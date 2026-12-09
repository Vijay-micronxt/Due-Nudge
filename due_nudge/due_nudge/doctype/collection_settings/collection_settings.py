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
		currencies = [row.currency for row in self.currency_limits]
		if len(currencies) != len(set(currencies)):
			frappe.throw(_("Each currency can appear only once in Amount Limits by Currency."))
		for row in self.currency_limits:
			for fieldname in ("minimum_outstanding", "high_value_threshold", "auto_send_max_amount"):
				if (row.get(fieldname) or 0) < 0:
					frappe.throw(
						_("Row {0}: {1} cannot be negative.").format(row.idx, row.meta.get_label(fieldname))
					)
		self.validate_whatsapp()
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

	def validate_whatsapp(self):
		code = (self.default_country_code or "").strip().lstrip("+")
		if code and not code.isdigit():
			frappe.throw(_("Default Country Code must be digits only, e.g. 91."))
		self.default_country_code = code
		self.whats91_sender_id = "".join(c for c in (self.whats91_sender_id or "") if c.isdigit())
		if not self.whatsapp_paused:
			self.whatsapp_paused_reason = None
			self.whatsapp_paused_on = None

	def on_update(self):
		if self.kill_switch and self.has_value_changed("kill_switch"):
			from due_nudge.sending import halt_queued_emails

			halted = halt_queued_emails()
			frappe.msgprint(
				_("Kill switch is on. All sending stopped; {0} queued email(s) halted.").format(halted),
				indicator="red",
				alert=True,
			)
