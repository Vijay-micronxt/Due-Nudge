"""Phase 2: sending WhatsApp drafts, provider outcomes, status reports and the statement PDF.

No network: the provider is a fake that records what it was asked to send.
"""

from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, now_datetime

from due_nudge import aging, message_log, reminders, sending, whatsapp_sending
from due_nudge.constants import (
	APPROVED,
	CANCELLED,
	CHANNEL_EMAIL,
	CHANNEL_WHATSAPP,
	DELIVERED,
	FAILED,
	READ,
	SENDING,
	SENT,
)
from due_nudge.providers import base
from due_nudge.tests.utils import (
	NOON,
	DueNudgeTestCase,
	approve,
	drafts_for,
	enable_whatsapp,
	make_customer,
	make_invoice,
	make_rule,
	make_whatsapp_rule,
	make_whatsapp_template,
	pay_invoice,
	set_settings,
	set_whatsapp_consent,
)

MOBILE = "+91 98765 43210"
NUMBER = "919876543210"


class FakeProvider(base.WhatsAppProvider):
	name = "Fake"

	def __init__(self, result=None, status_data=None, reports=None):
		self.result = result or base.SendResult(base.ACCEPTED, message_id="wamid.TEST1", request_id="req-1")
		self.sent = []
		self.status_data = status_data
		self.reports = reports or []

	def send_template(self, to, template, parameters, *, language=None, document=None):
		self.sent.append(
			{"to": to, "template": template, "parameters": list(parameters), "document": document}
		)
		self.result.request = {"to": to, "templateName": template, "parameters": list(parameters)}
		return self.result

	def message_status(self, message_id):
		if self.status_data is None:
			return base.ApiResult(ok=False, error_code="MESSAGE_NOT_FOUND")
		return base.ApiResult(ok=True, data=self.status_data)

	def find_messages(self, receiver, template, date_from):
		return base.ApiResult(ok=True, data={"reports": self.reports})


def blank_pdf() -> bytes:
	"""A valid one-page PDF, so the test does not need wkhtmltopdf."""
	import io

	from pypdf import PdfWriter

	writer = PdfWriter()
	writer.add_blank_page(width=200, height=200)
	out = io.BytesIO()
	writer.write(out)
	return out.getvalue()


def logs_of(draft):
	return frappe.get_all(
		"Collection Message Log",
		filters={"draft": draft},
		fields=[
			"name",
			"status",
			"channel",
			"phone",
			"provider_message_id",
			"is_dry_run",
			"error",
			"template",
		],
		order_by="creation asc",
	)


class WhatsAppSendCase(DueNudgeTestCase):
	def setUp(self):
		super().setUp()
		enable_whatsapp()
		make_whatsapp_template()
		self.rule = make_whatsapp_rule("+7", 7)

	def approved_draft(self, amount=1500, customer=None):
		customer = customer or make_customer(mobile=MOBILE)
		set_whatsapp_consent(customer)
		si = make_invoice(customer, amount, days_overdue=10)
		aging.run_scan(triggered_by="Manual")
		name = drafts_for(customer)[0].name
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "channel"), CHANNEL_WHATSAPP)
		approve(name)
		return name, si

	def send_live(self, name, provider):
		set_settings(dry_run=0, whatsapp_provider="Whats91")
		with patch.object(whatsapp_sending, "get_provider", return_value=provider):
			return sending.send_draft(name, now=NOON)


