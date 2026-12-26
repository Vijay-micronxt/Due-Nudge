"""The web app's notification bell: the user's own alerts and tasks, read state, approval counts."""

from __future__ import annotations

from datetime import UTC, datetime, timezone

import frappe
from frappe.utils import add_days, now_datetime

from due_nudge import api, notifications, risk
from due_nudge.aging import run_scan
from due_nudge.tests.utils import (
	DueNudgeTestCase,
	make_customer,
	make_exec_user,
	make_invoice,
	make_rule,
	set_settings,
)

EXEC = "dn_bell_exec@example.com"
OTHER = "dn_bell_other@example.com"


class BellTestCase(DueNudgeTestCase):
	def setUp(self):
		super().setUp()
		make_exec_user(EXEC)
		make_exec_user(OTHER)
		set_settings(risk_alerts_enabled=1, risk_bell_enabled=1, risk_digest_enabled=0)
		frappe.db.delete("Notification Log", {"for_user": ["in", [EXEC, OTHER]]})
		self.customer = make_customer()
		frappe.db.set_value("Customer", self.customer, "account_manager", EXEC)
		self.customer_name = frappe.db.get_value("Customer", self.customer, "customer_name")

	def alert(self, kind=risk.BROKEN_PROMISE, key="a") -> str:
		return risk.raise_alert(self.customer, kind, "Nothing paid by 19 Dec", f"{key}:{self.customer}")

	def dispute(self, assignee=EXEC):
		set_settings(dispute_assignee=assignee)
		return frappe.get_doc(
			{
				"doctype": "Collection Dispute",
				"customer": self.customer,
				"reason": "Goods were <b>damaged</b>",
			}
		).insert()

	def feed(self, user=EXEC, **kw) -> dict:
		frappe.set_user(user)
		try:
			return api.notifications(**kw)
		finally:
			frappe.set_user("Administrator")


class TestFeed(BellTestCase):
	def test_risk_alert_shows_for_the_account_manager_only(self):
		name = self.alert()
		feed = self.feed()
		self.assertEqual(feed["unread"], 1)
		[item] = [i for i in feed["items"] if i["document_name"] == name]
		self.assertEqual(item["kind"], "alert")
		self.assertEqual(item["document_type"], risk.ALERT)
		self.assertEqual(item["customer"], self.customer)
		self.assertEqual(item["severity"], "High")
		self.assertEqual(item["title"], f"Broken Promise: {self.customer_name}")
		self.assertEqual(item["detail"], "Nothing paid by 19 Dec")
		self.assertFalse(item["read"])
		# With the site's offset, so browsers in any time zone read it right.
		moment = datetime.fromisoformat(item["time"])
		self.assertIsNotNone(moment.tzinfo)
		self.assertLess(abs((datetime.now(UTC) - moment).total_seconds()), 300)
		self.assertEqual(self.feed(OTHER)["items"], [], "someone else's notification is not shown")

	def test_dispute_assignment_is_a_task_with_plain_text(self):
		d = self.dispute()
		items = [i for i in self.feed()["items"] if i["document_name"] == d.name]
		self.assertEqual(len(items), 1)
		[task] = items
		self.assertEqual(task["kind"], "task")
		self.assertEqual(task["title"], f"Dispute to handle: {self.customer_name}")
		self.assertIn("Goods were damaged", task["detail"])
		self.assertNotIn("<b>", task["detail"])

	def test_other_notifications_and_old_ones_are_left_out(self):
		frappe.get_doc(
			{
				"doctype": "Notification Log",
				"type": "Alert",
				"for_user": EXEC,
				"subject": "Not ours",
				"document_type": "Customer",
				"document_name": self.customer,
			}
		).insert(ignore_permissions=True)
		old = self.alert()
		log = frappe.db.get_value("Notification Log", {"document_name": old, "for_user": EXEC})
		frappe.db.set_value(
			"Notification Log", log, "creation", add_days(now_datetime(), -notifications.DAYS - 1)
		)
		feed = self.feed()
		self.assertEqual((feed["unread"], feed["items"]), (0, []))

	def test_newest_first_and_limit(self):
		first = self.alert(risk.BROKEN_PROMISE, "a")
		second = self.alert(risk.DISPUTE_OPENED, "b")
		for name, minutes in ((first, -5), (second, -1)):
			log = frappe.db.get_value("Notification Log", {"document_name": name, "for_user": EXEC})
			frappe.db.set_value(
				"Notification Log", log, "creation", frappe.utils.add_to_date(now_datetime(), minutes=minutes)
			)
		feed = self.feed()
		self.assertEqual([i["document_name"] for i in feed["items"]], [second, first])
		limited = self.feed(limit=1)
		self.assertEqual(len(limited["items"]), 1)
		self.assertEqual(limited["unread"], 2, "the count is not limited")

	def test_pending_counts(self):
		before = self.feed()
		make_rule("Overdue", 7)
		make_invoice(self.customer, amount=1000, days_overdue=10)
		run_scan()
		after = self.feed()
		self.assertGreaterEqual(after["pending_approval"], before["pending_approval"] + 1)
		self.assertEqual(after["pending_replies"], before["pending_replies"], "reminders are not replies")

	def test_needs_an_app_user(self):
		frappe.set_user("Guest")
		try:
			with self.assertRaises(frappe.AuthenticationError):
				api.notifications()
		finally:
			frappe.set_user("Administrator")


class TestMarkRead(BellTestCase):
	def test_mark_one_then_all(self):
		a = self.alert(risk.BROKEN_PROMISE, "a")
		self.alert(risk.DISPUTE_OPENED, "b")
		item = next(i for i in self.feed()["items"] if i["document_name"] == a)
		frappe.set_user(EXEC)
		self.assertEqual(api.mark_notifications_read([item["name"]]), {"marked": 1})
		self.assertEqual(api.mark_notifications_read([item["name"]]), {"marked": 0}, "already read")
		frappe.set_user("Administrator")
		feed = self.feed()
		self.assertEqual(feed["unread"], 1)
		self.assertTrue(next(i for i in feed["items"] if i["name"] == item["name"])["read"])
		frappe.set_user(EXEC)
		self.assertEqual(api.mark_notifications_read(), {"marked": 1})
		frappe.set_user("Administrator")
		self.assertEqual(self.feed()["unread"], 0)

	def test_cannot_mark_someone_elses(self):
		self.alert()
		item = self.feed()["items"][0]
		frappe.set_user(OTHER)
		self.assertEqual(api.mark_notifications_read([item["name"]]), {"marked": 0})
		self.assertEqual(api.mark_notifications_read(), {"marked": 0})
		frappe.set_user("Administrator")
		self.assertEqual(self.feed()["unread"], 1)

	def test_bad_names_are_refused(self):
		frappe.set_user(EXEC)
		try:
			with self.assertRaises(frappe.ValidationError):
				api.mark_notifications_read('{"not": "a list"}')
			self.assertEqual(api.mark_notifications_read("[]"), {"marked": 0})
		finally:
			frappe.set_user("Administrator")
