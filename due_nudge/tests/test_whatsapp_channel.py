"""Phase 2: phone numbers, channel choice, WhatsApp drafts, one reminder per stage across channels."""

import frappe
from frappe.utils import add_days, now_datetime

from due_nudge import aging, channels, guards, phones, reminders
from due_nudge.constants import (
	CHANNEL_EMAIL,
	CHANNEL_WHATSAPP,
	DELIVERED,
	PENDING_APPROVAL,
	READ,
	SENT,
)
from due_nudge.drafts import set_system_status
from due_nudge.settings import get_settings
from due_nudge.tests.utils import (
	NOON,
	DueNudgeTestCase,
	approve,
	drafts_for,
	enable_whatsapp,
	make_contact,
	make_customer,
	make_invoice,
	make_rule,
	make_whatsapp_rule,
	make_whatsapp_template,
	set_settings,
	set_whatsapp_consent,
)

MOBILE = "+91 98765 43210"
NUMBER = "919876543210"


def run_scan(as_of=None):
	return frappe.get_doc("Collection Run", aging.run_scan(as_of=as_of, triggered_by="Manual"))


class TestPhones(DueNudgeTestCase):
	def test_normalise(self):
		cases = {
			"+91 98765 43210": NUMBER,
			"98765-43210": NUMBER,
			"098765 43210": NUMBER,
			"919876543210": NUMBER,
			"0091 9876543210": NUMBER,
			"+44 7700 900123": "447700900123",
			# Ticket P2-TC-08
			"98450 12345": "919845012345",
			"09845012345": "919845012345",
			"+91-98450-12345": "919845012345",
			"12345": None,
			"+91 12345 67890": None,  # Indian mobiles start 6-9
			"": None,
			None: None,
		}
		for raw, expected in cases.items():
			self.assertEqual(phones.normalise(raw, "91"), expected, raw)

	def test_ten_digits_take_default_country_code(self):
		self.assertEqual(phones.normalise("7700900123", "44"), "447700900123")

	def test_resolve_order(self):
		customer = make_customer(mobile="98765 43210")
		self.assertEqual(phones.resolve_whatsapp_number(customer), (NUMBER, "Primary contact"))

		contact = make_contact(customer, "ar@example.com", first_name="Ravi", mobile="+91 91234 56789")
		profile = frappe.get_doc(
			{"doctype": "Customer Collection Profile", "customer": customer, "collections_contact": contact}
		).insert(ignore_permissions=True)
		self.assertEqual(
			phones.resolve_whatsapp_number(customer, profile), ("919123456789", "Collections contact")
		)

	def test_customer_mobile_used_last(self):
		customer = make_customer()
		self.assertEqual(phones.resolve_whatsapp_number(customer), (None, None))
		frappe.db.set_value("Customer", customer, "mobile_no", "9876543210")
		self.assertEqual(phones.resolve_whatsapp_number(customer), (NUMBER, "Customer"))

	def test_customers_for_number(self):
		a = make_customer(mobile=MOBILE)
		b = make_customer(mobile="9876543210")
		make_customer(mobile="9876500000")
		self.assertEqual(set(phones.customers_for_number(NUMBER)), {a, b})


