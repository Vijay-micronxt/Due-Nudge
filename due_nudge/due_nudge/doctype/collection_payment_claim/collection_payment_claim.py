# Copyright (c) 2026, MicroNXT and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime

from due_nudge import holds

OPEN = "Open"


class CollectionPaymentClaim(Document):
	"""A customer says they have already paid. Reminders pause until accounts checks it."""

	def validate(self):
		if self.sales_invoice:
			customer = frappe.db.get_value("Sales Invoice", self.sales_invoice, "customer")
			if customer != self.customer:
				frappe.throw(_("{0} belongs to another customer.").format(self.sales_invoice))
		if self.is_new() and not self.claimed_on:
			self.claimed_on = now_datetime()
		if not self.is_new() and self.has_value_changed("status") and self.status != OPEN:
			self.checked_by = frappe.session.user
			self.checked_on = now_datetime()

	def after_insert(self):
		cancelled = holds.cancel_open_drafts(
			self.customer,
			[self.sales_invoice] if self.sales_invoice else None,
			_("payment claim {0} being checked").format(self.name),
		)
		if cancelled:
			self.add_comment("Info", _("Open reminders paused: {0}").format(", ".join(cancelled)))
		from due_nudge.settings import get_settings

		holds.assign(
			self,
			get_settings().get("payment_claim_assignee"),
			_(
				"{0} says they have already paid{1}. Please check the bank and record the payment, or mark Not Paid."
			).format(
				self.customer_name or self.customer,
				f" {self.sales_invoice}" if self.sales_invoice else "",
			),
		)
