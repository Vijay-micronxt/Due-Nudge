"""Sending approved Collection Drafts by email through the Frappe Email Queue.

Order of checks for each draft (any failure stops the send):
	1. Global gate: kill switch, enabled, channel, holiday, quiet hours  -> defer
	2. Draft must still be Approved
	3. Customer disabled / do-not-contact                              -> Cancelled
	4. Daily cap per customer                                          -> defer
	5. Recipient present                                               -> Failed
	6. Pre-send balance check (re-read each instalment and the credits on account):
	     all paid                                                       -> Cancelled
	     any balance changed: paid lines dropped, stage re-picked; re-rendered and sent,
	     or back to Pending Approval if the message was edited by hand
	7. Kill switch re-read right before handing off
	8. dry_run: log payload only and mark Sent (is_dry_run = 1); otherwise queue the email
"""

from __future__ import annotations

import datetime as dt
import json
import traceback
from dataclasses import dataclass, field

import frappe
from frappe.utils import flt, getdate, now_datetime, split_emails

from due_nudge import drafts, guards, instalments
from due_nudge.constants import (
	APPROVED,
	CANCELLED,
	CHANNEL_EMAIL,
	FAILED,
	PENDING_APPROVAL,
	SENDING,
	SENT,
)
from due_nudge.settings import get_settings, is_kill_switch_on

DRY_RUN_MESSAGE_ID = "DRY-RUN"

# Send outcomes
OUTCOME_SENT = "Sent"
OUTCOME_DRY_RUN = "Dry Run"
OUTCOME_DEFERRED = "Deferred"
OUTCOME_CANCELLED = "Cancelled"
OUTCOME_FAILED = "Failed"
OUTCOME_REAPPROVAL = "Needs Re-approval"
OUTCOME_SKIPPED = "Skipped"


@dataclass
class SendResult:
	outcome: str
	reason: str = ""


@dataclass
class PreSendResult:
	total: float
	changed: bool
	all_paid: bool
	# Keyed by the draft's child row name: amount still to collect, and the ledger amount.
	current: dict[str, float] = field(default_factory=dict)
	ledger: dict[str, float] = field(default_factory=dict)


# ------------------------------------------------------------------ pre-send check


def _live_line(
	live: dict[str, dict[str, dict]], sales_invoice: str, schedule_row: str | None
) -> tuple[float, float]:
	"""(amount to collect, ledger amount) of one draft line; paid or cancelled lines are (0, 0)."""
	lines = live.get(sales_invoice, {})
	if schedule_row:
		line = lines.get(schedule_row)
		return (
			(flt(line["outstanding_amount"], 2), flt(line["ledger_outstanding"], 2)) if line else (0.0, 0.0)
		)
	# No schedule row recorded: the whole invoice (drafts made before instalment tracking).
	return (
		flt(sum(r["outstanding_amount"] for r in lines.values()), 2),
		flt(sum(r["ledger_outstanding"] for r in lines.values()), 2),
	)


def pre_send_check(draft) -> PreSendResult:
	"""Re-read every instalment on the draft and compare with the amounts at draft time.

	Reads the customer's open instalments and credits on account from the ledger now,
	so a payment, credit note or advance posted after drafting is taken into account.
	``current`` is keyed by the draft's child row name, since one invoice can have
	several instalments on the same draft.
	"""
	live = instalments.live_lines(draft.customer, draft.company, draft.currency)
	current: dict[str, float] = {}
	ledger: dict[str, float] = {}
	changed = False
	for row in draft.invoices:
		now_amt, ledger_amt = _live_line(live, row.sales_invoice, row.schedule_row)
		current[row.name], ledger[row.name] = now_amt, ledger_amt
		row.db_set("pre_send_outstanding", now_amt, update_modified=False)
		if now_amt != flt(row.outstanding_amount, 2):
			changed = True
	total = flt(sum(current.values()), 2)
	return PreSendResult(total=total, changed=changed, all_paid=total <= 0, current=current, ledger=ledger)


REFRESH_SEND = "send"
REFRESH_REAPPROVE = "reapprove"
REFRESH_CANCELLED = "cancelled"


