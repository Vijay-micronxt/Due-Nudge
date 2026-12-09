# Copyright (c) 2026, MicroNXT and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime, split_emails, validate_email_address

from due_nudge.constants import (
	APPROVED,
	CANCELLED,
	CHANNEL_WHATSAPP,
	COLLECTIONS_MANAGER,
	DRAFT,
	FAILED,
	PENDING_APPROVAL,
	SENT_STATUSES,
)

# Fields a human may not change once a draft is approved (cancel it instead).
LOCKED_WHEN_APPROVED = ("subject", "body", "recipients", "cc", "whatsapp_number")
# Message fields: a hand edit here stops automatic re-rendering before sending.
MESSAGE_FIELDS = ("subject", "body")
# Recipient fields: a hand edit here stops re-reading recipients at send time.
RECIPIENT_FIELDS = ("recipients", "cc")
# WhatsApp number: a hand edit stops re-reading the customer's number at send time.
WHATSAPP_NUMBER_FIELDS = ("whatsapp_number",)
# Roles that can approve even when Executives may not (D-6).
APPROVER_ROLES = (COLLECTIONS_MANAGER, "System Manager")


def user_edited_draft(draft_name: str, user: str, fields=LOCKED_WHEN_APPROVED) -> bool:
	"""True if `user` changed any of `fields` on the draft, per its version history."""
	for data in frappe.get_all(
		"Version",
		filters={"ref_doctype": "Collection Draft", "docname": draft_name, "owner": user},
		pluck="data",
	):
		changed = (frappe.parse_json(data) or {}).get("changed") or []
		if any(row and row[0] in fields for row in changed):
			return True
	return False


class CollectionDraft(Document):
	def validate(self):
		self.validate_emails()
		self.validate_whatsapp_number()
		if self.flags.system_update:
			return
		before = self.get_doc_before_save()
		if not before:
			return
		self.validate_not_sent(before)
		self.validate_no_edit_after_approval(before)
		self.track_hand_edits(before)
		self.track_approval(before)
		self.track_cancellation(before)

	def validate_emails(self):
		for fieldname in ("recipients", "cc"):
			for email in split_emails(self.get(fieldname) or ""):
				validate_email_address(email, throw=True)

	def validate_whatsapp_number(self):
		if self.channel != CHANNEL_WHATSAPP or not self.whatsapp_number:
			return
		from due_nudge import phones

		cc = frappe.db.get_single_value("Collection Settings", "default_country_code") or "91"
		number = phones.normalise(self.whatsapp_number, cc)
		if not number:
			frappe.throw(_("{0} is not a valid WhatsApp number.").format(self.whatsapp_number))
		self.whatsapp_number = number

	def validate_not_sent(self, before):
		"""A sent draft is the record of what was sent: no change through a save (To-Do 8)."""
		if before.status in SENT_STATUSES:
			frappe.throw(_("This draft was sent and is kept as a record; it cannot be changed."))

	def validate_no_edit_after_approval(self, before):
		if before.status == APPROVED and self.status == APPROVED:
			changed = [f for f in LOCKED_WHEN_APPROVED if (self.get(f) or "") != (before.get(f) or "")]
			if changed:
				frappe.throw(
					_(
						"This draft is already approved and cannot be edited ({0}). Cancel it instead; the next scan creates a fresh draft."
					).format(", ".join(changed))
				)

	def track_hand_edits(self, before):
		if any((self.get(f) or "") != (before.get(f) or "") for f in MESSAGE_FIELDS):
			self.body_edited = 1
		if any((self.get(f) or "") != (before.get(f) or "") for f in RECIPIENT_FIELDS):
			self.recipients_edited = 1
		if any((self.get(f) or "") != (before.get(f) or "") for f in WHATSAPP_NUMBER_FIELDS):
			self.whatsapp_number_edited = 1
			self.whatsapp_number_source = "Edited"

	def track_approval(self, before):
		if self.status == before.status:
			return
		if self.status == APPROVED:
			if self.channel == CHANNEL_WHATSAPP:
				if not self.whatsapp_number:
					frappe.throw(_("Add a WhatsApp number before approving."))
			elif not split_emails(self.recipients or ""):
				frappe.throw(_("Add at least one recipient email before approving."))
			self.validate_can_approve()
			# Edits in this same save are not in the version history yet, so check both.
			edited_now = any((self.get(f) or "") != (before.get(f) or "") for f in LOCKED_WHEN_APPROVED)
			if frappe.db.get_single_value("Collection Settings", "block_self_approval_of_edits") and (
				edited_now or user_edited_draft(self.name, frappe.session.user)
			):
				frappe.throw(
					_("You edited this draft, so someone else must approve it (Collection Settings)."),
					frappe.PermissionError,
				)
			self.approved_by = frappe.session.user
			self.approved_on = now_datetime()
			self.status_reason = None
			if before.status == FAILED:
				self.error = None
		elif self.status in (DRAFT, PENDING_APPROVAL):
			self.approved_by = None
			self.approved_on = None

	def validate_can_approve(self):
		"""D-6: with "Collections Executives Can Approve" off, only managers approve."""
		if frappe.db.get_single_value("Collection Settings", "executives_can_approve"):
			return
		if frappe.session.user == "Administrator" or set(APPROVER_ROLES) & set(frappe.get_roles()):
			return
		frappe.throw(
			_("Only a Collections Manager can approve drafts (Collection Settings)."),
			frappe.PermissionError,
		)

	def on_trash(self):
		"""Nobody deletes a Sent draft, whatever their role (To-Do 8)."""
		if self.status in SENT_STATUSES:
			frappe.throw(_("A sent draft is kept as a record and cannot be deleted."), frappe.PermissionError)

	def track_cancellation(self, before):
		if self.status != CANCELLED or before.status == CANCELLED:
			return
		if not (self.rejection_reason or "").strip():
			frappe.throw(
				_(
					"A reason is required to reject or cancel a draft. In the list, use Actions > Reject / Cancel with reason."
				)
			)
		self.cancelled_by = frappe.session.user
		self.cancelled_on = now_datetime()

	def on_update(self):
		before = self.get_doc_before_save()
		if before and before.status != self.status and not self.flags.system_update:
			from due_nudge import reminders

			reminders.sync_with_draft(self.name, self.status, before.status, by_person=True)
		if before and before.status != APPROVED and self.status == APPROVED and not self.flags.system_update:
			from due_nudge.sending import enqueue_send

			enqueue_send(self.name)
