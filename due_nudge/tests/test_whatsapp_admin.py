"""Collection Settings WhatsApp actions: webhook registration and the account-wide pause."""

from unittest.mock import patch

import frappe

from due_nudge import whatsapp_admin
from due_nudge.providers.whats91 import Whats91Provider
from due_nudge.tests.test_whats91_provider import FakeResponse, FakeSession
from due_nudge.tests.utils import DueNudgeTestCase, make_exec_user, set_settings


def catalog():
	return FakeResponse(
		200,
		{
			"success": True,
			"data": {
				"eventKeys": [
					"message.inbound.text",
					"message.status.delivered",
					"message.status.read",
					"template.status_update",
					"campaign.finished",
				]
			},
		},
	)


class TestWhatsAppAdmin(DueNudgeTestCase):
	def setUp(self):
		super().setUp()
		doc = frappe.get_single("Collection Settings")
		doc.whatsapp_provider = "Whats91"
		doc.whats91_api_token = "w91_live_x"
		doc.webhook_uid = None
		doc.webhook_signing_secret = None
		doc.flags.ignore_permissions = True
		doc.save()

	def _with_session(self, session):
		return patch(
			"due_nudge.providers.whats91_from_settings",
			side_effect=lambda s: Whats91Provider("w91_live_x", session=session),
		)

	def test_register_creates_webhook_and_stores_secrets(self):
		created = FakeResponse(
			200,
			{"success": True, "data": {"webhookUid": "wh_1"}, "signingSecret": "whsec_once"},
		)
		session = FakeSession(catalog(), created)
		with self._with_session(session):
			result = whatsapp_admin.register_whatsapp_webhook()
		sent = session.calls[1]["json"]["webhook"]
		self.assertEqual(
			sent["events"],
			[
				"message.inbound.text",
				"message.status.delivered",
				"message.status.read",
				"template.status_update",
			],
		)
		self.assertTrue(sent["endpointUrl"].endswith("/api/method/due_nudge.webhooks.whats91"))
		settings = frappe.get_single("Collection Settings")
		self.assertEqual(settings.webhook_uid, "wh_1")
		self.assertEqual(settings.get_password("webhook_signing_secret"), "whsec_once")
		self.assertEqual(settings.get_password("webhook_verification_token"), sent["verificationToken"])
		self.assertTrue(result["new_signing_secret"])

	def test_register_again_updates_and_keeps_secret(self):
		set_settings(webhook_uid="wh_1")
		doc = frappe.get_single("Collection Settings")
		doc.webhook_signing_secret = "whsec_old"
		doc.flags.ignore_permissions = True
		doc.save()
		session = FakeSession(catalog(), FakeResponse(200, {"success": True, "data": {"webhookUid": "wh_1"}}))
		with self._with_session(session):
			whatsapp_admin.register_whatsapp_webhook()
		self.assertTrue(session.calls[1]["url"].endswith("/webhooks/wh_1"))
		self.assertEqual(
			frappe.get_single("Collection Settings").get_password("webhook_signing_secret"), "whsec_old"
		)

	def test_executive_cannot_register(self):
		user = make_exec_user("dn_exec_admin@example.com")
		frappe.set_user(user)
		self.assertRaises(frappe.PermissionError, whatsapp_admin.register_whatsapp_webhook)

	def test_pause_notifies_managers_once(self):
		manager = make_exec_user("dn_mgr_pause@example.com", role="Collections Manager")
		whatsapp_admin.pause_whatsapp("Whats91: Insufficient billing balance")
		whatsapp_admin.pause_whatsapp("again")
		self.assertTrue(frappe.db.get_single_value("Collection Settings", "whatsapp_paused"))
		self.assertEqual(
			frappe.db.get_single_value("Collection Settings", "whatsapp_paused_reason"),
			"Whats91: Insufficient billing balance",
		)
		self.assertEqual(
			frappe.db.count(
				"Notification Log", {"for_user": manager, "document_type": "Collection Settings"}
			),
			1,
		)

	def test_unpausing_clears_the_reason(self):
		whatsapp_admin.pause_whatsapp("wallet")
		doc = frappe.get_single("Collection Settings")
		doc.whatsapp_paused = 0
		doc.flags.ignore_permissions = True
		doc.save()
		self.assertFalse(frappe.db.get_single_value("Collection Settings", "whatsapp_paused_reason"))
