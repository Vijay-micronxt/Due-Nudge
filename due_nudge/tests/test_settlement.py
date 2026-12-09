"""Phase 3: stop chasing when money arrives (Payment Entry, Journal Entry, credit note),
resume when it is cancelled, part payments, and the optional thank-you message."""

from __future__ import annotations

import datetime as dt

import frappe
from frappe.utils import add_days, getdate, nowdate

from due_nudge import aging, reminders, sending, settlement
from due_nudge.constants import APPROVED, EXPIRED, PENDING_APPROVAL, SENT
from due_nudge.tests.utils import (
	NOON,
	DueNudgeTestCase,
	approve,
	drafts_for,
	make_credit_note,
	make_customer,
	make_invoice,
	make_rule,
	pay_invoice,
	set_settings,
)


def make_journal_receipt(sales_invoice: str, amount: float):
	"""Bank receipt booked as a Journal Entry against the invoice."""
	si = frappe.get_doc("Sales Invoice", sales_invoice)
	cash = frappe.get_cached_value("Company", si.company, "default_cash_account")
	je = frappe.get_doc(
		{
			"doctype": "Journal Entry",
			"company": si.company,
			"posting_date": nowdate(),
			"voucher_type": "Journal Entry",
			"accounts": [
				{"account": cash, "debit_in_account_currency": amount},
				{
					"account": si.debit_to,
					"party_type": "Customer",
					"party": si.customer,
					"credit_in_account_currency": amount,
					"reference_type": "Sales Invoice",
					"reference_name": si.name,
				},
			],
		}
	)
	je.insert(ignore_permissions=True)
	je.submit()
	return je


def mark_sent(draft_name: str, days_ago: int = 1):
	"""A real (not dry-run) send, without the mail server; yesterday by default."""
	from due_nudge.drafts import set_system_status

	sent_on = frappe.utils.add_days(frappe.utils.now_datetime(), -days_ago)
	set_system_status(draft_name, SENT, "Sent (test)", is_dry_run=0, sent_on=sent_on)


class SettlementCase(DueNudgeTestCase):
	def setUp(self):
		super().setUp()
		frappe.flags.dn_settle_now = True
		self.rule = make_rule("+7", 7)

	def draft_for(self, amounts=(1000,), customer=None):
		customer = customer or make_customer()
		invoices = [make_invoice(customer, amount, days_overdue=10) for amount in amounts]
		aging.run_scan(triggered_by="Manual")
		return customer, invoices, drafts_for(customer)[0].name


