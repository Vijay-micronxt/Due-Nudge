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

Credits on account (D-5): credit notes that keep their own outstanding, payments
and journal entries not allocated to an invoice, and overpaid invoices all show in
the Payment Ledger as a negative balance against their own voucher. They reduce
the amount chased: a credit note first reduces the invoice it was made against,
then every other credit is applied to the customer's open instalments oldest first.
Each line keeps its ledger amount (``ledger_outstanding``), the credit applied to it
(``credit_applied``) and the amount still to collect (``outstanding_amount``).
Credits are applied only where the receivable account currency equals the invoice
currency; other invoices are chased at their ledger amount.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable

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


# ------------------------------------------------------------------ credits on account


def credit_pool(customers: Iterable[str]) -> dict[tuple[str, str, str], list[dict]]:
	"""Unallocated credits per (customer, company, account currency), from the Payment Ledger.

	A credit is a voucher whose own receivable balance is negative. Amounts are positive,
	in the receivable account currency. ``return_against`` is set for credit notes.
	"""
	customers = sorted(set(customers))
	if not customers:
		return {}
	rows = frappe.db.sql(
		"""
		select party, company, account_currency, against_voucher_type as voucher_type,
			against_voucher_no as voucher_no, min(posting_date) as posting_date,
			sum(amount_in_account_currency) as balance
		from `tabPayment Ledger Entry`
		where party_type = 'Customer' and party in %(customers)s and delinked = 0
			and account_type = 'Receivable' and docstatus = 1
		group by party, company, account_currency, against_voucher_type, against_voucher_no
		having balance < %(tolerance)s
		""",
		{"customers": customers, "tolerance": -TOLERANCE},
		as_dict=True,
	)
	invoice_credits = [r.voucher_no for r in rows if r.voucher_type == "Sales Invoice"]
	return_against = (
		dict(
			frappe.get_all(
				"Sales Invoice",
				filters={"name": ["in", invoice_credits], "is_return": 1},
				fields=["name", "return_against"],
				as_list=True,
			)
		)
		if invoice_credits
		else {}
	)
	pool: dict[tuple[str, str, str], list[dict]] = defaultdict(list)
	for r in sorted(rows, key=lambda r: (getdate(r.posting_date), r.voucher_no)):
		pool[(r.party, r.company, r.account_currency)].append(
			{
				"voucher_type": r.voucher_type,
				"voucher_no": r.voucher_no,
				"amount": flt(-r.balance, 2),
				"return_against": return_against.get(r.voucher_no),
			}
		)
	return pool


def apply_credits(lines: list[dict], credits: list[dict]) -> float:
	"""Apply credits to the lines (all open instalments of one customer, company and currency).

	Credit notes go to their own invoice first; what is left goes oldest instalment first.
	Sets ``credit_applied`` and reduces ``outstanding_amount`` on each line. Returns the
	credit left over.
	"""
	order = sorted(
		lines,
		key=lambda r: (getdate(r["due_date"]), getdate(r["posting_date"]), r["sales_invoice"]),
	)

	def take(targets: list[dict], amount: float) -> float:
		for line in targets:
			if amount <= 0:
				break
			used = min(amount, line["outstanding_amount"])
			if used > 0:
				line["credit_applied"] = flt(line["credit_applied"] + used, 2)
				line["outstanding_amount"] = flt(line["outstanding_amount"] - used, 2)
				amount = flt(amount - used, 2)
		return amount

	left = 0.0
	for credit in credits:
		amount = credit["amount"]
		if credit.get("return_against"):
			amount = take([r for r in order if r["sales_invoice"] == credit["return_against"]], amount)
		left = flt(left + amount, 2)
	return take(order, left)


# ------------------------------------------------------------------ open lines


def open_lines(filters: dict | None = None) -> list[dict]:
	"""Every open instalment of submitted Sales Invoices, with credits on account applied.

	Lines fully covered by credits are kept, with ``outstanding_amount`` 0.
	"""
	invoices = frappe.get_all(
		"Sales Invoice",
		filters={"docstatus": 1, "outstanding_amount": [">", 0], **(filters or {})},
		fields=list(INVOICE_FIELDS),
		order_by="posting_date asc, name asc",
	)
	schedules = get_schedules([inv.name for inv in invoices])
	lines: list[dict] = []
	for inv in invoices:
		for line in due_lines(inv, schedules.get(inv.name, [])):
			if line["outstanding_amount"] > 0:
				lines.append(
					{
						**line,
						"ledger_outstanding": line["outstanding_amount"],
						"credit_applied": 0.0,
						"customer": inv.customer,
						"customer_name": inv.customer_name,
						"customer_group": inv.customer_group,
						"company": inv.company,
						"currency": inv.currency,
						"_credit_currency": inv.party_account_currency or inv.currency,
					}
				)
	pool = credit_pool(line["customer"] for line in lines)
	groups: dict[tuple[str, str, str], list[dict]] = defaultdict(list)
	for line in lines:
		if line.pop("_credit_currency") == line["currency"]:
			groups[(line["customer"], line["company"], line["currency"])].append(line)
	for key, group in groups.items():
		if pool.get(key):
			apply_credits(group, pool[key])
	return lines


def fetch_open_due_lines(cutoff) -> list[dict]:
	"""Open instalments due on or before ``cutoff`` with an amount still to collect.

	Each line carries the invoice's customer, company and currency for grouping.
	Credits are applied across all open instalments first, so they reach the oldest.
	"""
	cutoff = getdate(cutoff)
	return [
		line
		for line in open_lines()
		if line["due_date"] <= cutoff and line["posting_date"] <= cutoff and line["outstanding_amount"] > 0
	]


def live_lines(customer: str, company: str, currency: str) -> dict[str, dict[str, dict]]:
	"""Current open instalments of one customer, net of credits: invoice -> schedule_row -> line."""
	out: dict[str, dict[str, dict]] = defaultdict(dict)
	for line in open_lines({"customer": customer, "company": company, "currency": currency}):
		out[line["sales_invoice"]][line["schedule_row"]] = line
	return out


def live_outstanding_by_line(sales_invoice: str) -> dict[str, float]:
	"""Current outstanding per instalment of one invoice, keyed by schedule_row.

	Cancelled or missing invoices return an empty dict (everything counts as 0).
	"""
	invoice = frappe.db.get_value("Sales Invoice", sales_invoice, list(INVOICE_FIELDS), as_dict=True)
	if not invoice or invoice.docstatus != 1:
		return {}
	schedule = get_schedules([sales_invoice]).get(sales_invoice, [])
	return {line["schedule_row"]: line["outstanding_amount"] for line in due_lines(invoice, schedule)}