class TestChannelChoice(DueNudgeTestCase):
	def setUp(self):
		super().setUp()
		enable_whatsapp()
		self.settings = get_settings()

	def choose(self, rule_channel, customer):
		self.settings = get_settings()
		return channels.choose(rule_channel, customer, guards.get_profile(customer), self.settings)

	def test_whatsapp_needs_opt_in(self):
		customer = make_customer(mobile=MOBILE)
		choice = self.choose(CHANNEL_WHATSAPP, customer)
		self.assertIsNone(choice.channel)
		self.assertIn("opt-in", choice.reason)

		set_whatsapp_consent(customer)
		choice = self.choose(CHANNEL_WHATSAPP, customer)
		self.assertEqual((choice.channel, choice.whatsapp_number), (CHANNEL_WHATSAPP, NUMBER))

	def test_opt_in_not_required_when_setting_off(self):
		set_settings(whatsapp_require_opt_in=0)
		customer = make_customer(mobile=MOBILE)
		self.assertEqual(self.choose(CHANNEL_WHATSAPP, customer).channel, CHANNEL_WHATSAPP)

	def test_opted_out_never_whatsapp(self):
		set_settings(whatsapp_require_opt_in=0)
		customer = make_customer(mobile=MOBILE)
		set_whatsapp_consent(customer, "Opted out")
		self.assertIsNone(self.choose(CHANNEL_WHATSAPP, customer).channel)

	def test_fallback_to_email(self):
		customer = make_customer(mobile=MOBILE)  # has email too, but no opt-in
		choice = self.choose("WhatsApp, else Email", customer)
		self.assertEqual(choice.channel, CHANNEL_EMAIL)
		self.assertIn("WhatsApp is not possible", choice.reason)

	def test_fallback_when_no_number(self):
		customer = make_customer()
		set_whatsapp_consent(customer)
		choice = self.choose("WhatsApp, else Email", customer)
		self.assertEqual(choice.channel, CHANNEL_EMAIL)
		self.assertIn("No valid WhatsApp number", choice.reason)

	def test_prefers_email(self):
		customer = make_customer(mobile=MOBILE)
		set_whatsapp_consent(customer, preferred_channel="Email")
		self.assertEqual(self.choose("WhatsApp, else Email", customer).channel, CHANNEL_EMAIL)

	def test_whatsapp_disabled(self):
		set_settings(whatsapp_enabled=0)
		customer = make_customer(mobile=MOBILE)
		set_whatsapp_consent(customer)
		self.assertEqual(self.choose("WhatsApp, else Email", customer).channel, CHANNEL_EMAIL)
		self.assertIsNone(self.choose(CHANNEL_WHATSAPP, customer).channel)

	def test_do_not_contact_whatsapp(self):
		customer = make_customer(mobile=MOBILE)
		set_whatsapp_consent(customer, do_not_contact_whatsapp=1)
		choice = self.choose(CHANNEL_WHATSAPP, customer)
		self.assertIsNone(choice.channel)
		self.assertTrue(choice.blocked_by_do_not_contact)
		self.assertEqual(self.choose("WhatsApp, else Email", customer).channel, CHANNEL_EMAIL)

	def test_nothing_possible(self):
		customer = make_customer(email=None)
		choice = self.choose("WhatsApp, else Email", customer)
		self.assertIsNone(choice.channel)
		self.assertIn("WhatsApp:", choice.reason)
		self.assertIn("Email:", choice.reason)


