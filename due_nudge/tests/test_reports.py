"""Phase 6 reporting: effectiveness, promise tracker, DSO, stuck customers, payer rating."""

from __future__ import annotations

import frappe
from frappe.utils import add_days, get_datetime, getdate, now_datetime, nowdate

from due_nudge import api, promises, reports
from due_nudge.aging import run_scan
from due_nudge.tests.utils import (
	DueNudgeTestCase,
	drafts_for,
	get_company,
	make_credit_note,
	make_customer,
	make_invoice,
	make_rule,
	pay_invoice,
)


def reminder(name: str, days_ago: int, invoices: list[str]) -> tuple[frappe._dict, list]:
	sent_on = add_days(now_datetime(), -days_ago)
	r = frappe._dict(name=name, sent_on=get_datetime(sent_on), sent_date=getdate(sent_on))
	return r, [frappe._dict(sales_invoice=i) for i in invoices]


def mark_sent(draft: str, days_ago: int, dry_run: int = 0) -> None:
	frappe.db.set_value(
		"Collection Draft",
		draft,
		{"status": "Sent", "sent_on": add_days(now_datetime(), -days_ago), "is_dry_run": dry_run},
	)


class TestAttribution(DueNudgeTestCase):
	def setUp(self):
		super().setUp()
		self.customer = make_customer()

	def test_payment_counts_once_for_the_last_reminder(self):
		si = make_invoice(self.customer, amount=1000, days_overdue=20)
		pay_invoice(si.name, 600)
		early, early_lines = reminder("R-EARLY", 10, [si.name])
		late, late_lines = reminder("R-LATE", 3, [si.name])
		result = reports.attribute([early, late], {"R-EARLY": early_lines, "R-LATE": late_lines}, 14)
		self.assertEqual(result["R-LATE"]["collected"], 600)
		self.assertEqual(result["R-EARLY"]["collected"], 0)
		self.assertEqual(result["R-LATE"]["first_paid"], getdate(nowdate()))

	def test_payment_outside_the_window_is_not_counted(self):
		si = make_invoice(self.customer, amount=1000, days_overdue=30)
		pay_invoice(si.name)
		r, lines = reminder("R-OLD", 20, [si.name])
		self.assertEqual(reports.attribute([r], {"R-OLD": lines}, 14)["R-OLD"]["collected"], 0)
		self.assertEqual(reports.attribute([r], {"R-OLD": lines}, 30)["R-OLD"]["collected"], 1000)

	def test_credit_notes_are_not_money_collected(self):
		si = make_invoice(self.customer, amount=1000, days_overdue=20)
		make_credit_note(si.name, 400)
		r, lines = reminder("R-CN", 2, [si.name])
		self.assertEqual(reports.attribute([r], {"R-CN": lines}, 14)["R-CN"]["collected"], 0)

	def test_payment_on_another_invoice_is_not_counted(self):
		chased = make_invoice(self.customer, amount=1000, days_overdue=20)
		other = make_invoice(self.customer, amount=500, days_overdue=20)
		pay_invoice(other.name)
		r, lines = reminder("R-ONE", 2, [chased.name])
		self.assertEqual(reports.attribute([r], {"R-ONE": lines}, 14)["R-ONE"]["collected"], 0)


