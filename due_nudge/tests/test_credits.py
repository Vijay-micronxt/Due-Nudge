"""Credits on account (D-5): credit notes and unallocated payments reduce the amount chased."""

import frappe

from due_nudge import sending
from due_nudge.aging import run_scan
from due_nudge.tests.utils import (
	NOON,
	DueNudgeTestCase,
	approve,
	drafts_for,
	make_advance,
	make_credit_note,
	make_customer,
	make_invoice,
	make_rule,
)


def lines_of(draft_name):
	draft = frappe.get_doc("Collection Draft", draft_name)
	return draft, {
		r.sales_invoice: (r.ledger_outstanding, r.credit_applied, r.outstanding_amount)
		for r in draft.invoices
	}


class TestCredits(DueNudgeTestCase):
	def setUp(self):
		super().setUp()
		make_rule("Overdue 7", 7)

	def test_partial_credit_note_reduces_its_invoice(self):
		c = make_customer()
		si = make_invoice(c, 1000, days_overdue=10)
		make_credit_note(si.name, 400)
		run_scan()
		(d,) = drafts_for(c)
		draft, lines = lines_of(d.name)
		self.assertEqual(draft.total_outstanding, 600)
		self.assertEqual(draft.credits_applied, 400)
		self.assertEqual(lines[si.name], (1000, 400, 600))
		self.assertIn("Less: credit notes and payments on account", draft.body)

	def test_credit_note_goes_to_its_own_invoice_first(self):
		c = make_customer()
		older = make_invoice(c, 1000, days_overdue=20)
		newer = make_invoice(c, 500, days_overdue=10)
		make_credit_note(newer.name, 300)
		run_scan()
		(d,) = drafts_for(c)
		_draft, lines = lines_of(d.name)
		self.assertEqual(lines[older.name], (1000, 0, 1000))
		self.assertEqual(lines[newer.name], (500, 300, 200))

	def test_advance_clears_oldest_instalment_first(self):
		c = make_customer()
		older = make_invoice(c, 300, days_overdue=20)
		newer = make_invoice(c, 1000, days_overdue=10)
		make_advance(c, 500)
		run_scan()
		(d,) = drafts_for(c)
		draft, lines = lines_of(d.name)
		self.assertNotIn(older.name, lines, "an instalment fully covered by credit was chased")
		self.assertEqual(lines[newer.name], (1000, 200, 800))
		self.assertEqual(draft.total_outstanding, 800)

	def test_no_draft_when_credits_cover_everything(self):
		c = make_customer()
		make_invoice(c, 1000, days_overdue=10)
		make_advance(c, 1500)
		run_scan()
		self.assertEqual(drafts_for(c), [])

	def test_no_body_note_without_credits(self):
		c = make_customer()
		make_invoice(c, 1000, days_overdue=10)
		run_scan()
		(d,) = drafts_for(c)
		draft, _ = lines_of(d.name)
		self.assertEqual(draft.credits_applied, 0)
		self.assertNotIn("Less: credit notes", draft.body)

	def test_pre_send_check_applies_advance_posted_after_drafting(self):
		c = make_customer()
		si = make_invoice(c, 1000, days_overdue=10)
		run_scan()
		(d,) = drafts_for(c)
		approve(d.name)
		make_advance(c, 400)
		result = sending.send_draft(d.name, now=NOON)
		self.assertEqual(result.outcome, sending.OUTCOME_DRY_RUN)
		draft, lines = lines_of(d.name)
		self.assertEqual(draft.total_outstanding, 600)
		self.assertEqual(draft.credits_applied, 400)
		self.assertEqual(lines[si.name], (1000, 400, 600))
		self.assertIn("Less: credit notes and payments on account", draft.body)

	def test_pre_send_cancels_when_credit_note_settles_everything(self):
		c = make_customer()
		si = make_invoice(c, 1000, days_overdue=10)
		run_scan()
		(d,) = drafts_for(c)
		approve(d.name)
		make_credit_note(si.name)
		result = sending.send_draft(d.name, now=NOON)
		self.assertEqual(result.outcome, sending.OUTCOME_CANCELLED)
