# Copyright (c) 2026, MicroNXT and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from due_nudge.constants import CHANNEL_EMAIL


class CollectionRule(Document):
	def validate(self):
		if self.channel == CHANNEL_EMAIL and not self.email_template:
			frappe.throw(_("Email Template is required for the Email channel."))
		if abs(self.days_offset or 0) > 3650:
			frappe.throw(_("Days Offset must be between -3650 and 3650."))
		self.validate_no_ambiguous_duplicate()

	def validate_no_ambiguous_duplicate(self):
		if not self.enabled:
			return
		filters = {
			"enabled": 1,
			"channel": self.channel,
			"days_offset": self.days_offset,
			"priority": self.priority or 0,
			"customer_group": self.customer_group or ("is", "not set"),
			"name": ("!=", self.name or ""),
		}
		other = frappe.db.get_value("Collection Rule", filters, "name")
		if other:
			frappe.throw(
				_(
					"Rule {0} already covers this customer group, channel and days offset with the same priority."
				).format(other)
			)
