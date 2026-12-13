"""Risk alerts: rating drops, paying slower, big balances, credit limit, broken promises,
disputes, the bell, the daily digest, and the API. Alerts never touch reminders."""

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.utils import add_days, nowdate

from due_nudge import api, promises, reports, risk
from due_nudge.aging import run_scan
from due_nudge.tests.utils import (
	DueNudgeTestCase,
	drafts_for,
	get_company,
	make_customer,
	make_exec_user,
	make_invoice,
	make_rule,
	set_currency_limit,
	set_settings,
)

EXEC = "dn_risk_exec@example.com"
MANAGER = "dn_risk_manager@example.com"


def alerts(customer: str, **filters) -> list:
	return frappe.get_all(
		risk.ALERT,
		filters={"customer": customer, **filters},
		fields=["name", "alert_type", "severity", "status", "message", "amount", "company", "dedupe_key"],
		order_by="creation asc",
	)


def rating(grade: str, slower: bool = False) -> dict:
	return {
		"rating": grade,
		"label": reports.RATING_TEXT[grade],
		"avg_days_late": 20.0,
		"slower": slower,
		"reasons": ["20 days late on average over 5 invoices in the last year"],
	}


class RiskTestCase(DueNudgeTestCase):
	def setUp(self):
		super().setUp()
		make_exec_user(EXEC)
		make_exec_user(MANAGER, role="Collections Manager")
		set_settings(
			risk_alerts_enabled=1,
			risk_bell_enabled=1,
			risk_digest_enabled=1,
			risk_digest_recipients=None,
		)
		self.company = get_company()
		self.currency = frappe.get_cached_value("Company", self.company, "default_currency")

	def line(self, customer: str, amount: float = 1000, days: int = 10) -> dict:
		return {
			"customer": customer,
			"company": self.company,
			"base_outstanding": amount,
			"days_overdue": days,
			"base_currency": self.currency,
		}

	def open_lines(self, customer: str) -> list[dict]:
		return [ln for ln in api._open_lines(customer) if ln["customer"] == customer]


class TestRatingAlerts(RiskTestCase):
	def check(self, customer, grade, slower=False):
		with patch("due_nudge.reports.payer_ratings", return_value={customer: rating(grade, slower)}):
			return risk.check_ratings([self.line(customer)], risk._settings())

	def test_first_look_records_then_a_drop_alerts_once(self):
		customer = make_customer()
		self.assertEqual(self.check(customer, "B"), [], "the first look only records the rating")
		self.assertEqual(frappe.db.get_value(risk.STATE, customer, "rating"), "B")

		self.assertEqual(self.check(customer, "A"), [], "a better rating is no alert")
		self.assertEqual(len(self.check(customer, "D")), 1)
		[alert] = alerts(customer)
		self.assertEqual((alert.alert_type, alert.severity, alert.status), (risk.RATING_DROP, "High", "Open"))
		self.assertIn("from A", alert.message)
		self.assertEqual(alert.company, self.company)
		self.assertEqual(self.check(customer, "D"), [], "no second alert while one is open")

	def test_c_is_medium(self):
		customer = make_customer()
		self.check(customer, "A")
		self.check(customer, "C")
		[alert] = alerts(customer)
		self.assertEqual(alert.severity, "Medium")

	def test_paying_slower_alerts_and_clears_itself(self):
		customer = make_customer()
		self.check(customer, "B")
		self.check(customer, "B", slower=True)
		[alert] = alerts(customer)
		self.assertEqual(alert.alert_type, risk.PAYING_SLOWER)
		self.check(customer, "B", slower=True)
		self.assertEqual(len(alerts(customer)), 1)
		self.check(customer, "B", slower=False)
		self.assertEqual(alerts(customer)[0].status, "Resolved")

	def test_bell_goes_to_the_account_manager_or_managers(self):
		with_manager = make_customer()
		frappe.db.set_value("Customer", with_manager, "account_manager", EXEC)
		without = make_customer()
		for customer in (with_manager, without):
			self.check(customer, "A")
			self.check(customer, "D")
		logs = lambda c: frappe.get_all(  # noqa: E731
			"Notification Log",
			filters={"document_type": risk.ALERT, "document_name": alerts(c)[0].name},
			fields=["for_user", "type"],
		)
		self.assertEqual([(r.for_user, r.type) for r in logs(with_manager)], [(EXEC, "Alert")])
		self.assertIn(MANAGER, {r.for_user for r in logs(without)})
		self.assertTrue(frappe.db.get_value(risk.ALERT, alerts(without)[0].name, "notified"))

	def test_no_bell_when_switched_off(self):
		set_settings(risk_bell_enabled=0)
		customer = make_customer()
		self.check(customer, "A")
		self.check(customer, "D")
		name = alerts(customer)[0].name
		self.assertFalse(frappe.db.exists("Notification Log", {"document_name": name}))


