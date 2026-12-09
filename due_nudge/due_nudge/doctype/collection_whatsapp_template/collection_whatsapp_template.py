# Copyright (c) 2026, MicroNXT and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class CollectionWhatsAppTemplate(Document):
	def validate(self):
		from due_nudge.whatsapp_templates import set_counts

		self.template_name = (self.template_name or "").strip()
		set_counts(self)
		if self.has_value_changed("status") and not self.is_new() and self.status != "APPROVED":
			used = frappe.get_all(
				"Collection Rule", filters={"whatsapp_template": self.name, "enabled": 1}, pluck="name"
			)
			if used:
				frappe.msgprint(
					_("Template is now {0}. Rules using it will not send WhatsApp: {1}").format(
						self.status or "-", ", ".join(used)
					),
					indicator="orange",
				)
