"""Collection Settings actions for WhatsApp: test the connection, register the webhook,
and pause sending for the whole account."""

from __future__ import annotations

import secrets

import frappe
from frappe import _
from frappe.utils import get_url, now_datetime

from due_nudge.constants import COLLECTIONS_MANAGER, PROVIDER_WHATS91
from due_nudge.settings import get_settings

WEBHOOK_METHOD = "due_nudge.webhooks.whats91"
WEBHOOK_NAME = "Due Nudge"
# Subscribed when the provider's catalog lists them: delivery statuses, customer
# messages and template review changes.
WEBHOOK_EVENT_PREFIXES = ("message.status.", "message.inbound.", "template.")


def webhook_url() -> str:
	return get_url(f"/api/method/{WEBHOOK_METHOD}")


def _require_manager() -> None:
	# Not frappe.only_for: it lets everyone through while tests run.
	if frappe.session.user != "Administrator" and not {COLLECTIONS_MANAGER, "System Manager"} & set(
		frappe.get_roles()
	):
		raise frappe.PermissionError(_("Only a Collections Manager can change the WhatsApp setup."))


def _whats91(settings):
	from due_nudge.providers import whats91_from_settings

	if settings.whatsapp_provider != PROVIDER_WHATS91:
		frappe.throw(_("Set WhatsApp Provider to Whats91 first."))
	if not settings.get_password("whats91_api_token", raise_exception=False):
		frappe.throw(_("Enter the Whats91 API Token and save first."))
	return whats91_from_settings(settings)


@frappe.whitelist()
def test_whatsapp_connection() -> dict:
	"""Read the template list: proves the token, the sender and the network path."""
	_require_manager()
	result = _whats91(get_settings()).list_templates(limit=1)
	if not result.ok:
		return {
			"ok": False,
			"message": _("Whats91 refused the request: {0} {1}").format(
				result.error_code or "", result.error_message or ""
			),
		}
	data = result.data or {}
	total = (data.get("pagination") or {}).get("total")
	return {
		"ok": True,
		"message": _("Connected. Sender {0}; {1} template(s).").format(
			data.get("senderId") or "-", total if total is not None else "?"
		),
	}


@frappe.whitelist()
def register_whatsapp_webhook() -> dict:
	"""Create (or update) the Whats91 webhook for this site and store its secrets.

	A new verification token is generated each time. Whats91 returns the signing
	secret only when a webhook is created, so it is saved at once.
	"""
	_require_manager()
	settings = get_settings()
	provider = _whats91(settings)
	catalog = provider.webhook_event_catalog()
	if not catalog.ok:
		frappe.throw(
			_("Could not read the Whats91 event list: {0} {1}").format(
				catalog.error_code or "", catalog.error_message or ""
			)
		)
	available = (catalog.data or {}).get("eventKeys") or []
	events = sorted(e for e in available if e.startswith(WEBHOOK_EVENT_PREFIXES))
	if not events:
		frappe.throw(_("Whats91 offers none of the message status or inbound events."))

	header = settings.webhook_verification_header or "X-Due-Nudge-Token"
	token = secrets.token_urlsafe(32)
	url = webhook_url()
	if settings.webhook_uid:
		result = provider.update_webhook(
			settings.webhook_uid,
			endpointUrl=url,
			events=events,
			status="ACTIVE",
			verificationHeaderKey=header,
			verificationToken=token,
		)
		secret = None
	else:
		result = provider.create_webhook(
			name=WEBHOOK_NAME, url=url, events=events, header=header, token=token
		)
		secret = (result.raw or {}).get("signingSecret") if isinstance(result.raw, dict) else None
	if not result.ok:
		frappe.throw(
			_("Whats91 refused the webhook: {0} {1}").format(
				result.error_code or "", result.error_message or ""
			)
		)

	doc = frappe.get_single("Collection Settings")
	doc.webhook_url = url
	doc.webhook_uid = (result.data or {}).get("webhookUid") or settings.webhook_uid
	doc.webhook_events = "\n".join(events)
	doc.webhook_verification_header = header
	doc.webhook_verification_token = token
	if secret:
		doc.webhook_signing_secret = secret
	doc.flags.ignore_permissions = True
	doc.save()
	return {"webhook_uid": doc.webhook_uid, "events": events, "url": url, "new_signing_secret": bool(secret)}


def pause_whatsapp(reason: str) -> None:
	"""Stop WhatsApp sends for the whole account and tell the Collections Managers.

	Drafts stay Approved and go out once a person unticks WhatsApp Paused.
	"""
	if frappe.db.get_single_value("Collection Settings", "whatsapp_paused", cache=False):
		return
	frappe.db.set_single_value(
		"Collection Settings",
		{"whatsapp_paused": 1, "whatsapp_paused_reason": reason[:1000], "whatsapp_paused_on": now_datetime()},
	)
	notify_managers(_("Due Nudge paused WhatsApp sending"), reason)


def notify_managers(subject: str, message: str) -> None:
	users = frappe.get_all(
		"Has Role",
		filters={"role": COLLECTIONS_MANAGER, "parenttype": "User"},
		pluck="parent",
		distinct=True,
	)
	for user in users:
		if not frappe.db.get_value("User", user, "enabled"):
			continue
		frappe.get_doc(
			{
				"doctype": "Notification Log",
				"for_user": user,
				"type": "Alert",
				"subject": subject,
				"email_content": message,
				"document_type": "Collection Settings",
				"document_name": "Collection Settings",
			}
		).insert(ignore_permissions=True)
