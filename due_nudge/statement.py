"""Customer statement PDF for WhatsApp template document headers.

Built from the draft's invoice lines (ERPNext data, refreshed by the pre-send check)
with Frappe's PDF tools, saved as a private File on the draft, and uploaded to the
provider as the message's document. No public URL is ever made for it.
"""

from __future__ import annotations

import frappe
from frappe.utils import escape_html, flt, fmt_money, formatdate, getdate

from due_nudge.drafts import invoice_label
from due_nudge.providers.base import Document

TEMPLATE = "due_nudge/templates/statement/statement.html"


def statement_context(draft) -> dict:
	currency = draft.currency

	def money(value):
		return escape_html(fmt_money(flt(value), currency=currency))

	rows = []
	credits = 0.0
	for row in draft.invoices:
		ledger = flt(row.ledger_outstanding or row.outstanding_amount)
		credits += flt(row.credit_applied)
		rows.append(
			{
				"label": escape_html(invoice_label(row.as_dict())),
				"posting_date": formatdate(row.posting_date),
				"due_date": formatdate(row.due_date),
				"days_overdue": int(row.days_overdue or 0),
				"invoice_total": money(row.invoice_total),
				"outstanding": money(ledger),
			}
		)
	return {
		"company": escape_html(draft.company),
		"customer_name": escape_html(draft.customer_name or draft.customer),
		"statement_date": formatdate(getdate()),
		"rows": rows,
		"credits": money(credits) if flt(credits, 2) > 0 else None,
		"total": money(draft.total_outstanding),
	}


def statement_html(draft) -> str:
	return frappe.render_template(TEMPLATE, statement_context(draft))


def filename_for(draft) -> str:
	safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in draft.customer)[:40]
	return f"Statement-{safe}-{getdate()}.pdf"


def build_statement(draft) -> Document:
	"""Render the PDF, attach it privately to the draft, and return it for upload."""
	from frappe.utils.pdf import get_pdf

	content = get_pdf(statement_html(draft))
	filename = filename_for(draft)
	file_doc = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": filename,
			"attached_to_doctype": "Collection Draft",
			"attached_to_name": draft.name,
			"is_private": 1,
			"content": content,
		}
	)
	file_doc.flags.ignore_permissions = True
	file_doc.insert()
	return Document(filename=filename, content=content, mime_type="application/pdf")
