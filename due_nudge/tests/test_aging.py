import frappe
from frappe.utils import add_days, getdate, nowdate

from due_nudge import aging
from due_nudge.constants import EXPIRED, PENDING_APPROVAL
from due_nudge.tests.utils import (
	DueNudgeTestCase,
	drafts_for,
	ensure_payment_term,
	make_customer,
	make_invoice,
	make_rule,
	pay_invoice,
	set_currency_limit,
	set_settings,
)


class TestAgingHelpers(DueNudgeTestCase):
	def test_days_overdue(self):
		self.assertEqual(aging.days_overdue("2026-01-01", "2026-01-11"), 10)
		self.assertEqual(aging.days_overdue("2026-01-11", "2026-01-11"), 0)
		self.assertEqual(aging.days_overdue("2026-01-14", "2026-01-11"), -3)

	def test_group_by_customer(self):
		rows = [
			dict(
				sales_invoice="SI-1",
				customer="A",
				customer_name="A",
				customer_group="G",
				company="C",
				currency="INR",
				posting_date="2026-01-01",
				due_date="2026-01-01",
				grand_total=100,
				outstanding_amount=100,
			),
			dict(
				sales_invoice="SI-2",
				customer="A",
				customer_name="A",
				customer_group="G",
				company="C",
				currency="INR",
				posting_date="2026-01-05",
				due_date="2026-01-20",
				grand_total=50,
				outstanding_amount=40,
			),
			dict(
				sales_invoice="SI-3",
				customer="A",
				customer_name="A",
				customer_group="G",
				company="C",
				currency="USD",
				posting_date="2026-01-05",
				due_date="2026-01-05",
				grand_total=10,
				outstanding_amount=10,
			),
			dict(
				sales_invoice="SI-4",
				customer="B",
				customer_name="B",
				customer_group="G",
				company="C",
				currency="INR",
				posting_date="2026-01-05",
				due_date="2026-01-05",
				grand_total=70,
				outstanding_amount=70,
			),
		]
		groups = {(g.customer, g.currency): g for g in aging.group_by_customer(rows, "2026-01-11")}
		self.assertEqual(len(groups), 3)
		a = groups[("A", "INR")]
		self.assertEqual(a.total_outstanding, 140)
		self.assertEqual(a.key_days, 10)
		self.assertEqual(a.trigger_invoice, "SI-1")
		self.assertEqual(sorted(i["days_overdue"] for i in a.invoices), [-9, 10])


