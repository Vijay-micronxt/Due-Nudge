"""Sending approved Collection Drafts: email through the Frappe Email Queue, WhatsApp
through the configured provider (due_nudge.whatsapp_sending).

Order of checks for each draft (any failure stops the send):
	1. Global gate: kill switch, enabled, the draft's channel (WhatsApp also: not paused),
	   holiday, quiet hours                                               -> defer
	2. Draft must still be Approved
	3. Customer disabled / do-not-contact / WhatsApp consent             -> Cancelled
	   (a cancelled WhatsApp reminder is released, so the next scan can email instead)
	4. Daily cap per customer, shared by all channels                    -> defer
	5. Email: recipient present                                          -> Failed
	   WhatsApp: number re-read unless edited; none left                 -> Cancelled
	6. Pre-send balance check (re-read each instalment and the credits on account):
	     all paid                                                       -> Cancelled
	     any balance changed: paid lines dropped, stage re-picked; re-rendered and sent,
	     or back to Pending Approval if the message was edited by hand
	7. Recipients re-read from the customer's contacts, unless a person edited them
	8. Kill switch re-read right before handing off
	9. dry_run: log payload only and mark Sent (is_dry_run = 1); otherwise queue the email
	   and stay in Sending until the Email Queue says the mail server sent it

The hourly ``reconcile_email_status`` job moves Sending drafts to Sent or Failed from
their Email Queue row (To-Do 6). Every message is also written to the Collection
Message Log.
"""

from __future__ import annotations

import datetime as dt
import json
import traceback
from dataclasses import dataclass, field

import frappe
from frappe.utils import flt, getdate, now_datetime, split_emails

from due_nudge import drafts, guards, instalments, message_log, payments
from due_nudge.constants import (
	APPROVED,
	CANCELLED,
	CHANNEL_EMAIL,
	CHANNEL_WHATSAPP,
	FAILED,
	PENDING_APPROVAL,
	SENDING,
	SENT,
)
from due_nudge.settings import get_settings, is_kill_switch_on

DRY_RUN_MESSAGE_ID = "DRY-RUN"
RELEASED_NOTE = ". The reminder was released, so the next scan can use email where the rule allows."

# Send outcomes
OUTCOME_SENT = "Sent"
OUTCOME_QUEUED = "Queued"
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