class TestWhatsAppSend(WhatsAppSendCase):
	def test_dry_run_logs_only(self):
		name, _si = self.approved_draft()
		with patch.object(whatsapp_sending, "get_provider", side_effect=AssertionError("no provider")):
			result = sending.send_draft(name, now=NOON)
		self.assertEqual(result.outcome, sending.OUTCOME_DRY_RUN)
		draft = frappe.get_doc("Collection Draft", name)
		self.assertEqual(draft.status, SENT)
		self.assertTrue(draft.is_dry_run)
		payload = frappe.parse_json(draft.sent_payload)
		self.assertEqual(payload["to"], NUMBER)
		self.assertEqual(payload["template"], "_dn_payment_reminder")
		self.assertEqual(len(payload["parameters"]), 4)
		logs = logs_of(name)
		self.assertEqual([(r.status, r.is_dry_run, r.phone) for r in logs], [("Dry Run", 1, NUMBER)])

	def test_provider_dry_run_sends_nothing_even_with_dry_run_off(self):
		name, _si = self.approved_draft()
		set_settings(dry_run=0, whatsapp_provider="Dry Run")
		result = sending.send_draft(name, now=NOON)
		self.assertEqual(result.outcome, sending.OUTCOME_DRY_RUN)
		self.assertTrue(frappe.db.get_value("Collection Draft", name, "is_dry_run"))

	def test_accepted(self):
		name, _si = self.approved_draft()
		provider = FakeProvider()
		result = self.send_live(name, provider)
		self.assertEqual(result.outcome, sending.OUTCOME_SENT)
		draft = frappe.get_doc("Collection Draft", name)
		self.assertEqual((draft.status, draft.is_dry_run), (SENT, 0))
		self.assertEqual(draft.provider_message_id, "wamid.TEST1")
		self.assertEqual(draft.provider_request_id, "req-1")
		self.assertEqual(provider.sent[0]["to"], NUMBER)
		# Values come from ERPNext data.
		self.assertIn("1,500", provider.sent[0]["parameters"][2])
		self.assertEqual(
			frappe.db.get_value("Collection Reminder", {"draft": name}, "status"), reminders.R_SENT
		)
		self.assertEqual([r.status for r in logs_of(name)], ["Sent"])

	def test_queued_then_reconciled(self):
		name, _si = self.approved_draft()
		provider = FakeProvider(base.SendResult(base.QUEUED, queue_id="rep_1"))
		self.assertEqual(self.send_live(name, provider).outcome, sending.OUTCOME_QUEUED)
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), SENDING)
		self.assertEqual(logs_of(name)[0].status, "Queued")

		provider.status_data = {"message": {"messageId": "wamid.Q", "latestStatus": "delivered"}}
		with patch.object(whatsapp_sending, "get_provider", return_value=provider):
			counts = whatsapp_sending.reconcile_whatsapp_status()
		self.assertEqual(counts["updated"], 1)
		draft = frappe.get_doc("Collection Draft", name)
		self.assertEqual(draft.status, DELIVERED)
		self.assertEqual(draft.provider_message_id, "wamid.Q")
		self.assertEqual(logs_of(name)[0].status, "Delivered")

	def test_unknown_found_by_number_and_template(self):
		name, _si = self.approved_draft()
		provider = FakeProvider(base.SendResult(base.UNKNOWN, error_message="Read timed out"))
		self.send_live(name, provider)
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), SENDING)
		provider.reports = [{"messageId": "wamid.U", "latestStatus": "sent"}]
		with patch.object(whatsapp_sending, "get_provider", return_value=provider):
			whatsapp_sending.reconcile_whatsapp_status()
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), SENT)
		self.assertEqual(len(provider.sent), 1)  # never re-sent

	def test_unknown_gives_up_after_hours(self):
		name, _si = self.approved_draft()
		provider = FakeProvider(base.SendResult(base.UNKNOWN))
		self.send_live(name, provider)
		frappe.db.set_value("Collection Draft", name, "sent_on", add_to_date(now_datetime(), hours=-7))
		with patch.object(whatsapp_sending, "get_provider", return_value=provider):
			counts = whatsapp_sending.reconcile_whatsapp_status()
		self.assertEqual(counts["failed"], 1)
		draft = frappe.get_doc("Collection Draft", name)
		self.assertEqual(draft.status, FAILED)
		self.assertIn("before you Retry", draft.error)

	def test_rejected(self):
		name, _si = self.approved_draft()
		provider = FakeProvider(
			base.SendResult(base.REJECTED, error_code="INVALID_RECIPIENT", error_message="bad number")
		)
		self.assertEqual(self.send_live(name, provider).outcome, sending.OUTCOME_FAILED)
		draft = frappe.get_doc("Collection Draft", name)
		self.assertEqual(draft.status, FAILED)
		self.assertIn("INVALID_RECIPIENT", draft.error)
		self.assertEqual(logs_of(name)[0].status, "Failed")
		self.assertEqual(
			frappe.db.get_value("Collection Reminder", {"draft": name}, "status"), reminders.R_FAILED
		)

	def test_retry_later_stays_approved(self):
		name, _si = self.approved_draft()
		provider = FakeProvider(base.SendResult(base.RETRY, error_code="RATE_LIMITED", http_status=429))
		self.assertEqual(self.send_live(name, provider).outcome, sending.OUTCOME_DEFERRED)
		draft = frappe.get_doc("Collection Draft", name)
		self.assertEqual(draft.status, APPROVED)
		self.assertFalse(draft.sent_on)
		self.assertIn("Waiting", draft.status_reason)
		self.assertEqual(
			frappe.db.get_value("Collection Reminder", {"draft": name}, "status"), reminders.R_PENDING
		)

	def test_account_blocked_pauses_whatsapp(self):
		name, _si = self.approved_draft()
		provider = FakeProvider(
			base.SendResult(
				base.ACCOUNT_BLOCKED, error_code="INSUFFICIENT_BALANCE", error_message="wallet empty"
			)
		)
		self.send_live(name, provider)
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), APPROVED)
		self.assertTrue(frappe.db.get_single_value("Collection Settings", "whatsapp_paused"))
		frappe.clear_document_cache("Collection Settings", "Collection Settings")
		with patch.object(whatsapp_sending, "get_provider", return_value=provider):
			result = sending.send_draft(name, now=NOON)
		self.assertEqual(result.outcome, sending.OUTCOME_DEFERRED)
		self.assertIn("paused", result.reason)
		self.assertEqual(len(provider.sent), 1)

	def test_paused_whatsapp_does_not_stop_email(self):
		set_settings(whatsapp_paused=1, whatsapp_paused_reason="test")
		make_rule("+7 email", 7, priority=5)
		frappe.db.set_value("Collection Rule", self.rule, "enabled", 0)
		customer = make_customer()
		make_invoice(customer, 100, days_overdue=10)
		aging.run_scan(triggered_by="Manual")
		name = drafts_for(customer)[0].name
		approve(name)
		self.assertEqual(sending.send_draft(name, now=NOON).outcome, sending.OUTCOME_DRY_RUN)

	def test_test_number_override(self):
		name, _si = self.approved_draft()
		provider = FakeProvider()
		with patch.dict(frappe.conf, {whatsapp_sending.TEST_NUMBER_CONF: "9123456789"}):
			self.send_live(name, provider)
		self.assertEqual(provider.sent[0]["to"], "919123456789")
		payload = frappe.parse_json(frappe.db.get_value("Collection Draft", name, "sent_payload"))
		self.assertTrue(payload["test_number_override"])
		self.assertEqual(payload["customer_number"], NUMBER)

	def test_kill_switch(self):
		name, _si = self.approved_draft()
		set_settings(kill_switch=1)
		provider = FakeProvider()
		self.assertEqual(self.send_live(name, provider).outcome, sending.OUTCOME_DEFERRED)
		self.assertEqual(provider.sent, [])

	def test_unapproved_template_fails(self):
		name, _si = self.approved_draft()
		frappe.db.set_value("Collection WhatsApp Template", "_dn_payment_reminder", "status", "PAUSED")
		frappe.clear_document_cache("Collection WhatsApp Template", "_dn_payment_reminder")
		provider = FakeProvider()
		self.assertEqual(self.send_live(name, provider).outcome, sending.OUTCOME_FAILED)
		self.assertIn("not approved", frappe.db.get_value("Collection Draft", name, "error"))
		self.assertEqual(provider.sent, [])