class TestAgingScan(DueNudgeTestCase):
	def setUp(self):
		super().setUp()
		make_rule("Pre-due", -3)
		make_rule("Due", 0)
		self.rule7 = make_rule("+7", 7)
		self.rule30 = make_rule("+30", 30)

	def run_scan(self, as_of=None):
		return frappe.get_doc("Collection Run", aging.run_scan(as_of=as_of, triggered_by="Manual"))

	def test_fetch_respects_lookahead(self):
		customer = make_customer()
		overdue = make_invoice(customer, 100, days_overdue=5)
		soon = make_invoice(customer, 100, days_overdue=-2)
		later = make_invoice(customer, 100, days_overdue=-10)
		draft_si = make_invoice(customer, 100, days_overdue=5, submit=False)
		names = {r["sales_invoice"] for r in aging.fetch_open_lines(nowdate(), 3)}
		self.assertIn(overdue.name, names)
		self.assertIn(soon.name, names)
		self.assertNotIn(later.name, names)
		self.assertNotIn(draft_si.name, names)

	def test_scan_creates_one_aggregated_draft_per_customer(self):
		customer = make_customer()
		si1 = make_invoice(customer, 1000, days_overdue=10)
		si2 = make_invoice(customer, 500, days_overdue=2)
		run = self.run_scan()
		self.assertEqual(run.status, "Completed")

		drafts = drafts_for(customer)
		self.assertEqual(len(drafts), 1)
		draft = frappe.get_doc("Collection Draft", drafts[0].name)
		self.assertEqual(draft.status, PENDING_APPROVAL)
		self.assertEqual(draft.stage, "+7")
		self.assertEqual(draft.rule, self.rule7)
		self.assertEqual(draft.trigger_invoice, si1.name)
		self.assertEqual(draft.total_outstanding, 1500)
		self.assertEqual({r.sales_invoice for r in draft.invoices}, {si1.name, si2.name})
		self.assertEqual(draft.approval_mode, "Manual")
		self.assertEqual(draft.collection_run, run.name)
		# Numbers in the message come from ERPNext data.
		self.assertIn(si1.name, draft.body)
		self.assertIn(si2.name, draft.body)
		self.assertIn("billing@example.com", draft.recipients)
		self.assertTrue(draft.subject)

	def test_second_scan_does_not_duplicate(self):
		customer = make_customer()
		make_invoice(customer, 1000, days_overdue=10)
		self.run_scan()
		run = self.run_scan()
		self.assertEqual(len(drafts_for(customer)), 1)
		self.assertGreaterEqual(run.skipped_duplicate, 1)

	def test_next_stage_supersedes_open_draft(self):
		customer = make_customer()
		make_invoice(customer, 1000, days_overdue=10)
		self.run_scan()
		later = add_days(getdate(), 25)  # now 35 days overdue
		self.run_scan(as_of=later)
		drafts = drafts_for(customer)
		self.assertEqual([d.stage for d in drafts], ["+7", "+30"])
		self.assertEqual([d.status for d in drafts], [EXPIRED, PENDING_APPROVAL])

	def test_no_rule_reached(self):
		customer = make_customer()
		make_invoice(customer, 1000, days_overdue=3)  # 3 days overdue
		frappe.db.delete("Collection Rule", {"days_offset": ["<", 7]})  # cadence starts at +7
		run = self.run_scan()
		self.assertEqual(drafts_for(customer), [])
		self.assertGreaterEqual(run.skipped_no_rule, 1)

	def test_pre_due_reminder(self):
		customer = make_customer()
		make_invoice(customer, 1000, days_overdue=-2)
		self.run_scan()
		self.assertEqual([d.stage for d in drafts_for(customer)], ["Pre-due"])

	def test_do_not_contact_skipped(self):
		customer = make_customer()
		make_invoice(customer, 1000, days_overdue=10)
		frappe.get_doc(
			{"doctype": "Customer Collection Profile", "customer": customer, "do_not_contact": 1}
		).insert()
		run = self.run_scan()
		self.assertEqual(drafts_for(customer), [])
		self.assertGreaterEqual(run.skipped_do_not_contact, 1)

	def test_minimum_outstanding(self):
		customer = make_customer()
		make_invoice(customer, 50, days_overdue=10)
		set_currency_limit(minimum_outstanding=100)
		run = self.run_scan()
		self.assertEqual(drafts_for(customer), [])
		self.assertGreaterEqual(run.skipped_below_minimum, 1)

	def test_minimum_outstanding_of_another_currency_does_not_apply(self):
		# A minimum is in its own currency: a EUR minimum of 100 does not skip 50 in the
		# company's currency (not EUR on the test sites).
		customer = make_customer()
		make_invoice(customer, 50, days_overdue=10)
		set_currency_limit(currency="EUR", minimum_outstanding=100)
		self.run_scan()
		self.assertEqual(len(drafts_for(customer)), 1)

	def test_kill_switch_scan_runs_and_notes_it(self):
		from due_nudge import sending
		from due_nudge.tests.utils import NOON, approve

		customer = make_customer()
		make_invoice(customer, 1000, days_overdue=10)
		set_settings(kill_switch=1)
		run = self.run_scan()
		self.assertEqual(run.status, "Completed")
		self.assertTrue(run.kill_switch_on)
		self.assertIn("Kill switch is on", run.log)
		drafts = drafts_for(customer)
		self.assertEqual(len(drafts), 1)
		# Nothing is sent while the kill switch is on.
		approve(drafts[0].name)
		self.assertEqual(sending.send_draft(drafts[0].name, now=NOON).outcome, sending.OUTCOME_DEFERRED)

	def test_no_usable_email_makes_a_draft_without_recipient(self):
		# Shown in the queue so a person adds a contact; approving needs a recipient.
		customer = make_customer(email=None)
		make_invoice(customer, 1000, days_overdue=10)
		run = self.run_scan()
		[draft] = drafts_for(customer)
		self.assertFalse(frappe.db.get_value("Collection Draft", draft.name, "recipients"))
		self.assertGreaterEqual(run.skipped_no_email, 1)
		self.assertIn("No usable email", run.log)

	def test_customer_email_field_is_not_used(self):
		# A4: only the collections contact or the primary contact count.
		customer = make_customer(email=None)
		frappe.db.set_value("Customer", customer, "email_id", "generic@example.com")
		make_invoice(customer, 1000, days_overdue=10)
		self.run_scan()
		[draft] = drafts_for(customer)
		self.assertFalse(frappe.db.get_value("Collection Draft", draft.name, "recipients"))

	def test_disabled_customer_skipped_with_own_counter(self):
		customer = make_customer()
		make_invoice(customer, 1000, days_overdue=10)
		frappe.db.set_value("Customer", customer, "disabled", 1)
		run = self.run_scan()
		self.assertEqual(drafts_for(customer), [])
		self.assertGreaterEqual(run.skipped_disabled, 1)
		self.assertIn("customer is disabled", run.log)

	def test_unknown_template_variable_blocks_draft(self):
		template = frappe.get_doc(
			{
				"doctype": "Email Template",
				"name": "_DN Typo Template",
				"subject": "Reminder",
				"response": "Total {{ total_outstanding_formatted }}",
			}
		).insert()
		frappe.db.delete("Collection Rule")
		make_rule("+7 typo", 7, email_template=template.name)
		# The template is edited after the rule was saved (a typo slips in).
		frappe.db.set_value(
			"Email Template", template.name, "response", "Total {{ total_outstanding_formated }}"
		)
		customer = make_customer()
		make_invoice(customer, 1000, days_overdue=10)
		run = self.run_scan()
		self.assertEqual(drafts_for(customer), [])
		self.assertGreaterEqual(run.errors_count, 1)
		self.assertIn("total_outstanding_formated", run.log)

	def test_run_scan_now_returns_queued_run(self):
		name = aging.run_scan_now()
		run = frappe.get_doc("Collection Run", name)
		self.assertEqual((run.status, run.triggered_by), ("Queued", "Manual"))
		self.assertRaises(frappe.ValidationError, aging.run_scan_now)  # already queued
		# The background job fills in the same run.
		self.assertEqual(aging.run_scan(triggered_by="Manual", run_name=name), name)
		self.assertEqual(frappe.db.get_value("Collection Run", name, "status"), "Completed")

	def test_run_scan_now_is_manager_only(self):
		from due_nudge.tests.utils import make_exec_user

		frappe.set_user(make_exec_user("dn.exec.scan@example.com"))
		self.assertRaises(frappe.PermissionError, aging.run_scan_now)

	def test_disabled_skips_scan(self):
		set_settings(enabled=0)
		run = self.run_scan()
		self.assertEqual(run.status, "Skipped")

	def test_holiday_still_creates_drafts(self):
		customer = make_customer()
		make_invoice(customer, 1000, days_overdue=10)
		hl = frappe.get_doc(
			{
				"doctype": "Holiday List",
				"holiday_list_name": "_DN Scan Holidays",
				"from_date": add_days(getdate(), -5),
				"to_date": add_days(getdate(), 5),
				"holidays": [{"holiday_date": getdate(), "description": "Test"}],
			}
		).insert()
		set_settings(holiday_list=hl.name)
		run = self.run_scan()
		self.assertEqual(len(drafts_for(customer)), 1)
		self.assertIn("Holiday", run.log)

	def test_high_value_escalation_recorded(self):
		customer = make_customer()
		make_invoice(customer, 90000, days_overdue=10)
		set_currency_limit(high_value_threshold=50000)
		self.run_scan()
		draft = frappe.get_doc("Collection Draft", drafts_for(customer)[0].name)
		self.assertIn("high-value", draft.approval_reasons)
		self.assertEqual(draft.status, PENDING_APPROVAL)

	def test_overdue_instalment_is_chased_before_final_due_date(self):
		# ERPNext sets the invoice due date to the LAST instalment (due in 20 days),
		# but the first instalment is 10 days overdue and must be chased now.
		term = ensure_payment_term("_DN First Half")
		customer = make_customer()
		si = make_invoice(customer, 1000, instalments=[(50, 10, term), (50, -20)])
		self.assertEqual(getdate(si.due_date), add_days(getdate(), 20))

		self.run_scan()
		draft = frappe.get_doc("Collection Draft", drafts_for(customer)[0].name)
		self.assertEqual(draft.stage, "+7")
		self.assertEqual(draft.total_outstanding, 500)  # only the instalment that is due
		self.assertEqual(len(draft.invoices), 1)
		row = draft.invoices[0]
		self.assertEqual((row.sales_invoice, row.payment_term, row.days_overdue), (si.name, term, 10))
		self.assertEqual(row.outstanding_amount, 500)
		self.assertTrue(row.schedule_row)
		self.assertEqual(getdate(draft.trigger_due_date), add_days(getdate(), -10))
		self.assertIn(f"{si.name} ({term})", draft.body)

	def test_instalment_within_lookahead_is_included(self):
		customer = make_customer()
		make_invoice(customer, 1000, instalments=[(50, 10), (50, -2)])
		self.run_scan()
		draft = frappe.get_doc("Collection Draft", drafts_for(customer)[0].name)
		self.assertEqual(sorted(r.days_overdue for r in draft.invoices), [-2, 10])
		self.assertEqual(draft.total_outstanding, 1000)

	def test_paid_first_instalment_is_not_chased(self):
		customer = make_customer()
		si = make_invoice(customer, 1000, instalments=[(50, 10), (50, -20)])
		pay_invoice(si.name, 500)
		self.run_scan()
		self.assertEqual(drafts_for(customer), [])

	def test_later_instalment_reaching_same_stage_gets_new_draft(self):
		customer = make_customer()
		si = make_invoice(customer, 1000, instalments=[(50, 10), (50, 2)])
		self.run_scan()
		first = drafts_for(customer)
		self.assertEqual(len(first), 1)
		frappe.db.set_value("Collection Draft", first[0].name, "status", "Sent")
		pay_invoice(si.name, 500)  # clears the first instalment

		later = add_days(getdate(), 6)  # second instalment now 8 days overdue
		self.run_scan(as_of=later)
		drafts = drafts_for(customer)
		self.assertEqual(len(drafts), 2)
		new = frappe.get_doc("Collection Draft", drafts[1].name)
		self.assertEqual(new.stage, "+7")
		self.assertEqual(getdate(new.trigger_due_date), add_days(getdate(), -2))
		self.assertEqual(new.total_outstanding, 500)

	def test_settings_record_last_run(self):
		run = self.run_scan()
		self.assertEqual(frappe.db.get_single_value("Collection Settings", "last_run"), run.name)