class TestStopOnPayment(SettlementCase):
	def test_full_payment_expires_pending_draft(self):
		"""P3-TC-05, AC-3.06: the draft expires, its reminders are released, the customer is noted."""
		customer, invoices, name = self.draft_for()
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), PENDING_APPROVAL)
		pe = pay_invoice(invoices[0].name)
		draft = frappe.get_doc("Collection Draft", name)
		self.assertEqual(draft.status, EXPIRED)
		self.assertIn(pe.name, draft.status_reason)
		self.assertEqual(
			{
				r.status
				for r in frappe.get_all("Collection Reminder", filters={"draft": name}, fields=["status"])
			},
			{reminders.R_CANCELLED},
		)
		comments = frappe.get_all(
			"Comment", filters={"reference_doctype": "Customer", "reference_name": customer}, pluck="content"
		)
		self.assertTrue(any("nothing left to collect" in c for c in comments))
		# The cadence stops: a new scan makes no draft.
		aging.run_scan(triggered_by="Manual")
		self.assertEqual(len(drafts_for(customer)), 1)

	def test_approved_draft_expires_too(self):
		_customer, invoices, name = self.draft_for()
		approve(name)
		pay_invoice(invoices[0].name)
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), EXPIRED)

	def test_one_invoice_paid_trims_the_draft(self):
		"""P3-TC-06: the other invoice stays, the total is recalculated."""
		_customer, invoices, name = self.draft_for((1000, 2500))
		pay_invoice(invoices[0].name)
		draft = frappe.get_doc("Collection Draft", name)
		self.assertEqual(draft.status, PENDING_APPROVAL)
		self.assertEqual([r.sales_invoice for r in draft.invoices], [invoices[1].name])
		self.assertEqual(draft.total_outstanding, 2500)
		self.assertNotIn(invoices[0].name, draft.body)
		self.assertIn("2,500", draft.body)

	def test_trimmed_approved_draft_stays_approved_and_sends_the_rest(self):
		_customer, invoices, name = self.draft_for((1000, 2500))
		approve(name)
		pay_invoice(invoices[1].name, 1000)
		draft = frappe.get_doc("Collection Draft", name)
		self.assertEqual(draft.status, APPROVED)
		self.assertEqual(draft.total_outstanding, 2500)
		result = sending.send_draft(name, now=NOON)
		self.assertEqual(result.outcome, sending.OUTCOME_DRY_RUN)
		self.assertIn("1,500", sending.payload_of(name)["message"])

	def test_journal_entry_stops_reminders(self):
		"""P3-TC-16, AC-3.14."""
		_customer, invoices, name = self.draft_for()
		make_journal_receipt(invoices[0].name, 1000)
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), EXPIRED)

	def test_credit_note_stops_reminders(self):
		"""P3-TC-17, AC-3.14."""
		_customer, invoices, name = self.draft_for()
		make_credit_note(invoices[0].name)
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), EXPIRED)

	def test_cancelled_payment_makes_the_cadence_eligible_again(self):
		"""P3-TC-08, AC-3.07: the reminder at the reached stage comes back."""
		customer, invoices, name = self.draft_for()
		pe = pay_invoice(invoices[0].name)
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), EXPIRED)
		pe.reload()
		pe.cancel()
		aging.run_scan(triggered_by="Manual")
		new = [d for d in drafts_for(customer) if d.name != name]
		self.assertEqual(len(new), 1)
		new_draft = frappe.get_doc("Collection Draft", new[0].name)
		self.assertEqual((new_draft.stage, new_draft.total_outstanding), ("+7", 1000))

	def test_a_new_invoice_settles_nothing(self):
		customer, _invoices, name = self.draft_for()
		make_invoice(customer, 500, days_overdue=-5)
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), PENDING_APPROVAL)

	def test_sent_drafts_are_left_alone(self):
		_customer, invoices, name = self.draft_for()
		mark_sent(name)
		pay_invoice(invoices[0].name)
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), SENT)

	def test_hook_failure_never_blocks_the_payment(self):
		_customer, invoices, _name = self.draft_for()
		from unittest.mock import patch

		with patch.object(settlement, "_reconcile_draft", side_effect=RuntimeError("boom")):
			pe = pay_invoice(invoices[0].name)
		self.assertEqual(pe.docstatus, 1)

	def test_off_in_tests_unless_asked(self):
		frappe.flags.dn_settle_now = False
		_customer, invoices, name = self.draft_for()
		pay_invoice(invoices[0].name)
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), PENDING_APPROVAL)


class TestPartPayment(SettlementCase):
	def test_next_reminder_is_next_stage_by_default(self):
		"""AC-3.09: a part payment does not reset the stage."""
		make_rule("+20", 20)
		customer, invoices, name = self.draft_for()
		mark_sent(name)
		pay_invoice(invoices[0].name, 400)
		aging.run_scan(triggered_by="Manual")
		self.assertEqual(len(drafts_for(customer)), 1)  # +7 already sent; +20 not reached
		aging.run_scan(as_of=add_days(getdate(), 10), triggered_by="Manual")
		later = [d for d in drafts_for(customer) if d.name != name]
		self.assertEqual(len(later), 1)
		draft = frappe.get_doc("Collection Draft", later[0].name)
		self.assertEqual((draft.stage, draft.total_outstanding), ("+20", 600))

	def test_rule_can_allow_the_same_stage_again(self):
		"""P3-TC-07: remind again for the rest when the rule says so."""
		frappe.db.set_value("Collection Rule", self.rule, "remind_again_after_part_payment", 1)
		customer, invoices, name = self.draft_for()
		mark_sent(name)
		record = frappe.get_doc("Collection Reminder", {"draft": name})
		self.assertEqual(record.outstanding_at_reminder, 1000)
		pay_invoice(invoices[0].name, 400)
		record.reload()
		self.assertTrue(record.released_after_part_payment)
		self.assertFalse(record.dedupe_key)
		aging.run_scan(triggered_by="Manual")
		again = [d for d in drafts_for(customer) if d.name != name]
		self.assertEqual(len(again), 1)
		draft = frappe.get_doc("Collection Draft", again[0].name)
		self.assertEqual((draft.stage, draft.total_outstanding), ("+7", 600))


