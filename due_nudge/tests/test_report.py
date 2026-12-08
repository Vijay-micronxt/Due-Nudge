import frappe

from due_nudge import aging
from due_nudge.due_nudge.report.collection_approval_queue import collection_approval_queue as report
from due_nudge.tests.utils import (
	DueNudgeTestCase,
	ensure_customer_group,
	make_customer,
	make_invoice,
	make_rule,
)


class TestApprovalQueueReport(DueNudgeTestCase):
	def setUp(self):
		super().setUp()
		make_rule("+7", 7)
		parent = ensure_customer_group("_DN Report Parent", is_group=1)
		self.retail = ensure_customer_group("_DN Report Retail", parent=parent)
		self.parent = parent
		self.small = make_customer(group=self.retail)
		self.big = make_customer()
		make_invoice(self.small, 500, days_overdue=10)
		make_invoice(self.big, 90000, days_overdue=10)
		aging.run_scan(triggered_by="Manual")

	def customers(self, **filters):
		_cols, rows = report.execute(filters)
		return {r.customer for r in rows}

	def test_pending_by_default(self):
		self.assertTrue({self.small, self.big} <= self.customers())

	def test_customer_group_filter_includes_child_groups(self):
		self.assertEqual(self.customers(customer_group=self.parent) & {self.small, self.big}, {self.small})

	def test_amount_filters(self):
		self.assertEqual(self.customers(min_amount=10000) & {self.small, self.big}, {self.big})
		self.assertEqual(self.customers(max_amount=1000) & {self.small, self.big}, {self.small})
