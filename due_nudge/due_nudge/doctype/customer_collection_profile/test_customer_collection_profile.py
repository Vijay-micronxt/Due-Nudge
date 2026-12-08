# Copyright (c) 2026, MicroNXT and Contributors
# See license.txt

import frappe

from due_nudge.tests.utils import EXTERNAL_DOCTYPES, DueNudgeTestCase, make_contact, make_customer

test_ignore = EXTERNAL_DOCTYPES


class TestCustomerCollectionProfile(DueNudgeTestCase):
	def test_named_after_customer(self):
		customer = make_customer()
		profile = frappe.get_doc({"doctype": "Customer Collection Profile", "customer": customer}).insert()
		self.assertEqual(profile.name, customer)
		self.assertRaises(
			frappe.DuplicateEntryError,
			frappe.get_doc({"doctype": "Customer Collection Profile", "customer": customer}).insert,
		)

	def test_contact_must_belong_to_customer(self):
		customer = make_customer()
		other = make_customer()
		foreign = make_contact(other, "x@example.com")
		profile = frappe.get_doc(
			{"doctype": "Customer Collection Profile", "customer": customer, "collections_contact": foreign}
		)
		self.assertRaises(frappe.ValidationError, profile.insert)

	def test_collections_contact_needs_email(self):
		customer = make_customer(email=None)
		contact = frappe.get_doc(
			{
				"doctype": "Contact",
				"first_name": "No Email",
				"links": [{"link_doctype": "Customer", "link_name": customer}],
			}
		).insert()
		profile = frappe.get_doc(
			{
				"doctype": "Customer Collection Profile",
				"customer": customer,
				"collections_contact": contact.name,
			}
		)
		self.assertRaises(frappe.ValidationError, profile.insert)

	def test_cc_is_opt_in(self):
		from due_nudge.drafts import resolve_recipients

		customer = make_customer(email="primary@example.com")
		other = make_contact(customer, "other@example.com")
		profile = frappe.get_doc(
			{
				"doctype": "Customer Collection Profile",
				"customer": customer,
				"alt_contacts": [{"contact": other}],  # CC not ticked
			}
		).insert()
		self.assertEqual(profile.alt_contacts[0].cc_on_email, 0)
		self.assertEqual(resolve_recipients(customer, profile)[:2], (["primary@example.com"], []))

	def test_profile_contact_used_as_recipient(self):
		from due_nudge.drafts import resolve_recipients

		customer = make_customer(email="primary@example.com")
		ar = make_contact(customer, "ar@example.com", first_name="Ravi")
		cc = make_contact(customer, "cfo@example.com")
		profile = frappe.get_doc(
			{
				"doctype": "Customer Collection Profile",
				"customer": customer,
				"collections_contact": ar,
				"alt_contacts": [{"contact": cc, "cc_on_email": 1}],
			}
		).insert()
		to, cc_list, name = resolve_recipients(customer, profile)
		self.assertEqual(to, ["ar@example.com"])
		self.assertEqual(cc_list, ["cfo@example.com"])
		self.assertEqual(name, "Ravi Test")
		# Without a profile, the customer's primary contact is used.
		self.assertEqual(resolve_recipients(customer, None)[0], ["primary@example.com"])
