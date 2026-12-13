"""Sending an approved reply draft (Phase 4).

``sending.send_draft`` has already checked the sending gates (kill switch, channel,
holidays, quiet hours), the draft's status and the customer's do-not-contact flags.
A reply is not a reminder: no balance re-check, no stage logic, no payment links, and
it does not count towards the daily reminder cap. Email goes to the person who wrote,
with invoice PDFs (the Sales Invoice print format) or a statement attached. WhatsApp
replies are free text, so they are only sent within 24 hours of the customer's message.
"""

from __future__ import annotations

import re
from html import unescape

import frappe
from frappe.utils import split_emails

from due_nudge import drafts, message_log
from due_nudge.constants import APPROVED, CANCELLED, CHANNEL_WHATSAPP, FAILED, SENDING, SENT
from due_nudge.settings import is_kill_switch_on


def print_format() -> str:
	return frappe.get_meta("Sales Invoice").default_print_format or "Standard"


def invoice_attachments(draft) -> list[dict]:
	"""Frappe renders these with the print format when the mail goes out."""
	if not draft.attach_invoice_pdf:
		return []
	fmt = print_format()
	seen: list[str] = []
	for row in draft.invoices:
		if row.sales_invoice not in seen:
			seen.append(row.sales_invoice)
	return [
		{"print_format_attachment": 1, "doctype": "Sales Invoice", "name": si, "print_format": fmt}
		for si in seen
	]


def html_to_text(html: str) -> str:
	text = re.sub(r"(?i)<br\s*/?>", "\n", html or "")
	text = re.sub(r"(?i)</p\s*>", "\n\n", text)
	text = unescape(frappe.utils.strip_html_tags(text))
	return re.sub(r"\n{3,}", "\n\n", text).strip()


def build_payload(draft, settings) -> dict:
	payload = {
		"type": "reply",
		"channel": draft.channel,
		"in_reply_to": draft.in_reply_to,
		"subject": draft.subject,
		"invoice_pdfs": [a["name"] for a in invoice_attachments(draft)],
		"print_format": print_format() if draft.attach_invoice_pdf else None,
		"statement": bool(draft.attach_statement),
	}
	if draft.channel == CHANNEL_WHATSAPP:
		payload.update(to=draft.whatsapp_number, text=html_to_text(draft.body))
	else:
		payload.update(
			recipients=split_emails(draft.recipients or ""),
			cc=split_emails(draft.cc or ""),
			message=draft.body,
			sender_account=settings.email_account or None,
		)
	return payload


def _fail(draft, reason: str, payload=None):
	from due_nudge.sending import OUTCOME_FAILED, SendResult

	drafts.set_system_status(
		draft.name,
		FAILED,
		reason,
		error=reason,
		sent_payload=drafts.payload_json(payload) if payload else None,
	)
	return SendResult(OUTCOME_FAILED, reason)


def send(draft, settings, now):
	from due_nudge.sending import (
		OUTCOME_CANCELLED,
		OUTCOME_DEFERRED,
		OUTCOME_DRY_RUN,
		OUTCOME_QUEUED,
		OUTCOME_SENT,
		SendResult,
		_dry_run_for,
		_sender_address,
		unsubscribed_emails,
	)

	payload = build_payload(draft, settings)
	if draft.channel == CHANNEL_WHATSAPP:
		from due_nudge import inbound

		if not draft.whatsapp_number:
			return _fail(draft, "No WhatsApp number", payload)
		if not inbound.window_open(draft.whatsapp_number, now):
			reason = "More than 24 hours since the customer's message; WhatsApp allows only templates now"
			drafts.set_system_status(draft.name, CANCELLED, reason)
			return SendResult(OUTCOME_CANCELLED, reason)
		if not settings.allow_free_text_in_window:
			return _fail(draft, "Free-text WhatsApp replies are switched off in Collection Settings", payload)
	elif not payload["recipients"]:
		return _fail(draft, "No recipient email address", payload)

	if is_kill_switch_on():
		return SendResult(OUTCOME_DEFERRED, "Kill switch is on")
	dry = _dry_run_for(draft.channel, settings)
	drafts.set_system_status(draft.name, SENDING, None, last_attempt_on=now)

	if draft.channel == CHANNEL_WHATSAPP:
		return _send_whatsapp(draft, settings, now, payload, dry)

	if dry:
		drafts.set_system_status(
			draft.name,
			SENT,
			"Dry run: logged only, not sent",
			is_dry_run=1,
			sent_on=now,
			sent_to=", ".join(payload["recipients"] + payload["cc"]),
			sent_payload=drafts.payload_json(payload),
			provider_response=drafts.payload_json({"dry_run": True, "sent": False}),
			error=None,
		)
		_log(draft, message_log.L_DRY_RUN, payload, email=payload["recipients"], dry=True)
		return SendResult(OUTCOME_DRY_RUN)

	unsubscribed = unsubscribed_emails(payload["recipients"] + payload["cc"], draft.name)
	to = [e for e in payload["recipients"] if e not in unsubscribed]
	cc = [e for e in payload["cc"] if e not in unsubscribed]
	if not to:
		return _fail(draft, "The recipient has unsubscribed from email", payload)
	attachments = invoice_attachments(draft)
	if draft.attach_statement:
		from due_nudge import statement

		doc = statement.build_statement(draft)
		attachments.append({"fname": doc.filename, "fcontent": doc.content})
	communication = frappe.db.get_value(message_log.DOCTYPE, draft.in_reply_to, "communication")
	try:
		queue = frappe.sendmail(
			recipients=to,
			cc=cc,
			sender=_sender_address(settings.email_account),
			subject=draft.subject,
			message=draft.body,
			reference_doctype="Collection Draft",
			reference_name=draft.name,
			attachments=attachments,
			in_reply_to=communication or None,
			delayed=True,
		)
	except Exception:
		frappe.log_error(title=f"Due Nudge: reply email failed for {draft.name}")
		return _fail(draft, "Email could not be queued", payload)
	queue_name = getattr(queue, "name", None)
	if not queue_name:
		return _fail(draft, "The email was not queued (no deliverable recipient)", payload)
	drafts.set_system_status(
		draft.name,
		SENDING,
		"In the email queue; waiting for the mail server",
		is_dry_run=0,
		sent_on=now,
		sent_to=", ".join(to + cc),
		provider_message_id=queue_name,
		sent_payload=drafts.payload_json(payload),
		provider_response=drafts.payload_json({"email_queue": queue_name}),
		error=None,
	)
	_log(draft, message_log.L_QUEUED, payload, email=to + cc, queue_name=queue_name)
	return SendResult(OUTCOME_QUEUED)


