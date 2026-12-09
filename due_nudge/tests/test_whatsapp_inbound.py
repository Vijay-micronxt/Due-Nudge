"""Phase 2: webhook endpoint, status events, incoming messages, STOP / START, manual replies. No network."""

import hashlib
import hmac
import json
from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, now_datetime

from due_nudge import aging, inbound, sending, webhooks, whatsapp_sending
from due_nudge.constants import CANCELLED, CHANNEL_EMAIL, DELIVERED, PENDING_APPROVAL
from due_nudge.providers import base
from due_nudge.providers.base import WebhookEvent
from due_nudge.settings import get_settings
from due_nudge.tests.test_whatsapp_sending import MOBILE, NUMBER, FakeProvider
from due_nudge.tests.utils import (
	NOON,
	DueNudgeTestCase,
	approve,
	drafts_for,
	enable_whatsapp,
	make_customer,
	make_invoice,
	make_whatsapp_rule,
	make_whatsapp_template,
	set_settings,
	set_whatsapp_consent,
)

SECRET = "_dn_test_signing_secret"  # test-only value, not a real credential
TOKEN = "_dn_test_header_token"


def inbound_event(text="Paid yesterday", phone=NUMBER, message_id="wamid.IN1", ts=None, message_type="text"):
	return WebhookEvent(
		kind="inbound",
		event="message.inbound.text",
		message_id=message_id,
		phone=phone,
		text=text,
		message_type=message_type,
		timestamp=ts,
		raw={"event": "message.inbound.text"},
	)


def inbound_logs(phone=NUMBER):
	return frappe.get_all(
		"Collection Message Log",
		filters={"direction": "In", "phone": phone},
		fields=["name", "customer", "matched_customers", "needs_review", "review_note", "content"],
		order_by="creation asc",
	)


class InboundCase(DueNudgeTestCase):
	def setUp(self):
		super().setUp()
		enable_whatsapp()
		self.settings = get_settings()

	def receive(self, *events):
		return webhooks.process_events(list(events), get_settings())


