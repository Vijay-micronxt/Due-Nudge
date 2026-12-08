# Copyright (c) 2026, MicroNXT and Contributors
# See license.txt

import frappe
from frappe.utils import getdate

from due_nudge import reminders
from due_nudge.aging import run_scan
from due_nudge.tests.utils import (
	EXTERNAL_DOCTYPES,
	DueNudgeTestCase,
	approve,
	drafts_for,
	make_customer,
	make_invoice,
	make_rule,
)

test_ignore = EXTERNAL_DOCTYPES


def records(draft):
	return frappe.get_all(
		"Collection Reminder",
		filters={"draft": draft},
		fields=["status", "is_dry_run", "stage", "dedupe_key", "sales_invoice"],
	)


class TestCollectionReminder(DueNudgeTestCase):
	def _draft(self, **kw):
		make_rule("Overdue 7", 7)
		c = make_customer()
		si = make_invoice(c, 1000, days_overdue=10)
		run_scan()
		(d,) = drafts_for(c)
		return c, si, d.name

	def test_draft_gets_pending_record_per_reminded_line(self):
		_c, si, name = self._draft()
		(r,) = records(name)
		self.assertEqual((r.status, r.stage, r.sales_invoice), ("Pending", "Overdue 7", si.name))
		self.assertTrue(r.dedupe_key.startswith(f"{si.name}|"))

	def test_unique_key_blocks_a_second_live_record(self):
		_c, si, name = self._draft()
		draft = frappe.get_doc("Collection Draft", name)
		row = draft.invoices[0]
		line = {"sales_invoice": si.name, "schedule_row": row.schedule_row, "due_date": row.due_date}
		rule = {"stage_name": "Overdue 7", "name": draft.rule, "days_offset": 7}
		with self.assertRaises(reminders.DuplicateReminder):
			reminders.create_records(draft, [(line, rule)])

	def test_released_records_have_no_key(self):
		_c, _si, name = self._draft()
		frappe.get_doc("Collection Draft", name)
		from due_nudge import drafts

		drafts.set_system_status(name, "Expired", "test")
		(r,) = records(name)
		self.assertEqual(r.status, "Cancelled")
		self.assertIsNone(r.dedupe_key)

	def test_reject_by_person_keeps_record_blocking(self):
		_c, _si, name = self._draft()
		from due_nudge.drafts import reject_draft

		reject_draft(name, "Customer called, paying Friday")
		(r,) = records(name)
		self.assertEqual(r.status, "Rejected")
		self.assertTrue(r.dedupe_key)

	def test_cancel_after_approval_releases_record(self):
		_c, _si, name = self._draft()
		approve(name)
		from due_nudge.drafts import reject_draft

		reject_draft(name, "wrong contact", action="Cancel")
		(r,) = records(name)
		self.assertEqual(r.status, "Cancelled")
		self.assertIsNone(r.dedupe_key)

	def test_dry_run_sent_record_has_no_key(self):
		_c, _si, name = self._draft()
		from due_nudge import drafts

		drafts.set_system_status(name, "Sent", "test", is_dry_run=1, sent_on=frappe.utils.now_datetime())
		(r,) = records(name)
		self.assertEqual((r.status, r.is_dry_run), ("Sent", 1))
		self.assertIsNone(r.dedupe_key)

	def test_backfill_matches_draft_status(self):
		_c, _si, name = self._draft()
		frappe.db.delete("Collection Reminder", {"draft": name})
		draft = frappe.get_doc("Collection Draft", name)
		self.assertEqual(reminders.backfill_draft(draft), 1)
		self.assertEqual(reminders.backfill_draft(draft), 0)  # idempotent
		(r,) = records(name)
		self.assertEqual(r.status, "Pending")
		self.assertEqual(
			getdate(frappe.db.get_value("Collection Reminder", {"draft": name}, "due_date")),
			getdate(draft.invoices[0].due_date),
		)