class TestEffectiveness(DueNudgeTestCase):
	def setUp(self):
		super().setUp()
		make_rule("Overdue", 7)
		self.company = get_company()

	def reminder_for(self, amount: float, days_ago: int, dry_run: int = 0) -> tuple[str, str, str]:
		customer = make_customer()
		si = make_invoice(customer, amount=amount, days_overdue=20)
		run_scan()
		[d] = drafts_for(customer)
		mark_sent(d.name, days_ago, dry_run)
		return customer, si.name, d.name

	def rows(self, data: dict, names: set[str]) -> list[dict]:
		return [r for r in data["reminders"] if r["name"] in names]

	def test_collected_reply_and_grouping(self):
		_paid_customer, paid_si, paid = self.reminder_for(1000, 4)
		pay_invoice(paid_si, 400)
		reply_customer, _si, replied = self.reminder_for(2000, 2)
		frappe.get_doc(
			{
				"doctype": "Collection Message Log",
				"direction": "In",
				"channel": "Email",
				"status": "Received",
				"customer": reply_customer,
				"received_on": now_datetime(),
				"content": "Will pay next week",
			}
		).insert(ignore_permissions=True)
		_c, _s, dry = self.reminder_for(3000, 1, dry_run=1)

		data = reports.effectiveness(self.company, add_days(nowdate(), -7), nowdate(), 14)
		rows = {r["name"]: r for r in self.rows(data, {paid, replied, dry})}
		self.assertNotIn(dry, rows, "dry-run sends are left out by default")
		self.assertEqual(rows[paid]["collected"], 400)
		self.assertEqual(rows[paid]["chased"], 1000)
		self.assertEqual(rows[paid]["days_to_pay"], 4)
		self.assertFalse(rows[paid]["replied"])
		self.assertTrue(rows[replied]["replied"])
		self.assertEqual(rows[replied]["collected"], 0)
		self.assertTrue(rows[paid]["window_open"])

		with_dry = reports.effectiveness(
			self.company, add_days(nowdate(), -7), nowdate(), 14, include_dry_run=1
		)
		self.assertIn(dry, {r["name"] for r in with_dry["reminders"]})

		email = next(g for g in data["by_channel"] if g["key"] == "Email")
		self.assertGreaterEqual(email["collected"], 400)
		self.assertGreaterEqual(email["reminders"], 2)
		self.assertIn("Overdue", {g["key"] for g in data["by_stage"]})
		self.assertIn("Template", {g["key"] for g in data["by_wording"]})

	def test_summary_rates(self):
		rows = [
			{
				"chased": 1000,
				"collected": 500,
				"first_paid": "x",
				"days_to_pay": 3,
				"replied": True,
				"window_open": False,
			},
			{
				"chased": 1000,
				"collected": 0,
				"first_paid": None,
				"days_to_pay": None,
				"replied": False,
				"window_open": True,
			},
		]
		s = reports._summary(rows)
		self.assertEqual(s["collection_rate"], 25.0)
		self.assertEqual(s["paid_share"], 50.0)
		self.assertEqual(s["reply_rate"], 50.0)
		self.assertEqual(s["median_days_to_pay"], 3)
		self.assertEqual(s["still_open"], 1)

	def test_bad_input_is_refused(self):
		for kw in (
			{"window": 10},
			{"from_date": "2026-12-10", "to_date": "2026-12-01"},
			{"company": "No Such Co"},
		):
			with self.assertRaises(frappe.ValidationError):
				reports.effectiveness(**{"company": self.company, **kw})


class TestPromiseTracker(DueNudgeTestCase):
	def test_summary_and_kept_rate(self):
		company = get_company()
		customer = make_customer()
		invoices = [make_invoice(customer, amount=100, days_overdue=10) for _ in range(4)]
		names = []
		for i, si in enumerate(invoices):
			names.append(
				promises.create_promise(
					customer=customer,
					company=company,
					invoices=[si.name],
					promised_date=add_days(nowdate(), 2 + i),
				).name
			)
		frappe.db.set_value("Promise to Pay", names[0], {"status": "Kept", "closed_on": now_datetime()})
		frappe.db.set_value("Promise to Pay", names[1], {"status": "Broken", "closed_on": now_datetime()})
		frappe.db.set_value("Promise to Pay", names[2], {"status": "Kept", "closed_on": now_datetime()})

		data = reports.promise_tracker(company)
		self.assertIn(names[3], {p["name"] for p in data["open"]})
		self.assertEqual({p["name"] for p in data["closed"]} & set(names), set(names[:3]))
		mine = next(c for c in data["by_customer"] if c["customer"] == customer)
		self.assertEqual((mine["kept"], mine["broken"], mine["closed"]), (2, 1, 3))
		self.assertAlmostEqual(mine["kept_rate"], 66.7)
		self.assertGreaterEqual(data["summary"]["due_this_week"], 1)


