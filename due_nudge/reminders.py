"""Collection Reminder records: whether an instalment was already reminded at a stage.

One record per (instalment, stage) that a draft is about, whatever the channel: an
instalment gets one reminder per stage, by email or WhatsApp, not both. The record
keeps the channel of its draft. Its status follows the draft:

	draft Draft / Pending Approval / Approved / Sending  -> Pending
	draft Sent / Delivered / Read                        -> Sent (is_dry_run as sent)
	draft Failed                                         -> Failed
	rejected by a person before it was approved,
	or a failed draft cancelled instead of retried       -> Rejected
	draft Expired, cancelled by the system, or an
	approved draft cancelled by a person                 -> Cancelled

A line is blocked from a new reminder at a stage when a record exists that is
Pending, Failed, Rejected or Sent for real. A dry-run Sent record blocks only while
dry-run is still on (decision D-1); otherwise dry-run would re-draft every day.

``dedupe_key`` is unique in the database. It is set while a record is Pending, Failed,
Rejected or Sent for real, and empty otherwise, so two overlapping scans cannot both
create a live reminder for the same instalment and stage.
"""

from __future__ import annotations

from collections.abc import Iterable

import frappe

from due_nudge.constants import (
	APPROVED,
	CANCELLED,
	CHANNEL_EMAIL,
	DRAFT,
	EXPIRED,
	FAILED,
	PENDING_APPROVAL,
	SENDING,
	SENT_STATUSES,
)

DOCTYPE = "Collection Reminder"

R_PENDING = "Pending"
R_SENT = "Sent"
R_FAILED = "Failed"
R_REJECTED = "Rejected"
R_CANCELLED = "Cancelled"

# Draft statuses whose reminder records are Pending.
DRAFT_IN_FLIGHT = (DRAFT, PENDING_APPROVAL, APPROVED, SENDING)


class DuplicateReminder(frappe.ValidationError):
	"""Another job created the same reminder at the same time."""


def line_key(line: dict) -> tuple[str, str, str]:
	"""Identity of an instalment: invoice, schedule row and due date."""
	return (line["sales_invoice"], line.get("schedule_row") or "", str(line["due_date"]))


def dedupe_key(line: dict, stage: str) -> str:
	"""Unique while the reminder blocks a new one. Channel is not part of it (Phase 2)."""
	invoice, row, due = line_key(line)
	return f"{invoice}|{row or '-'}|{due}|{stage}"


# ------------------------------------------------------------------ reading


def records_for_lines(lines: Iterable[dict]) -> list[frappe._dict]:
	invoices = sorted({line["sales_invoice"] for line in lines})
	if not invoices:
		return []
	return frappe.get_all(
		DOCTYPE,
		filters={"sales_invoice": ["in", invoices]},
		fields=[
			"name",
			"status",
			"is_dry_run",
			"sales_invoice",
			"schedule_row",
			"due_date",
			"stage",
			"draft",
			"released_after_part_payment",
		],
	)


def blocking_index(
	records: Iterable[dict], *, dry_run_on: bool, ignore_drafts: Iterable[str] = ()
) -> set[tuple]:
	"""(line key + stage) pairs that must not get a new reminder.

	``ignore_drafts``: open drafts the scan is about to replace; their Pending records
	do not block, since the new draft takes their lines over.
	"""
	ignore = set(ignore_drafts)
	blocked: set[tuple] = set()
	for r in records:
		key = (*line_key(r), r["stage"])
		if r["status"] == R_PENDING:
			if r.get("draft") not in ignore:
				blocked.add(key)
		elif r["status"] in (R_FAILED, R_REJECTED):
			blocked.add(key)
		elif r["status"] == R_SENT and r.get("released_after_part_payment"):
			continue  # part paid since, and the rule allows the same stage again
		elif r["status"] == R_SENT and (not r.get("is_dry_run") or dry_run_on):
			blocked.add(key)
	return blocked


# ------------------------------------------------------------------ writing


