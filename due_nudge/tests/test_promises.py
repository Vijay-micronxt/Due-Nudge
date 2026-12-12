"""Phase 4: Promise to Pay, disputes and "already paid" claims pause and resume reminders."""

from __future__ import annotations

import frappe
from frappe.utils import add_days, getdate, nowdate

from due_nudge import holds, promises, sending
from due_nudge.aging import run_scan
from due_nudge.constants import CANCELLED, PENDING_APPROVAL
from due_nudge.tests.utils import (
	NOON,
	DueNudgeTestCase,
	approve,
	drafts_for,
	get_company,
	make_customer,
	make_exec_user,
	make_invoice,
	make_rule,
	pay_invoice,
	set_settings,
)

MANAGER = "dn_ptp_manager@example.com"


def promise(customer, invoices, days_ahead=2, amount=None):
	return promises.create_promise(
		customer=customer,
		company=get_company(),
		invoices=[getattr(i, "name", i) for i in invoices],
		promised_date=add_days(nowdate(), days_ahead),
		amount=amount,
	)


class TestPromiseToPay(DueNudgeTestCase):
	def setUp(self):
		super().setUp()
		make_exec_user(MANAGER, role="Collections Manager")
		self.overdue = make_rule("Overdue", 7)
		self.final = make_rule("Final Notice", 30)
		self.customer = make_customer()

	def send_first_reminder(self):
		run_scan()
		[d] = drafts_for(self.customer)
		approve(d.name)
		sending.send_draft(d.name, now=NOON)
		return d.name

	def test_no_reminder_while_promise_is_open(self):
		"""P4-TC-22 / AC-4.14: promised for Friday, scan on Wednesday: no reminder."""
		si = make_invoice(self.customer, amount=1000, days_overdue=10)
		other = make_invoice(self.customer, amount=300, days_overdue=10)
		promise(self.customer, [si], days_ahead=2)
		run_scan()
		[d] = drafts_for(self.customer)
		lines = frappe.get_all("Collection Draft Invoice", filters={"parent": d.name}, pluck="sales_invoice")
		self.assertEqual(lines, [other.name], "only the invoice without a promise is chased")
		run = frappe.get_last_doc("Collection Run")
		self.assertIn("Promise to pay", run.log)

	def test_promise_for_everything_skips_the_customer_and_lifts_after_grace(self):
		si = make_invoice(self.customer, amount=1000, days_overdue=10)
		p = promise(self.customer, [si], days_ahead=1)
		run_scan()
		self.assertEqual(drafts_for(self.customer), [])
		self.assertGreaterEqual(frappe.get_last_doc("Collection Run").skipped_paused, 1)
		# Promised date + 2 grace days still pauses; the day after, reminders resume.
		self.assertTrue(holds.paused_invoices(self.customer, add_days(nowdate(), 3)))
		self.assertFalse(holds.paused_invoices(self.customer, add_days(nowdate(), 4)))
		promises.cancel_promise(p.name, "Customer changed their mind")
		run_scan()
		self.assertEqual(len(drafts_for(self.customer)), 1)

	def test_new_promise_cancels_the_open_reminder(self):
		si = make_invoice(self.customer, amount=1000, days_overdue=10)
		run_scan()
		[d] = drafts_for(self.customer)
		promise(self.customer, [si])
		self.assertEqual(frappe.db.get_value("Collection Draft", d.name, "status"), CANCELLED)
		self.assertIn(
			"Paused: promise to pay", frappe.db.get_value("Collection Draft", d.name, "status_reason")
		)

	def test_promise_kept_on_payment(self):
		"""P4-TC-12."""
		si = make_invoice(self.customer, amount=1000, days_overdue=10)
		p = promise(self.customer, [si])
		frappe.flags.dn_settle_now = True
		pay_invoice(si.name)
		p.reload()
		self.assertEqual(p.status, promises.KEPT)
		self.assertEqual(p.paid_amount, 1000)
		self.assertFalse(holds.paused_invoices(self.customer))

	def test_promise_broken_creates_next_stage_follow_up(self):
		"""P4-TC-13 / AC-4.07: date passes unpaid -> Broken, follow-up at the stage after the last one sent."""
		si = make_invoice(self.customer, amount=1000, days_overdue=10)
		first = self.send_first_reminder()
		self.assertEqual(frappe.db.get_value("Collection Draft", first, "stage"), "Overdue")
		p = promise(self.customer, [si], days_ahead=0)
		result = promises.check_due_promises(add_days(nowdate(), 3))
		self.assertIn(p.name, result[promises.BROKEN])
		p.reload()
		self.assertEqual((p.status, p.paid_amount, p.unpaid_amount), (promises.BROKEN, 0, 1000))
		self.assertTrue(p.follow_up_draft)
		follow = frappe.get_doc("Collection Draft", p.follow_up_draft)
		self.assertEqual(follow.stage, "Final Notice", "the next stage, although only 10 days overdue")
		self.assertEqual(follow.status, PENDING_APPROVAL)
		self.assertIn(p.name, follow.approval_reasons)

	def test_partly_kept_follows_up_the_remainder(self):
		"""P4-TC-27 / AC-4.19: promise 50,000, payment 20,000."""
		si = make_invoice(self.customer, amount=50000, days_overdue=10)
		p = promise(self.customer, [si], days_ahead=0, amount=50000)
		frappe.flags.dn_settle_now = True
		pay_invoice(si.name, amount=20000)
		p.reload()
		self.assertEqual(p.status, promises.OPEN)
		promises.check_due_promises(add_days(nowdate(), 3))
		p.reload()
		self.assertEqual((p.status, p.paid_amount, p.unpaid_amount), (promises.PARTLY_KEPT, 20000, 30000))
		follow = frappe.get_doc("Collection Draft", p.follow_up_draft)
		self.assertEqual(follow.total_outstanding, 30000)

	def test_last_stage_gives_a_task_instead(self):
		si = make_invoice(self.customer, amount=1000, days_overdue=40)
		self.send_first_reminder()  # Final Notice already sent
		p = promise(self.customer, [si], days_ahead=0)
		promises.check_due_promises(add_days(nowdate(), 3))
		p.reload()
		self.assertEqual(p.status, promises.BROKEN)
		self.assertFalse(p.follow_up_draft)
		self.assertTrue(
			frappe.db.exists("ToDo", {"reference_type": "Promise to Pay", "reference_name": p.name})
		)

	def test_validation(self):
		si = make_invoice(self.customer, amount=1000, days_overdue=10)
		other = make_invoice(make_customer(), amount=500, days_overdue=10)
		with self.assertRaises(frappe.ValidationError):
			promise(self.customer, [si], days_ahead=-1)
		with self.assertRaises(frappe.ValidationError):
			promise(self.customer, [other])
		with self.assertRaises(frappe.ValidationError):
			promise(self.customer, [si], amount=5000)
		p = promise(self.customer, [si])
		p.status = promises.KEPT
		with self.assertRaises(frappe.ValidationError):
			p.save()