def refresh_draft_after_change(draft, check: PreSendResult, *, at_send: bool = True) -> str:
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
	old_total, old_stage, old_rule = draft.total_outstanding, draft.stage, draft.rule
	summary = (
		f"Balances changed{' after approval' if at_send else ''}: total {flt(old_total, 2)} → {aging.total_outstanding}, "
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
	if draft.channel == CHANNEL_WHATSAPP:
		# WhatsApp messages are template values, never hand-edited: always re-rendered.
		send_now = True
		_rerender_whatsapp(draft, aging, old_rule)
	else:
		send_now = bool(draft.email_template) and not draft.body_edited
	if send_now and draft.channel != CHANNEL_WHATSAPP:
		template = (
			frappe.db.get_value("Collection Rule", draft.rule, "email_template") or draft.email_template
		)
		draft.email_template = template
		contact_name = drafts.resolve_recipients(draft.customer, guards.get_profile(draft.customer))[2]
		draft.subject, draft.body = drafts.render_email(template, aging, draft.stage, contact_name)
		if draft.generated_by == "AI":
			# The AI wording was for the old amounts; the plain template text is used now.
			draft.generated_by, draft.validation_status = "Rule", "Not Required"
			draft.validation_notes = "Balances changed: re-rendered from the template, without AI wording."
	else:
		draft.approved_by = None
		draft.approved_on = None
	draft.flags.system_update = True
	draft.flags.ignore_permissions = True
	draft.save()

	if send_now:
		draft.add_comment(
			"Info",
			f"{summary} Message re-rendered from the template"
			+ (" and sent without re-approval." if at_send else "."),
		)
		return REFRESH_SEND
	drafts.set_system_status(
		draft.name,
		PENDING_APPROVAL,
		f"{summary} The message was edited by hand, so it was not re-rendered; please update and re-approve.",
	)
	return REFRESH_REAPPROVE


def _rerender_whatsapp(draft, aging, old_rule: str) -> None:
	"""New template values from the refreshed amounts.

	If the re-picked stage's rule has no WhatsApp template, the draft keeps the template
	and value mapping of the rule it was made from.
	"""
	rule = frappe.get_doc("Collection Rule", draft.rule)
	if not rule.whatsapp_template:
		rule = frappe.get_doc("Collection Rule", old_rule)
	contact_name = drafts.resolve_recipients(draft.customer, guards.get_profile(draft.customer))[2]
	message = drafts.render_whatsapp(rule, aging, draft.stage, contact_name)
	draft.whatsapp_template = message["template"]
	draft.whatsapp_parameters = message["parameters_json"]
	draft.subject, draft.body = message["subject"], message["body"]


# ------------------------------------------------------------------ send one draft


def _defer(draft_name: str, reason: str) -> SendResult:
	"""Note why an Approved draft waits. Any other draft is left alone (To-Do 39)."""
	status = frappe.db.sql("select status from `tabCollection Draft` where name = %s for update", draft_name)
	if not status or status[0][0] != APPROVED:
		return SendResult(OUTCOME_SKIPPED, f"Status is {status[0][0] if status else 'missing'}")
	frappe.db.set_value(
		"Collection Draft",
		draft_name,
		{"last_attempt_on": now_datetime(), "status_reason": f"Waiting: {reason}"},
		update_modified=False,
	)
	return SendResult(OUTCOME_DEFERRED, reason)


def refresh_recipients(draft) -> None:
	"""Re-read To and CC from the customer's contacts now, unless a person edited them (To-Do 7)."""
	if draft.recipients_edited:
		return
	to, cc, _name = drafts.resolve_recipients(draft.customer, guards.get_profile(draft.customer))
	new_to, new_cc = ", ".join(to), ", ".join(cc)
	if (new_to, new_cc) == ((draft.recipients or ""), (draft.cc or "")):
		return
	draft.add_comment(
		"Info",
		f"Recipients updated from the customer's current contacts: To {draft.recipients or '-'} → {new_to or '-'}"
		+ (f", CC {draft.cc or '-'} → {new_cc or '-'}" if new_cc != (draft.cc or "") else ""),
	)
	draft.recipients, draft.cc = new_to, new_cc
	frappe.db.set_value(
		"Collection Draft", draft.name, {"recipients": new_to, "cc": new_cc}, update_modified=False
	)


def unsubscribed_emails(emails: list[str], draft_name: str) -> set[str]:
	"""Addresses Frappe will not mail: globally unsubscribed, or unsubscribed from this draft."""
	if not emails:
		return set()
	rows = frappe.get_all(
		"Email Unsubscribe",
		filters={"email": ["in", emails]},
		fields=["email", "global_unsubscribe", "reference_doctype", "reference_name"],
	)
	return {
		r.email
		for r in rows
		if r.global_unsubscribe
		or (r.reference_doctype == "Collection Draft" and r.reference_name == draft_name)
	}


def _dry_run_for(channel: str, settings) -> bool:
	if frappe.db.get_single_value("Collection Settings", "dry_run", cache=False):
		return True
	if channel == CHANNEL_WHATSAPP:
		from due_nudge import whatsapp_sending

		return whatsapp_sending.provider_is_dry_run(settings)
	return False


def build_email_payload(draft, settings, links: dict | None = None) -> dict:
	"""The email as it goes out: link markers in the body become real payment links."""
	links = links or {}
	payload = {
		"channel": CHANNEL_EMAIL,
		"recipients": split_emails(draft.recipients or ""),
		"cc": split_emails(draft.cc or ""),
		"sender_account": settings.email_account or None,
		"subject": draft.subject,
		"message": payments.apply_to_html(draft.body, links),
		"reference_doctype": "Collection Draft",
		"reference_name": draft.name,
		"invoices": [r.sales_invoice for r in draft.invoices],
		"total_outstanding": draft.total_outstanding,
		"currency": draft.currency,
	}
	if payments.payload_summary(links):
		payload["payment_links"] = payments.payload_summary(links)
	return payload


def send_draft(draft_name: str, settings=None, now: dt.datetime | None = None) -> SendResult:
	settings = settings or get_settings()
	now = now or now_datetime()

	channel = frappe.db.get_value("Collection Draft", draft_name, "channel") or CHANNEL_EMAIL
	gate = guards.sending_allowed(settings, now, channel)
	if not gate.ok:
		return _defer(draft_name, gate.reason)

	# One send per customer at a time, so two jobs cannot both pass the daily cap (To-Do 10).
	# Lock order is always customer, then draft, so concurrent sends cannot deadlock.
	customer = frappe.db.get_value("Collection Draft", draft_name, "customer")
	if customer:
		frappe.db.sql("select name from `tabCustomer` where name = %s for update", customer)
	draft = frappe.get_doc("Collection Draft", draft_name, for_update=True)
	if draft.status != APPROVED:
		return SendResult(OUTCOME_SKIPPED, f"Status is {draft.status}")

	block = guards.customer_contact_block(draft.customer, channel, settings)
	if not block.ok:
		reason = block.reason
		if channel == CHANNEL_WHATSAPP:
			reason += RELEASED_NOTE
		drafts.set_system_status(draft.name, CANCELLED, reason)
		return SendResult(OUTCOME_CANCELLED, reason)

	if draft.get("draft_type") == "Reply":
		from due_nudge import reply_sending

		return reply_sending.send(draft, settings, now)

	if guards.is_daily_cap_reached(draft.customer, int(settings.daily_cap_per_customer or 0), now):
		return _defer(draft.name, "Daily cap per customer reached")

	if channel == CHANNEL_WHATSAPP:
		from due_nudge import whatsapp_sending

		if not whatsapp_sending.refresh_number(draft, settings):
			reason = "The customer has no valid WhatsApp number any more" + RELEASED_NOTE
			drafts.set_system_status(draft.name, CANCELLED, reason)
			return SendResult(OUTCOME_CANCELLED, reason)
	else:
		if not drafts.has_usable_email(draft.customer, guards.get_profile(draft.customer)):
			reason = "Customer has no usable email address any more (collections contact or primary contact)"
			drafts.set_system_status(draft.name, FAILED, reason, error=reason)
			return SendResult(OUTCOME_FAILED, reason)

		refresh_recipients(draft)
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

	# Payment links for what is due now, made after the balance check (Phase 3).
	links = payments.prepare_links(draft, settings, dry_run=_dry_run_for(channel, settings))

	drafts.set_system_status(draft.name, SENDING, None, last_attempt_on=now)
	if channel == CHANNEL_WHATSAPP:
		return whatsapp_sending.send(draft, settings, now, links=links)
	payload = build_email_payload(draft, settings, links)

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
			sent_to=", ".join(payload["recipients"] + payload["cc"]),
			provider_message_id=DRY_RUN_MESSAGE_ID,
			sent_payload=drafts.payload_json(payload),
			provider_response=drafts.payload_json({"dry_run": True, "sent": False}),
			error=None,
		)
		_log_email(draft, payload, message_log.L_DRY_RUN, is_dry_run=True)
		return SendResult(OUTCOME_DRY_RUN)

	unsubscribed = unsubscribed_emails(payload["recipients"] + payload["cc"], draft.name)
	to = [e for e in payload["recipients"] if e not in unsubscribed]
	cc = [e for e in payload["cc"] if e not in unsubscribed]
	if not to:
		reason = "The recipient has unsubscribed from email: " + ", ".join(payload["recipients"])
		drafts.set_system_status(
			draft.name, FAILED, reason, error=reason, sent_payload=drafts.payload_json(payload)
		)
		_log_email(draft, payload, message_log.L_FAILED, error=reason)
		return SendResult(OUTCOME_FAILED, reason)

	try:
		queue = frappe.sendmail(
			recipients=to,
			cc=cc,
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
		_log_email(draft, payload, message_log.L_FAILED, error="Email could not be queued")
		return SendResult(OUTCOME_FAILED, "Email could not be queued")

	queue_name = getattr(queue, "name", None)
	if not queue_name:
		reason = "The email was not queued (no deliverable recipient)"
		drafts.set_system_status(
			draft.name, FAILED, reason, error=reason, sent_payload=drafts.payload_json(payload)
		)
		return SendResult(OUTCOME_FAILED, reason)
	# Not Sent yet: the mail server has not accepted it. reconcile_email_status finishes this.
	drafts.set_system_status(
		draft.name,
		SENDING,
		"In the email queue; waiting for the mail server",
		is_dry_run=0,
		sent_on=now,
		sent_to=", ".join(to + cc),
		provider_message_id=queue_name,
		sent_payload=drafts.payload_json(payload),
		provider_response=drafts.payload_json(
			{
				"email_queue": queue_name,
				"status": getattr(queue, "status", None),
				"unsubscribed": sorted(unsubscribed),
			}
		),
		error=None,
	)
	_log_email(draft, payload, message_log.L_QUEUED, queue_name=queue_name, to=to + cc)
	return SendResult(OUTCOME_QUEUED)


def _log_email(
	draft, payload: dict, status: str, *, is_dry_run=False, error=None, queue_name=None, to=None
) -> None:
	from types import SimpleNamespace

	result = (
		SimpleNamespace(
			message_id=queue_name,
			queue_id=None,
			request_id=None,
			error_code=None,
			error_message=None,
			request=None,
			response={"email_queue": queue_name},
		)
		if queue_name
		else None
	)
	message_log.log_outbound(
		draft,
		status,
		channel=CHANNEL_EMAIL,
		email=", ".join(to or payload["recipients"] + payload["cc"]),
		content=payload["message"],
		message_type="email",
		provider="Email Queue",
		result=result,
		is_dry_run=is_dry_run,
		error=error,
		request=payload,
	)


def _sender_address(email_account: str | None) -> str | None:
	if not email_account:
		return None
	return frappe.db.get_value("Email Account", email_account, "email_id")


# ------------------------------------------------------------------ queue processing


# The hourly job stays short (To-Do 37): what is left waits for the next run.
SEND_BATCH_LIMIT = 200
SEND_TIME_BUDGET_SECONDS = 240


def process_send_queue(
	limit: int = SEND_BATCH_LIMIT, time_budget: float = SEND_TIME_BUDGET_SECONDS
) -> dict[str, int]:
	"""Try to send Approved drafts, oldest approval first. Runs hourly; each approval also enqueues its own send.

	Stops after ``limit`` drafts or ``time_budget`` seconds; the rest go in the next run.
	"""
	import time

	settings = get_settings()
	gate = guards.sending_allowed(settings, channel=None)
	if not gate.ok:
		return {}
	started = time.monotonic()
	results: dict[str, int] = {}
	for name in frappe.get_all(
		"Collection Draft",
		filters={"status": APPROVED},
		order_by="approved_on asc",
		pluck="name",
		limit=limit,
	):
		if is_kill_switch_on() or time.monotonic() - started > time_budget:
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


QUEUE_DONE = ("Sent",)
QUEUE_FAILED = ("Error", "Expired")


def reconcile_email_status(stuck_minutes: int = 30) -> dict[str, int]:
	"""Finish Sending drafts from their Email Queue row (hourly).

	Queue row Sent -> draft Sent. Error or Expired -> draft Failed with the queue's
	error. Still queued -> left in Sending. A draft with no queue row after
	``stuck_minutes`` (a worker killed mid-send) -> Failed. Nothing is re-sent from here.
	"""
	from frappe.utils import add_to_date

	cutoff = add_to_date(now_datetime(), minutes=-stuck_minutes)
	counts = {SENT: 0, FAILED: 0}
	for d in frappe.get_all(
		"Collection Draft", filters={"status": SENDING}, fields=["name", "provider_message_id", "modified"]
	):
		queue = None
		if d.provider_message_id:
			queue = frappe.db.get_value(
				"Email Queue", d.provider_message_id, ["name", "status", "error", "modified"], as_dict=True
			)
		if queue and queue.status in QUEUE_DONE:
			drafts.set_system_status(
				d.name,
				SENT,
				"The mail server accepted the email",
				provider_response=drafts.payload_json({"email_queue": queue.name, "status": queue.status}),
			)
			_update_email_log(queue.name, message_log.L_SENT)
			counts[SENT] += 1
		elif queue and queue.status in QUEUE_FAILED:
			reason = f"The email could not be delivered (email queue {queue.status})"
			drafts.set_system_status(
				d.name,
				FAILED,
				reason,
				error=queue.error or reason,
				provider_response=drafts.payload_json(
					{"email_queue": queue.name, "status": queue.status, "error": queue.error}
				),
			)
			_update_email_log(queue.name, message_log.L_FAILED, error=queue.error or reason)
			counts[FAILED] += 1
		elif not queue and d.modified < cutoff:
			reason = "Interrupted while sending; nothing was queued. Review and Retry."
			drafts.set_system_status(d.name, FAILED, reason, error=reason)
			counts[FAILED] += 1
	return counts


def _update_email_log(queue_name: str, status: str, error: str | None = None) -> None:
	for row in message_log.logs_for_message(queue_name):
		message_log.update_status(row.name, status, error=error)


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
		_update_email_log(row.name, message_log.L_FAILED, error=reason)
		# SENT: drafts queued before To-Do 6, which were marked Sent on queueing.
		if frappe.db.get_value("Collection Draft", row.reference_name, "status") in (SENDING, SENT):
			drafts.set_system_status(row.reference_name, FAILED, reason, error=reason)
	return len(rows)


def payload_of(draft_name: str) -> dict:
	raw = frappe.db.get_value("Collection Draft", draft_name, "sent_payload")
	return json.loads(raw) if raw else {}
