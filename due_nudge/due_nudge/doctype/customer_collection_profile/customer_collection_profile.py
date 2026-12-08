# Copyright (c) 2026, MicroNXT and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


def contact_belongs_to(contact: str, customer: str) -> bool:
	return bool(
		frappe.db.exists(
			"Dynamic Link",
			{"parenttype": "Contact", "parent": contact, "link_doctype": "Customer", "link_name": customer},
		)
	)


class CustomerCollectionProfile(Document):
	def validate(self):
		if self.collections_contact:
			if not contact_belongs_to(self.collections_contact, self.customer):
				frappe.throw(
					_("Contact {0} is not linked to customer {1}.").format(
						self.collections_contact, self.customer
					)
				)
			if not frappe.db.get_value("Contact", self.collections_contact, "email_id"):
				frappe.throw(
					_("Collections contact {0} has no email address. Add one to the contact first.").format(
						self.collections_contact
					)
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
