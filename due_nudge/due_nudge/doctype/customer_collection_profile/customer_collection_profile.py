# Copyright (c) 2026, MicroNXT and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime


def contact_belongs_to(contact: str, customer: str) -> bool:
	return bool(
		frappe.db.exists(
			"Dynamic Link",
			{"parenttype": "Contact", "parent": contact, "link_doctype": "Customer", "link_name": customer},
		)
	)


def contact_has_email_or_mobile(contact: str) -> bool:
	from due_nudge.phones import contact_mobile

	return bool(frappe.db.get_value("Contact", contact, "email_id") or contact_mobile(contact))


class CustomerCollectionProfile(Document):
	def validate(self):
		self.track_whatsapp_consent()
		if self.collections_contact:
			if not contact_belongs_to(self.collections_contact, self.customer):
				frappe.throw(
					_("Contact {0} is not linked to customer {1}.").format(
						self.collections_contact, self.customer
					)
				)
			if not contact_has_email_or_mobile(self.collections_contact):
				frappe.throw(
					_(
						"Collections contact {0} has no email address or mobile number. Add one to the contact first."
					).format(self.collections_contact)
				)
		seen = set()
		for row in self.alt_contacts:
			if row.contact in seen or row.contact == self.collections_contact:
				frappe.throw(_("Row {0}: contact {1} is listed twice.").format(row.idx, row.contact))
			seen.add(row.contact)
			if not contact_belongs_to(row.contact, self.customer):
				frappe.throw(
					_("Row {0}: contact {1} is not linked to customer {2}.").format(
						row.idx, row.contact, self.customer
					)
				)

	def track_whatsapp_consent(self):
		"""Record who changed WhatsApp consent and when; an opt-in needs its source."""
		self.whatsapp_consent = self.whatsapp_consent or "Unknown"
		before = self.get_doc_before_save()
		old = (before.whatsapp_consent if before else None) or "Unknown"
		if self.whatsapp_consent == "Opted in" and not self.whatsapp_consent_source:
			frappe.throw(_("Record where the WhatsApp opt-in came from (Consent Source)."))
		if self.whatsapp_consent == old and before:
			return
		if self.whatsapp_consent == "Unknown":
			self.whatsapp_consent_source = None
			self.whatsapp_consent_on = None
			self.whatsapp_consent_by = None
			return
		# The bulk action may pass the date the customer gave consent.
		self.whatsapp_consent_on = self.flags.consent_on or now_datetime()
		self.whatsapp_consent_by = frappe.session.user
		if self.whatsapp_consent == "Opted in" and self.whatsapp_opted_out_by_keyword:
			# The customer sent STOP earlier; a person recording a new opt-in lifts that block.
			self.whatsapp_opted_out_by_keyword = 0
			self.do_not_contact_whatsapp = 0
