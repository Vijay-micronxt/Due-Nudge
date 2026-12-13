# Copyright (c) 2026, MicroNXT and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime

from due_nudge import holds

OPEN = "Open"


class CollectionDispute(Document):
	"""While Open: reminders for the invoice (or the whole customer) pause, and every draft
	for the customer needs manual approval."""

	def validate(self):
		if self.sales_invoice:
			customer = frappe.db.get_value("Sales Invoice", self.sales_invoice, "customer")
			if customer != self.customer:
				frappe.throw(_("{0} belongs to another customer.").format(self.sales_invoice))
		if self.is_new() and not self.opened_on:
			self.opened_on = now_datetime()
		if self.status == "Resolved" and not (self.resolution or "").strip():
			frappe.throw(_("Write how the dispute was resolved."))
		if self.status == OPEN:
			self.resolved_on = None
		elif self.has_value_changed("status") or not self.resolved_on:
			self.resolved_on = now_datetime()

	def after_insert(self):
		self.pause_reminders()
		from due_nudge import risk

		risk.on_dispute_opened(self)
		from due_nudge.settings import get_settings

		holds.assign(
			self,
			self.assigned_to or get_settings().get("dispute_assignee"),
			_("Dispute from {0}: {1}").format(self.customer_name or self.customer, (self.reason or "")[:140]),
		)

	def on_update(self):
		if not self.is_new() and self.has_value_changed("status"):
			if self.status == OPEN:
				self.pause_reminders()
			else:
				self.add_comment(
					"Info", _("Dispute {0}: reminders resume with the next scan.").format(self.status.lower())
				)

	def pause_reminders(self):
		cancelled = holds.cancel_open_drafts(
			self.customer,
			[self.sales_invoice] if self.sales_invoice else None,
			_("open dispute {0}").format(self.name),
		)
		if cancelled:
			self.add_comment("Info", _("Open reminders paused: {0}").format(", ".join(cancelled)))