class TestInbound(InboundCase):
	def test_message_matched_and_logged(self):
		customer = make_customer(mobile=MOBILE)
		set_whatsapp_consent(customer)
		self.assertEqual(self.receive(inbound_event()), 1)
		logs = inbound_logs()
		self.assertEqual(len(logs), 1)
		self.assertEqual(logs[0].customer, customer)
		self.assertTrue(logs[0].needs_review)
		profile = frappe.get_doc("Customer Collection Profile", {"customer": customer})
		self.assertTrue(profile.last_whatsapp_inbound_on)

	def test_repeated_webhook_logged_once(self):
		make_customer(mobile=MOBILE)
		self.receive(inbound_event(), inbound_event())
		self.assertEqual(len(inbound_logs()), 1)

	def test_unknown_number(self):
		self.receive(inbound_event(phone="919000000001"))
		logs = inbound_logs("919000000001")
		self.assertFalse(logs[0].customer)
		self.assertIn("No customer", logs[0].review_note)

	def test_several_customers(self):
		a, b = make_customer(mobile=MOBILE), make_customer(mobile=MOBILE)
		self.receive(inbound_event())
		log = inbound_logs()[0]
		self.assertFalse(log.customer)
		self.assertEqual(set(log.matched_customers.split("\n")), {a, b})

	def test_stop_opts_out_and_cancels_open_drafts(self):
		make_whatsapp_template()
		make_whatsapp_rule("+7", 7)
		customer = make_customer(mobile=MOBILE)
		set_whatsapp_consent(customer)
		make_invoice(customer, 100, days_overdue=10)
		aging.run_scan(triggered_by="Manual")
		draft = drafts_for(customer)[0].name
		self.assertEqual(frappe.db.get_value("Collection Draft", draft, "status"), PENDING_APPROVAL)

		self.receive(inbound_event(" stop "))
		profile = frappe.get_doc("Customer Collection Profile", {"customer": customer})
		self.assertEqual(profile.whatsapp_consent, "Opted out")
		self.assertEqual(profile.whatsapp_consent_source, "Customer message")
		self.assertTrue(profile.do_not_contact_whatsapp)
		self.assertTrue(profile.whatsapp_opted_out_by_keyword)
		self.assertEqual(frappe.db.get_value("Collection Draft", draft, "status"), CANCELLED)
		self.assertFalse(inbound_logs()[0].needs_review)

		# The next scan reminds by email instead.
		aging.run_scan(triggered_by="Manual")
		new = [d for d in drafts_for(customer) if d.name != draft]
		self.assertEqual(frappe.db.get_value("Collection Draft", new[0].name, "channel"), CHANNEL_EMAIL)

	def test_keyword_must_be_whole_message(self):
		customer = make_customer(mobile=MOBILE)
		set_whatsapp_consent(customer)
		self.receive(inbound_event("please don't stop the service"))
		profile = frappe.get_doc("Customer Collection Profile", {"customer": customer})
		self.assertEqual(profile.whatsapp_consent, "Opted in")

	def test_start_after_stop(self):
		customer = make_customer(mobile=MOBILE)
		set_whatsapp_consent(customer)
		self.receive(
			inbound_event("STOP", message_id="wamid.A"), inbound_event("Start", message_id="wamid.B")
		)
		profile = frappe.get_doc("Customer Collection Profile", {"customer": customer})
		self.assertEqual(profile.whatsapp_consent, "Opted in")
		self.assertFalse(profile.do_not_contact_whatsapp)

	def test_start_does_not_lift_manual_do_not_contact(self):
		customer = make_customer(mobile=MOBILE)
		set_whatsapp_consent(customer, "Opted out", "Manual", do_not_contact_whatsapp=1)
		self.receive(inbound_event("START"))
		profile = frappe.get_doc("Customer Collection Profile", {"customer": customer})
		self.assertEqual(profile.whatsapp_consent, "Opted out")
		self.assertTrue(profile.do_not_contact_whatsapp)
		self.assertIn("ignored", inbound_logs()[0].review_note)

	def test_keyword_lists_from_settings(self):
		self.assertEqual(inbound.keyword_of("Not  interested", self.settings), inbound.OPT_OUT)
		self.assertEqual(inbound.keyword_of("subscribe!", self.settings), inbound.OPT_IN)
		self.assertIsNone(inbound.keyword_of("stop please", self.settings))

	def test_timestamps(self):
		self.assertIsNotNone(inbound.parse_timestamp("2026-06-05T08:00:00.000Z"))
		self.assertIsNotNone(inbound.parse_timestamp(1780646400))
		self.assertIsNone(inbound.parse_timestamp("not a date"))


class TestStatusWebhooks(InboundCase):
	def test_status_events_update_draft(self):
		make_whatsapp_template()
		make_whatsapp_rule("+7", 7)
		customer = make_customer(mobile=MOBILE)
		set_whatsapp_consent(customer)
		make_invoice(customer, 100, days_overdue=10)
		aging.run_scan(triggered_by="Manual")
		name = drafts_for(customer)[0].name
		approve(name)
		set_settings(dry_run=0, whatsapp_provider="Whats91")
		with patch.object(whatsapp_sending, "get_provider", return_value=FakeProvider()):
			sending.send_draft(name, now=NOON)
		event = WebhookEvent(
			kind="status", event="message.status.delivered", message_id="wamid.TEST1", status="delivered"
		)
		self.assertEqual(self.receive(event), 1)
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), DELIVERED)

	def test_template_status_event(self):
		make_whatsapp_template()
		event = WebhookEvent(
			kind="template",
			event="template.status_update",
			template_name="_dn_payment_reminder",
			template_status="paused",
		)
		self.receive(event)
		self.assertEqual(
			frappe.db.get_value("Collection WhatsApp Template", "_dn_payment_reminder", "status"), "PAUSED"
		)

	def test_bad_event_does_not_stop_the_rest(self):
		make_customer(mobile=MOBILE)
		with patch.object(inbound, "handle_inbound", side_effect=[RuntimeError("boom"), None]):
			handled = self.receive(inbound_event(message_id="a"), inbound_event(message_id="b"))
		self.assertEqual(handled, 1)


