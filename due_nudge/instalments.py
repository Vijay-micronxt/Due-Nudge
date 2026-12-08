"""Instalment-level outstanding from the Sales Invoice Payment Schedule.

ERPNext sets ``Sales Invoice.due_date`` to the *last* instalment's due date, so an
overdue first instalment would not be chased until the final instalment is due.
Due Nudge therefore works per instalment (Payment Schedule row).

Outstanding per instalment:
- The invoice ``outstanding_amount`` is the source of truth for the total.
- If the schedule's per-row ``outstanding`` adds up to it (ERPNext v15 keeps them
  in sync, clearing the earliest instalment first), those row values are used.
- Otherwise (older data, rounding, manual journal entries) the invoice outstanding
  is spread from the latest instalment backwards, so payments count as clearing
  the earliest instalments first.
- An invoice without a Payment Schedule is treated as one instalment on its due date.

All instalment amounts are in the invoice (transaction) currency.
"""

from __future__ import annotations

from collections import defaultdict

import frappe
from frappe.utils import flt, getdate

TOLERANCE = 0.01
NO_SCHEDULE = ""  # schedule_row key for invoices without a Payment Schedule

INVOICE_FIELDS = (
	"name",
	"customer",
	"customer_name",
	"customer_group",
	"company",
	"currency",
	"party_account_currency",
	"conversion_rate",
	"posting_date",
	"due_date",
	"grand_total",
	"outstanding_amount",
	"docstatus",
)

SCHEDULE_FIELDS = ("name", "parent", "idx", "payment_term", "due_date", "payment_amount", "outstanding")


def invoice_outstanding_in_txn_currency(invoice: dict) -> float:
	"""Invoice outstanding in the invoice currency.

	``outstanding_amount`` is in the party account currency, which differs from the
	invoice currency when a foreign-currency invoice is booked to a company-currency
	receivable account.
	"""
	outstanding = flt(invoice.get("outstanding_amount"))
	party_currency = invoice.get("party_account_currency")
	if party_currency and party_currency != invoice.get("currency"):
		outstanding = outstanding / (flt(invoice.get("conversion_rate")) or 1)
	return max(0.0, flt(outstanding, 2))


def allocate(schedule: list[dict], invoice_outstanding: float) -> list[dict]:
	"""Return schedule rows (sorted by due date) with ``outstanding`` set per instalment."""
	rows = sorted(
		(dict(r) for r in schedule),
		key=lambda r: (getdate(r["due_date"]), int(r.get("idx") or 0)),
	)
	if not rows:
		return rows
	invoice_outstanding = max(0.0, flt(invoice_outstanding, 2))

	tracked = flt(sum(flt(r.get("outstanding")) for r in rows), 2)
	if abs(tracked - invoice_outstanding) <= TOLERANCE and all(flt(r.get("outstanding")) >= 0 for r in rows):
		for r in rows:
			r["outstanding"] = flt(r.get("outstanding"), 2)
		return rows

	remaining = invoice_outstanding
	for r in reversed(rows):
		amount = min(flt(r.get("payment_amount")), remaining)
		r["outstanding"] = flt(max(0.0, amount), 2)
		remaining = flt(remaining - r["outstanding"], 2)
	if remaining > 0:
		# Outstanding above the schedule total (rounding adjustments): add it to the last instalment.
		rows[-1]["outstanding"] = flt(rows[-1]["outstanding"] + remaining, 2)
	return rows


def due_lines(invoice: dict, schedule: list[dict]) -> list[dict]:
	"""One line per instalment of an invoice, with outstanding in the invoice currency."""
	outstanding = invoice_outstanding_in_txn_currency(invoice) if invoice.get("docstatus", 1) == 1 else 0.0
	base = {
		"sales_invoice": invoice["name"],
		"posting_date": getdate(invoice["posting_date"]),
		"grand_total": flt(invoice.get("grand_total")),
	}
	if not schedule:
		return [
			{
				**base,
				"schedule_row": NO_SCHEDULE,
				"payment_term": None,
				"due_date": getdate(invoice["due_date"]),
				"outstanding_amount": outstanding,
			}
		]
	return [
		{
			**base,
			"schedule_row": r["name"],
			"payment_term": r.get("payment_term"),
			"due_date": getdate(r["due_date"]),
			"outstanding_amount": r["outstanding"],
		}
		for r in allocate(schedule, outstanding)
	]


def get_schedules(invoice_names: list[str]) -> dict[str, list[dict]]:
	if not invoice_names:
		return {}
	rows = frappe.get_all(
		"Payment Schedule",
		filters={"parenttype": "Sales Invoice", "parent": ["in", invoice_names]},
		fields=list(SCHEDULE_FIELDS),
		order_by="parent asc, due_date asc, idx asc",
	)
	by_parent: dict[str, list[dict]] = defaultdict(list)
	for r in rows:
		by_parent[r.parent].append(r)
	return by_parent


def fetch_open_due_lines(cutoff) -> list[dict]:
	"""Open instalments due on or before ``cutoff`` across all submitted Sales Invoices.

	Each line carries the invoice's customer, company and currency for grouping.
	"""
	cutoff = getdate(cutoff)
	invoices = frappe.get_all(
		"Sales Invoice",
		filters={"docstatus": 1, "outstanding_amount": [">", 0], "posting_date": ["<=", cutoff]},
		fields=list(INVOICE_FIELDS),
		order_by="posting_date asc, name asc",
	)
	schedules = get_schedules([inv.name for inv in invoices])
	lines: list[dict] = []
	for inv in invoices:
		for line in due_lines(inv, schedules.get(inv.name, [])):
			if line["due_date"] <= cutoff and line["outstanding_amount"] > 0:
				lines.append(
					{
						**line,
						"customer": inv.customer,
						"customer_name": inv.customer_name,
						"customer_group": inv.customer_group,
						"company": inv.company,
						"currency": inv.currency,
					}
				)
	return lines


def live_outstanding_by_line(sales_invoice: str) -> dict[str, float]:
	"""Current outstanding per instalment of one invoice, keyed by schedule_row.

	Cancelled or missing invoices return an empty dict (everything counts as 0).
	"""
	invoice = frappe.db.get_value("Sales Invoice", sales_invoice, list(INVOICE_FIELDS), as_dict=True)
	if not invoice or invoice.docstatus != 1:
		return {}
	schedule = get_schedules([sales_invoice]).get(sales_invoice, [])
	return {line["schedule_row"]: line["outstanding_amount"] for line in due_lines(invoice, schedule)}