class TestBalanceAndCreditAlerts(RiskTestCase):
	def test_big_balance_60_then_90_and_clears(self):
		make_rule("Overdue", 7)
		set_currency_limit(risk_alert_amount=50_000)
		customer = make_customer()
		small = make_customer()
		make_invoice(small, amount=10_000, days_overdue=95)
		make_invoice(customer, amount=60_000, days_overdue=70)
		run_scan()
		[draft] = drafts_for(customer)
		settings = risk._settings()

		risk.check_balances(self.open_lines(customer) + self.open_lines(small), settings)
		[a60] = alerts(customer)
		self.assertEqual((a60.alert_type, a60.severity), (risk.BIG_BALANCE_60, "Medium"))
		self.assertAlmostEqual(a60.amount, 60_000, places=2)
		self.assertEqual(alerts(small), [], "under the alert level")
		risk.check_balances(self.open_lines(customer), settings)
		self.assertEqual(len(alerts(customer)), 1, "raised once")

		# An older invoice makes the oldest overdue 95 days.
		make_invoice(customer, amount=1000, days_overdue=95)
		risk.check_balances(self.open_lines(customer), settings)
		by_type = {a.alert_type: a for a in alerts(customer)}
		self.assertEqual(by_type[risk.BIG_BALANCE_90].severity, "High")
		self.assertEqual(by_type[risk.BIG_BALANCE_60].status, "Resolved")

		risk.check_balances([], settings)
		self.assertEqual({a.status for a in alerts(customer)}, {"Resolved"})
		# Alerts never touch reminders.
		self.assertEqual(frappe.db.get_value("Collection Draft", draft.name, "status"), draft.status)

	def test_no_level_set_means_no_balance_alert(self):
		customer = make_customer()
		make_invoice(customer, amount=900_000, days_overdue=120)
		risk.check_balances(self.open_lines(customer), risk._settings())
		self.assertEqual(alerts(customer), [])

	def test_over_credit_limit_and_back(self):
		customer = make_customer()
		make_invoice(customer, amount=800, days_overdue=5)
		doc = frappe.get_doc("Customer", customer)
		doc.append("credit_limits", {"company": self.company, "credit_limit": 1000})
		doc.save()
		row = doc.credit_limits[0].name
		settings = risk._settings()
		lines = self.open_lines(customer)

		risk.check_credit_limits(lines, settings)
		self.assertEqual(alerts(customer), [], "within the limit")
		frappe.db.set_value("Customer Credit Limit", row, "credit_limit", 500)
		risk.check_credit_limits(lines, settings)
		[alert] = alerts(customer)
		self.assertEqual((alert.alert_type, alert.severity), (risk.OVER_CREDIT_LIMIT, "High"))
		self.assertAlmostEqual(alert.amount, 800, places=2)
		frappe.db.set_value("Customer Credit Limit", row, "credit_limit", 5000)
		risk.check_credit_limits(lines, settings)
		self.assertEqual(alerts(customer)[0].status, "Resolved")


class TestPromiseAndDisputeAlerts(RiskTestCase):
	def test_broken_promise_raises_once(self):
		customer = make_customer()
		inv = make_invoice(customer, amount=700, days_overdue=20)
		doc = promises.create_promise(
			customer=customer,
			company=self.company,
			invoices=[inv.name],
			promised_date=add_days(nowdate(), 3),
		)
		frappe.db.set_value("Promise to Pay", doc.name, "promised_date", add_days(nowdate(), -5))
		self.assertEqual(promises.close_due_promise(doc.name), promises.BROKEN)
		[alert] = alerts(customer)
		self.assertEqual((alert.alert_type, alert.severity), (risk.BROKEN_PROMISE, "High"))
		# No amount on the promise: it was for the whole balance, never "Promised 0".
		self.assertIn("whole balance", frappe.db.get_value(risk.ALERT, alert.name, "message"))
		self.assertEqual(
			frappe.db.get_value(risk.ALERT, alert.name, ["reference_doctype", "reference_name"]),
			("Promise to Pay", doc.name),
		)
		# Resolved or not, the same promise never alerts again; the daily sweep agrees.
		api.update_risk_alert(alert.name, "resolve")
		self.assertIsNone(risk.on_promise_broken(frappe.get_doc("Promise to Pay", doc.name)))
		risk.sweep_promises_and_disputes(risk._settings())
		self.assertEqual(len(alerts(customer)), 1)

	def test_new_dispute_alerts(self):
		customer = make_customer()
		inv = make_invoice(customer, amount=400, days_overdue=12)
		dispute = frappe.get_doc(
			{
				"doctype": "Collection Dispute",
				"customer": customer,
				"sales_invoice": inv.name,
				"reason": "Goods arrived damaged",
			}
		).insert(ignore_permissions=True)
		[alert] = alerts(customer)
		self.assertEqual(alert.alert_type, risk.DISPUTE_OPENED)
		self.assertIn("damaged", alert.message)
		self.assertEqual(alert.company, self.company)
		self.assertEqual(alert.dedupe_key, f"dispute:{dispute.name}")

	def test_off_means_no_alerts(self):
		set_settings(risk_alerts_enabled=0)
		customer = make_customer()
		frappe.get_doc(
			{"doctype": "Collection Dispute", "customer": customer, "reason": "Wrong rate"}
		).insert(ignore_permissions=True)
		self.assertEqual(alerts(customer), [])
		self.assertEqual(risk.run_checks(), {})


