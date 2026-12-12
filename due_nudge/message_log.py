"""Collection Message Log: one row per message sent or received, on any channel.

Drafts keep the approval story; the log keeps what went over the wire and what
happened to it afterwards (delivered, read, failed), plus customer messages coming in.
Status only moves forward: Queued/Unknown < Sent < Delivered < Read. Failed is
accepted until the message is Read (a provider can report failure after "sent").
"""

from __future__ import annotations

import json

import frappe
from frappe.utils import now_datetime

DOCTYPE = "Collection Message Log"

L_QUEUED = "Queued"
L_UNKNOWN = "Unknown"
L_SENT = "Sent"
L_DELIVERED = "Delivered"
L_READ = "Read"
L_FAILED = "Failed"
L_RECEIVED = "Received"
L_DRY_RUN = "Dry Run"

RANK = {L_QUEUED: 0, L_UNKNOWN: 0, L_SENT: 1, L_DELIVERED: 2, L_READ: 3}
TIME_FIELD = {
	L_SENT: "sent_on",
	L_DELIVERED: "delivered_on",
	L_READ: "read_on",
	L_FAILED: "failed_on",
}


def _json(value) -> str | None:
	if value is None:
		return None
	return json.dumps(value, indent=1, default=str, ensure_ascii=False)


def log_outbound(
	draft,
	status: str,
	*,
	channel: str,
	phone: str | None = None,
	email: str | None = None,
	template: str | None = None,
	parameters: list | None = None,
	content: str | None = None,
	message_type: str | None = None,
	provider: str | None = None,
	result=None,
	is_dry_run: bool = False,
	error: str | None = None,
	request: dict | None = None,
	in_reply_to: str | None = None,
) -> str:
	"""Record one outgoing message. ``result``: a providers.base.SendResult, if any."""
	now = now_datetime()
	doc = frappe.get_doc(
		{
			"doctype": DOCTYPE,
			"direction": "Out",
			"channel": channel,
			"status": status,
			"customer": draft.customer if draft else None,
			"customer_name": draft.get("customer_name") if draft else None,
			"draft": draft.name if draft else None,
			"in_reply_to": in_reply_to,
			"phone": phone,
			"email": email,
			"is_dry_run": int(is_dry_run),
			"message_type": message_type or ("template" if template else "text"),
			"template": template,
			"parameters": _json(parameters) if parameters is not None else None,
			"content": content,
			"provider": provider,
			"provider_message_id": (result.message_id or result.queue_id) if result else None,
			"provider_request_id": result.request_id if result else None,
			"error_code": result.error_code if result else None,
			"error": error or (result.error_message if result else None),
			"sent_on": now if status in (L_SENT, L_DRY_RUN) else None,
			"failed_on": now if status == L_FAILED else None,
			"request": _json(request if request is not None else (result.request if result else None)),
			"response": _json(result.response) if result else None,
		}
	)
	doc.flags.ignore_permissions = True
	doc.insert()
	return doc.name


def log_inbound(
	*,
	channel: str,
	phone: str | None,
	text: str | None,
	message_type: str | None,
	provider: str | None,
	provider_message_id: str | None,
	customer: str | None,
	matched: list[str],
	received_on=None,
	raw: dict | None = None,
	needs_review: bool = False,
	review_note: str | None = None,
	email: str | None = None,
	draft: str | None = None,
	communication: str | None = None,
) -> str:
	doc = frappe.get_doc(
		{
			"doctype": DOCTYPE,
			"direction": "In",
			"channel": channel,
			"status": L_RECEIVED,
			"customer": customer,
			"customer_name": frappe.db.get_value("Customer", customer, "customer_name") if customer else None,
			"phone": phone,
			"email": email,
			"draft": draft,
			"communication": communication,
			"message_type": message_type or "text",
			"content": text,
			"provider": provider,
			"provider_message_id": provider_message_id,
			"matched_customers": "\n".join(matched) if matched else None,
			"needs_review": int(needs_review),
			"review_note": review_note,
			"received_on": received_on or now_datetime(),
			"response": _json(raw),
		}
	)
	doc.flags.ignore_permissions = True
	doc.insert()
	return doc.name


def logs_for_message(message_id: str) -> list[frappe._dict]:
	if not message_id:
		return []
	return frappe.get_all(
		DOCTYPE,
		filters={"provider_message_id": message_id, "direction": "Out"},
		fields=["name", "status", "draft"],
	)


def moves_forward(old: str, new: str) -> bool:
	"""Whether a status report may replace the current status (reports can arrive out of order)."""
	if old == new or old == L_DRY_RUN:
		return False
	if new == L_FAILED:
		return old not in (L_READ, L_FAILED)
	if old == L_FAILED:
		# A later "delivered"/"read" proves the message arrived after all.
		return new in (L_DELIVERED, L_READ)
	return RANK.get(new, -1) > RANK.get(old, -1)


def update_status(
	log_name: str,
	new_status: str,
	*,
	at=None,
	error_code: str | None = None,
	error: str | None = None,
	message_id: str | None = None,
) -> bool:
	"""Move a log row to a later status. False if the report is stale or repeated."""
	old = frappe.db.get_value(DOCTYPE, log_name, "status")
	if not moves_forward(old, new_status):
		return False
	values = {"status": new_status}
	if TIME_FIELD.get(new_status):
		values[TIME_FIELD[new_status]] = at or now_datetime()
	if new_status == L_FAILED:
		values.update(error_code=error_code, error=error)
	if message_id:
		values["provider_message_id"] = message_id
	frappe.db.set_value(DOCTYPE, log_name, values, update_modified=True)
	return True


def last_for_draft(draft_name: str) -> str | None:
	return frappe.db.get_value(
		DOCTYPE,
		{"draft": draft_name, "direction": "Out", "in_reply_to": ["is", "not set"]},
		"name",
		order_by="creation desc",
	)
