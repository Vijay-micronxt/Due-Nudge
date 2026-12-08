# Copyright (c) 2026, MicroNXT and Contributors
# See license.txt

import frappe

from due_nudge.tests.utils import EXTERNAL_DOCTYPES, DueNudgeTestCase

test_ignore = EXTERNAL_DOCTYPES


class TestCollectionSettings(DueNudgeTestCase):
	def test_safe_defaults(self):
		meta = frappe.get_meta("Collection Settings")
		self.assertEqual(meta.get_field("dry_run").default, "1")
		self.assertEqual(meta.get_field("kill_switch").default, "0")
		self.assertEqual(meta.get_field("enabled").default, "0")
		self.assertEqual(meta.get_field("default_mode").default, "Manual")

	def test_quiet_hours_need_both_ends(self):
		s = frappe.get_single("Collection Settings")
		s.quiet_hours_start = "20:00:00"
		s.quiet_hours_end = None
		self.assertRaises(frappe.ValidationError, s.save)

	def test_negative_values_rejected(self):
		s = frappe.get_single("Collection Settings")
		s.daily_cap_per_customer = -1
		self.assertRaises(frappe.ValidationError, s.save)

	def test_group_defaults_unique(self):
		s = frappe.get_single("Collection Settings")
		s.set("group_defaults", [])
		s.append("group_defaults", {"customer_group": "All Customer Groups", "approval_mode": "Manual"})
		s.append("group_defaults", {"customer_group": "All Customer Groups", "approval_mode": "Autopilot"})
		self.assertRaises(frappe.ValidationError, s.save)
