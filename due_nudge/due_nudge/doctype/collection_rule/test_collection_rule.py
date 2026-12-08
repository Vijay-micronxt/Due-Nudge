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

	def test_offset_range(self):
		self.assertRaises(frappe.ValidationError, make_rule, "far", 5000)
