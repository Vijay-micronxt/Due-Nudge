import frappe

from due_nudge import instalments
from due_nudge.tests.utils import DueNudgeTestCase, make_customer, make_invoice, pay_invoice


def row(name, due, amount, outstanding=0, idx=1, term=None):
	return dict(
		name=name, idx=idx, due_date=due, payment_amount=amount, outstanding=outstanding, payment_term=term
	)


SCHEDULE = [
	row("r2", "2026-02-01", 600, idx=2),
	row("r1", "2026-01-01", 400, idx=1),
]


def outstanding_by_name(rows):
	return {r["name"]: r["outstanding"] for r in rows}


class TestInstalmentAllocation(DueNudgeTestCase):
	def test_uses_tracked_row_outstanding_when_consistent(self):
		rows = [row("r1", "2026-01-01", 400, 100), row("r2", "2026-02-01", 600, 600, idx=2)]
		self.assertEqual(outstanding_by_name(instalments.allocate(rows, 700)), {"r1": 100, "r2": 600})

	def test_fifo_when_rows_not_tracked(self):
		# Row outstanding not maintained (all 0): payments clear the earliest instalment first.
		self.assertEqual(outstanding_by_name(instalments.allocate(SCHEDULE, 1000)), {"r1": 400, "r2": 600})
		self.assertEqual(outstanding_by_name(instalments.allocate(SCHEDULE, 700)), {"r1": 100, "r2": 600})
		self.assertEqual(outstanding_by_name(instalments.allocate(SCHEDULE, 500)), {"r1": 0, "r2": 500})
		self.assertEqual(outstanding_by_name(instalments.allocate(SCHEDULE, 0)), {"r1": 0, "r2": 0})

	def test_sorted_by_due_date(self):
		self.assertEqual([r["name"] for r in instalments.allocate(SCHEDULE, 1000)], ["r1", "r2"])

	def test_rounding_excess_goes_to_last_instalment(self):
		self.assertEqual(
			outstanding_by_name(instalments.allocate(SCHEDULE, 1000.4)), {"r1": 400, "r2": 600.4}
		)

	def test_invoice_without_schedule_is_one_line(self):
		inv = dict(
			name="SI-1",
			posting_date="2026-01-01",
			due_date="2026-01-31",
			grand_total=900,
			outstanding_amount=900,
			currency="INR",
			party_account_currency="INR",
			conversion_rate=1,
			docstatus=1,
		)
		lines = instalments.due_lines(inv, [])
		self.assertEqual(len(lines), 1)
		self.assertEqual(lines[0]["schedule_row"], instalments.NO_SCHEDULE)
		self.assertEqual(lines[0]["outstanding_amount"], 900)

	def test_foreign_currency_outstanding_converted_to_invoice_currency(self):
		# USD invoice booked to an INR receivable: outstanding_amount is in INR.
		inv = dict(outstanding_amount=8300, currency="USD", party_account_currency="INR", conversion_rate=83)
		self.assertEqual(instalments.invoice_outstanding_in_txn_currency(inv), 100)

	def test_live_outstanding_after_partial_payment(self):
		customer = make_customer()
		si = make_invoice(customer, 1000, instalments=[(40, 10), (60, -20)])
		live = instalments.live_outstanding_by_line(si.name)
		self.assertEqual(sorted(live.values()), [400, 600])
		pay_invoice(si.name, 300)
		live = instalments.live_outstanding_by_line(si.name)
		rows = {r.due_date: r.name for r in frappe.get_doc("Sales Invoice", si.name).payment_schedule}
		first = rows[min(rows)]
		self.assertEqual(live[first], 100)
		self.assertEqual(sum(live.values()), 700)

	def test_cancelled_invoice_has_no_outstanding(self):
		customer = make_customer()
		si = make_invoice(customer, 1000)
		si.cancel()
		self.assertEqual(instalments.live_outstanding_by_line(si.name), {})
