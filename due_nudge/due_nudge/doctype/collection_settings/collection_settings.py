# Copyright (c) 2026, MicroNXT and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from due_nudge.constants import MANUAL


class CollectionSettings(Document):
	def validate(self):
		if bool(self.quiet_hours_start) != bool(self.quiet_hours_end):
			frappe.throw(_("Set both quiet hours start and end, or neither."))
		for fieldname in ("daily_cap_per_customer", "draft_expiry_days"):
			if (self.get(fieldname) or 0) < 0:
				frappe.throw(_("{0} cannot be negative.").format(self.meta.get_label(fieldname)))
		if (self.minimum_outstanding or 0) < 0:
			frappe.throw(_("{0} cannot be negative.").format(self.meta.get_label("minimum_outstanding")))
		currencies = [row.currency for row in self.currency_limits]
		if len(currencies) != len(set(currencies)):
			frappe.throw(_("Each currency can appear only once in Amount Limits by Currency."))
		for row in self.currency_limits:
			for fieldname in ("high_value_threshold", "auto_send_max_amount"):
				if (row.get(fieldname) or 0) < 0:
					frappe.throw(
						_("Row {0}: {1} cannot be negative.").format(row.idx, row.meta.get_label(fieldname))
					)
		groups = [row.customer_group for row in self.group_defaults]
		if len(groups) != len(set(groups)):
			frappe.throw(_("Each customer group can appear only once in Customer Group Defaults."))
		if self.default_mode != MANUAL and self.has_value_changed("default_mode"):
			frappe.msgprint(
				_("{0} is not active yet. Every draft still needs manual approval until Phase 5.").format(
					self.default_mode
				),
				indicator="orange",
			)

	def on_update(self):
		if self.kill_switch and self.has_value_changed("kill_switch"):
			from due_nudge.sending import halt_queued_emails

			halted = halt_queued_emails()
			frappe.msgprint(
				_("Kill switch is on. All sending stopped; {0} queued email(s) halted.").format(halted),
				indicator="red",
				alert=True,
			)
