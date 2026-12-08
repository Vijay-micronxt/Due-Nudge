import frappe

from due_nudge.constants import CANCELLED, PENDING_APPROVAL, WORKFLOW_NAME
from due_nudge.setup.install import ensure_workflow
from due_nudge.tests.utils import DueNudgeTestCase


class TestInstall(DueNudgeTestCase):
	def test_workflow_sync_adds_reject_and_drops_retired_cancel(self):
		wf = frappe.get_doc("Workflow", WORKFLOW_NAME)
		wf.set("transitions", [t for t in wf.transitions if t.action != "Reject"])
		wf.append(
			"transitions",
			{
				"state": PENDING_APPROVAL,
				"action": "Cancel",
				"next_state": CANCELLED,
				"allowed": "Collections Manager",
			},
		)
		wf.save()
		ensure_workflow()
		wf.reload()
		pairs = {(t.state, t.action) for t in wf.transitions}
		self.assertIn((PENDING_APPROVAL, "Reject"), pairs)
		self.assertNotIn((PENDING_APPROVAL, "Cancel"), pairs)

	def test_settings_defaults_fill_only_missing_values(self):
		from due_nudge.setup.install import ensure_settings_defaults

		frappe.db.delete("Singles", {"doctype": "Collection Settings", "field": "executives_can_approve"})
		ensure_settings_defaults()
		self.assertEqual(
			frappe.db.get_single_value("Collection Settings", "executives_can_approve", cache=False), 1
		)
		frappe.db.set_single_value("Collection Settings", "executives_can_approve", 0)
		ensure_settings_defaults()
		self.assertEqual(
			frappe.db.get_single_value("Collection Settings", "executives_can_approve", cache=False), 0
		)
