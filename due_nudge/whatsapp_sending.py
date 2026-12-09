"""Sending an approved WhatsApp draft, and finding out what happened to it.

``due_nudge.sending.send_draft`` runs the shared checks (gate, consent, cap, pre-send
balance check) and then calls ``send``. What the provider answers decides the draft:

	accepted          -> Sent (Delivered / Read follow from webhooks or the hourly check)
	queued            -> Sending, until a report gives the message's status
	unknown (timeout) -> Sending, flagged; the hourly check looks the message up before
	                     anyone retries, so a customer is never sent the same reminder twice
	rejected          -> Failed, with the provider's error
	retry later       -> back to Approved, sent on the next run
	account blocked   -> WhatsApp paused for everyone, managers told, draft back to Approved

Every attempt is written to the Collection Message Log.
"""

from __future__ import annotations

import datetime as dt

import frappe
from frappe.utils import add_to_date, get_datetime, now_datetime

from due_nudge import drafts, guards, message_log, payments, phones
from due_nudge.constants import (
	APPROVED,
	CHANNEL_WHATSAPP,
	DELIVERED,
	FAILED,
	PROVIDER_DRY_RUN,
	READ,
	SENDING,
	SENT,
)
from due_nudge.providers import base, get_provider
from due_nudge.providers.dry_run import DryRunProvider
from due_nudge.settings import is_kill_switch_on

TEST_NUMBER_CONF = "due_nudge_whatsapp_test_number"
# Sending drafts we cannot confirm after this long are failed for a person to check.
GIVE_UP_HOURS = 6

# Provider report status -> draft status
REPORT_STATUS = {"sent": SENT, "delivered": DELIVERED, "read": READ, "failed": FAILED}
DRAFT_RANK = {SENDING: 0, SENT: 1, DELIVERED: 2, READ: 3}


def refresh_number(draft, settings) -> bool:
	"""Re-read the customer's WhatsApp number now, unless a person edited it. False if none is left."""
	cc = settings.default_country_code or "91"
	if draft.whatsapp_number_edited:
		return bool(phones.normalise(draft.whatsapp_number, cc))
	number, source = phones.resolve_whatsapp_number(draft.customer, guards.get_profile(draft.customer), cc)
	if not number:
		return False
	if number != draft.whatsapp_number:
		draft.add_comment(
			"Info",
			f"WhatsApp number updated from the customer's current contacts: {draft.whatsapp_number or '-'} → {number}",
		)
		draft.whatsapp_number, draft.whatsapp_number_source = number, source
		frappe.db.set_value(
			"Collection Draft",
			draft.name,
			{"whatsapp_number": number, "whatsapp_number_source": source},
			update_modified=False,
		)
	return True


def test_number() -> str | None:
	"""A site-config number that receives every real WhatsApp send (testing on a live account)."""
	raw = frappe.conf.get(TEST_NUMBER_CONF)
	return phones.normalise(str(raw)) if raw else None


def template_problem(template: str | None, parameters: list[str]) -> str | None:
	if not template or not frappe.db.exists("Collection WhatsApp Template", template):
		return f"WhatsApp template {template or '-'} does not exist"
	t = frappe.get_cached_doc("Collection WhatsApp Template", template)
	if (t.status or "").upper() != "APPROVED":
		return f"WhatsApp template {template} is not approved (status {t.status or 'unknown'})"
	if int(t.body_parameter_count or 0) != len(parameters):
		return (
			f"WhatsApp template {template} expects {t.body_parameter_count} values, the draft has "
			f"{len(parameters)}; sync templates and check the rule"
		)
	if t.header_format in ("Image", "Video"):
		return f"WhatsApp template {template} has an image or video header, which is not supported"
	return None