class TestDigest(RiskTestCase):
	def raise_one(self) -> str:
		customer = make_customer()
		return risk.raise_alert(customer, risk.DISPUTE_OPENED, "Test", f"t:{customer}")

	def test_dry_run_logs_and_never_sends(self):
		name = self.raise_one()
		with patch("frappe.sendmail") as sendmail:
			out = risk.send_digest()
		sendmail.assert_not_called()
		self.assertIn(name, out["alerts"])
		self.assertEqual(frappe.db.get_value(risk.ALERT, name, "digest_status"), risk.DIGEST_DRY_RUN)
		self.assertNotIn(name, risk.send_digest()["alerts"], "only new alerts")

	def test_sends_once_when_live(self):
		set_settings(dry_run=0, risk_digest_recipients="ops@example.com, cfo@example.com")
		name = self.raise_one()
		with patch("frappe.sendmail") as sendmail:
			risk.send_digest()
		sendmail.assert_called_once()
		self.assertEqual(sendmail.call_args.kwargs["recipients"], ["ops@example.com", "cfo@example.com"])
		self.assertIn("Test", sendmail.call_args.kwargs["message"])
		self.assertEqual(frappe.db.get_value(risk.ALERT, name, "digest_status"), risk.DIGEST_SENT)

	def test_kill_switch_holds_the_digest(self):
		set_settings(dry_run=0, kill_switch=1)
		name = self.raise_one()
		with patch("frappe.sendmail") as sendmail:
			out = risk.send_digest()
		sendmail.assert_not_called()
		self.assertEqual(out["status"], "held: kill switch")
		self.assertFalse(frappe.db.get_value(risk.ALERT, name, "digest_status"))

	def test_digest_off(self):
		set_settings(risk_digest_enabled=0)
		name = self.raise_one()
		risk.send_digest()
		self.assertEqual(frappe.db.get_value(risk.ALERT, name, "digest_status"), risk.DIGEST_OFF)

	def test_digest_escapes_names(self):
		customer = make_customer()
		frappe.db.set_value("Customer", customer, "customer_name", "<b>Bold</b> Traders")
		risk.raise_alert(customer, risk.DISPUTE_OPENED, "<script>x</script>", f"t:{customer}")
		alert = frappe.get_all(risk.ALERT, filters={"customer": customer}, fields=["*"])
		html = risk._digest_html(alert)
		self.assertNotIn("<script>", html)
		self.assertNotIn("<b>Bold</b>", html)


class TestRiskApi(RiskTestCase):
	def test_list_counts_and_actions(self):
		customer = make_customer()
		high = risk.raise_alert(customer, risk.BROKEN_PROMISE, "Broken", f"a:{customer}")
		medium = risk.raise_alert(customer, risk.DISPUTE_OPENED, "Dispute", f"b:{customer}")
		frappe.set_user(EXEC)
		listed = api.list_risk_alerts(customer=customer)
		self.assertEqual([r["name"] for r in listed["items"]], [high, medium], "high severity first")
		self.assertEqual(listed["total"], 2)
		self.assertEqual(
			api.risk_alert_counts(customer=customer), {"open": 2, "acknowledged": 0, "high_open": 1}
		)

		row = api.update_risk_alert(high, "acknowledge", "Called the buyer")
		self.assertEqual((row["status"], row["acknowledged_by"]), ("Acknowledged", EXEC))
		self.assertIn("Called the buyer", row["note"])
		row = api.update_risk_alert(high, "resolve")
		self.assertEqual((row["status"], row["resolved_by"]), ("Resolved", EXEC))
		self.assertEqual(api.list_risk_alerts(customer=customer)["total"], 1)
		self.assertEqual(api.list_risk_alerts(customer=customer, status=["Resolved"])["total"], 1)
		row = api.update_risk_alert(high, "reopen")
		self.assertEqual((row["status"], row["resolved_by"], row["acknowledged_by"]), ("Open", None, None))

		with self.assertRaises(frappe.ValidationError):
			api.update_risk_alert(high, "delete")
		with self.assertRaises(frappe.ValidationError):
			api.list_risk_alerts(status=["Gone"])
		with self.assertRaises(frappe.PermissionError):
			api.run_risk_checks_now()