def refresh_draft_after_change(draft, check: PreSendResult) -> str:
	"""Drop paid instalments, update amounts and re-pick the stage after a balance change.

	The reminder records of paid lines are released, and the draft's stage becomes the
	most advanced stage among the lines it still reminds about. If none of those lines
	is left, the draft is cancelled (returns "cancelled"): the remaining lines were
	already reminded at their stage.

	If nobody edited the subject or body by hand, the message is re-rendered from its
	template with the new amounts and stage, and the draft stays Approved, so it is sent
	in this same run (returns "send"). A hand-edited message cannot be re-rendered safely,
	so that draft goes back to Pending Approval (returns "reapprove").
	"""
	from due_nudge import reminders
	from due_nudge.aging import CustomerAging, days_overdue

	as_of = getdate()
	aging = CustomerAging(
		customer=draft.customer,
		customer_name=draft.customer_name or draft.customer,
		customer_group=None,
		company=draft.company,
		currency=draft.currency,
		as_of=as_of,
	)
	keep = [r for r in draft.invoices if check.current.get(r.name, 0) > 0]
	for row in keep:
		row.outstanding_amount = check.current[row.name]
		row.ledger_outstanding = check.ledger.get(row.name) or row.outstanding_amount
		row.credit_applied = flt(row.ledger_outstanding - row.outstanding_amount, 2)
		row.days_overdue = days_overdue(row.due_date, as_of)
		aging.invoices.append(
			{
				"sales_invoice": row.sales_invoice,
				"schedule_row": row.schedule_row or "",
				"payment_term": row.payment_term,
				"posting_date": row.posting_date,
				"due_date": row.due_date,
				"days_overdue": row.days_overdue,
				"grand_total": row.invoice_total,
				"outstanding_amount": row.outstanding_amount,
				"ledger_outstanding": row.ledger_outstanding,
				"credit_applied": row.credit_applied,
			}
		)
	reminders.cancel_lines(draft.name, {reminders.line_key(line) for line in aging.invoices})
	best = reminders.stage_of_draft(draft.name)
	old_total, old_stage = draft.total_outstanding, draft.stage
	summary = (
		f"Balances changed after approval: total {flt(old_total, 2)} → {aging.total_outstanding}, "
		f"{len(keep)} line(s) still due."
	)
	if not best:
		drafts.set_system_status(
			draft.name,
			CANCELLED,
			f"{summary} The instalments this reminder was for are paid; the others were already reminded at their stage.",
		)
		return REFRESH_CANCELLED

	draft.set("invoices", keep)
	draft.total_outstanding = aging.total_outstanding
	draft.credits_applied = aging.credits_applied
	draft.max_days_overdue = aging.key_days
	draft.stage, draft.rule = best.stage, best.rule
	if draft.stage != old_stage:
		summary += f" Stage {old_stage} → {draft.stage}."
	send_now = bool(draft.email_template) and not draft.body_edited
	if send_now:
		template = (
			frappe.db.get_value("Collection Rule", draft.rule, "email_template") or draft.email_template
		)
		draft.email_template = template
		contact_name = drafts.resolve_recipients(draft.customer, guards.get_profile(draft.customer))[2]
		draft.subject, draft.body = drafts.render_email(template, aging, draft.stage, contact_name)
	else:
		draft.approved_by = None
		draft.approved_on = None
	draft.flags.system_update = True
	draft.flags.ignore_permissions = True
	draft.save()

	if send_now:
		draft.add_comment(
			"Info", f"{summary} Message re-rendered from the template and sent without re-approval."
		)
		return REFRESH_SEND
	drafts.set_system_status(
		draft.name,
		PENDING_APPROVAL,
		f"{summary} The message was edited by hand, so it was not re-rendered; please update and re-approve.",
	)
	return REFRESH_REAPPROVE


# ------------------------------------------------------------------ send one draft


def _defer(draft_name: str, reason: str) -> SendResult:
	frappe.db.set_value(
		"Collection Draft",
		draft_name,
		{"last_attempt_on": now_datetime(), "status_reason": f"Waiting: {reason}"},
		update_modified=False,
	)
	return SendResult(OUTCOME_DEFERRED, reason)


