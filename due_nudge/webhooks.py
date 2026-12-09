"""Whats91 webhook endpoint: /api/method/due_nudge.webhooks.whats91

Every request is verified (shared header token and/or HMAC body signature) before
anything is read from it; a request that fails is refused with 401 and not stored.
Events are applied right away and are safe to receive twice: status reports only
move a message forward, and an incoming message already logged is skipped.
"""

from __future__ import annotations

import json

import frappe

from due_nudge.constants import PROVIDER_WHATS91

STATUS_MAP = {"sent": "Sent", "delivered": "Delivered", "read": "Read", "failed": "Failed"}


def _respond(code: int, body: dict) -> dict:
	frappe.local.response.http_status_code = code
	return body


@frappe.whitelist(allow_guest=True, methods=["POST"])
def whats91():
	from due_nudge.providers import whats91_from_settings
	from due_nudge.settings import get_settings

	settings = get_settings()
	if settings.whatsapp_provider != PROVIDER_WHATS91:
		return _respond(404, {"ok": False})
	provider = whats91_from_settings(settings)
	raw = frappe.request.get_data() or b""
	ok, reason = provider.verify_webhook(dict(frappe.request.headers), raw)
	if not ok:
		frappe.log_error(title="Due Nudge: Whats91 webhook refused", message=reason)
		return _respond(401, {"ok": False})
	try:
		payload = json.loads(raw or b"{}")
	except ValueError:
		return _respond(400, {"ok": False})
	handled = process_events(provider.parse_webhook(payload), settings, provider.name)
	return {"ok": True, "handled": handled}


def process_events(events, settings, provider_name: str = PROVIDER_WHATS91) -> int:
	"""Apply parsed webhook events. Each in its own savepoint, so one bad event does not lose the rest."""
	from due_nudge import inbound, whatsapp_sending, whatsapp_templates

	handled = 0
	for event in events:
		frappe.db.savepoint("dn_webhook")
		try:
			if event.kind == "status" and event.message_id and STATUS_MAP.get(event.status or ""):
				whatsapp_sending.apply_status(
					event.message_id,
					STATUS_MAP[event.status],
					at=inbound.parse_timestamp(event.timestamp),
					error_code=event.error_code,
					error=event.error_message,
				)
			elif event.kind == "inbound":
				inbound.handle_inbound(event, settings, provider_name)
			elif event.kind == "template":
				whatsapp_templates.apply_status_event(event)
			else:
				continue
			handled += 1
		except Exception:
			frappe.db.rollback(save_point="dn_webhook")
			frappe.log_error(title=f"Due Nudge: webhook event {event.event} failed")
	if not frappe.flags.in_test:
		frappe.db.commit()
	return handled
