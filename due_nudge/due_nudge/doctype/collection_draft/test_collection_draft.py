# Copyright (c) 2026, MicroNXT and Contributors
# See license.txt

import frappe
from frappe.model.workflow import apply_workflow

from due_nudge import aging
from due_nudge.constants import APPROVED, CANCELLED, DRAFT, PENDING_APPROVAL, SENT
from due_nudge.drafts import reject_draft
from due_nudge.tests.utils import (
	EXTERNAL_DOCTYPES,
	DueNudgeTestCase,
	drafts_for,
	make_customer,
	make_exec_user,
	make_invoice,
	make_rule,
	set_settings,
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

	def test_reject_requires_reason(self):
		self.assertRaises(frappe.ValidationError, apply_workflow, self.draft, "Reject")
		self.assertRaises(frappe.ValidationError, reject_draft, self.draft.name, "  ")

	def test_reject_with_reason(self):
		reject_draft(self.draft.name, "Customer paid by cheque yesterday")
		doc = frappe.get_doc("Collection Draft", self.draft.name)
		self.assertEqual(doc.status, CANCELLED)
		self.assertEqual(doc.rejection_reason, "Customer paid by cheque yesterday")
		self.assertEqual(doc.cancelled_by, "Administrator")
		self.assertTrue(doc.cancelled_on)

	def test_cancel_approved_with_reason(self):
		apply_workflow(self.draft, "Approve")
		reject_draft(self.draft.name, "Wrong contact", action="Cancel")
		self.assertEqual(frappe.db.get_value("Collection Draft", self.draft.name, "status"), CANCELLED)

	def test_pending_has_no_plain_cancel(self):
		# "Cancel" from Pending Approval was replaced by "Reject" (needs a reason).
		self.assertRaises(frappe.ValidationError, apply_workflow, self.draft, "Cancel")

	def test_hand_edit_flagged(self):
		self.assertFalse(self.draft.body_edited)
		self.draft.body = "<p>Please pay soon.</p>"
		self.draft.save()
		self.assertTrue(frappe.db.get_value("Collection Draft", self.draft.name, "body_edited"))

	def test_block_self_approval_of_edits(self):
		editor = make_exec_user("dn.editor@example.com")
		other = make_exec_user("dn.other@example.com")
		frappe.set_user(editor)
		doc = frappe.get_doc("Collection Draft", self.draft.name)
		doc.subject = "Edited by the editor"
		doc.save(ignore_version=False)  # Frappe skips versions in tests by default

		set_settings(block_self_approval_of_edits=1)
		self.assertRaises(
			frappe.PermissionError,
			apply_workflow,
			frappe.get_doc("Collection Draft", self.draft.name),
			"Approve",
		)
		frappe.set_user(other)
		doc = apply_workflow(frappe.get_doc("Collection Draft", self.draft.name), "Approve")
		self.assertEqual(doc.approved_by, other)

	def test_self_approval_of_edits_allowed_by_default(self):
		editor = make_exec_user("dn.editor2@example.com")
		frappe.set_user(editor)
		doc = frappe.get_doc("Collection Draft", self.draft.name)
		doc.subject = "Edited"
		doc.save(ignore_version=False)
		doc = apply_workflow(frappe.get_doc("Collection Draft", self.draft.name), "Approve")
		self.assertEqual(doc.approved_by, editor)

	def test_edit_while_pending_is_tracked(self):
		self.draft.subject = "Edited subject"
		self.draft.save(ignore_version=False)  # Frappe skips versions in tests by default
		self.assertTrue(
			frappe.db.exists("Version", {"ref_doctype": "Collection Draft", "docname": self.draft.name})
		)

	def test_executive_can_approve(self):
		user = make_exec_user("dn.exec@example.com")
		frappe.set_user(user)
		doc = apply_workflow(frappe.get_doc("Collection Draft", self.draft.name), "Approve")
		self.assertEqual(doc.approved_by, user)

	def test_recipient_edit_counts_as_own_edit(self):
		editor = make_exec_user("dn.editor3@example.com")
		frappe.set_user(editor)
		doc = frappe.get_doc("Collection Draft", self.draft.name)
		doc.cc = "someone@example.com"
		doc.save(ignore_version=False)
		self.assertTrue(doc.recipients_edited)
		set_settings(block_self_approval_of_edits=1)
		self.assertRaises(
			frappe.PermissionError,
			apply_workflow,
			frappe.get_doc("Collection Draft", self.draft.name),
			"Approve",
		)

	def test_executives_cannot_approve_when_setting_off(self):
		set_settings(executives_can_approve=0)
		frappe.set_user(make_exec_user("dn.exec.off@example.com"))
		self.assertRaises(
			frappe.PermissionError,
			apply_workflow,
			frappe.get_doc("Collection Draft", self.draft.name),
			"Approve",
		)
		frappe.set_user(make_exec_user("dn.mgr.off@example.com", "Collections Manager"))
		doc = apply_workflow(frappe.get_doc("Collection Draft", self.draft.name), "Approve")
		self.assertEqual(doc.status, APPROVED)

	def test_sent_draft_is_immutable_even_for_administrator(self):
		from due_nudge.drafts import set_system_status

		set_system_status(self.draft.name, SENT, "test", is_dry_run=1)
		doc = frappe.get_doc("Collection Draft", self.draft.name)
		doc.subject = "Changed after sending"
		self.assertRaises(frappe.ValidationError, doc.save)
		self.assertRaises(frappe.PermissionError, frappe.delete_doc, "Collection Draft", self.draft.name)
		self.assertTrue(frappe.db.exists("Collection Draft", self.draft.name))

	def test_manager_has_no_delete_permission(self):
		user = make_exec_user("dn.mgr.del@example.com", "Collections Manager")
		self.assertFalse(frappe.has_permission("Collection Draft", "delete", user=user))

	def test_reject_drafts_with_one_reason_reports_what_failed(self):
		from due_nudge.drafts import reject_drafts, set_system_status

		other = make_customer()
		make_invoice(other, 500, days_overdue=10)
		aging.run_scan(triggered_by="Manual")
		sent = drafts_for(other)[0].name
		set_system_status(sent, SENT, "test", is_dry_run=1)
		result = reject_drafts([self.draft.name, sent], "Duplicate contact")
		self.assertEqual(result["rejected"], [self.draft.name])
		self.assertEqual([f["name"] for f in result["failed"]], [sent])
		doc = frappe.get_doc("Collection Draft", self.draft.name)
		self.assertEqual((doc.status, doc.rejection_reason), (CANCELLED, "Duplicate contact"))
		self.assertEqual(frappe.db.get_value("Collection Draft", sent, "status"), SENT)

	def test_reject_drafts_needs_a_reason(self):
		from due_nudge.drafts import reject_drafts

		self.assertRaises(frappe.ValidationError, reject_drafts, [self.draft.name], "  ")