def _fail(
	draft, reason: str, payload: dict | None = None, result=None, to=None, dry=False
) -> base.SendResult:
	from due_nudge.sending import OUTCOME_FAILED, SendResult

	drafts.set_system_status(
		draft.name,
		FAILED,
		reason,
		error=reason,
		sent_payload=drafts.payload_json(payload) if payload else None,
		provider_response=drafts.payload_json(result.as_dict()) if result else None,
	)
	_log(draft, message_log.L_FAILED, payload or {}, result, to, dry, error=reason)
	return SendResult(OUTCOME_FAILED, reason)


def _log(draft, status, payload, result, to, dry, error=None) -> str:
	return message_log.log_outbound(
		draft,
		status,
		channel=CHANNEL_WHATSAPP,
		phone=to,
		template=payload.get("template"),
		parameters=payload.get("parameters"),
		content=frappe.utils.strip_html(draft.body or ""),
		message_type="template",
		provider=payload.get("provider"),
		result=result,
		is_dry_run=dry,
		error=error,
		request=result.request if result else payload,
	)


def provider_is_dry_run(settings) -> bool:
	return (settings.whatsapp_provider or PROVIDER_DRY_RUN) == PROVIDER_DRY_RUN


def build_payload(draft, settings, to: str, document, links: dict | None = None) -> dict:
	parameters = payments.apply_to_parameters(drafts.whatsapp_parameters(draft), links or {})
	payload = {
		"channel": CHANNEL_WHATSAPP,
		"provider": settings.whatsapp_provider or PROVIDER_DRY_RUN,
		"to": to,
		"customer_number": draft.whatsapp_number,
		"template": draft.whatsapp_template,
		"language": frappe.db.get_value("Collection WhatsApp Template", draft.whatsapp_template, "language"),
		"parameters": parameters,
		"document": {"filename": document.filename, "bytes": len(document.content)} if document else None,
		"reference_doctype": "Collection Draft",
		"reference_name": draft.name,
		"invoices": [r.sales_invoice for r in draft.invoices],
		"total_outstanding": draft.total_outstanding,
		"currency": draft.currency,
	}
	if payments.payload_summary(links):
		payload["payment_links"] = payments.payload_summary(links)
	return payload


