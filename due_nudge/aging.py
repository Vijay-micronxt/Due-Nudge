"""Aging scan: read open Sales Invoices, group per customer, create Collection Drafts.

One draft per (customer, company, currency). The scan creates drafts only;
it never sends. Sending happens in ``due_nudge.sending`` after approval.
"""

from __future__ import annotations

import datetime as dt
import json
import traceback
from dataclasses import dataclass, field

import frappe
from frappe.utils import add_days, add_to_date, date_diff, flt, getdate, now_datetime, nowdate

from due_nudge import drafts, guards, rules
from due_nudge.constants import CHANNEL_EMAIL, COLLECTIONS_MANAGER
from due_nudge.settings import get_settings, is_kill_switch_on

INVOICE_FIELDS = (
	"name",
	"customer",
	"customer_name",
	"customer_group",
	"company",
	"currency",
	"posting_date",
	"due_date",
	"grand_total",
	"outstanding_amount",
)


@dataclass
class CustomerAging:
	customer: str
	customer_name: str
	customer_group: str | None
	company: str
	currency: str
	as_of: dt.date
	invoices: list[dict] = field(default_factory=list)

	@property
	def total_outstanding(self) -> float:
		return flt(sum(flt(i["outstanding_amount"]) for i in self.invoices), 2)

	@property
	def key_days(self) -> int:
		"""Days overdue of the most overdue invoice (negative = not yet due)."""
		return max(i["days_overdue"] for i in self.invoices)

	@property
	def trigger_invoice(self) -> str:
		"""The invoice that drives the stage: most overdue, then oldest name for stability."""
		return min(self.invoices, key=lambda i: (-i["days_overdue"], i["sales_invoice"]))["sales_invoice"]


def days_overdue(due_date, as_of) -> int:
	"""Positive = overdue by N days, 0 = due today, negative = due in N days."""
	return date_diff(getdate(as_of), getdate(due_date))


def fetch_open_invoices(as_of, lookahead_days: int = 0) -> list[dict]:
	"""Submitted Sales Invoices with a positive outstanding due on or before as_of + lookahead."""
	return frappe.get_all(
		"Sales Invoice",
		filters={
			"docstatus": 1,
			"outstanding_amount": [">", 0],
			"due_date": ["<=", add_days(getdate(as_of), max(0, lookahead_days))],
		},
		fields=list(INVOICE_FIELDS),
		order_by="due_date asc, name asc",
	)


def group_by_customer(invoice_rows: list[dict], as_of) -> list[CustomerAging]:
	as_of = getdate(as_of)
	groups: dict[tuple, CustomerAging] = {}
	for row in invoice_rows:
		key = (row["customer"], row["company"], row["currency"])
		if key not in groups:
			groups[key] = CustomerAging(
				customer=row["customer"],
				customer_name=row.get("customer_name") or row["customer"],
				customer_group=row.get("customer_group"),
				company=row["company"],
				currency=row["currency"],
				as_of=as_of,
			)
		groups[key].invoices.append(
			{
				"sales_invoice": row["name"],
				"posting_date": getdate(row["posting_date"]),
				"due_date": getdate(row["due_date"]),
				"days_overdue": days_overdue(row["due_date"], as_of),
				"grand_total": flt(row["grand_total"]),
				"outstanding_amount": flt(row["outstanding_amount"]),
			}
		)
	return list(groups.values())


# ------------------------------------------------------------------ scan


