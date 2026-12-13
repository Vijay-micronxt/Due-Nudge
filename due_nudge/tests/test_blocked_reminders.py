"""Customers with no email or WhatsApp number still get a reminder in the queue, marked
with what blocks it; it cannot be approved until it has a recipient."""

import frappe

from due_nudge import aging, api
from due_nudge.constants import PENDING_APPROVAL
from due_nudge.tests.utils import (
	DueNudgeTestCase,
	drafts_for,
	enable_whatsapp,
	make_contact,
	make_customer,
	make_invoice,
	make_rule,
	make_whatsapp_rule,
	set_whatsapp_consent,
)


class TestBlockedReminders(DueNudgeTestCase):
	def run_scan(self):
		return frappe.get_doc("Collection Run", aging.run_scan(triggered_by="Manual"))

	def view(self, name):
		return api.draft_view(name)

	def test_no_email_still_makes_a_blocked_reminder(self):
		make_rule("Overdue", 7)
		customer = make_customer(email=None)
		make_invoice(customer, 1000, days_overdue=10)
		run = self.run_scan()
		[draft] = drafts_for(customer)
		self.assertEqual(draft.status, PENDING_APPROVAL)
		self.assertGreaterEqual(run.skipped_no_email, 1)
		self.assertIn("needs a contact", run.log)
		view = self.view(draft.name)
		self.assertEqual(view["recipients"], [])
		self.assertEqual(view["blockers"], [api.NO_EMAIL])

		result = api.approve_drafts([draft.name])
		self.assertEqual(result["done"], [])
		self.assertIn("recipient", result["skipped"][0]["reason"])

		listed = api.list_drafts(needs_contact=1)
		self.assertIn(draft.name, [d["name"] for d in listed["items"]])
		self.assertGreaterEqual(listed["needs_contact"], 1)

		view = api.update_draft(
			draft.name, view["subject"], api.get_draft(draft.name)["body"], ["billing@example.com"]
		)
		self.assertEqual(view["blockers"], [])
		self.assertNotIn(draft.name, [d["name"] for d in api.list_drafts(needs_contact=1)["items"]])
		self.assertEqual(api.approve_drafts([draft.name])["done"], [draft.name])

	def test_next_scan_picks_up_a_contact_added_in_erpnext(self):
		make_rule("Overdue", 7)
		customer = make_customer(email=None)
		make_invoice(customer, 1000, days_overdue=10)
		self.run_scan()
		[draft] = drafts_for(customer)
		contact = make_contact(customer, "accounts@example.com")
		frappe.db.set_value("Customer", customer, "customer_primary_contact", contact)
		self.run_scan()
		[same] = drafts_for(customer)
		self.assertEqual(same.name, draft.name)
		self.assertEqual(self.view(draft.name)["recipients"], ["accounts@example.com"])
		self.assertEqual(self.view(draft.name)["blockers"], [])

	def test_do_not_contact_is_still_skipped(self):
		make_rule("Overdue", 7)
		customer = make_customer(email=None)
		make_invoice(customer, 1000, days_overdue=10)
		frappe.get_doc(
			{"doctype": "Customer Collection Profile", "customer": customer, "do_not_contact": 1}
		).insert()
		run = self.run_scan()
		self.assertEqual(drafts_for(customer), [])
		self.assertGreaterEqual(run.skipped_do_not_contact, 1)

	def test_whatsapp_only_rule_without_a_number(self):
		enable_whatsapp()
		make_whatsapp_rule("Overdue", 7, channel="WhatsApp")
		customer = make_customer(email=None)
		set_whatsapp_consent(customer)
		make_invoice(customer, 1000, days_overdue=10)
		self.run_scan()
		[draft] = drafts_for(customer)
		self.assertEqual(frappe.db.get_value("Collection Draft", draft.name, "channel"), "WhatsApp")
		view = self.view(draft.name)
		self.assertEqual(view["blockers"], [api.NO_NUMBER])
		self.assertEqual(api.approve_drafts([draft.name])["done"], [])
		body = api.get_draft(draft.name)["body"]
		view = api.update_draft(draft.name, view["subject"], body, whatsapp_number="98765 43210")
		self.assertEqual(view["whatsapp_number"], "919876543210")
		self.assertEqual(view["blockers"], [])
