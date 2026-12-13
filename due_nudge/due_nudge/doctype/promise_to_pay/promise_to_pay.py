# Copyright (c) 2026, MicroNXT and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, getdate, nowdate

from due_nudge import holds, promises


class PromisetoPay(Document):
	"""A customer's promise to pay invoices by a date. Reminders for them pause until then."""

	def validate(self):
		if not self.invoices:
			frappe.throw(_("Add at least one invoice."))
		seen = set()
		for row in self.invoices:
			if row.sales_invoice in seen:
				frappe.throw(_("Row {0}: invoice {1} is listed twice.").format(row.idx, row.sales_invoice))
			seen.add(row.sales_invoice)
			si = frappe.db.get_value(
				"Sales Invoice",
				row.sales_invoice,
				["customer", "company", "currency", "docstatus", "outstanding_amount"],
				as_dict=True,
			)
			if not si or si.docstatus != 1:
				frappe.throw(
					_("Row {0}: {1} is not a submitted Sales Invoice.").format(row.idx, row.sales_invoice)
				)
			if si.customer != self.customer or si.company != self.company:
				frappe.throw(
					_("Row {0}: {1} belongs to another customer or company.").format(
						row.idx, row.sales_invoice
					)
				)
			if self.is_new():
				if flt(si.outstanding_amount) <= 0:
					frappe.throw(_("Row {0}: {1} is already paid.").format(row.idx, row.sales_invoice))
				row.outstanding_at_promise = flt(si.outstanding_amount, 2)
				row.outstanding_now = row.outstanding_at_promise
			row.currency = si.currency
			self.currency = si.currency
		if len({r.currency for r in self.invoices}) > 1:
			frappe.throw(_("All invoices in one promise must be in the same currency."))
		total = flt(sum(flt(r.outstanding_at_promise) for r in self.invoices), 2)
		if self.amount is not None and flt(self.amount) < 0:
			frappe.throw(_("The promised amount cannot be negative."))
		if flt(self.amount) > total + 0.005:
			frappe.throw(_("The promised amount is more than the invoices' outstanding ({0}).").format(total))
		if self.is_new() and getdate(self.promised_date) < getdate(nowdate()):
			frappe.throw(_("The promised date cannot be in the past."))
		if not self.is_new() and not self.flags.system_update:
			before = self.get_doc_before_save()
			if before and before.status != self.status:
				frappe.throw(_("The status is set by Due Nudge; use Cancel Promise to cancel it."))
			if before and before.status != promises.OPEN:
				frappe.throw(_("A closed promise cannot be changed."))

	def after_insert(self):
		invoices = [r.sales_invoice for r in self.invoices]
		cancelled = holds.cancel_open_drafts(
			self.customer,
			invoices,
			_("promise to pay {0} by {1}").format(self.name, frappe.format(self.promised_date, "Date")),
		)
		if cancelled:
			self.add_comment("Info", _("Open reminders paused: {0}").format(", ".join(cancelled)))