def create_records(draft, lines_with_rules: list[tuple[dict, dict]]) -> list[str]:
	"""Create Pending records for a new draft. Raises DuplicateReminder on a unique-key clash."""
	names = []
	for line, rule in lines_with_rules:
		doc = frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"status": R_PENDING,
				"customer": draft.customer,
				"company": draft.company,
				"currency": draft.currency,
				"sales_invoice": line["sales_invoice"],
				"schedule_row": line.get("schedule_row") or "",
				"due_date": line["due_date"],
				"outstanding_at_reminder": line.get("outstanding_amount"),
				"stage": rule["stage_name"],
				"rule": rule["name"],
				"days_offset": int(rule.get("days_offset") or 0),
				"channel": draft.channel or CHANNEL_EMAIL,
				"draft": draft.name,
				"dedupe_key": dedupe_key(line, rule["stage_name"]),
			}
		)
		doc.flags.ignore_permissions = True
		try:
			doc.db_insert()
		except (frappe.DuplicateEntryError, frappe.UniqueValidationError) as e:
			frappe.clear_last_message()
			raise DuplicateReminder(
				frappe._("Reminder for {0} at stage {1} was created by another job.").format(
					line["sales_invoice"], rule["stage_name"]
				)
			) from e
		names.append(doc.name)
	return names


def _update(names: list[str], status: str, *, keep_key: bool, **values) -> None:
	for name in names:
		row = frappe.db.get_value(
			DOCTYPE, name, ["sales_invoice", "schedule_row", "due_date", "stage"], as_dict=True
		)
		key = dedupe_key(row, row.stage) if keep_key else None
		frappe.db.set_value(
			DOCTYPE, name, {"status": status, "dedupe_key": key, **values}, update_modified=True
		)


def records_of_draft(draft_name: str, statuses: Iterable[str] | None = None) -> list[str]:
	filters = {"draft": draft_name}
	if statuses:
		filters["status"] = ["in", list(statuses)]
	return frappe.get_all(DOCTYPE, filters=filters, pluck="name")


def sync_with_draft(
	draft_name: str, new_status: str, old_status: str | None = None, *, by_person: bool = False
) -> None:
	"""Move the draft's reminder records to match a draft status change."""
	if new_status in DRAFT_IN_FLIGHT:
		# Includes Retry (Failed -> Approved) and Send Back.
		_update(records_of_draft(draft_name, (R_FAILED,)), R_PENDING, keep_key=True)
		return
	open_records = records_of_draft(draft_name, (R_PENDING, R_FAILED))
	if new_status in SENT_STATUSES:
		# Delivered / Read without a Sent step (queued WhatsApp sends) count as sent.
		values = frappe.db.get_value("Collection Draft", draft_name, ["is_dry_run", "sent_on"], as_dict=True)
		_update(
			open_records,
			R_SENT,
			keep_key=not values.is_dry_run,
			is_dry_run=values.is_dry_run,
			sent_on=values.sent_on,
		)
	elif new_status == FAILED:
		# Also a Sent draft whose queued email was stopped or bounced.
		_update(
			records_of_draft(draft_name, (R_PENDING, R_SENT, R_FAILED)), R_FAILED, keep_key=True, is_dry_run=0
		)
	elif new_status == CANCELLED and by_person and old_status in (DRAFT, PENDING_APPROVAL, FAILED):
		# A person decided not to send this reminder: do not recreate it for the same stage (D-2).
		_update(open_records, R_REJECTED, keep_key=True)
	elif new_status in (CANCELLED, EXPIRED):
		_update(open_records, R_CANCELLED, keep_key=False)


def system_cancel(draft_name: str) -> None:
	"""Release the records of a draft cancelled by the system (paid, do-not-contact, ...)."""
	_update(records_of_draft(draft_name, (R_PENDING, R_FAILED)), R_CANCELLED, keep_key=False)


def cancel_lines(draft_name: str, keep_line_keys: set[tuple]) -> None:
	"""Release records of lines dropped from a draft (paid before sending)."""
	for r in frappe.get_all(
		DOCTYPE,
		filters={"draft": draft_name, "status": R_PENDING},
		fields=["name", "sales_invoice", "schedule_row", "due_date"],
	):
		if line_key(r) not in keep_line_keys:
			_update([r.name], R_CANCELLED, keep_key=False)