class TestThankYou(SettlementCase):
	def setUp(self):
		super().setUp()
		if not frappe.db.exists("Email Template", "_DN Thank You"):
			frappe.get_doc(
				{
					"doctype": "Email Template",
					"name": "_DN Thank You",
					"subject": "Thank you, {{ customer_name }}",
					"use_html": 1,
					"response_html": "<p>We received {{ amount_received_formatted }}. Thank you.</p>",
				}
			).insert(ignore_permissions=True)

	def enable(self, **kw):
		set_settings(thank_you_enabled=1, thank_you_email_template="_DN Thank You", **kw)

	def test_off_by_default(self):
		"""P3-TC-11."""
		_customer, invoices, name = self.draft_for()
		mark_sent(name)
		pay_invoice(invoices[0].name)
		self.assertFalse(frappe.db.exists(settlement.THANK_YOU, {"customer": _customer}))

	def test_sent_after_payment_when_on(self):
		self.enable()
		customer, invoices, name = self.draft_for()
		mark_sent(name)
		pe = pay_invoice(invoices[0].name, 300)
		ty = frappe.get_doc(settlement.THANK_YOU, {"payment_entry": pe.name})
		self.assertEqual((ty.status, ty.amount), (settlement.TY_QUEUED, 300))
		settlement.process_thank_yous(now=NOON)
		ty.reload()
		self.assertEqual((ty.status, ty.channel), (settlement.TY_DRY_RUN, "Email"))
		log = frappe.get_doc("Collection Message Log", ty.message_log)
		self.assertEqual((log.customer, log.status, log.is_dry_run), (customer, "Dry Run", 1))
		self.assertIn("300", log.content)

	def test_only_for_customers_we_reminded(self):
		self.enable()
		customer = make_customer()
		si = make_invoice(customer, 1000, days_overdue=10)
		pay_invoice(si.name)
		self.assertFalse(frappe.db.exists(settlement.THANK_YOU, {"customer": customer}))

	def test_waits_for_quiet_hours_and_kill_switch(self):
		self.enable(quiet_hours_start="21:00:00", quiet_hours_end="08:00:00")
		_customer, invoices, name = self.draft_for()
		mark_sent(name)
		pe = pay_invoice(invoices[0].name)
		night = dt.datetime.combine(getdate(), dt.time(23, 0))
		settlement.process_thank_yous(now=night)
		self.assertEqual(
			frappe.db.get_value(settlement.THANK_YOU, {"payment_entry": pe.name}, "status"),
			settlement.TY_QUEUED,
		)
		set_settings(kill_switch=1, quiet_hours_start=None, quiet_hours_end=None)
		settlement.process_thank_yous(now=NOON)
		self.assertEqual(
			frappe.db.get_value(settlement.THANK_YOU, {"payment_entry": pe.name}, "status"),
			settlement.TY_QUEUED,
		)

	def test_daily_cap_counts_the_reminder_sent_today(self):
		self.enable()
		_customer, invoices, name = self.draft_for()
		mark_sent(name, days_ago=0)
		pe = pay_invoice(invoices[0].name)
		settlement.process_thank_yous(now=frappe.utils.now_datetime())
		self.assertEqual(
			frappe.db.get_value(settlement.THANK_YOU, {"payment_entry": pe.name}, "status"),
			settlement.TY_QUEUED,
		)

	def test_do_not_contact_skips(self):
		self.enable()
		customer, invoices, name = self.draft_for()
		mark_sent(name)
		frappe.get_doc(
			{"doctype": "Customer Collection Profile", "customer": customer, "do_not_contact": 1}
		).insert(ignore_permissions=True)
		pe = pay_invoice(invoices[0].name)
		settlement.process_thank_yous(now=NOON)
		ty = frappe.get_doc(settlement.THANK_YOU, {"payment_entry": pe.name})
		self.assertEqual(ty.status, settlement.TY_SKIPPED)
		self.assertIn("do-not-contact", ty.reason)

	def test_cancelled_payment_cancels_the_thank_you(self):
		self.enable()
		_customer, invoices, name = self.draft_for()
		mark_sent(name)
		pe = pay_invoice(invoices[0].name)
		pe.reload()
		pe.cancel()
		self.assertEqual(
			frappe.db.get_value(settlement.THANK_YOU, {"payment_entry": pe.name}, "status"),
			settlement.TY_CANCELLED,
		)

	def test_settings_need_a_template(self):
		settings = frappe.get_single("Collection Settings")
		settings.thank_you_enabled = 1
		settings.thank_you_email_template = None
		settings.thank_you_whatsapp_template = None
		with self.assertRaisesRegex(frappe.ValidationError, "thank-you"):
			settings.save()
