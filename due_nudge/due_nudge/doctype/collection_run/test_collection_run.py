# Copyright (c) 2026, MicroNXT and Contributors
# See license.txt

import frappe

from due_nudge import aging
from due_nudge.tests.utils import EXTERNAL_DOCTYPES, DueNudgeTestCase

test_ignore = EXTERNAL_DOCTYPES


class TestCollectionRun(DueNudgeTestCase):
	def test_run_is_logged(self):
		run = frappe.get_doc("Collection Run", aging.run_scan(triggered_by="Manual"))
		self.assertIn(run.status, ("Completed", "Skipped"))
		self.assertTrue(run.started_on and run.finished_on)
		self.assertEqual(run.triggered_by, "Manual")
