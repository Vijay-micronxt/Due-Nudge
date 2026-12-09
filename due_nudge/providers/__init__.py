"""WhatsApp providers. ``get_provider`` returns the one Collection Settings names."""

from __future__ import annotations

from due_nudge.constants import PROVIDER_WHATS91
from due_nudge.providers.base import WhatsAppProvider
from due_nudge.providers.dry_run import DryRunProvider


def whats91_from_settings(settings):
	from due_nudge.providers.whats91 import Whats91Provider

	return Whats91Provider(
		settings.get_password("whats91_api_token", raise_exception=False),
		sender_id=settings.whats91_sender_id,
		base_url=settings.whats91_base_url,
		webhook_header=settings.webhook_verification_header,
		webhook_token=settings.get_password("webhook_verification_token", raise_exception=False),
		webhook_secret=settings.get_password("webhook_signing_secret", raise_exception=False),
	)


def get_provider(settings) -> WhatsAppProvider:
	"""The configured provider. Dry Run unless Whats91 is chosen.

	The sender also treats Collection Settings' dry_run as "send nothing", whatever
	provider this returns.
	"""
	if settings.whatsapp_provider == PROVIDER_WHATS91:
		return whats91_from_settings(settings)
	return DryRunProvider()