class TestDashboard(DueNudgeTestCase):
	def test_dso_moves_with_a_new_credit_sale(self):
		company = get_company()
		today = getdate(nowdate())
		before = reports.dso_at(company, today)
		make_invoice(make_customer(), amount=1234, days_overdue=-10)
		after = reports.dso_at(company, today)
		self.assertAlmostEqual(after["receivable"] - before["receivable"], 1234, places=2)
		self.assertAlmostEqual(after["credit_sales_90d"] - before["credit_sales_90d"], 1234, places=2)
		self.assertAlmostEqual(after["dso"], after["receivable"] / after["credit_sales_90d"] * 90, places=1)
		self.assertEqual(len(reports.dso_trend(company)), 12)

	def test_stuck_until_the_customer_does_something(self):
		company = get_company()
		quiet = make_customer()
		make_invoice(quiet, amount=700, days_overdue=75)
		fresh = make_customer()
		make_invoice(fresh, amount=700, days_overdue=40)
		stuck = {r["customer"] for r in reports.stuck_customers(company)}
		self.assertIn(quiet, stuck)
		self.assertNotIn(fresh, stuck, "only 40 days overdue")

		frappe.get_doc(
			{
				"doctype": "Collection Message Log",
				"direction": "In",
				"channel": "WhatsApp",
				"status": "Received",
				"customer": quiet,
				"received_on": now_datetime(),
				"content": "Checking with accounts",
			}
		).insert(ignore_permissions=True)
		self.assertNotIn(quiet, {r["customer"] for r in reports.stuck_customers(company)})

	def test_recovered_counts_only_reminded_invoices(self):
		make_rule("Overdue", 7)
		company = get_company()
		today = getdate(nowdate())
		before = reports._recovered(company, today, today, 0)
		customer = make_customer()
		chased = make_invoice(customer, amount=800, days_overdue=20)
		run_scan()
		[d] = drafts_for(customer)
		mark_sent(d.name, 2)
		pay_invoice(chased.name)
		unchased = make_invoice(make_customer(), amount=300, days_overdue=-5)
		pay_invoice(unchased.name)
		after = reports._recovered(company, today, today, 0)
		self.assertAlmostEqual(after["collected"] - before["collected"], 1100, places=2)
		self.assertAlmostEqual(after["recovered"] - before["recovered"], 800, places=2)

	def test_owner_dashboard_shape(self):
		data = api.report_dashboard(get_company())
		for key in (
			"week",
			"month",
			"now",
			"dso",
			"top_overdue",
			"stuck",
			"collections_trend",
			"reminders_trend",
			"rating_mix",
		):
			self.assertIn(key, data)
		self.assertLessEqual(len(data["top_overdue"]), 10)
		self.assertEqual(len(data["collections_trend"]), reports.TREND_WEEKS)
		self.assertEqual(len(data["reminders_trend"]), reports.TREND_WEEKS)
		self.assertEqual([r["rating"] for r in data["rating_mix"]], ["A", "B", "C", "D", "New"])
		# Every overdue customer lands in exactly one rating.
		self.assertEqual(sum(r["customers"] for r in data["rating_mix"]), data["now"]["overdue_customers"])
		self.assertAlmostEqual(
			sum(r["overdue_amount"] for r in data["rating_mix"]), data["now"]["overdue_amount"], places=1
		)

	def test_weekly_trends(self):
		make_rule("Overdue", 7)
		company = get_company()
		weeks = reports._week_starts(getdate(nowdate()))
		self.assertEqual(weeks[-1].weekday(), 0)
		self.assertEqual((weeks[-1] - weeks[0]).days, 7 * (reports.TREND_WEEKS - 1))

		def totals():
			pay = reports.collections_trend(company)
			sent = reports.reminders_trend(company)
			return (
				pay[-1]["after_reminder"],
				pay[-1]["other"],
				sum(w["email"] + w["whatsapp"] for w in sent),
			)

		def sent_with_dry_run():
			return sum(w["email"] + w["whatsapp"] for w in reports.reminders_trend(company, include_dry_run=1))

		before = totals()
		dry_before = sent_with_dry_run()
		customer = make_customer()
		chased = make_invoice(customer, amount=900, days_overdue=20)
		run_scan()
		[d] = drafts_for(customer)
		mark_sent(d.name, 2)
		pay_invoice(chased.name)
		pay_invoice(make_invoice(make_customer(), amount=250, days_overdue=-5).name)
		after = totals()
		self.assertAlmostEqual(after[0] - before[0], 900, places=2)
		self.assertAlmostEqual(after[1] - before[1], 250, places=2)
		self.assertEqual(after[2] - before[2], 1)
		# A dry-run send is left out unless asked for.
		mark_sent(d.name, 2, dry_run=1)
		self.assertEqual(totals()[2], before[2])
		self.assertEqual(sent_with_dry_run(), dry_before + 1)

	def test_rating_mix(self):
		mix = reports.rating_mix(
			[
				{"rating": "A", "overdue_amount": 100},
				{"rating": "D", "overdue_amount": 50.5},
				{"rating": "D", "overdue_amount": 49.5},
				{"rating": None, "overdue_amount": 10},
			]
		)
		by = {r["rating"]: r for r in mix}
		self.assertEqual((by["A"]["customers"], by["A"]["overdue_amount"]), (1, 100))
		self.assertEqual((by["D"]["customers"], by["D"]["overdue_amount"]), (2, 100))
		self.assertEqual(by["New"]["customers"], 1)
		self.assertEqual(by["B"]["customers"], 0)

	def test_dashboard_stats_are_per_company(self):
		company = get_company()
		stats = api.dashboard_stats(company)
		self.assertEqual(stats["company"], company)
		self.assertEqual(stats["currency"], reports.company_currency(company))
		before = stats["total_overdue"]
		make_invoice(make_customer(), amount=555, days_overdue=12)
		self.assertAlmostEqual(api.dashboard_stats(company)["total_overdue"] - before, 555, places=2)
		with self.assertRaises(frappe.ValidationError):
			api.dashboard_stats("No Such Company")