def build_email_payload(draft, settings) -> dict:
	return {
		"channel": CHANNEL_EMAIL,
		"recipients": split_emails(draft.recipients or ""),
		"cc": split_emails(draft.cc or ""),
		"sender_account": settings.email_account or None,
		"subject": draft.subject,
		"message": draft.body,
		"reference_doctype": "Collection Draft",
		"reference_name": draft.name,
		"invoices": [r.sales_invoice for r in draft.invoices],
		"total_outstanding": draft.total_outstanding,
		"currency": draft.currency,
	}


def send_draft(draft_name: str, settings=None, now: dt.datetime | None = None) -> SendResult:
	settings = settings or get_settings()
	now = now or now_datetime()

	gate = guards.sending_allowed(settings, now, CHANNEL_EMAIL)
	if not gate.ok:
		return _defer(draft_name, gate.reason)

	draft = frappe.get_doc("Collection Draft", draft_name, for_update=True)
	if draft.status != APPROVED:
		return SendResult(OUTCOME_SKIPPED, f"Status is {draft.status}")

	block = guards.customer_contact_block(draft.customer, draft.channel or CHANNEL_EMAIL)
	if not block.ok:
		drafts.set_system_status(draft.name, CANCELLED, block.reason)
		return SendResult(OUTCOME_CANCELLED, block.reason)

	if guards.is_daily_cap_reached(draft.customer, int(settings.daily_cap_per_customer or 0), now):
		return _defer(draft.name, "Daily cap per customer reached")

	if not drafts.has_usable_email(draft.customer, guards.get_profile(draft.customer)):
		reason = "Customer has no usable email address any more (collections contact or primary contact)"
		drafts.set_system_status(draft.name, FAILED, reason, error=reason)
		return SendResult(OUTCOME_FAILED, reason)

	if not split_emails(draft.recipients or ""):
		drafts.set_system_status(draft.name, FAILED, "No recipient email address", error="No recipient")
		return SendResult(OUTCOME_FAILED, "No recipient email address")

	check = pre_send_check(draft)
	frappe.db.set_value(
		"Collection Draft", draft.name, "pre_send_outstanding", check.total, update_modified=False
	)
	if check.all_paid:
		drafts.set_system_status(draft.name, CANCELLED, "All invoices are paid; nothing to chase")
		return SendResult(OUTCOME_CANCELLED, "All invoices paid")
	if check.changed:
		refreshed = refresh_draft_after_change(draft, check)
		if refreshed == REFRESH_CANCELLED:
			return SendResult(OUTCOME_CANCELLED, "Reminder lines paid")
		if refreshed == REFRESH_REAPPROVE:
			return SendResult(OUTCOME_REAPPROVAL, "Balances changed and the message was edited by hand")

	drafts.set_system_status(draft.name, SENDING, None, last_attempt_on=now)
	payload = build_email_payload(draft, settings)

	# Last-moment safety checks: kill switch and dry run are re-read from the database.
	if is_kill_switch_on():
		drafts.set_system_status(draft.name, APPROVED, "Kill switch turned on before sending")
		return SendResult(OUTCOME_DEFERRED, "Kill switch is on")
	dry_run = bool(frappe.db.get_single_value("Collection Settings", "dry_run", cache=False))

	if dry_run:
		drafts.set_system_status(
			draft.name,
			SENT,
			"Dry run: logged only, not sent",
			is_dry_run=1,
			sent_on=now,
			provider_message_id=DRY_RUN_MESSAGE_ID,
			sent_payload=drafts.payload_json(payload),
			provider_response=drafts.payload_json({"dry_run": True, "sent": False}),
			error=None,
		)
		return SendResult(OUTCOME_DRY_RUN)

	try:
		queue = frappe.sendmail(
			recipients=payload["recipients"],
			cc=payload["cc"],
			sender=_sender_address(settings.email_account),
			subject=payload["subject"],
			message=payload["message"],
			reference_doctype="Collection Draft",
			reference_name=draft.name,
			delayed=True,
		)
	except Exception:
		err = traceback.format_exc(limit=-8)
		drafts.set_system_status(
			draft.name,
			FAILED,
			"Email could not be queued",
			error=err,
			sent_payload=drafts.payload_json(payload),
		)
		frappe.log_error(title=f"Due Nudge: email failed for {draft.name}")
		return SendResult(OUTCOME_FAILED, "Email could not be queued")

	queue_name = getattr(queue, "name", None)
	drafts.set_system_status(
		draft.name,
		SENT,
		"Handed to the Frappe email queue",
		is_dry_run=0,
		sent_on=now,
		provider_message_id=queue_name,
		sent_payload=drafts.payload_json(payload),
		provider_response=drafts.payload_json(
			{"email_queue": queue_name, "status": getattr(queue, "status", None)}
		),
		error=None,
	)
	return SendResult(OUTCOME_SENT)