class TestWhatsAppSendChecks(WhatsAppSendCase):
	def test_opt_out_before_send_cancels_and_releases(self):
		name, _si = self.approved_draft()
		customer = frappe.db.get_value("Collection Draft", name, "customer")
		set_whatsapp_consent(customer, "Opted out", "Customer message")
		result = sending.send_draft(name, now=NOON)
		self.assertEqual(result.outcome, sending.OUTCOME_CANCELLED)
		self.assertIn("released", result.reason)
		self.assertEqual(
			frappe.db.get_value("Collection Reminder", {"draft": name}, "status"), reminders.R_CANCELLED
		)
		# The next scan falls back to email for the same stage.
		aging.run_scan(triggered_by="Manual")
		new = [d for d in drafts_for(customer) if d.name != name]
		self.assertEqual(len(new), 1)
		self.assertEqual(frappe.db.get_value("Collection Draft", new[0].name, "channel"), CHANNEL_EMAIL)

	def test_number_gone_cancels(self):
		name, _si = self.approved_draft()
		customer = frappe.db.get_value("Collection Draft", name, "customer")
		contact = frappe.db.get_value("Customer", customer, "customer_primary_contact")
		frappe.db.set_value("Contact", contact, "mobile_no", None)
		frappe.db.delete("Contact Phone", {"parent": contact})
		result = sending.send_draft(name, now=NOON)
		self.assertEqual(result.outcome, sending.OUTCOME_CANCELLED)
		self.assertIn("no valid WhatsApp number", result.reason)

	def test_number_refreshed_unless_edited(self):
		name, _si = self.approved_draft()
		customer = frappe.db.get_value("Collection Draft", name, "customer")
		contact = frappe.db.get_value("Customer", customer, "customer_primary_contact")
		frappe.db.set_value("Contact", contact, "mobile_no", "9123456789")
		sending.send_draft(name, now=NOON)
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "whatsapp_number"), "919123456789")

	def test_cap_shared_with_email(self):
		name, _si = self.approved_draft()
		customer = frappe.db.get_value("Collection Draft", name, "customer")
		# An email already sent today to the same customer uses up the cap of 1.
		frappe.db.sql(
			"""insert into `tabCollection Draft` (name, customer, channel, status, sent_on, creation, modified)
			values ('_DN-CAP-EMAIL', %s, 'Email', 'Sent', %s, now(), now())""",
			(customer, NOON),
		)
		result = sending.send_draft(name, now=NOON)
		self.assertEqual(result.outcome, sending.OUTCOME_DEFERRED)
		self.assertIn("cap", result.reason)

	def test_part_payment_rerenders_values(self):
		name, si = self.approved_draft(amount=1500)
		pay_invoice(si.name, 500)
		provider = FakeProvider()
		self.send_live(name, provider)
		self.assertIn("1,000", provider.sent[0]["parameters"][2])
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), SENT)

	def test_paid_before_send_cancels(self):
		name, si = self.approved_draft()
		pay_invoice(si.name)
		provider = FakeProvider()
		self.assertEqual(self.send_live(name, provider).outcome, sending.OUTCOME_CANCELLED)
		self.assertEqual(provider.sent, [])