class TestPayerRating(DueNudgeTestCase):
	def test_grades(self):
		self.assertEqual(reports._grade(3, 0, False), "A")
		self.assertEqual(reports._grade(10, 0, False), "B")
		self.assertEqual(reports._grade(3, 1, False), "B")
		self.assertEqual(reports._grade(45, 0, False), "C")
		self.assertEqual(reports._grade(70, 0, False), "D")
		self.assertEqual(reports._grade(3, 3, False), "D")
		self.assertEqual(reports._grade(3, 0, True), "D")

	def test_ratings_from_history(self):
		new = make_customer()
		make_invoice(new, amount=100, days_overdue=5)

		late = make_customer()
		for _ in range(2):
			make_invoice(late, amount=100, days_overdue=45)

		prompt = make_customer()
		for _ in range(2):
			si = make_invoice(prompt, amount=100, days_overdue=0)
			pay_invoice(si.name)

		r = reports.payer_ratings([new, late, prompt])
		self.assertEqual(r[new]["rating"], "New")
		self.assertEqual(r[late]["rating"], "C")
		self.assertEqual(r[late]["avg_days_late"], 45)
		self.assertIn("45 days late on average over 2 invoices in the last year", r[late]["reasons"])
		self.assertEqual(r[prompt]["rating"], "A")
		self.assertEqual(r[prompt]["on_time_share"], 100)

	def test_worklist_carries_rating_and_next_action(self):
		make_rule("Overdue", 7)
		make_rule("Final Notice", 60)
		customer = make_customer()
		for _ in range(2):
			make_invoice(customer, amount=100, days_overdue=95)
		rows = {r["customer"]: r for r in api.get_worklist(rating="D")}
		self.assertIn(customer, rows)
		self.assertIn("An invoice is more than 90 days overdue", rows[customer]["rating_reasons"])
		self.assertEqual(rows[customer]["next_action"], "No further reminder step")

		other = make_customer()
		make_invoice(other, amount=100, days_overdue=10)
		row = next(r for r in api.get_worklist() if r["customer"] == other)
		self.assertTrue(row["next_action"].startswith("Final Notice around "))
		with self.assertRaises(frappe.ValidationError):
			api.get_worklist(rating="Z")


class TestStatement(DueNudgeTestCase):
	def test_statement_lists_open_invoices(self):
		customer = make_customer()
		a = make_invoice(customer, amount=1500, days_overdue=10)
		b = make_invoice(customer, amount=250, days_overdue=-5)
		html = api.statement_of_account(customer)["html"]
		self.assertIn("Statement of account", html)
		self.assertIn(a.name, html)
		self.assertIn(b.name, html)
		with self.assertRaises(frappe.ValidationError):
			reports.statement_of_account(make_customer())