def _send_whatsapp(draft, settings, now, payload, dry):
	from due_nudge.providers import base, get_provider
	from due_nudge.providers.dry_run import DryRunProvider
	from due_nudge.sending import OUTCOME_DRY_RUN, OUTCOME_SENT, SendResult
	from due_nudge.whatsapp_sending import test_number

	# Files first: if a PDF cannot be made, nothing has gone out and a person can retry.
	try:
		documents = _documents(draft)
	except Exception:
		frappe.log_error(title=f"Due Nudge: reply PDF failed for {draft.name}")
		return _fail(draft, "The invoice PDF or statement could not be made", payload)
	provider = DryRunProvider() if dry else get_provider(settings)
	to = (None if dry else test_number()) or draft.whatsapp_number
	sent_docs = []
	result = None
	try:
		result = provider.send_text(to, payload["text"])
		if result.status == base.ACCEPTED:
			for doc in documents:
				sent_docs.append({"file": doc.filename, "status": provider.send_document(to, doc).status})
	except Exception:
		frappe.log_error(title=f"Due Nudge: WhatsApp reply error for {draft.name}")
		if result is None:  # the text itself may or may not have gone: never re-sent blindly
			result = base.SendResult(base.UNKNOWN, error_message="Error while calling the provider")
		else:  # the text went; a file failed. Recorded, not re-sent.
			sent_docs.append({"file": "(next file)", "status": "Error"})
	payload["documents_sent"] = sent_docs
	if result.status in (base.ACCEPTED, base.QUEUED):  # queued at the provider: it goes out, never re-sent
		drafts.set_system_status(
			draft.name,
			SENT,
			"Dry run: logged only, not sent" if dry else "Accepted by WhatsApp provider",
			is_dry_run=int(dry),
			sent_on=now,
			sent_to=to,
			provider_message_id=result.message_id,
			sent_payload=drafts.payload_json(payload),
			provider_response=drafts.payload_json(result.as_dict()),
			error=None,
		)
		_log(
			draft,
			message_log.L_DRY_RUN if dry else message_log.L_SENT,
			payload,
			phone=to,
			dry=dry,
			result=result,
		)
		return SendResult(OUTCOME_DRY_RUN if dry else OUTCOME_SENT)
	error = f"{result.error_code or 'Error'}: {result.error_message or 'no details'}"
	if result.status == base.UNKNOWN:
		return _fail(draft, "No clear answer from the WhatsApp provider; check before sending again", payload)
	if result.status in (base.RETRY, base.ACCOUNT_BLOCKED):
		from due_nudge.sending import OUTCOME_DEFERRED

		if result.status == base.ACCOUNT_BLOCKED:
			from due_nudge.whatsapp_admin import pause_whatsapp

			pause_whatsapp(f"WhatsApp provider refused a send for the account: {error}")
		drafts.set_system_status(draft.name, APPROVED, f"Waiting: WhatsApp provider did not send ({error})")
		return SendResult(OUTCOME_DEFERRED, error)
	return _fail(draft, f"WhatsApp provider rejected the reply ({error})", payload)


def _documents(draft) -> list:
	from due_nudge.providers.base import Document

	docs = []
	if draft.attach_statement:
		from due_nudge import statement

		docs.append(statement.build_statement(draft))
	for att in invoice_attachments(draft):
		content = frappe.get_print("Sales Invoice", att["name"], att["print_format"], as_pdf=True)
		docs.append(Document(filename=f"{att['name']}.pdf", content=content, mime_type="application/pdf"))
	return docs


def _log(draft, status, payload, *, email=None, phone=None, dry=False, queue_name=None, result=None):
	from types import SimpleNamespace

	if result is None and queue_name:
		result = SimpleNamespace(
			message_id=queue_name,
			queue_id=None,
			request_id=None,
			error_code=None,
			error_message=None,
			request=None,
			response={"email_queue": queue_name},
		)
	message_log.log_outbound(
		draft,
		status,
		channel=draft.channel,
		phone=phone,
		email=", ".join(email) if email else None,
		content=payload.get("message") or payload.get("text"),
		message_type="text" if draft.channel == CHANNEL_WHATSAPP else "email",
		provider=(settings_provider(draft) if draft.channel == CHANNEL_WHATSAPP else "Email Queue"),
		result=result,
		is_dry_run=dry,
		request=payload,
		in_reply_to=draft.in_reply_to,
	)


def settings_provider(draft) -> str | None:
	return frappe.db.get_single_value("Collection Settings", "whatsapp_provider")