class TestEndpoint(InboundCase):
	def call(self, body: bytes, headers: dict):
		from werkzeug.test import EnvironBuilder
		from werkzeug.wrappers import Request

		env = EnvironBuilder(method="POST", data=body, headers=headers).get_environ()
		frappe.local.request = Request(env)
		frappe.local.response = frappe._dict()
		try:
			result = webhooks.whats91()
		finally:
			code = frappe.local.response.get("http_status_code") or 200
			del frappe.local.request
		return code, result

	def configure(self):
		set_settings(whatsapp_provider="Whats91", webhook_verification_header="X-Due-Nudge-Token")
		settings = frappe.get_single("Collection Settings")
		from frappe.utils.password import set_encrypted_password

		set_encrypted_password(
			"Collection Settings", "Collection Settings", TOKEN, "webhook_verification_token"
		)
		set_encrypted_password("Collection Settings", "Collection Settings", SECRET, "webhook_signing_secret")
		self.assertTrue(settings)

	def body(self):
		return json.dumps(
			{
				"event": "message.inbound.text",
				"data": {"messageId": "wamid.E1", "from": NUMBER, "text": {"body": "hello"}},
			}
		).encode()

	def test_refuses_unsigned(self):
		self.configure()
		make_customer(mobile=MOBILE)
		code, _ = self.call(self.body(), {"X-Due-Nudge-Token": "wrong"})
		self.assertEqual(code, 401)
		self.assertEqual(inbound_logs(), [])

	def test_accepts_signed(self):
		self.configure()
		make_customer(mobile=MOBILE)
		body = self.body()
		sig = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
		code, result = self.call(body, {"X-Due-Nudge-Token": TOKEN, "X-Whats91-Signature": f"sha256={sig}"})
		self.assertEqual(code, 200)
		self.assertEqual(result["handled"], 1)
		self.assertEqual(len(inbound_logs()), 1)

	def test_not_whats91(self):
		code, _ = self.call(self.body(), {})
		self.assertEqual(code, 404)


class TestManualReply(InboundCase):
	def setUp(self):
		super().setUp()
		self.customer = make_customer(mobile=MOBILE)
		set_whatsapp_consent(self.customer)
		self.receive(inbound_event())
		self.log = inbound_logs()[0].name

	def replies(self):
		return frappe.get_all(
			"Collection Message Log",
			filters={"in_reply_to": self.log},
			fields=["status", "content", "is_dry_run", "phone"],
		)

	def test_dry_run_reply(self):
		result = inbound.reply_on_whatsapp(self.log, "Thanks, we will check.")
		self.assertEqual(result["status"], "Dry Run")
		self.assertEqual(self.replies()[0].phone, NUMBER)
		self.assertFalse(frappe.db.get_value("Collection Message Log", self.log, "needs_review"))

	def test_live_reply(self):
		set_settings(dry_run=0, whatsapp_provider="Whats91")
		provider = FakeProvider()
		provider.send_text = lambda to, text: base.SendResult(
			base.ACCEPTED, message_id="wamid.R", request={"to": to}
		)
		with patch("due_nudge.providers.get_provider", return_value=provider):
			result = inbound.reply_on_whatsapp(self.log, "Thanks")
		self.assertEqual(result["status"], "Sent")

	def test_outside_window(self):
		frappe.db.set_value(
			"Collection Message Log", self.log, "received_on", add_to_date(now_datetime(), hours=-25)
		)
		self.assertRaises(frappe.ValidationError, inbound.reply_on_whatsapp, self.log, "Hi")

	def test_guards(self):
		set_settings(kill_switch=1)
		self.assertRaises(frappe.ValidationError, inbound.reply_on_whatsapp, self.log, "Hi")
		set_settings(kill_switch=0, allow_free_text_in_window=0)
		self.assertRaises(frappe.ValidationError, inbound.reply_on_whatsapp, self.log, "Hi")
		set_settings(allow_free_text_in_window=1)
		set_whatsapp_consent(self.customer, "Opted out", "Customer message")
		self.assertRaises(frappe.ValidationError, inbound.reply_on_whatsapp, self.log, "Hi")
		self.assertEqual(self.replies(), [])

	def test_not_counted_in_cap(self):
		from due_nudge import guards

		inbound.reply_on_whatsapp(self.log, "Thanks")
		self.assertEqual(guards.messages_sent_today(self.customer, now_datetime()), 0)

	def test_needs_collections_role(self):
		from due_nudge.tests.utils import make_exec_user

		frappe.set_user(make_exec_user("dn-no-role@example.com", role="Blogger"))
		self.assertRaises(frappe.PermissionError, inbound.reply_on_whatsapp, self.log, "Hi")
