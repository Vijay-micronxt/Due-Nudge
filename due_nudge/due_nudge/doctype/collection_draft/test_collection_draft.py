# Copyright (c) 2026, MicroNXT and Contributors
# See license.txt

import frappe
from frappe.model.workflow import apply_workflow

from due_nudge import aging
from due_nudge.constants import APPROVED, CANCELLED, DRAFT, PENDING_APPROVAL
from due_nudge.tests.utils import (
	EXTERNAL_DOCTYPES,
	DueNudgeTestCase,
	drafts_for,
	make_customer,
	make_invoice,
	make_rule,
)

test_ignore = EXTERNAL_DOCTYPES


class TestCollectionDraft(DueNudgeTestCase):
	def setUp(self):
		super().setUp()
		make_rule("+7", 7)
		self.customer = make_customer()
		make_invoice(self.customer, 1000, days_overdue=10)
		aging.run_scan(triggered_by="Manual")
		self.draft = frappe.get_doc("Collection Draft", drafts_for(self.customer)[0].name)

	def test_workflow_is_installed(self):
		self.assertEqual(frappe.get_meta("Collection Draft").get_workflow(), "Collection Draft Approval")

	def test_approve_records_approver(self):
		self.assertEqual(self.draft.status, PENDING_APPROVAL)
		doc = apply_workflow(self.draft, "Approve")
		self.assertEqual(doc.status, APPROVED)
		self.assertEqual(doc.approved_by, "Administrator")
		self.assertTrue(doc.approved_on)

	def test_send_back_clears_approval_fields(self):
		doc = apply_workflow(self.draft, "Send Back")
		self.assertEqual(doc.status, DRAFT)
		self.assertIsNone(doc.approved_by)

	def test_cannot_approve_without_recipient(self):
		self.draft.recipients = ""
		self.draft.save()
		self.assertRaises(frappe.ValidationError, apply_workflow, self.draft, "Approve")

	def test_invalid_email_rejected(self):
		self.draft.recipients = "not-an-email"
		self.assertRaises(frappe.ValidationError, self.draft.save)

	def test_no_edit_after_approval(self):
		doc = apply_workflow(self.draft, "Approve")
		doc.reload()
		doc.body = "<p>changed</p>"
		self.assertRaises(frappe.ValidationError, doc.save)

	def test_cancel(self):
		doc = apply_workflow(self.draft, "Cancel")
		self.assertEqual(doc.status, CANCELLED)

	def test_edit_while_pending_is_tracked(self):
		self.draft.subject = "Edited subject"
		self.draft.save(ignore_version=False)  # Frappe skips versions in tests by default
		self.assertTrue(
			frappe.db.exists("Version", {"ref_doctype": "Collection Draft", "docname": self.draft.name})
		)

	def test_executive_can_approve(self):
		user = "dn.exec@example.com"
		if not frappe.db.exists("User", user):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": user,
					"first_name": "Exec",
					"send_welcome_email": 0,
					"roles": [{"role": "Collections Executive"}],
				}
			).insert(ignore_permissions=True)
		frappe.set_user(user)
		doc = apply_workflow(frappe.get_doc("Collection Draft", self.draft.name), "Approve")
		self.assertEqual(doc.approved_by, user)
