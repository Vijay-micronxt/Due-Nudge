"""To-Do 5: the collection profile follows its Customer through renames and merges."""

import frappe

from due_nudge import guards
from due_nudge.customer_events import PROFILE
from due_nudge.patches.v1_0 import rename_profiles_to_customer
from due_nudge.tests.utils import DueNudgeTestCase, make_customer


def make_profile(customer, **values):
	return frappe.get_doc({"doctype": PROFILE, "customer": customer, **values}).insert(
		ignore_permissions=True
	)


class TestCustomerRename(DueNudgeTestCase):
	def test_profile_is_renamed_with_customer(self):
		c = make_customer()
		make_profile(c, do_not_contact=1)
		new = frappe.rename_doc("Customer", c, f"{c} Renamed", force=True)
		self.assertTrue(frappe.db.exists(PROFILE, new))
		self.assertFalse(frappe.db.exists(PROFILE, c))
		self.assertTrue(guards.is_do_not_contact(guards.get_profile(new)))

	def test_profile_found_by_customer_link_when_names_differ(self):
		c = make_customer()
		make_profile(c, do_not_contact=1)
		other = make_customer()
		# A profile whose name no longer matches its customer (renamed before the fix).
		frappe.db.set_value(PROFILE, c, "customer", other)
		self.assertTrue(guards.is_do_not_contact(guards.get_profile(other)))
		self.assertIsNone(guards.get_profile(c))

	def test_merge_keeps_do_not_contact_from_either_profile(self):
		old, target = make_customer(), make_customer()
		make_profile(old, do_not_contact=1)
		make_profile(target)
		frappe.rename_doc("Customer", old, target, merge=True, force=True)
		self.assertEqual(frappe.get_all(PROFILE, filters={"customer": target}, pluck="name"), [target])
		self.assertFalse(frappe.db.exists(PROFILE, old))
		self.assertTrue(guards.is_do_not_contact(guards.get_profile(target)))

	def test_merge_moves_profile_when_target_has_none(self):
		old, target = make_customer(), make_customer()
		make_profile(old, do_not_contact=1)
		frappe.rename_doc("Customer", old, target, merge=True, force=True)
		self.assertTrue(frappe.db.exists(PROFILE, target))
		self.assertTrue(guards.is_do_not_contact(guards.get_profile(target)))

	def test_patch_renames_left_behind_profiles(self):
		c = make_customer()
		make_profile(c)
		other = make_customer()
		frappe.db.set_value(PROFILE, c, "customer", other)
		rename_profiles_to_customer.execute()
		self.assertTrue(frappe.db.exists(PROFILE, other))
		self.assertFalse(frappe.db.exists(PROFILE, c))