def send(draft, settings, now: dt.datetime, links: dict | None = None):
	"""Send one WhatsApp draft that passed the shared checks and is now Sending."""
	from due_nudge.sending import (
		OUTCOME_DEFERRED,
		OUTCOME_DRY_RUN,
		OUTCOME_QUEUED,
		OUTCOME_SENT,
		SendResult,
	)
	from due_nudge.whatsapp_admin import pause_whatsapp

	# Link markers become the pay page (or the one invoice's link); "-" if none could be made.
	parameters = payments.apply_to_parameters(drafts.whatsapp_parameters(draft), links or {})
	problem = template_problem(draft.whatsapp_template, parameters)
	if problem:
		return _fail(draft, problem, to=draft.whatsapp_number)

	# Last-moment safety checks: kill switch and dry run are re-read from the database.
	if is_kill_switch_on():
		drafts.set_system_status(draft.name, APPROVED, "Kill switch turned on before sending")
		return SendResult(OUTCOME_DEFERRED, "Kill switch is on")
	dry = bool(frappe.db.get_single_value("Collection Settings", "dry_run", cache=False)) or (
		provider_is_dry_run(settings)
	)
	provider = DryRunProvider() if dry else get_provider(settings)
	override = None if dry else test_number()
	to = override or draft.whatsapp_number

	document = None
	header = frappe.db.get_value("Collection WhatsApp Template", draft.whatsapp_template, "header_format")
	if draft.attach_statement or header == "Document":
		from due_nudge import statement

		try:
			document = statement.build_statement(draft)
		except Exception:
			frappe.log_error(title=f"Due Nudge: statement PDF failed for {draft.name}")
			return _fail(draft, "The statement PDF could not be made", to=to, dry=dry)

	payload = build_payload(draft, settings, to, document, links)
	if override:
		payload["test_number_override"] = True

	try:
		result = provider.send_template(
			to, draft.whatsapp_template, parameters, language=payload["language"], document=document
		)
	except Exception:
		# A bug before or while calling: we cannot know if it went out. Check before retrying.
		frappe.log_error(title=f"Due Nudge: WhatsApp send error for {draft.name}")
		result = base.SendResult(base.UNKNOWN, error_message="Error while calling the provider")

	common = {
		"sent_payload": drafts.payload_json(payload),
		"provider_response": drafts.payload_json(result.as_dict()),
		"provider_request_id": result.request_id,
	}
	if result.status == base.ACCEPTED:
		drafts.set_system_status(
			draft.name,
			SENT,
			"Dry run: logged only, not sent" if dry else "Accepted by WhatsApp provider",
			is_dry_run=int(dry),
			sent_on=now,
			sent_to=to,
			provider_message_id=result.message_id,
			error=None,
			**common,
		)
		_log(draft, message_log.L_DRY_RUN if dry else message_log.L_SENT, payload, result, to, dry)
		return SendResult(OUTCOME_DRY_RUN if dry else OUTCOME_SENT)

	if result.status in (base.QUEUED, base.UNKNOWN):
		queued = result.status == base.QUEUED
		reason = (
			"Queued by the WhatsApp provider; waiting for its report"
			if queued
			else "No clear answer from the WhatsApp provider; checking its reports before anything is re-sent"
		)
		drafts.set_system_status(
			draft.name,
			SENDING,
			reason,
			is_dry_run=0,
			sent_on=now,
			sent_to=to,
			provider_message_id=result.message_id or result.queue_id,
			error=None if queued else (result.error_message or reason),
			**common,
		)
		_log(draft, message_log.L_QUEUED if queued else message_log.L_UNKNOWN, payload, result, to, dry)
		return SendResult(OUTCOME_QUEUED, reason)

	error = f"{result.error_code or 'Error'}: {result.error_message or 'no details'}"
	if result.status in (base.RETRY, base.ACCOUNT_BLOCKED):
		if result.status == base.ACCOUNT_BLOCKED:
			pause_whatsapp(f"WhatsApp provider refused a send for the account: {error}")
		reason = f"Waiting: WhatsApp provider did not send ({error})"
		drafts.set_system_status(draft.name, APPROVED, reason, sent_on=None, error=error, **common)
		_log(draft, message_log.L_FAILED, payload, result, to, dry, error=f"Not sent, will retry: {error}")
		return SendResult(OUTCOME_DEFERRED, reason)

	return _fail(draft, f"WhatsApp provider rejected the message ({error})", payload, result, to, dry)


# ------------------------------------------------------------------ status updates


def apply_status(
	message_id: str,
	status: str,
	*,
	at=None,
	error_code: str | None = None,
	error: str | None = None,
) -> int:
	"""A provider status report (webhook or report): update the log rows and their draft.

	Returns how many log rows moved. Stale or repeated reports change nothing.
	"""
	moved = 0
	for row in message_log.logs_for_message(message_id):
		if not message_log.update_status(row.name, status, at=at, error_code=error_code, error=error):
			continue
		moved += 1
		if row.draft and not frappe.db.get_value("Collection Message Log", row.name, "in_reply_to"):
			update_draft_status(row.draft, status, at=at, error=error, error_code=error_code)
	return moved


def update_draft_status(draft_name: str, status: str, *, at=None, error=None, error_code=None) -> None:
	draft = frappe.db.get_value(
		"Collection Draft", draft_name, ["status", "is_dry_run"], as_dict=True, for_update=True
	)
	if not draft or draft.is_dry_run:
		return
	at = get_datetime(at) if at else now_datetime()
	new = {
		message_log.L_SENT: SENT,
		message_log.L_DELIVERED: DELIVERED,
		message_log.L_READ: READ,
		message_log.L_FAILED: FAILED,
	}.get(status)
	if not new:
		return
	if new == FAILED:
		if draft.status not in (SENDING, SENT, DELIVERED):
			return
		reason = f"WhatsApp could not deliver the message ({error_code or 'error'}: {error or 'no details'})"
		drafts.set_system_status(draft_name, FAILED, reason, error=reason)
		return
	if draft.status == FAILED or DRAFT_RANK.get(new, -1) > DRAFT_RANK.get(draft.status, 99):
		values = {}
		if new == DELIVERED:
			values["delivered_on"] = at
		elif new == READ:
			values["read_on"] = at
		drafts.set_system_status(draft_name, new, f"WhatsApp: {status.lower()}", error=None, **values)


