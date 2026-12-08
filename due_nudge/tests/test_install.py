import frappe

from due_nudge.constants import CANCELLED, PENDING_APPROVAL, WORKFLOW_NAME
from due_nudge.setup.install import ensure_workflow
from due_nudge.tests.utils import DueNudgeTestCase


class TestInstall(DueNudgeTestCase):
	def _installed(self):
		import json

		return set(json.loads(frappe.db.get_single_value("Collection Settings", "installed_workflow_rows")))

	def test_workflow_sync_adds_new_rows_once_and_drops_retired_cancel(self):
		import json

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
		# A site upgraded from a version without Reject: Reject was never installed there.
		installed = {k for k in self._installed() if "|Reject|" not in k}
		frappe.db.set_single_value(
			"Collection Settings", "installed_workflow_rows", json.dumps(sorted(installed))
		)
		ensure_workflow()
		wf.reload()
		pairs = {(t.state, t.action) for t in wf.transitions}
		self.assertIn((PENDING_APPROVAL, "Reject"), pairs)
		self.assertNotIn((PENDING_APPROVAL, "Cancel"), pairs)
		# Once installed, a removed Reject stays removed.
		wf.set("transitions", [t for t in wf.transitions if t.action != "Reject"])
		wf.save()
		ensure_workflow()
		wf.reload()
		self.assertNotIn((PENDING_APPROVAL, "Reject"), {(t.state, t.action) for t in wf.transitions})

	def test_first_sync_on_existing_site_adds_nothing(self):
		wf = frappe.get_doc("Workflow", WORKFLOW_NAME)
		wf.set("transitions", [t for t in wf.transitions if t.allowed != "Collections Executive"])
		wf.save()
		frappe.db.set_single_value("Collection Settings", "installed_workflow_rows", None)
		ensure_workflow()
		wf.reload()
		self.assertNotIn("Collections Executive", {t.allowed for t in wf.transitions})
		self.assertIn("transition|Pending Approval|Approve|Approved|Collections Executive", self._installed())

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

	def test_fresh_install_blocks_sending_at_night(self):
		import datetime as dt

		from due_nudge import guards
		from due_nudge.settings import get_settings
		from due_nudge.setup.install import after_install
		from due_nudge.tests.utils import clear_caches

		# What Frappe stores on install: the install time in both fields.
		now = frappe.utils.nowtime()
		frappe.db.set_single_value("Collection Settings", {"quiet_hours_start": now, "quiet_hours_end": now})
		after_install()
		clear_caches()
		settings = get_settings()
		today = frappe.utils.getdate()
		for hour, allowed in ((22, False), (2, False), (12, True)):
			gate = guards.sending_allowed(settings, dt.datetime.combine(today, dt.time(hour, 0)))
			self.assertEqual(gate.ok, allowed, f"{hour}:00 {gate.reason}")

	def test_patch_repairs_zero_length_quiet_hours_only(self):
		from due_nudge.setup.install import set_default_quiet_hours

		frappe.db.set_single_value(
			"Collection Settings",
			{"quiet_hours_start": "11:24:45.773229", "quiet_hours_end": "11:24:45.773313"},
		)
		self.assertTrue(set_default_quiet_hours())
		self.assertEqual(
			str(frappe.db.get_single_value("Collection Settings", "quiet_hours_start", cache=False)),
			"20:00:00",
		)
		frappe.db.set_single_value(
			"Collection Settings", {"quiet_hours_start": "21:00", "quiet_hours_end": "08:00"}
		)
		self.assertFalse(set_default_quiet_hours())
		frappe.db.set_single_value(
			"Collection Settings", {"quiet_hours_start": None, "quiet_hours_end": None}
		)
		self.assertFalse(set_default_quiet_hours())