def _sender_address(email_account: str | None) -> str | None:
	if not email_account:
		return None
	return frappe.db.get_value("Email Account", email_account, "email_id")


# ------------------------------------------------------------------ queue processing


def process_send_queue() -> dict[str, int]:
	"""Try to send every Approved draft. Runs hourly and after each approval."""
	settings = get_settings()
	gate = guards.sending_allowed(settings)
	if not gate.ok:
		return {}
	results: dict[str, int] = {}
	for name in frappe.get_all(
		"Collection Draft", filters={"status": APPROVED}, order_by="approved_on asc", pluck="name"
	):
		if is_kill_switch_on():
			break
		try:
			result = send_draft(name, settings)
		except Exception:
			frappe.log_error(title=f"Due Nudge: send failed for {name}")
			result = SendResult(OUTCOME_FAILED)
		results[result.outcome] = results.get(result.outcome, 0) + 1
		if not frappe.flags.in_test:
			frappe.db.commit()
	return results


def enqueue_send(draft_name: str) -> None:
	frappe.enqueue(
		"due_nudge.sending.send_draft",
		queue="short",
		draft_name=draft_name,
		enqueue_after_commit=True,
		job_id=f"due_nudge_send::{draft_name}",
		deduplicate=True,
	)


# ------------------------------------------------------------------ kill switch


def recover_stuck_sending(minutes: int = 30) -> int:
	"""Safety net for drafts left in Sending (e.g. a worker killed mid-send).

	If Frappe's Email Queue already has the email, the draft is marked Sent with
	that reference; otherwise it is marked Failed so a manager can review and Retry.
	A draft is never re-sent automatically from here.
	"""
	from frappe.utils import add_to_date

	cutoff = add_to_date(now_datetime(), minutes=-minutes)
	names = frappe.get_all(
		"Collection Draft", filters={"status": SENDING, "modified": ["<", cutoff]}, pluck="name"
	)
	for name in names:
		queue = frappe.db.get_value(
			"Email Queue", {"reference_doctype": "Collection Draft", "reference_name": name}, "name"
		)
		if queue:
			drafts.set_system_status(
				name, SENT, "Recovered: email found in the queue", provider_message_id=queue
			)
		else:
			reason = "Interrupted while sending; nothing was queued. Review and Retry."
			drafts.set_system_status(name, FAILED, reason, error=reason)
	return len(names)


def halt_queued_emails(reason: str = "Stopped by Due Nudge kill switch") -> int:
	"""Stop Due Nudge emails already in the Frappe Email Queue but not yet sent.

	The queue rows are marked Error (Frappe never retries those automatically)
	and the drafts are marked Failed so a manager can review and retry.
	"""
	rows = frappe.get_all(
		"Email Queue",
		filters={
			"reference_doctype": "Collection Draft",
			"status": ["in", ["Not Sent", "Partially Sent"]],
		},
		fields=["name", "reference_name"],
	)
	for row in rows:
		frappe.db.set_value("Email Queue", row.name, {"status": "Error", "error": reason})
		if frappe.db.get_value("Collection Draft", row.reference_name, "status") == SENT:
			drafts.set_system_status(row.reference_name, FAILED, reason, error=reason)
	return len(rows)


def payload_of(draft_name: str) -> dict:
	raw = frappe.db.get_value("Collection Draft", draft_name, "sent_payload")
	return json.loads(raw) if raw else {}
