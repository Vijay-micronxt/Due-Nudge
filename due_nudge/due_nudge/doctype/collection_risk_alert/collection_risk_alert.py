# Copyright (c) 2026, MicroNXT and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document
from frappe.utils import now_datetime

OPEN = "Open"
ACKNOWLEDGED = "Acknowledged"
RESOLVED = "Resolved"


class CollectionRiskAlert(Document):
	"""A warning about a customer for people to look at. It never pauses or changes reminders."""

	def validate(self):
		if self.is_new():
			self.raised_on = self.raised_on or now_datetime()
			return
		if not self.has_value_changed("status"):
			return
		user = frappe.session.user
		if self.status == ACKNOWLEDGED and not self.acknowledged_on:
			self.acknowledged_by, self.acknowledged_on = user, now_datetime()
		if self.status == RESOLVED:
			self.resolved_by, self.resolved_on = user, now_datetime()
			if not self.acknowledged_on:
				self.acknowledged_by, self.acknowledged_on = user, self.resolved_on
		if self.status == OPEN:
			self.resolved_by = self.resolved_on = None
			self.acknowledged_by = self.acknowledged_on = None
