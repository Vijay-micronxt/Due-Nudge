"""Messages from customers on WhatsApp: matching, STOP / START keywords, manual replies.

A message is matched to customers by its number. The text is never acted on except
for an exact opt-out or opt-in keyword (whole message, any case). Everything else is
logged for a person to read and, when reply reading is on, read by the AI in the
background (``due_nudge.replies``), which never sends anything itself.
"""

from __future__ import annotations

import datetime as dt

import frappe
from frappe import _
from frappe.utils import add_to_date, get_datetime, now_datetime

from due_nudge import drafts, guards, message_log, phones
from due_nudge.constants import (
	APPROVED,
	CANCELLED,
	CHANNEL_WHATSAPP,
	COLLECTIONS_EXECUTIVE,
	COLLECTIONS_MANAGER,
	OPEN_STATUSES,
	PROVIDER_DRY_RUN,
)
from due_nudge.customer_events import PROFILE, profile_name

# WhatsApp allows free text only within 24 hours of the customer's last message.
REPLY_WINDOW_HOURS = 24
MAX_REPLY_LENGTH = 4096

OPT_OUT = "opt-out"
OPT_IN = "opt-in"


def _keywords(text: str | None) -> set[str]:
	return {" ".join(k.split()).upper() for k in (text or "").splitlines() if k.strip()}


def keyword_of(text: str | None, settings) -> str | None:
	"""OPT_OUT / OPT_IN when the whole message is one of the configured keywords."""
	words = " ".join((text or "").split()).upper().strip(".!")
	if not words:
		return None
	if words in _keywords(settings.opt_out_keywords):
		return OPT_OUT
	if words in _keywords(settings.opt_in_keywords):
		return OPT_IN
	return None


def parse_timestamp(value) -> dt.datetime | None:
	"""Provider timestamps: ISO text or Unix seconds; returned as local naive datetime."""
	if value in (None, ""):
		return None
	try:
		if isinstance(value, int | float) or str(value).isdigit():
			from frappe.utils import convert_utc_to_system_timezone

			utc = dt.datetime.fromtimestamp(int(value), tz=dt.UTC)
			return convert_utc_to_system_timezone(utc).replace(tzinfo=None)
		parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
		if parsed.tzinfo:
			from frappe.utils import convert_utc_to_system_timezone

			return convert_utc_to_system_timezone(parsed.astimezone(dt.UTC)).replace(tzinfo=None)
		return parsed
	except (ValueError, OverflowError, OSError):
		return None


def _profile(customer: str):
	name = profile_name(customer)
	if name:
		return frappe.get_doc(PROFILE, name)
	return frappe.get_doc({"doctype": PROFILE, "customer": customer})


def _cancel_open_whatsapp_drafts(customer: str, reason: str) -> int:
	count = 0
	for name in frappe.get_all(
		"Collection Draft",
		filters={"customer": customer, "channel": CHANNEL_WHATSAPP, "status": ["in", [*OPEN_STATUSES]]},
		pluck="name",
	):
		drafts.set_system_status(name, CANCELLED, reason)
		count += 1
	return count


def apply_keyword(customer: str, keyword: str, log_name: str) -> str:
	"""Record the customer's own opt-out or opt-in. Returns a note for the log."""
	profile = _profile(customer)
	if keyword == OPT_OUT:
		profile.update(
			{
				"whatsapp_consent": guards.OPTED_OUT,
				"whatsapp_consent_source": "Customer message",
				"whatsapp_consent_note": _("Opt-out keyword in message {0}").format(log_name),
				"do_not_contact_whatsapp": 1,
				"whatsapp_opted_out_by_keyword": 1,
			}
		)
		profile.flags.ignore_permissions = True
		profile.save()
		cancelled = _cancel_open_whatsapp_drafts(
			customer,
			"The customer opted out of WhatsApp. The reminder was released, so the next scan can use email where the rule allows.",
		)
		return f"{customer}: opted out of WhatsApp" + (
			f", {cancelled} open draft(s) cancelled" if cancelled else ""
		)
	# Opt-in: never lifts a do-not-contact a person set; only one a STOP keyword set.
	if profile.get("do_not_contact_whatsapp") and not profile.get("whatsapp_opted_out_by_keyword"):
		return f"{customer}: opt-in keyword ignored, do-not-contact (WhatsApp) was set by a person"
	profile.update(
		{
			"whatsapp_consent": guards.OPTED_IN,
			"whatsapp_consent_source": "Customer message",
			"whatsapp_consent_note": _("Opt-in keyword in message {0}").format(log_name),
		}
	)
	profile.flags.ignore_permissions = True
	profile.save()
	return f"{customer}: opted in to WhatsApp"


def handle_inbound(event, settings, provider_name: str) -> str | None:
	"""Log one incoming message, match it to customers, and act on STOP / START."""
	if event.message_id and frappe.db.exists(
		message_log.DOCTYPE, {"direction": "In", "provider_message_id": event.message_id}
	):
		return None  # repeated delivery of the same webhook
	cc = settings.default_country_code or "91"
	number = phones.normalise(event.phone, cc) or event.phone
	matched = phones.customers_for_number(number, cc) if number else []
	received = parse_timestamp(event.timestamp) or now_datetime()
	keyword = keyword_of(event.text, settings) if event.message_type in (None, "", "text") else None
	notes = []
	if not matched:
		notes.append("No customer has this number")
	elif len(matched) > 1:
		notes.append("Several customers have this number: " + ", ".join(matched))
	name = message_log.log_inbound(
		channel=CHANNEL_WHATSAPP,
		phone=number,
		text=event.text,
		message_type=event.message_type,
		provider=provider_name,
		provider_message_id=event.message_id,
		customer=matched[0] if len(matched) == 1 else None,
		matched=matched,
		received_on=received,
		raw=event.raw,
		needs_review=not keyword or len(matched) != 1,
		review_note="; ".join(notes) or None,
	)
	for customer in matched:
		if frappe.db.exists(PROFILE, {"customer": customer}):
			frappe.db.set_value(
				PROFILE, profile_name(customer), "last_whatsapp_inbound_on", received, update_modified=False
			)
		if keyword:
			notes.append(apply_keyword(customer, keyword, name))
	if keyword:
		frappe.db.set_value(message_log.DOCTYPE, name, "review_note", "; ".join(notes) or None)
	elif len(matched) == 1 and event.message_type in (None, "", "text") and (event.text or "").strip():
		from due_nudge import replies

		if replies.wants_reading(settings):
			replies.queue(name)
	return name