class TestWhatsAppScan(DueNudgeTestCase):
	def setUp(self):
		super().setUp()
		enable_whatsapp()
		make_whatsapp_template()

	def test_scan_makes_whatsapp_draft(self):
		make_whatsapp_rule("+7", 7)
		customer = make_customer(mobile=MOBILE)
		set_whatsapp_consent(customer)
		si = make_invoice(customer, 1500, days_overdue=10)
		run_scan()
		self.assertEqual(len(drafts_for(customer)), 1)

		draft = frappe.get_doc("Collection Draft", drafts_for(customer)[0].name)
		self.assertEqual(draft.channel, CHANNEL_WHATSAPP)
		self.assertEqual(draft.status, PENDING_APPROVAL)
		self.assertEqual(draft.whatsapp_number, NUMBER)
		self.assertEqual(draft.whatsapp_number_source, "Primary contact")
		self.assertFalse(draft.recipients)
		self.assertFalse(draft.email_template)
		params = frappe.parse_json(draft.whatsapp_parameters)
		self.assertEqual(len(params), 4)
		self.assertEqual(params[0], frappe.db.get_value("Customer", customer, "customer_name"))
		self.assertEqual(params[1], "1")
		self.assertIn("1,500", params[2])  # from ERPNext data
		self.assertIn("1,500", draft.body)
		self.assertEqual(
			frappe.db.get_value("Collection Reminder", {"draft": draft.name}, "channel"), CHANNEL_WHATSAPP
		)
		self.assertTrue(si.name)

	def test_scan_falls_back_to_email(self):
		make_whatsapp_rule("+7", 7)
		customer = make_customer(mobile=MOBILE)  # no opt-in
		make_invoice(customer, 1500, days_overdue=10)
		run = run_scan()
		self.assertEqual(len(drafts_for(customer)), 1)
		draft = frappe.get_doc("Collection Draft", drafts_for(customer)[0].name)
		self.assertEqual(draft.channel, CHANNEL_EMAIL)
		self.assertIn("billing@example.com", draft.recipients)
		self.assertIn("WhatsApp is not possible", run.log)

	def test_whatsapp_only_rule_skips_without_opt_in(self):
		make_whatsapp_rule("+7", 7, channel=CHANNEL_WHATSAPP)
		customer = make_customer(mobile=MOBILE)
		make_invoice(customer, 1500, days_overdue=10)
		run = run_scan()
		self.assertFalse(drafts_for(customer))
		self.assertIn("No WhatsApp opt-in recorded", run.log)

	def test_one_reminder_per_stage_across_channels(self):
		"""An instalment reminded by email at a stage is not reminded again by WhatsApp."""
		rule = make_rule("+7", 7)  # email
		customer = make_customer(mobile=MOBILE)
		set_whatsapp_consent(customer)
		make_invoice(customer, 1500, days_overdue=10)
		run_scan()
		email_draft = drafts_for(customer)[0].name
		set_system_status(email_draft, SENT, "test", is_dry_run=0, sent_on=now_datetime())

		# The same stage now goes out on WhatsApp.
		doc = frappe.get_doc("Collection Rule", rule)
		doc.channel = "WhatsApp, else Email"
		doc.whatsapp_template = "_dn_payment_reminder"
		for i, source in enumerate(["Customer Name", "Invoice Count", "Total Outstanding", "Company"], 1):
			doc.append("whatsapp_variables", {"position": i, "source": source})
		doc.save(ignore_permissions=True)
		run_scan()
		self.assertEqual(len(drafts_for(customer)), 1)

	def test_dedupe_key_has_no_channel(self):
		line = {"sales_invoice": "SINV-1", "schedule_row": "", "due_date": "2026-01-01"}
		self.assertEqual(reminders.dedupe_key(line, "+7"), "SINV-1|-|2026-01-01|+7")

	def test_delivered_and_read_count_as_sent(self):
		make_whatsapp_rule("+7", 7)
		customer = make_customer(mobile=MOBILE)
		set_whatsapp_consent(customer)
		make_invoice(customer, 1500, days_overdue=10)
		run_scan()
		draft = drafts_for(customer)[0].name
		set_system_status(draft, DELIVERED, "test", is_dry_run=0, sent_on=NOON)
		self.assertEqual(
			frappe.db.get_value("Collection Reminder", {"draft": draft}, "status"), reminders.R_SENT
		)
		self.assertEqual(guards.messages_sent_today(customer, NOON), 1)
		set_system_status(draft, READ, "test")
		self.assertEqual(guards.messages_sent_today(customer, NOON), 1)
		run_scan()
		self.assertEqual(len(drafts_for(customer)), 1)


class TestWhatsAppDraftController(DueNudgeTestCase):
	def setUp(self):
		super().setUp()
		enable_whatsapp()
		make_whatsapp_template()
		make_whatsapp_rule("+7", 7)
		self.customer = make_customer(mobile=MOBILE)
		set_whatsapp_consent(self.customer)
		make_invoice(self.customer, 1500, days_overdue=10)
		run_scan()
		self.draft = drafts_for(self.customer)[0].name

	def test_number_edit_is_normalised_and_tracked(self):
		doc = frappe.get_doc("Collection Draft", self.draft)
		doc.whatsapp_number = "91234 56789"
		doc.save()
		doc.reload()
		self.assertEqual(doc.whatsapp_number, "919123456789")
		self.assertTrue(doc.whatsapp_number_edited)
		self.assertEqual(doc.whatsapp_number_source, "Edited")

	def test_invalid_number_rejected(self):
		doc = frappe.get_doc("Collection Draft", self.draft)
		doc.whatsapp_number = "12345"
		self.assertRaises(frappe.ValidationError, doc.save)

	def test_approval_needs_number_not_email(self):
		frappe.db.set_value("Collection Draft", self.draft, "whatsapp_number", None)
		self.assertRaises(frappe.ValidationError, approve, self.draft)
		frappe.db.set_value("Collection Draft", self.draft, "whatsapp_number", NUMBER)
		# No email recipients on a WhatsApp draft, and approval still works.
		self.assertEqual(approve(self.draft).status, "Approved")

	def test_number_locked_after_approval(self):
		approve(self.draft)
		doc = frappe.get_doc("Collection Draft", self.draft)
		doc.whatsapp_number = "919123456789"
		self.assertRaises(frappe.ValidationError, doc.save)

	def test_delivered_draft_cannot_be_changed_or_deleted(self):
		set_system_status(self.draft, DELIVERED, "test", is_dry_run=0, sent_on=now_datetime())
		doc = frappe.get_doc("Collection Draft", self.draft)
		doc.whatsapp_number = "919123456789"
		self.assertRaises(frappe.ValidationError, doc.save)
		self.assertRaises(frappe.PermissionError, frappe.delete_doc, "Collection Draft", self.draft)