class TestStatusReports(WhatsAppSendCase):
	def sent_draft(self):
		name, _si = self.approved_draft()
		self.send_live(name, FakeProvider())
		return name

	def test_status_moves_forward_only(self):
		name = self.sent_draft()
		self.assertEqual(whatsapp_sending.apply_status("wamid.TEST1", "Read"), 1)
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), READ)
		# A late "delivered" after "read" changes nothing; neither does "failed".
		self.assertEqual(whatsapp_sending.apply_status("wamid.TEST1", "Delivered"), 0)
		self.assertEqual(whatsapp_sending.apply_status("wamid.TEST1", "Failed", error="x"), 0)
		draft = frappe.get_doc("Collection Draft", name)
		self.assertEqual(draft.status, READ)
		self.assertTrue(draft.read_on)

	def test_failed_after_sent(self):
		name = self.sent_draft()
		whatsapp_sending.apply_status("wamid.TEST1", "Failed", error_code="131026", error="undeliverable")
		draft = frappe.get_doc("Collection Draft", name)
		self.assertEqual(draft.status, FAILED)
		self.assertIn("131026", draft.error)
		self.assertEqual(
			frappe.db.get_value("Collection Reminder", {"draft": name}, "status"), reminders.R_FAILED
		)

	def test_repeated_report_ignored(self):
		self.sent_draft()
		self.assertEqual(whatsapp_sending.apply_status("wamid.TEST1", "Delivered"), 1)
		self.assertEqual(whatsapp_sending.apply_status("wamid.TEST1", "Delivered"), 0)

	def test_moves_forward_rules(self):
		mf = message_log.moves_forward
		self.assertTrue(mf("Sent", "Delivered"))
		self.assertTrue(mf("Queued", "Read"))
		self.assertFalse(mf("Read", "Delivered"))
		self.assertTrue(mf("Delivered", "Failed"))
		self.assertFalse(mf("Read", "Failed"))
		self.assertTrue(mf("Failed", "Delivered"))
		self.assertFalse(mf("Dry Run", "Delivered"))


class TestStatement(WhatsAppSendCase):
	def test_statement_attached_and_uploaded(self):
		make_whatsapp_template("_dn_statement", header="Document")
		frappe.db.set_value("Collection Rule", self.rule, "enabled", 0)
		make_whatsapp_rule("+7 doc", 7, template="_dn_statement", attach_statement=1)
		name, _si = self.approved_draft()
		provider = FakeProvider()
		with patch("frappe.utils.pdf.get_pdf", return_value=blank_pdf()):
			self.send_live(name, provider)
		self.assertTrue(provider.sent, frappe.db.get_value("Collection Draft", name, ["status", "error"]))
		document = provider.sent[0]["document"]
		self.assertIsNotNone(document)
		self.assertTrue(document.filename.endswith(".pdf"))
		files = frappe.get_all(
			"File",
			filters={"attached_to_doctype": "Collection Draft", "attached_to_name": name},
			fields=["is_private", "file_url"],
		)
		self.assertEqual(len(files), 1)
		self.assertTrue(files[0].is_private)
		self.assertTrue(files[0].file_url.startswith("/private/"))

	def test_statement_html_uses_draft_lines(self):
		from due_nudge import statement

		name, si = self.approved_draft()
		html = statement.statement_html(frappe.get_doc("Collection Draft", name))
		self.assertIn(si.name, html)
		self.assertIn("1,500", html)


class TestEmailMessageLog(DueNudgeTestCase):
	def test_email_dry_run_logged(self):
		make_rule("+7", 7)
		customer = make_customer()
		make_invoice(customer, 100, days_overdue=10)
		aging.run_scan(triggered_by="Manual")
		name = drafts_for(customer)[0].name
		approve(name)
		sending.send_draft(name, now=NOON)
		logs = logs_of(name)
		self.assertEqual([(r.channel, r.status) for r in logs], [(CHANNEL_EMAIL, "Dry Run")])