# ------------------------------------------------------------------ manual reply


def _require_collections_user() -> None:
	if frappe.session.user == "Administrator":
		return
	if not {COLLECTIONS_MANAGER, COLLECTIONS_EXECUTIVE, "System Manager"} & set(frappe.get_roles()):
		frappe.throw(_("Only Collections users can reply to customers."), frappe.PermissionError)


def last_inbound_on(phone: str) -> dt.datetime | None:
	value = frappe.db.get_value(
		message_log.DOCTYPE,
		{"direction": "In", "channel": CHANNEL_WHATSAPP, "phone": phone},
		"max(received_on)",
	)
	return get_datetime(value) if value else None


def window_open(phone: str, now: dt.datetime | None = None) -> bool:
	last = last_inbound_on(phone)
	return bool(last and last > add_to_date(now or now_datetime(), hours=-REPLY_WINDOW_HOURS))


@frappe.whitelist()
def reply_on_whatsapp(message_log_name: str, text: str) -> dict:
	"""Send a free-text reply to a customer's WhatsApp message, inside the 24-hour window.

	Same guards as reminders (kill switch, channel on and not paused, holiday, quiet
	hours, do-not-contact, consent, dry run). Logged; not counted in the daily cap.
	"""
	from due_nudge.providers import base, get_provider
	from due_nudge.providers.dry_run import DryRunProvider
	from due_nudge.settings import get_settings, is_kill_switch_on

	_require_collections_user()
	settings = get_settings()
	source = frappe.get_doc(message_log.DOCTYPE, message_log_name)
	text = (text or "").strip()
	if source.direction != "In" or source.channel != CHANNEL_WHATSAPP:
		frappe.throw(_("Replies can only be sent to a customer's WhatsApp message."))
	if not settings.allow_free_text_in_window:
		frappe.throw(_("Free-text replies are switched off in Collection Settings."))
	if not text:
		frappe.throw(_("Write a reply first."))
	if len(text) > MAX_REPLY_LENGTH:
		frappe.throw(_("A WhatsApp reply can be at most {0} characters.").format(MAX_REPLY_LENGTH))
	if not source.customer:
		frappe.throw(_("Link this message to one customer before replying (it matched none or several)."))
	if not window_open(source.phone):
		frappe.throw(
			_(
				"More than 24 hours since the customer's last message; WhatsApp allows only approved templates now."
			)
		)
	gate = guards.sending_allowed(settings, now_datetime(), CHANNEL_WHATSAPP)
	if not gate.ok:
		frappe.throw(_("Not sent: {0}").format(gate.reason))
	if frappe.db.get_value("Customer", source.customer, "disabled"):
		frappe.throw(_("Not sent: the customer is disabled."))
	profile = guards.get_profile(source.customer)
	if guards.is_do_not_contact(profile, CHANNEL_WHATSAPP):
		frappe.throw(_("Not sent: the customer is marked do-not-contact."))
	if (profile.get("whatsapp_consent") if profile else None) == guards.OPTED_OUT:
		frappe.throw(_("Not sent: the customer opted out of WhatsApp."))
	if is_kill_switch_on():
		frappe.throw(_("Not sent: kill switch is on."))

	dry = bool(frappe.db.get_single_value("Collection Settings", "dry_run", cache=False)) or (
		(settings.whatsapp_provider or PROVIDER_DRY_RUN) == PROVIDER_DRY_RUN
	)
	provider = DryRunProvider() if dry else get_provider(settings)
	try:
		result = provider.send_text(source.phone, text)
	except Exception:
		frappe.log_error(title=f"Due Nudge: WhatsApp reply error for {message_log_name}")
		result = base.SendResult(base.UNKNOWN, error_message="Error while calling the provider")
	status = {
		base.ACCEPTED: message_log.L_DRY_RUN if dry else message_log.L_SENT,
		base.QUEUED: message_log.L_QUEUED,
		base.UNKNOWN: message_log.L_UNKNOWN,
	}.get(result.status, message_log.L_FAILED)
	if result.status == base.ACCOUNT_BLOCKED:
		from due_nudge.whatsapp_admin import pause_whatsapp

		pause_whatsapp(
			f"WhatsApp provider refused a send for the account: {result.error_code}: {result.error_message}"
		)
	reply = message_log.log_outbound(
		frappe._dict(customer=source.customer, customer_name=source.customer_name, name=None),
		status,
		channel=CHANNEL_WHATSAPP,
		phone=source.phone,
		content=text,
		message_type="text",
		provider=settings.whatsapp_provider,
		result=result,
		is_dry_run=dry,
		in_reply_to=source.name,
	)
	frappe.db.set_value(message_log.DOCTYPE, source.name, "needs_review", 0)
	if status == message_log.L_FAILED:
		frappe.throw(
			_("The WhatsApp provider did not send the reply ({0}). It is logged in {1}.").format(
				result.error_code or result.error_message or "error", reply
			)
		)
	return {"message_log": reply, "status": status}