def run_scan(as_of=None, triggered_by: str = "Scheduler") -> str:
	"""Run the aging scan and return the Collection Run name."""
	as_of = getdate(as_of or nowdate())
	settings = get_settings()

	run = frappe.get_doc(
		{
			"doctype": "Collection Run",
			"status": "Running",
			"triggered_by": triggered_by,
			"run_date": as_of,
			"dry_run": settings.dry_run,
			"started_on": now_datetime(),
		}
	)
	run.flags.ignore_permissions = True
	run.insert()

	log: list[dict] = []
	counts = dict.fromkeys(
		(
			"invoices_scanned",
			"customers_scanned",
			"drafts_created",
			"drafts_superseded",
			"skipped_do_not_contact",
			"skipped_no_rule",
			"skipped_duplicate",
			"skipped_below_minimum",
			"errors_count",
		),
		0,
	)

	def finish(status: str, skip_reason: str | None = None, error: str | None = None):
		run.update(
			{
				**counts,
				"status": status,
				"skip_reason": skip_reason,
				"error": error,
				"finished_on": now_datetime(),
				"log": json.dumps(log, indent=1, default=str),
			}
		)
		run.save(ignore_permissions=True)
		frappe.db.set_single_value(
			"Collection Settings", {"last_scan_on": run.finished_on, "last_run": run.name}
		)
		return run.name

	skip = _scan_skip_reason(settings)
	if skip:
		return finish("Skipped", skip)

	try:
		rule_list = rules.get_enabled_rules(CHANNEL_EMAIL)
		if not rule_list:
			return finish("Skipped", "No enabled Collection Rules")

		if guards.is_holiday(settings.holiday_list, as_of):
			log.append({"note": "Holiday: drafts are created, sending waits for the next working day"})

		invoice_rows = fetch_open_invoices(as_of, rules.max_lookahead_days(rule_list))
		counts["invoices_scanned"] = len(invoice_rows)
		customers = group_by_customer(invoice_rows, as_of)
		counts["customers_scanned"] = len(customers)

		for aging in customers:
			if is_kill_switch_on():
				log.append({"note": "Kill switch turned on during the scan; stopped"})
				break
			_process_customer(aging, rule_list, settings, run.name, counts, log)
	except Exception:
		# Per-customer work is protected by savepoints; this catches failures outside it.
		frappe.log_error(title="Due Nudge aging scan failed")
		return finish("Failed", error=traceback.format_exc())

	return finish("Completed")


def _scan_skip_reason(settings) -> str | None:
	if is_kill_switch_on() or settings.kill_switch:
		return "Kill switch is on"
	if not settings.enabled:
		return "Due Nudge is disabled in Collection Settings"
	if not settings.email_enabled:
		return "No channel enabled"
	return None


def _process_customer(aging: CustomerAging, rule_list, settings, run_name, counts, log) -> None:
	entry = {"customer": aging.customer, "company": aging.company, "currency": aging.currency}
	log.append(entry)

	block = guards.customer_contact_block(aging.customer, CHANNEL_EMAIL)
	if not block.ok:
		counts["skipped_do_not_contact"] += 1
		entry["result"] = block.reason
		return

	if flt(settings.minimum_outstanding) and aging.total_outstanding < flt(settings.minimum_outstanding):
		counts["skipped_below_minimum"] += 1
		entry["result"] = "Below minimum outstanding"
		return

	# Use the customer's current group; the invoice copy may be out of date.
	aging.customer_group = (
		frappe.db.get_value("Customer", aging.customer, "customer_group") or aging.customer_group
	)
	lineage = rules.group_lineage(aging.customer_group)
	rule = rules.match_rule(rule_list, lineage, aging.key_days, aging.total_outstanding)
	if not rule:
		counts["skipped_no_rule"] += 1
		entry["result"] = f"No stage reached (most overdue: {aging.key_days} days)"
		return

	duplicate = drafts.find_duplicate(aging, rule["name"])
	if duplicate:
		counts["skipped_duplicate"] += 1
		entry["result"] = f"Already drafted: {duplicate}"
		return

	savepoint = "due_nudge_customer"
	frappe.db.savepoint(savepoint)
	try:
		counts["drafts_superseded"] += drafts.supersede_open_drafts(aging, rule["stage_name"])
		draft = drafts.create_draft(
			aging,
			rule,
			settings,
			profile=guards.get_profile(aging.customer),
			lineage=lineage,
			run=run_name,
		)
	except Exception:
		frappe.db.rollback(save_point=savepoint)
		counts["errors_count"] += 1
		entry["result"] = "Error"
		entry["error"] = traceback.format_exc(limit=-8)
		frappe.log_error(title=f"Due Nudge: draft failed for {aging.customer}")
		return

	counts["drafts_created"] += 1
	entry.update(result="Draft created", draft=draft.name, stage=rule["stage_name"], rule=rule["name"])


# ------------------------------------------------------------------ entry points


def scheduled_scan() -> None:
	"""Daily scheduler entry."""
	if _scan_in_progress():
		return
	run_scan(triggered_by="Scheduler")


@frappe.whitelist()
def run_scan_now() -> str:
	"""'Run scan now' button on Collection Settings. Collections Manager only."""
	frappe.only_for((COLLECTIONS_MANAGER, "System Manager"))
	if _scan_in_progress():
		frappe.throw(frappe._("A scan is already running."))
	frappe.enqueue(
		"due_nudge.aging.run_scan",
		queue="long",
		triggered_by="Manual",
		enqueue_after_commit=True,
		job_id="due_nudge_scan",
		deduplicate=True,
	)
	return "queued"


def _scan_in_progress() -> bool:
	return bool(
		frappe.db.exists(
			"Collection Run",
			{"status": "Running", "started_on": [">", add_to_date(now_datetime(), hours=-1)]},
		)
	)
