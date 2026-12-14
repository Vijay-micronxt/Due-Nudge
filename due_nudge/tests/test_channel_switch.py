"""Switching an email reminder that waits for approval over to WhatsApp."""

import frappe

from due_nudge import aging, channel_switch
from due_nudge.constants import CHANNEL_EMAIL, CHANNEL_WHATSAPP, PENDING_APPROVAL
from due_nudge.tests.utils import (
	DueNudgeTestCase,
	approve,
	drafts_for,
	enable_whatsapp,
	make_customer,
	make_invoice,
	make_rule,
	make_whatsapp_rule,
	make_whatsapp_template,
	set_whatsapp_consent,
)

MOBILE = "+91 98765 43210"
NUMBER = "919876543210"


def email_draft(customer: str):
	aging.run_scan(triggered_by="Manual")
	drafts = drafts_for(customer)
	assert len(drafts) == 1, drafts
	return frappe.get_doc("Collection Draft", drafts[0].name)


class TestChannelSwitch(DueNudgeTestCase):
	def setUp(self):
		super().setUp()
		enable_whatsapp()
		make_whatsapp_template()

	def test_switch_after_opt_in(self):
		make_whatsapp_rule("+7", 7)
		customer = make_customer(mobile=MOBILE)  # not opted in yet: the scan makes email
		make_invoice(customer, 1500, days_overdue=10)
		draft = email_draft(customer)
		self.assertEqual(draft.channel, CHANNEL_EMAIL)
		blocked = channel_switch.availability(draft)
		self.assertFalse(blocked["available"])
		self.assertIn("WhatsApp is not possible", blocked["reason"])
		self.assertRaises(frappe.ValidationError, channel_switch.switch_to_whatsapp, draft.name)

		set_whatsapp_consent(customer)
		self.assertTrue(
			channel_switch.availability(frappe.get_doc("Collection Draft", draft.name))["available"]
		)
		channel_switch.switch_to_whatsapp(draft.name)

		draft.reload()
		self.assertEqual((draft.channel, draft.status), (CHANNEL_WHATSAPP, PENDING_APPROVAL))
		self.assertEqual(draft.whatsapp_number, NUMBER)
		self.assertFalse(draft.recipients or draft.email_template)
		params = frappe.parse_json(draft.whatsapp_parameters)
		self.assertEqual(params[0], frappe.db.get_value("Customer", customer, "customer_name"))
		self.assertIn("1,500", params[2])  # from ERPNext data
		self.assertIn("1,500", draft.body)
		self.assertFalse(draft.body_edited)
		self.assertEqual(
			frappe.db.get_value("Collection Reminder", {"draft": draft.name}, "channel"), CHANNEL_WHATSAPP
		)
		self.assertTrue(
			frappe.db.exists(
				"Comment",
				{"reference_name": draft.name, "content": ("like", "Switched from Email to WhatsApp%")},
			)
		)
		self.assertFalse(channel_switch.availability(draft)["available"])
		# Not a hand edit: the same user can still approve it.
		approve(draft.name)

	def test_email_only_rule_cannot_switch(self):
		make_rule("+7", 7)
		customer = make_customer(mobile=MOBILE)
		set_whatsapp_consent(customer)
		make_invoice(customer, 1500, days_overdue=10)
		draft = email_draft(customer)
		reason = channel_switch.availability(draft)["reason"]
		self.assertIn("sends email only", reason)
		self.assertRaises(frappe.ValidationError, channel_switch.switch_to_whatsapp, draft.name)

	def test_template_not_approved(self):
		make_whatsapp_rule("+7", 7)
		customer = make_customer(mobile=MOBILE)
		make_invoice(customer, 1500, days_overdue=10)
		draft = email_draft(customer)
		set_whatsapp_consent(customer)
		frappe.db.set_value("Collection WhatsApp Template", "_dn_payment_reminder", "status", "PENDING")
		self.assertIn("PENDING", channel_switch.availability(draft)["reason"])