def release_after_part_payment(sales_invoices: Iterable[str]) -> list[str]:
	"""Sent reminders whose line was part paid since, under a rule that allows the same
	stage again (Collection Rule "Remind Again After Part Payment"). Their key is cleared,
	so the next scan can remind the line at that stage for what is left.
	"""
	from due_nudge import instalments

	invoices = sorted(set(sales_invoices))
	if not invoices:
		return []
	rules = set(
		frappe.get_all("Collection Rule", filters={"remind_again_after_part_payment": 1}, pluck="name")
	)
	if not rules:
		return []
	released = []
	for si in invoices:
		live = instalments.live_outstanding_by_line(si)
		for r in frappe.get_all(
			DOCTYPE,
			filters={
				"sales_invoice": si,
				"status": R_SENT,
				"released_after_part_payment": 0,
				"rule": ["in", list(rules)],
			},
			fields=["name", "schedule_row", "outstanding_at_reminder"],
		):
			now_due = live.get(r.schedule_row or "", 0) if r.schedule_row else sum(live.values())
			if 0 < now_due < float(r.outstanding_at_reminder or 0) - 0.005:
				frappe.db.set_value(DOCTYPE, r.name, {"released_after_part_payment": 1, "dedupe_key": None})
				released.append(r.name)
	return released


def stage_of_draft(draft_name: str) -> frappe._dict | None:
	"""The most advanced Pending record of a draft (decides the draft's stage)."""
	rows = frappe.get_all(
		DOCTYPE,
		filters={"draft": draft_name, "status": R_PENDING},
		fields=["stage", "rule", "days_offset"],
	)
	if not rows:
		return None
	priorities = {
		r.name: int(r.priority or 0)
		for r in frappe.get_all(
			"Collection Rule",
			filters={"name": ["in", [r.rule for r in rows if r.rule]]},
			fields=["name", "priority"],
		)
	}
	return max(rows, key=lambda r: (int(r.days_offset or 0), priorities.get(r.rule, 0), r.stage))


# ------------------------------------------------------------------ backfill (patch)


def status_for_existing_draft(draft) -> tuple[str, bool]:
	"""(record status, is_dry_run) for a draft made before reminder records existed."""
	if draft.status in DRAFT_IN_FLIGHT:
		return R_PENDING, False
	if draft.status in SENT_STATUSES:
		return R_SENT, bool(draft.is_dry_run)
	if draft.status == FAILED:
		return R_FAILED, False
	if draft.status == CANCELLED and draft.cancelled_by and not draft.approved_by:
		return R_REJECTED, False
	return R_CANCELLED, False


def backfill_draft(draft) -> int:
	"""Create reminder records for an existing draft, at the draft's stage, matching its status.

	Older versions could create duplicate drafts; a record whose key is already taken is
	kept for the audit trail without a key.
	"""
	if frappe.db.exists(DOCTYPE, {"draft": draft.name}):
		return 0
	status, dry = status_for_existing_draft(draft)
	offset = frappe.db.get_value("Collection Rule", draft.rule, "days_offset") if draft.rule else 0
	made = 0
	for row in draft.invoices:
		line = {
			"sales_invoice": row.sales_invoice,
			"schedule_row": row.schedule_row or "",
			"due_date": row.due_date,
		}
		blocks = status in (R_PENDING, R_FAILED, R_REJECTED) or (status == R_SENT and not dry)
		key = dedupe_key(line, draft.stage) if blocks else None
		if key and frappe.db.exists(DOCTYPE, {"dedupe_key": key}):
			key = None
		doc = frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"status": status,
				"is_dry_run": int(dry),
				"customer": draft.customer,
				"company": draft.company,
				"currency": draft.currency,
				"sales_invoice": row.sales_invoice,
				"schedule_row": row.schedule_row or "",
				"due_date": row.due_date,
				"stage": draft.stage,
				"rule": draft.rule,
				"days_offset": int(offset or 0),
				"channel": draft.channel or CHANNEL_EMAIL,
				"draft": draft.name,
				"sent_on": draft.sent_on if status == R_SENT else None,
				"dedupe_key": key,
			}
		)
		doc.db_insert()
		made += 1
	return made