class TestWhatsAppConsent(DueNudgeTestCase):
	def test_consent_stamped(self):
		customer = make_customer()
		name = set_whatsapp_consent(customer)
		profile = frappe.get_doc("Customer Collection Profile", name)
		self.assertEqual(profile.whatsapp_consent_by, "Administrator")
		self.assertTrue(profile.whatsapp_consent_on)

	def test_opt_in_needs_source(self):
		customer = make_customer()
		self.assertRaises(frappe.ValidationError, set_whatsapp_consent, customer, "Opted in", None)

	def test_new_profile_defaults_unknown(self):
		customer = make_customer()
		profile = frappe.get_doc({"doctype": "Customer Collection Profile", "customer": customer}).insert(
			ignore_permissions=True
		)
		self.assertEqual(profile.whatsapp_consent, "Unknown")
		self.assertFalse(profile.whatsapp_consent_on)

	def test_manual_opt_in_lifts_keyword_opt_out(self):
		customer = make_customer()
		name = set_whatsapp_consent(
			customer,
			"Opted out",
			"Customer message",
			do_not_contact_whatsapp=1,
			whatsapp_opted_out_by_keyword=1,
		)
		set_whatsapp_consent(customer, "Opted in", "Signed form")
		profile = frappe.get_doc("Customer Collection Profile", name)
		self.assertFalse(profile.do_not_contact_whatsapp)
		self.assertFalse(profile.whatsapp_opted_out_by_keyword)

	def test_collections_contact_with_mobile_only(self):
		customer = make_customer()
		contact = make_contact(customer, None, first_name="Mobile", mobile=MOBILE)
		frappe.get_doc(
			{"doctype": "Customer Collection Profile", "customer": customer, "collections_contact": contact}
		).insert(ignore_permissions=True)

	def test_bulk_opt_in(self):
		from due_nudge.consent import mark_whatsapp_opt_in

		new, opted_out, already = make_customer(), make_customer(), make_customer()
		set_whatsapp_consent(opted_out, "Opted out", "Customer message")
		set_whatsapp_consent(already)
		result = mark_whatsapp_opt_in(
			[new, opted_out, already, "_DN no such customer"], "Signed form", add_days(NOON, -5), "Form 12"
		)
		self.assertEqual(result["updated"], [new])
		self.assertEqual(len(result["skipped"]), 3)
		profile = guards.get_profile(new)
		self.assertEqual(profile.whatsapp_consent, "Opted in")
		self.assertEqual(profile.whatsapp_consent_source, "Signed form")
		self.assertEqual(str(profile.whatsapp_consent_on)[:10], str(add_days(NOON, -5))[:10])
		self.assertEqual(guards.get_profile(opted_out).whatsapp_consent, "Opted out")

	def test_bulk_opt_in_needs_manager(self):
		from due_nudge.consent import mark_whatsapp_opt_in
		from due_nudge.tests.utils import make_exec_user

		frappe.set_user(make_exec_user("dn-exec-consent@example.com"))
		self.assertRaises(frappe.PermissionError, mark_whatsapp_opt_in, [make_customer()], "Manual")


class TestReminderKeyPatch(DueNudgeTestCase):
	def test_patch_strips_channel(self):
		from due_nudge.patches.v2_0 import reminder_key_without_channel

		customer = make_customer()
		make_rule("+7", 7)
		make_invoice(customer, 100, days_overdue=10)
		run_scan()
		name = frappe.db.get_value("Collection Reminder", {"customer": customer}, "name")
		key = frappe.db.get_value("Collection Reminder", name, "dedupe_key")
		frappe.db.set_value("Collection Reminder", name, "dedupe_key", key + "|Email")
		reminder_key_without_channel.execute()
		self.assertEqual(frappe.db.get_value("Collection Reminder", name, "dedupe_key"), key)
