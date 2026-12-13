"""Aging scan: read open Sales Invoice instalments, group per customer, create Collection Drafts.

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

from due_nudge import approval, channels, drafts, guards, holds, instalments, reminders, rules
from due_nudge.constants import CHANNEL_EMAIL, CHANNEL_WHATSAPP, COLLECTIONS_MANAGER
from due_nudge.settings import get_settings, is_kill_switch_on


@dataclass
class CustomerAging:
	"""Open instalments of one customer in one company and currency.

	``invoices`` holds one line per instalment (Payment Schedule row) that is due
	or about to be due; an invoice with several instalments can appear more than once.
	"""

	customer: str
	customer_name: str
	customer_group: str | None
	company: str
	currency: str
	as_of: dt.date
	invoices: list[dict] = field(default_factory=list)
	# The instalment whose stage the draft is about (set by the scan); defaults to the most overdue.
	stage_line: dict | None = None

	@property
	def total_outstanding(self) -> float:
		return flt(sum(flt(i["outstanding_amount"]) for i in self.invoices), 2)

	@property
	def credits_applied(self) -> float:
		"""Credits on account taken off the lines on this draft (credit notes, advances)."""
		return flt(sum(flt(i.get("credit_applied")) for i in self.invoices), 2)

	@property
	def key_days(self) -> int:
		"""Days overdue of the most overdue instalment (negative = not yet due)."""
		return max(i["days_overdue"] for i in self.invoices)

	@property
	def trigger_line(self) -> dict:
		"""The instalment that sets the draft's stage, else the most overdue one."""
		if self.stage_line is not None:
			return self.stage_line
		return min(self.invoices, key=lambda i: (-i["days_overdue"], i["sales_invoice"], i["due_date"]))

	@property
	def trigger_invoice(self) -> str:
		return self.trigger_line["sales_invoice"]

	@property
	def trigger_due_date(self) -> dt.date:
		return self.trigger_line["due_date"]


def days_overdue(due_date, as_of) -> int:
	"""Positive = overdue by N days, 0 = due today, negative = due in N days."""
	return date_diff(getdate(as_of), getdate(due_date))


def fetch_open_lines(as_of, lookahead_days: int = 0) -> list[dict]:
	"""Open instalments due on or before as_of + lookahead (see due_nudge.instalments)."""
	return instalments.fetch_open_due_lines(add_days(getdate(as_of), max(0, lookahead_days)))


def group_by_customer(lines: list[dict], as_of) -> list[CustomerAging]:
	as_of = getdate(as_of)
	groups: dict[tuple, CustomerAging] = {}
	for line in sorted(lines, key=lambda r: (getdate(r["due_date"]), r["sales_invoice"])):
		key = (line["customer"], line["company"], line["currency"])
		if key not in groups:
			groups[key] = CustomerAging(
				customer=line["customer"],
				customer_name=line.get("customer_name") or line["customer"],
				customer_group=line.get("customer_group"),
				company=line["company"],
				currency=line["currency"],
				as_of=as_of,
			)
		groups[key].invoices.append(
			{
				"sales_invoice": line["sales_invoice"],
				"schedule_row": line.get("schedule_row") or "",
				"payment_term": line.get("payment_term"),
				"posting_date": getdate(line["posting_date"]),
				"due_date": getdate(line["due_date"]),
				"days_overdue": days_overdue(line["due_date"], as_of),
				"grand_total": flt(line["grand_total"]),
				"outstanding_amount": flt(line["outstanding_amount"]),
				"ledger_outstanding": flt(line.get("ledger_outstanding", line["outstanding_amount"])),
				"credit_applied": flt(line.get("credit_applied")),
			}
		)
	return list(groups.values())


# ------------------------------------------------------------------ scan


