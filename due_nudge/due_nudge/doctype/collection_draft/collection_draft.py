# Copyright (c) 2026, MicroNXT and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime, split_emails, validate_email_address

from due_nudge.constants import APPROVED, DRAFT, FAILED, PENDING_APPROVAL

# Fields a human may not change once a draft is approved (send it back first).
LOCKED_WHEN_APPROVED = ("subject", "body", "recipients", "cc")


class CollectionDraft(Document):
	def validate(self):
		self.validate_emails()
		if self.flags.system_update:
			return
		before = self.get_doc_before_save()
		if not before:
			return
		self.validate_no_edit_after_approval(before)
		self.track_approval(before)

	def validate_emails(self):
		for fieldname in ("recipients", "cc"):
			for email in split_emails(self.get(fieldname) or ""):
				validate_email_address(email, throw=True)

	def validate_no_edit_after_approval(self, before):
		if before.status == APPROVED and self.status == APPROVED:
			changed = [f for f in LOCKED_WHEN_APPROVED if (self.get(f) or "") != (before.get(f) or "")]
			if changed:
				frappe.throw(
					_(
						"This draft is already approved and cannot be edited ({0}). Cancel it instead; the next scan creates a fresh draft."
					).format(", ".join(changed))
				)

	def track_approval(self, before):
		if self.status == before.status:
			return
		if self.status == APPROVED:
			if not split_emails(self.recipients or ""):
				frappe.throw(_("Add at least one recipient email before approving."))
			self.approved_by = frappe.session.user
			self.approved_on = now_datetime()
			self.status_reason = None
			if before.status == FAILED:
				self.error = None
		elif self.status in (DRAFT, PENDING_APPROVAL):
			self.approved_by = None
			self.approved_on = None

	def on_update(self):
		before = self.get_doc_before_save()
		if before and before.status != APPROVED and self.status == APPROVED and not self.flags.system_update:
			from due_nudge.sending import enqueue_send

			enqueue_send(self.name)
