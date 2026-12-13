"""Which channel a reminder goes out on.

The rule names the channel: Email, WhatsApp, or "WhatsApp, else Email". The choice is
made when the draft is created and does not change afterwards. If WhatsApp is no
longer possible when it is sent (opt-out, number gone), that draft is cancelled and
its reminder released, so the next scan can make an email draft where the rule allows.
"""

from __future__ import annotations

from dataclasses import dataclass

from due_nudge import drafts, guards, phones
from due_nudge.constants import CHANNEL_EMAIL, CHANNEL_WHATSAPP


@dataclass
class ChannelChoice:
	channel: str | None  # None: nothing usable; see reason
	reason: str = ""
	whatsapp_number: str | None = None
	number_source: str | None = None
	# For the scan's counts: which kind of block stopped the last channel tried.
	blocked_by_do_not_contact: bool = False
	# No usable email or number: the draft is made without a recipient (see unreachable).
	missing_contact: bool = False


def whatsapp_possible(customer: str, profile, settings) -> ChannelChoice:
	"""WhatsApp for this customer, or why not (channel off, do-not-contact, consent, number)."""
	if not settings.whatsapp_enabled:
		return ChannelChoice(None, "WhatsApp channel is disabled")
	if guards.is_do_not_contact(profile, CHANNEL_WHATSAPP):
		return ChannelChoice(None, "Do-not-contact (WhatsApp)", blocked_by_do_not_contact=True)
	consent = guards.whatsapp_consent_block(profile, settings)
	if not consent.ok:
		return ChannelChoice(None, consent.reason, blocked_by_do_not_contact=True)
	number, source = phones.resolve_whatsapp_number(customer, profile, settings.default_country_code or "91")
	if not number:
		return ChannelChoice(
			None, "No valid WhatsApp number (collections contact, primary contact or customer)"
		)
	return ChannelChoice(CHANNEL_WHATSAPP, whatsapp_number=number, number_source=source)


def email_possible(customer: str, profile, settings) -> ChannelChoice:
	# As in Phase 1, email drafts are made while the email channel is off; only sending waits.
	if guards.is_do_not_contact(profile, CHANNEL_EMAIL):
		return ChannelChoice(None, "Do-not-contact (Email)", blocked_by_do_not_contact=True)
	if not drafts.has_usable_email(customer, profile):
		return ChannelChoice(None, "No usable email (collections contact or primary contact)")
	return ChannelChoice(CHANNEL_EMAIL)


def unreachable(rule: dict, reason: str) -> ChannelChoice:
	"""A draft for a customer with no usable email or WhatsApp number.

	The draft still goes to the approval queue, so a person sees the debt and adds a
	contact; it cannot be approved until it has a recipient (Collection Draft controller).
	Email when the rule has an email template, else WhatsApp.
	"""
	channel = CHANNEL_EMAIL if rule.get("email_template") else CHANNEL_WHATSAPP
	return ChannelChoice(channel, reason=reason, missing_contact=True)


def choose(rule_channel: str | None, customer: str, profile, settings) -> ChannelChoice:
	rule_channel = rule_channel or CHANNEL_EMAIL
	if rule_channel == CHANNEL_EMAIL:
		return email_possible(customer, profile, settings)
	if rule_channel == CHANNEL_WHATSAPP:
		return whatsapp_possible(customer, profile, settings)
	# "WhatsApp, else Email". A customer who prefers email gets email.
	prefers_email = (profile.get("preferred_channel") if profile else None) == CHANNEL_EMAIL
	whatsapp = (
		ChannelChoice(None, "Customer prefers email")
		if prefers_email
		else whatsapp_possible(customer, profile, settings)
	)
	if whatsapp.channel:
		return whatsapp
	email = email_possible(customer, profile, settings)
	if email.channel:
		email.reason = f"Email because WhatsApp is not possible: {whatsapp.reason}"
		return email
	email.reason = f"WhatsApp: {whatsapp.reason}; Email: {email.reason}"
	email.blocked_by_do_not_contact = whatsapp.blocked_by_do_not_contact and email.blocked_by_do_not_contact
	return email