def run_scan(as_of=None, triggered_by: str = "Scheduler", run_name: str | None = None) -> str:
	"""Run the aging scan and return the Collection Run name.

	`run_name` is a Collection Run created in status Queued by "Run scan now".
	"""
	as_of = getdate(as_of or nowdate())
	settings = get_settings()
	values = {
		"status": "Running",
		"triggered_by": triggered_by,
		"run_date": as_of,
		"dry_run": settings.dry_run,
		"started_on": now_datetime(),
	}
	if run_name:
		run = frappe.get_doc("Collection Run", run_name)
		run.update(values)
		run.save(ignore_permissions=True)
	else:
		run = frappe.get_doc({"doctype": "Collection Run", **values})
		run.flags.ignore_permissions = True
		run.insert()
	_commit()

	log: list[dict] = []
	counts = dict.fromkeys(
		(
			"invoices_scanned",
			"customers_scanned",
			"drafts_created",
			"drafts_superseded",
			"skipped_do_not_contact",
			"skipped_disabled",
			"skipped_no_email",
			"skipped_no_rule",
			"skipped_duplicate",
			"skipped_below_minimum",
			"skipped_paused",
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

	if is_kill_switch_on() or settings.kill_switch:
		# The scan still runs so the queue stays current; the sender sends nothing.
		run.kill_switch_on = 1
		log.append({"note": "Kill switch is on: drafts are created but nothing is sent until it is off"})

	try:
		rule_list = rules.get_enabled_rules()
		if not rule_list:
			return finish("Skipped", "No enabled Collection Rules")

		if guards.is_holiday(settings.holiday_list, as_of):
			log.append({"note": "Holiday: drafts are created, sending waits for the next working day"})

		lines = fetch_open_lines(as_of, rules.max_lookahead_days(rule_list))
		counts["invoices_scanned"] = len({line["sales_invoice"] for line in lines})
		customers = group_by_customer(lines, as_of)
		counts["customers_scanned"] = len(customers)

		for aging in customers:
			_process_customer(aging, rule_list, settings, run.name, counts, log)
			# Commit per customer (To-Do 16): locks, including the draft naming series,
			# are held for one customer, not the whole scan.
			_commit()
	except Exception:
		# Per-customer work is protected by savepoints; this catches failures outside it.
		frappe.log_error(title="Due Nudge aging scan failed")
		return finish("Failed", error=traceback.format_exc())

	return finish("Completed")


def _commit() -> None:
	if not frappe.flags.in_test:
		frappe.db.commit()


def _scan_skip_reason(settings) -> str | None:
	if not settings.enabled:
		return "Due Nudge is disabled in Collection Settings"
	if not settings.email_enabled:
		return "No channel enabled"
	return None


def _process_customer(aging: CustomerAging, rule_list, settings, run_name, counts, log) -> None:
	entry = {"customer": aging.customer, "company": aging.company, "currency": aging.currency}
	log.append(entry)

	if frappe.db.get_value("Customer", aging.customer, "disabled"):
		counts["skipped_disabled"] += 1
		entry["result"] = "Skipped: customer is disabled"
		return

	profile = guards.get_profile(aging.customer)
	if profile and profile.get("do_not_contact"):
		counts["skipped_do_not_contact"] += 1
		entry["result"] = "Skipped: do-not-contact (all channels)"
		return

	# Promises to pay, open disputes and "already paid" claims pause their invoices (Phase 4).
	paused = holds.remove_paused_lines(aging, holds.paused_invoices(aging.customer, aging.as_of, settings))
	if paused:
		entry["paused"] = paused
	if not aging.invoices:
		counts["skipped_paused"] += 1
		entry["result"] = "Paused: " + "; ".join(paused)
		return

	# The minimum is set per currency; a currency with no row has no minimum.
	limits = approval.currency_limits(settings, aging.currency)
	minimum = flt(limits.get("minimum_outstanding")) if limits else 0
	if minimum and aging.total_outstanding < minimum:
		counts["skipped_below_minimum"] += 1
		entry["result"] = f"Below minimum outstanding ({aging.currency} {minimum:,.2f})"
		return

	# Use the customer's current group; the invoice copy may be out of date.
	aging.customer_group = (
		frappe.db.get_value("Customer", aging.customer, "customer_group") or aging.customer_group
	)
	lineage = rules.group_lineage(aging.customer_group)
	rule_set = rules.rule_set_for(rule_list, lineage)

	# Each instalment gets its own stage: the latest rule its own days overdue has reached.
	staged = []
	for line in aging.invoices:
		rule = rules.pick_rule(rule_set, line["days_overdue"], aging.total_outstanding)
		if rule:
			staged.append((line, rule))
	if not staged:
		counts["skipped_no_rule"] += 1
		entry["result"] = f"No stage reached (most overdue: {aging.key_days} days)"
		return

	open_drafts = drafts.open_drafts_of(aging)
	records = reminders.records_for_lines(aging.invoices)
	blocked = reminders.blocking_index(records, dry_run_on=bool(settings.dry_run), ignore_drafts=open_drafts)
	needing = [
		(line, rule)
		for line, rule in staged
		if (*reminders.line_key(line), rule["stage_name"]) not in blocked
	]
	if not needing:
		counts["skipped_duplicate"] += 1
		entry["result"] = "Already reminded: every due instalment has a reminder at its stage"
		return

	in_open = {
		(*reminders.line_key(r), r["stage"])
		for r in records
		if r["status"] == reminders.R_PENDING and r.get("draft") in open_drafts
	}
	if open_drafts and all(
		(*reminders.line_key(line), rule["stage_name"]) in in_open for line, rule in needing
	):
		fill_missing_contacts(open_drafts, profile, settings)
		counts["skipped_duplicate"] += 1
		entry["result"] = f"Already drafted: {', '.join(open_drafts)}"
		return

	stage_line, rule = max(
		needing,
		key=lambda lr: (
			int(lr[1].get("days_offset") or 0),
			int(lr[1].get("priority") or 0),
			lr[0]["days_overdue"],
			lr[1].get("name") or "",
		),
	)
	aging.stage_line = stage_line

	# The draft's rule names the channel; the customer's contacts and consent decide.
	choice = channels.choose(rule.get("channel"), aging.customer, profile, settings)
	if not choice.channel:
		if choice.blocked_by_do_not_contact:
			counts["skipped_do_not_contact"] += 1
			entry["result"] = f"Skipped: {choice.reason}"
			return
		# No email or number: still make the draft so a person sees it and adds a contact.
		choice = channels.unreachable(rule, choice.reason)

	savepoint = "due_nudge_customer"
	frappe.db.savepoint(savepoint)
	try:
		counts["drafts_superseded"] += drafts.supersede_open_drafts(open_drafts, rule["stage_name"])
		draft = drafts.create_draft(
			aging,
			rule,
			settings,
			profile=profile,
			lineage=lineage,
			run=run_name,
			reminder_lines=needing,
			choice=choice,
		)
	except reminders.DuplicateReminder as exc:
		frappe.db.rollback(save_point=savepoint)
		counts["skipped_duplicate"] += 1
		entry["result"] = f"Skipped: {exc}"
		return
	except Exception as exc:
		frappe.db.rollback(save_point=savepoint)
		counts["errors_count"] += 1
		entry["result"] = f"Error: {frappe.utils.strip_html(str(exc))}"
		entry["error"] = traceback.format_exc(limit=-8)
		frappe.log_error(title=f"Due Nudge: draft failed for {aging.customer}")
		return

	counts["drafts_created"] += 1
	if choice.missing_contact:
		counts["skipped_no_email"] += 1
		draft.add_comment(
			"Info",
			f"Made without a recipient: {choice.reason}. Add an email or WhatsApp number on this "
			"reminder, or on the customer's contact, before approving.",
		)
	entry.update(
		result=f"Draft created, needs a contact: {choice.reason}"
		if choice.missing_contact
		else "Draft created",
		draft=draft.name,
		stage=rule["stage_name"],
		rule=rule["name"],
		channel=choice.channel,
		**({"channel_note": choice.reason} if choice.reason else {}),
		reminder_lines=len(needing),
	)


def fill_missing_contacts(draft_names, profile, settings) -> None:
	"""An open draft made without a recipient picks up a contact added since in ERPNext.
	Recipients a person typed are left alone."""
	from due_nudge import phones, sending

	for name in draft_names:
		d = frappe.db.get_value(
			"Collection Draft",
			name,
			[
				"name",
				"customer",
				"channel",
				"recipients",
				"whatsapp_number",
				"recipients_edited",
				"whatsapp_number_edited",
			],
			as_dict=True,
		)
		if not d:
			continue
		if d.channel == CHANNEL_WHATSAPP:
			if d.whatsapp_number or d.whatsapp_number_edited:
				continue
			number, source = phones.resolve_whatsapp_number(
				d.customer,
				profile,
				settings.default_country_code or "91",
			)
			if number:
				frappe.db.set_value(
					"Collection Draft",
					name,
					{"whatsapp_number": number, "whatsapp_number_source": source},
					update_modified=False,
				)
				frappe.get_doc("Collection Draft", name).add_comment(
					"Info", f"WhatsApp number added from the customer's contacts: {number}"
				)
		elif not d.recipients and not d.recipients_edited:
			sending.refresh_recipients(frappe.get_doc("Collection Draft", name))


# ------------------------------------------------------------------ entry points


def scheduled_scan() -> None:
	"""Daily scheduler entry."""
	if _scan_in_progress():
		return
	run_scan(triggered_by="Scheduler")


@frappe.whitelist()
def run_scan_now() -> str:
	"""'Run scan now' button on Collection Settings. Collections Manager only."""
	# Explicit check (frappe.only_for is skipped in tests, which would hide a regression).
	if not {COLLECTIONS_MANAGER, "System Manager"} & set(frappe.get_roles()):
		raise frappe.PermissionError(frappe._("Only a Collections Manager can run the scan."))
	if _scan_in_progress():
		frappe.throw(frappe._("A scan is already queued or running."))
	run = frappe.get_doc(
		{"doctype": "Collection Run", "status": "Queued", "triggered_by": "Manual", "run_date": nowdate()}
	)
	run.insert(ignore_permissions=True)
	frappe.enqueue(
		"due_nudge.aging.run_scan",
		queue="long",
		triggered_by="Manual",
		run_name=run.name,
		enqueue_after_commit=True,
		job_id="due_nudge_scan",
		deduplicate=True,
	)
	return run.name


def _scan_in_progress() -> bool:
	return bool(
		frappe.db.exists(
			"Collection Run",
			{
				"status": ["in", ["Queued", "Running"]],
				"modified": [">", add_to_date(now_datetime(), hours=-1)],
			},
		)
	)
