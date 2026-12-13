# Copyright (c) 2026, MicroNXT and contributors
# For license information, please see license.txt

import frappe

from due_nudge.tests.utils import EXTERNAL_DOCTYPES, DueNudgeTestCase, make_customer

# Behaviour is tested in due_nudge/tests/test_risk.py; no ERPNext test records needed.
test_ignore = [*EXTERNAL_DOCTYPES, "DocType", "Collection Risk Alert"]


class TestCollectionRiskAlert(DueNudgeTestCase):
	def test_status_changes_stamp_who_and_when(self):
		doc = frappe.get_doc(
			{
				"doctype": "Collection Risk Alert",
				"customer": make_customer(),
				"alert_type": "Dispute Opened",
				"severity": "Medium",
				"message": "x",
			}
		).insert(ignore_permissions=True)
		self.assertTrue(doc.raised_on)
		doc.status = "Resolved"
		doc.save()
		self.assertEqual(doc.resolved_by, "Administrator")
		self.assertTrue(doc.acknowledged_on, "resolving also counts as seen")
		doc.status = "Open"
		doc.save()
		self.assertIsNone(doc.resolved_on)
