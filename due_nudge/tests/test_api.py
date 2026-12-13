"""The web app's JSON API (due_nudge.api). Dummy data only."""

import frappe

from due_nudge import api
from due_nudge.aging import run_scan
from due_nudge.constants import APPROVED, CANCELLED, FAILED, PENDING_APPROVAL
from due_nudge.tests.utils import (
	DueNudgeTestCase,
	drafts_for,
	make_customer,
	make_exec_user,
	make_invoice,
	make_rule,
	set_settings,
)

EXEC = "dn_api_exec@example.com"
MANAGER = "dn_api_manager@example.com"
OUTSIDER = "dn_api_outsider@example.com"


class TestApi(DueNudgeTestCase):
	def setUp(self):
		super().setUp()
		make_exec_user(EXEC)
		make_exec_user(MANAGER, role="Collections Manager")
		make_exec_user(OUTSIDER, role="Blogger")
		make_rule("Overdue", 7)

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def pending_draft(self, amount: float = 1000, days: int = 10) -> str:
		customer = make_customer()
		make_invoice(customer, amount=amount, days_overdue=days)
		run_scan()
		[d] = drafts_for(customer)
		self.assertEqual(d.status, PENDING_APPROVAL)
		return d.name

	# -------------------------------------------------------------- access

	def test_me_reports_role(self):
		frappe.set_user(EXEC)
		self.assertEqual(api.me()["role"], "executive")
		frappe.set_user(MANAGER)
		self.assertEqual(api.me()["role"], "manager")

	def test_users_without_a_collections_role_are_refused(self):
		frappe.set_user(OUTSIDER)
		with self.assertRaises(frappe.PermissionError):
			api.me()
		with self.assertRaises(frappe.PermissionError):
			api.list_drafts()

	def test_settings_have_no_secrets(self):
		set_settings(whats91_api_token="secret-token-value")
		frappe.set_user(EXEC)
		view = api.get_settings()
		self.assertTrue(view["dry_run"])
		self.assertNotIn("secret-token-value", frappe.as_json(view))

	def test_only_managers_use_the_kill_switch(self):
		frappe.set_user(EXEC)
		with self.assertRaises(frappe.PermissionError):
			api.set_kill_switch(1)
		frappe.set_user(MANAGER)
		self.assertTrue(api.set_kill_switch(1)["kill_switch"])
		self.assertTrue(frappe.db.get_single_value("Collection Settings", "kill_switch"))
		self.assertFalse(api.set_kill_switch(0)["kill_switch"])

	# -------------------------------------------------------------- reading

	def test_list_and_get_carry_erpnext_amounts(self):
		name = self.pending_draft(amount=1234)
		frappe.set_user(EXEC)
		page = api.list_drafts(status='["Pending Approval"]', search=name)
		self.assertEqual(page["total"], 1)
		[row] = page["items"]
		self.assertEqual(row["name"], name)
		self.assertEqual(row["total_outstanding"], 1234)
		self.assertEqual(row["invoices"][0]["outstanding_amount"], 1234)
		self.assertIn(1234, row["allowed_amounts"])

		draft = api.get_draft(name)
		self.assertIn("body", draft)
		self.assertIn("body_preview", draft)
		self.assertEqual(draft["payment_links"], [])
		self.assertGreaterEqual(api.count_drafts().get(PENDING_APPROVAL, 0), 1)

	def test_paging(self):
		names = [self.pending_draft() for _ in range(3)]
		frappe.set_user(EXEC)
		page = api.list_drafts(status=PENDING_APPROVAL, page=2, page_size=2)
		self.assertEqual(page["page"], 2)
		self.assertGreaterEqual(page["total"], 3)
		self.assertTrue(set(names) & {r["name"] for r in api.list_drafts(page_size=500)["items"]})

	def test_queue_filters_and_sort(self):
		small = self.pending_draft(amount=500, days=10)
		big = self.pending_draft(amount=9000, days=45)
		mine = {small, big}
		frappe.db.set_value("Collection Draft", big, "approval_reasons", "Amount above the limit")
		frappe.db.set_value("Collection Draft", small, "creation", "2026-01-05 10:00:00")
		frappe.set_user(EXEC)

		def names(**kw) -> list[str]:
			rows = api.list_drafts(status=PENDING_APPROVAL, page_size=500, **kw)["items"]
			return [r["name"] for r in rows if r["name"] in mine]

		self.assertEqual(names(min_days_overdue=30), [big])
		self.assertEqual(names(min_amount=1000), [big])
		self.assertEqual(names(escalated=1), [big])
		self.assertEqual(names(channel="Email"), [big, small])
		self.assertEqual(names(channel="WhatsApp"), [])
		# Prepared on: both ends of the range are included.
		self.assertEqual(names(from_date="2026-01-05", to_date="2026-01-05"), [small])
		self.assertEqual(names(to_date="2026-01-04"), [])
		self.assertEqual(names(from_date="2026-01-06"), [big])

		self.assertEqual(names(sort="amount"), [big, small])
		self.assertEqual(names(sort="overdue"), [big, small])
		self.assertEqual(names(sort="oldest"), [small, big])
		self.assertEqual(names(), [big, small])

		for bad in (
			{"sort": "random"},
			{"channel": "Fax"},
			{"from_date": "2026-02-01", "to_date": "2026-01-01"},
		):
			with self.assertRaises(frappe.ValidationError):
				api.list_drafts(**bad)

	# -------------------------------------------------------------- decisions

	def test_approve_then_undo(self):
		name = self.pending_draft()
		frappe.set_user(MANAGER)
		result = api.approve_drafts([name])
		self.assertEqual(result["done"], [name])
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), APPROVED)

		again = api.approve_drafts([name])
		self.assertEqual(again["done"], [])
		self.assertEqual(again["skipped"][0]["name"], name)

		undo = api.undo_decision([name])
		self.assertEqual(undo["done"], [name])
		values = frappe.db.get_value("Collection Draft", name, ["status", "approved_by"], as_dict=True)
		self.assertEqual(values.status, PENDING_APPROVAL)
		self.assertIsNone(values.approved_by)

	def test_undo_refused_once_sending_started(self):
		name = self.pending_draft()
		frappe.db.set_value("Collection Draft", name, "status", "Sending")
		frappe.set_user(MANAGER)
		result = api.undo_decision([name])
		self.assertEqual(result["done"], [])
		self.assertIn("mail server", result["skipped"][0]["reason"])

	def test_executive_cannot_approve_when_settings_say_so(self):
		name = self.pending_draft()
		set_settings(executives_can_approve=0)
		frappe.set_user(EXEC)
		result = api.approve_drafts([name])
		self.assertEqual(result["done"], [])
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), PENDING_APPROVAL)

	def test_reject_needs_a_reason_and_is_recorded(self):
		name = self.pending_draft()
		frappe.set_user(EXEC)
		with self.assertRaises(frappe.ValidationError):
			api.reject_drafts([name], " ")
		result = api.reject_drafts([name], "Customer promised to pay")
		self.assertEqual(result["done"], [name])
		values = frappe.db.get_value("Collection Draft", name, ["status", "rejection_reason"], as_dict=True)
		self.assertEqual(values.status, CANCELLED)
		self.assertEqual(values.rejection_reason, "Customer promised to pay")
		# A rejection cannot be undone.
		self.assertEqual(api.undo_decision([name])["done"], [])

	def test_cancel_and_retry(self):
		name = self.pending_draft()
		frappe.set_user(MANAGER)
		api.approve_drafts([name])
		view = api.cancel_draft(name, "Invoice was credited")
		self.assertEqual(view["status"], CANCELLED)

		frappe.set_user("Administrator")
		other = self.pending_draft()
		frappe.db.set_value("Collection Draft", other, {"status": FAILED, "error": "SMTP 550"})
		frappe.set_user(MANAGER)
		self.assertEqual(api.retry_draft(other)["status"], APPROVED)

	def test_update_and_reset_to_template(self):
		name = self.pending_draft(amount=2500)
		frappe.set_user(EXEC)
		original = api.get_draft(name)
		edited = api.update_draft(
			name,
			subject="Changed subject",
			body=original["body"] + "<p>Thanks for the call.</p>",
			recipients='["accounts@example.com"]',
			cc="[]",
		)
		self.assertEqual(edited["subject"], "Changed subject")
		self.assertTrue(edited["edited_by_hand"])
		self.assertEqual(edited["recipients"], ["accounts@example.com"])

		reset = api.reset_draft_to_template(name)
		self.assertEqual(reset["subject"], original["subject"])
		self.assertEqual(reset["body"], original["body"])
		self.assertFalse(reset["edited_by_hand"])

	def test_approved_draft_cannot_be_edited(self):
		name = self.pending_draft()
		frappe.set_user(MANAGER)
		api.approve_drafts([name])
		with self.assertRaises(frappe.ValidationError):
			api.update_draft(name, subject="x", body="y")

	# -------------------------------------------------------------- dashboard

	def test_dashboard_stats(self):
		self.pending_draft(amount=4000, days=40)
		frappe.set_user(EXEC)
		stats = api.dashboard_stats()
		self.assertGreaterEqual(stats["total_overdue"], 4000)
		self.assertGreaterEqual(stats["overdue_customers"], 1)
		self.assertEqual(len(stats["aging"]), 4)
		self.assertGreaterEqual(stats["aging"][1]["amount"], 4000)
		self.assertGreaterEqual(stats["pending_approval"], 1)
		self.assertEqual(api.list_rules()[0]["stage_name"], "Overdue")
