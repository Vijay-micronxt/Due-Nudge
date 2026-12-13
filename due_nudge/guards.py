"""Safety checks shared by the scan and the sender.

Each check is a small pure-ish function so it can be unit tested on its own.
"""

from __future__ import annotations

import datetime as dt
from typing import NamedTuple

import frappe
from frappe.utils import add_days, get_datetime, get_time, getdate

from due_nudge.constants import CHANNEL_EMAIL, CHANNEL_WHATSAPP, SENDING, SENT_STATUSES


class GuardResult(NamedTuple):
	ok: bool
	reason: str = ""


def _to_time(value) -> dt.time | None:
	if value in (None, ""):
		return None
	return get_time(value)


def is_quiet_hours(now: dt.datetime, start, end) -> bool:
	"""True if `now` falls inside the quiet window [start, end).

	Handles windows that wrap past midnight (e.g. 20:00 -> 09:00).
	An empty or zero-length window means no quiet hours.
	"""
	start_t, end_t = _to_time(start), _to_time(end)
	if start_t is None or end_t is None or start_t == end_t:
		return False
	t = get_datetime(now).time()
	if start_t < end_t:
		return start_t <= t < end_t
	return t >= start_t or t < end_t


def is_holiday(holiday_list: str | None, date) -> bool:
	if not holiday_list:
		return False
	return bool(frappe.db.exists("Holiday", {"parent": holiday_list, "holiday_date": getdate(date)}))


def messages_sent_today(customer: str, now: dt.datetime) -> int:
	"""Messages sent, queued (Sending) or dry-run logged to a customer on `now`'s date, all channels.

	Email and WhatsApp share the one cap. Delivered and Read are sent messages too.
	Replies to a customer's own message (Phase 4) are not reminders and do not count.

	A locking read, so it sees sends committed by other jobs after this transaction
	began (a plain read would use the transaction's older snapshot). With the
	customer row locked by the sender, two sends cannot both pass the cap (To-Do 10).
	"""
	day = getdate(now)
	return frappe.db.sql(
		"""
		select count(*) from `tabCollection Draft`
		where customer = %s and status in %s and sent_on >= %s and sent_on < %s
			and ifnull(draft_type, 'Reminder') != 'Reply'
		lock in share mode
		""",
		(customer, (SENDING, *SENT_STATUSES), f"{day} 00:00:00", f"{add_days(day, 1)} 00:00:00"),
	)[0][0]


def is_daily_cap_reached(customer: str, cap: int, now: dt.datetime) -> bool:
	if not cap or cap <= 0:
		return False
	return messages_sent_today(customer, now) >= cap


def get_profile(customer: str):
	"""Customer Collection Profile as a dict, or None when the customer has none.

	Found by its customer link, not its name, so it survives a Customer rename.
	"""
	from due_nudge.customer_events import profile_name

	name = profile_name(customer)
	if not name:
		return None
	return frappe.get_cached_doc("Customer Collection Profile", name)


def is_do_not_contact(profile, channel: str = CHANNEL_EMAIL) -> bool:
	if not profile:
		return False
	if profile.get("do_not_contact"):
		return True
	if channel == CHANNEL_EMAIL and profile.get("do_not_contact_email"):
		return True
	if channel == CHANNEL_WHATSAPP and profile.get("do_not_contact_whatsapp"):
		return True
	return False


OPTED_IN = "Opted in"
OPTED_OUT = "Opted out"


def whatsapp_consent_block(profile, settings) -> GuardResult:
	"""WhatsApp consent: never after an opt-out; only after an opt-in when the setting asks for one."""
	consent = (profile.get("whatsapp_consent") if profile else None) or "Unknown"
	if consent == OPTED_OUT:
		return GuardResult(False, "Customer opted out of WhatsApp")
	if settings.whatsapp_require_opt_in and consent != OPTED_IN:
		return GuardResult(False, "No WhatsApp opt-in recorded for the customer")
	return GuardResult(True)


def customer_contact_block(customer: str, channel: str = CHANNEL_EMAIL, settings=None) -> GuardResult:
	"""Customer-level blocks: disabled customer, do-not-contact flags, WhatsApp consent."""
	if frappe.db.get_value("Customer", customer, "disabled"):
		return GuardResult(False, "Customer is disabled")
	profile = get_profile(customer)
	if is_do_not_contact(profile, channel):
		return GuardResult(False, f"Customer is marked do-not-contact ({channel})")
	if channel == CHANNEL_WHATSAPP:
		from due_nudge.settings import get_settings

		return whatsapp_consent_block(profile, settings or get_settings())
	return GuardResult(True)


def sending_allowed(
	settings, now: dt.datetime | None = None, channel: str | None = CHANNEL_EMAIL
) -> GuardResult:
	"""Global send gate: enabled, kill switch, channel, holiday, quiet hours.

	``channel=None`` checks everything but the channel (the send queue covers all channels).
	"""
	from due_nudge.settings import is_kill_switch_on

	now = now or frappe.utils.now_datetime()
	if is_kill_switch_on() or settings.kill_switch:
		return GuardResult(False, "Kill switch is on")
	if not settings.enabled:
		return GuardResult(False, "Due Nudge is disabled in Collection Settings")
	if channel == CHANNEL_EMAIL and not settings.email_enabled:
		return GuardResult(False, "Email channel is disabled")
	if channel == CHANNEL_WHATSAPP:
		if not settings.whatsapp_enabled:
			return GuardResult(False, "WhatsApp channel is disabled")
		if settings.whatsapp_paused:
			return GuardResult(
				False, f"WhatsApp is paused: {settings.whatsapp_paused_reason or 'see Collection Settings'}"
			)
	if is_holiday(settings.holiday_list, now):
		return GuardResult(False, "Today is a holiday")
	if is_quiet_hours(now, settings.quiet_hours_start, settings.quiet_hours_end):
		return GuardResult(False, "Quiet hours")
	return GuardResult(True)
