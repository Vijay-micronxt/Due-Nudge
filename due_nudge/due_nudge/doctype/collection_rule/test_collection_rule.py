# Copyright (c) 2026, MicroNXT and Contributors
# See license.txt

import frappe

from due_nudge.tests.utils import EXTERNAL_DOCTYPES, DueNudgeTestCase, make_rule

test_ignore = EXTERNAL_DOCTYPES


class TestCollectionRule(DueNudgeTestCase):
	def test_email_template_required(self):
		rule = frappe.get_doc(
			{"doctype": "Collection Rule", "stage_name": "x", "days_offset": 7, "channel": "Email"}
		)
		self.assertRaises(frappe.ValidationError, rule.insert)

	def test_ambiguous_duplicate_rejected(self):
		make_rule("+7", 7)
		self.assertRaises(frappe.ValidationError, make_rule, "+7 again", 7)
		# Different priority is an explicit tie-break, so it is allowed.
		make_rule("+7 priority", 7, priority=1)
		# Disabled duplicates are allowed.
		make_rule("+7 disabled", 7, enabled=0)

	def test_stage_name_unique_per_customer_group(self):
		from due_nudge.tests.utils import ensure_customer_group

		make_rule("Final", 30)
		self.assertRaises(frappe.ValidationError, make_rule, "Final", 45)
		# The same stage name is fine for a different customer group.
		make_rule("Final", 45, group=ensure_customer_group("_DN Retail"))

	def test_template_with_unknown_variable_rejected(self):
		frappe.get_doc(
			{
				"doctype": "Email Template",
				"name": "_DN Bad Template",
				"subject": "Hi {{ customer_nam }}",
				"response": "x",
			}
		).insert()
		self.assertRaises(frappe.ValidationError, make_rule, "+7", 7, email_template="_DN Bad Template")

	def test_offset_range(self):
		self.assertRaises(frappe.ValidationError, make_rule, "far", 5000)

	def test_rule_on_top_group_is_saved_as_general(self):
		from due_nudge.tests.utils import make_rule

		name = make_rule("Top", 9, group="All Customer Groups")
		self.assertIsNone(frappe.db.get_value("Collection Rule", name, "applies_to_group"))

	def test_patch_moves_group_and_clears_top_group(self):
		from due_nudge.patches.v1_0 import rename_rule_group_field
		from due_nudge.tests.utils import ensure_customer_group, make_rule

		group = ensure_customer_group("_DN Patch Group")
		kept = make_rule("Kept", 11, group=group)
		top = make_rule("Top2", 12)
		frappe.db.set_value("Collection Rule", top, "applies_to_group", "All Customer Groups")
		old_group = ensure_customer_group("_DN Patch Old Group")
		moved = make_rule("Moved", 13)
		if frappe.db.has_column("Collection Rule", "customer_group"):
			frappe.db.set_value(
				"Collection Rule", {"name": ["in", [kept, moved]]}, "customer_group", old_group
			)
		rename_rule_group_field.execute()
		# A value already in the new field is kept; an empty one gets the old value.
		self.assertEqual(frappe.db.get_value("Collection Rule", kept, "applies_to_group"), group)
		if frappe.db.has_column("Collection Rule", "customer_group"):
			self.assertEqual(frappe.db.get_value("Collection Rule", moved, "applies_to_group"), old_group)
		self.assertIsNone(frappe.db.get_value("Collection Rule", top, "applies_to_group"))