class TestDisputesAndClaims(DueNudgeTestCase):
	def setUp(self):
		super().setUp()
		make_exec_user(MANAGER, role="Collections Manager")
		make_rule("Overdue", 7)
		self.customer = make_customer()
		self.si = make_invoice(self.customer, amount=1000, days_overdue=10)
		self.other = make_invoice(self.customer, amount=400, days_overdue=10)

	def dispute(self, invoice=None):
		return frappe.get_doc(
			{
				"doctype": "Collection Dispute",
				"customer": self.customer,
				"sales_invoice": getattr(invoice, "name", invoice),
				"reason": "Goods were damaged",
			}
		).insert()

	def lines(self, draft):
		return frappe.get_all("Collection Draft Invoice", filters={"parent": draft}, pluck="sales_invoice")

	def test_open_dispute_pauses_the_invoice_and_forces_manual(self):
		"""P4-TC-14 / AC-4.08."""
		set_settings(default_mode="Autopilot")
		d = self.dispute(self.si)
		self.assertTrue(
			frappe.db.exists("ToDo", {"reference_type": "Collection Dispute", "reference_name": d.name})
		)
		run_scan()
		[draft] = drafts_for(self.customer)
		self.assertEqual(self.lines(draft.name), [self.other.name])
		self.assertIn("open dispute", frappe.db.get_value("Collection Draft", draft.name, "approval_reasons"))

	def test_resolving_the_dispute_resumes_reminders(self):
		"""P4-TC-15."""
		d = self.dispute()  # whole account
		run_scan()
		self.assertEqual(drafts_for(self.customer), [])
		d.reload()  # the assignment touched it
		d.status = "Resolved"
		with self.assertRaises(frappe.ValidationError):
			d.save()  # a resolution is required
		d.reload()
		d.status = "Resolved"
		d.resolution = "Replacement sent"
		d.save()
		self.assertTrue(d.resolved_on)
		run_scan()
		[draft] = drafts_for(self.customer)
		self.assertEqual(sorted(self.lines(draft.name)), sorted([self.si.name, self.other.name]))

	def test_already_paid_claim_pauses_and_creates_a_task(self):
		"""P4-TC-23 / AC-4.15."""
		set_settings(payment_claim_assignee=MANAGER)
		run_scan()
		[old] = drafts_for(self.customer)
		claim = frappe.get_doc(
			{"doctype": "Collection Payment Claim", "customer": self.customer, "sales_invoice": self.si.name}
		).insert()
		self.assertEqual(frappe.db.get_value("Collection Draft", old.name, "status"), CANCELLED)
		todo = frappe.get_all(
			"ToDo",
			filters={"reference_type": "Collection Payment Claim", "reference_name": claim.name},
			fields=["allocated_to", "description"],
		)
		self.assertEqual([t.allocated_to for t in todo], [MANAGER])
		run_scan()
		[draft] = [d for d in drafts_for(self.customer) if d.status == PENDING_APPROVAL]
		self.assertEqual(self.lines(draft.name), [self.other.name])
		# Nobody checked it within the pause days: reminders resume.
		self.assertFalse(holds.paused_invoices(self.customer, add_days(getdate(nowdate()), 8)))
		# Accounts finds no payment: the pause ends at once.
		claim.reload()
		claim.status = "Not Paid"
		claim.save()
		self.assertEqual(claim.checked_by, "Administrator")
		self.assertFalse(holds.paused_invoices(self.customer))

	def test_claim_is_confirmed_when_the_payment_is_recorded(self):
		claim = frappe.get_doc(
			{"doctype": "Collection Payment Claim", "customer": self.customer, "sales_invoice": self.si.name}
		).insert()
		frappe.flags.dn_settle_now = True
		pay_invoice(self.si.name)
		self.assertEqual(
			frappe.db.get_value("Collection Payment Claim", claim.name, "status"), "Confirmed Paid"
		)