def _report_status(data) -> tuple[str | None, str | None]:
	"""(status, message id) from a message-status or message-list report."""
	data = data or {}
	message = data.get("message") if isinstance(data, dict) else None
	if message:
		return (message.get("latestStatus") or message.get("status") or "").lower() or None, message.get(
			"messageId"
		)
	return None, None


def reconcile_whatsapp_status(give_up_hours: int = GIVE_UP_HOURS) -> dict[str, int]:
	"""Hourly: settle WhatsApp drafts left in Sending (queued, or no clear answer).

	Looks the message up by its id, or else by number and template since it was sent.
	Never re-sends. A draft still unknown after ``give_up_hours`` is Failed with a note
	to check the provider's reports before retrying.
	"""
	from due_nudge.settings import get_settings

	settings = get_settings()
	counts = {"updated": 0, "failed": 0}
	rows = frappe.get_all(
		"Collection Draft",
		filters={"status": SENDING, "channel": CHANNEL_WHATSAPP},
		fields=[
			"name",
			"provider_message_id",
			"whatsapp_number",
			"sent_to",
			"whatsapp_template",
			"sent_on",
			"modified",
		],
	)
	if not rows:
		return counts
	provider = get_provider(settings)
	cutoff = add_to_date(now_datetime(), hours=-give_up_hours)
	for d in rows:
		status, message_id = None, d.provider_message_id
		try:
			if message_id:
				res = provider.message_status(message_id)
				if res.ok:
					status, found_id = _report_status(res.data)
					message_id = found_id or message_id
			if not status and d.sent_on:
				res = provider.find_messages(
					d.sent_to or d.whatsapp_number, d.whatsapp_template, str(get_datetime(d.sent_on).date())
				)
				reports = (res.data or {}).get("reports") if res.ok and isinstance(res.data, dict) else []
				if len(reports or []) == 1:
					status = (reports[0].get("latestStatus") or reports[0].get("status") or "").lower()
					message_id = reports[0].get("messageId") or message_id
		except Exception:
			frappe.log_error(title=f"Due Nudge: WhatsApp status check failed for {d.name}")
		new = {
			"sent": message_log.L_SENT,
			"delivered": message_log.L_DELIVERED,
			"read": message_log.L_READ,
			"failed": message_log.L_FAILED,
		}.get(status or "")
		if new:
			if message_id and message_id != d.provider_message_id:
				frappe.db.set_value(
					"Collection Draft", d.name, "provider_message_id", message_id, update_modified=False
				)
				log = message_log.last_for_draft(d.name)
				if log:
					frappe.db.set_value("Collection Message Log", log, "provider_message_id", message_id)
			log = message_log.last_for_draft(d.name)
			if log:
				message_log.update_status(log, new, message_id=message_id)
			update_draft_status(d.name, new)
			counts["updated"] += 1
		elif get_datetime(d.sent_on or d.modified) < cutoff:
			reason = (
				f"Could not confirm with the WhatsApp provider within {give_up_hours} hours. "
				"Check its reports for this number before you Retry, so the customer is not messaged twice."
			)
			drafts.set_system_status(d.name, FAILED, reason, error=reason)
			log = message_log.last_for_draft(d.name)
			if log:
				message_log.update_status(log, message_log.L_FAILED, error=reason)
			counts["failed"] += 1
		if not frappe.flags.in_test:
			frappe.db.commit()
	return counts
