"""Web app API for the Scans, Activity, Customers, Rules, Templates and Settings screens."""

from unittest.mock import patch

import frappe

from due_nudge import api
from due_nudge.aging import run_scan
from due_nudge.tests.utils import (
	DueNudgeTestCase,
	drafts_for,
	make_customer,
	make_exec_user,
	make_invoice,
	make_rule,
)

EXEC = "dn_screens_exec@example.com"
MANAGER = "dn_screens_manager@example.com"
OUTSIDER = "dn_screens_outsider@example.com"


class ScreensCase(DueNudgeTestCase):
	def setUp(self):
		super().setUp()
		make_exec_user(EXEC)
		make_exec_user(MANAGER, role="Collections Manager")
		make_exec_user(OUTSIDER, role="Blogger")

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()


class TestRuns(ScreensCase):
	def test_runs_list_and_detail(self):
		make_rule("Overdue", 7)
		customer = make_customer()
		make_invoice(customer, amount=1000, days_overdue=10)
		name = run_scan(triggered_by="Manual")
		frappe.set_user(EXEC)
		[row] = [r for r in api.list_runs() if r["name"] == name]
		self.assertEqual(row["status"], "Completed")
		self.assertGreaterEqual(row["invoices_read"], 1)
		self.assertGreaterEqual(row["drafts_created"], 1)
		self.assertNotIn("log", row)
		detail = api.get_run(name)
		self.assertIn("log", detail)
		self.assertIsInstance(detail["errors"], list)

	def test_only_managers_can_start_a_scan(self):
		frappe.set_user(EXEC)
		with self.assertRaises(frappe.PermissionError):
			api.run_scan_now()
		frappe.set_user(MANAGER)
		with patch("frappe.enqueue") as enqueue:
			run = api.run_scan_now()
		self.assertEqual(run["status"], "Queued")
		self.assertEqual(run["triggered_by"], "Manual")
		enqueue.assert_called_once()
		with self.assertRaises(frappe.ValidationError):  # one at a time
			api.run_scan_now()

	def test_outsiders_are_refused(self):
		frappe.set_user(OUTSIDER)
		with self.assertRaises(frappe.PermissionError):
			api.list_runs()
		with self.assertRaises(frappe.PermissionError):
			api.list_activity()


class TestActivity(ScreensCase):
	def test_notes_and_changes_show_with_who_and_what(self):
		rule = make_rule("Overdue", 7)
		customer = make_customer()
		make_invoice(customer, amount=1000, days_overdue=10)
		run_scan()
		[draft] = drafts_for(customer)
		frappe.get_doc("Collection Draft", draft.name).add_comment("Info", "Checked with sales")
		doc = frappe.get_doc("Collection Rule", rule)
		doc.days_offset = 9
		doc.save(ignore_version=False)  # Frappe skips change records in tests otherwise

		frappe.set_user(EXEC)
		entries = api.list_activity()
		note = next(e for e in entries if e["target"] == draft.name and e["action"] == "Note")
		self.assertEqual(note["target_type"], "Reminder")
		self.assertIn("Checked with sales", note["details"])
		change = next(e for e in entries if e["target"] == rule and e["action"] == "Changed")
		self.assertIn("days offset", change["details"])
		self.assertEqual([e["when"] for e in entries], sorted((e["when"] for e in entries), reverse=True))

		only_rules = api.list_activity(target_type="Rule")
		self.assertTrue(only_rules)
		self.assertEqual({e["target_type"] for e in only_rules}, {"Rule"})
		self.assertTrue(all(e["target"] == draft.name for e in api.list_activity(search=draft.name)))


class TestCustomers(ScreensCase):
	def setUp(self):
		super().setUp()
		make_rule("Overdue", 7)

	def test_worklist_rows_add_up_and_sort(self):
		big, small = make_customer(), make_customer()
		make_invoice(big, amount=5000, days_overdue=40)
		make_invoice(big, amount=1000, days_overdue=5)
		make_invoice(small, amount=700, days_overdue=95)
		make_invoice(small, amount=300, days_overdue=-10)  # not due yet
		frappe.set_user(EXEC)
		rows = {r["customer"]: r for r in api.get_worklist()}
		self.assertEqual(rows[big]["overdue_amount"], 6000)
		self.assertEqual(rows[big]["open_invoice_count"], 2)
		self.assertEqual(rows[big]["aging"]["b31_60"], 5000)
		self.assertEqual(rows[big]["aging"]["b0_30"], 1000)
		self.assertEqual(rows[small]["total_outstanding"], 1000)
		self.assertEqual(rows[small]["overdue_amount"], 700)
		self.assertEqual(rows[small]["aging"]["b90_plus"], 700)
		self.assertEqual(rows[small]["oldest_days_overdue"], 95)
		ours = [r["customer"] for r in api.get_worklist(sort="oldest") if r["customer"] in (big, small)]
		self.assertEqual(ours, [small, big])
		self.assertEqual([r["customer"] for r in api.get_worklist(search=small)], [small])

	def test_customer_page_and_profile_edit(self):
		customer = make_customer()
		make_invoice(customer, amount=1200, days_overdue=10)
		run_scan()
		frappe.set_user(EXEC)
		page = api.get_customer_360(customer)
		self.assertEqual(page["row"]["overdue_amount"], 1200)
		self.assertEqual(len(page["invoices"]), 1)
		self.assertEqual(len(page["drafts"]), 1)
		self.assertFalse(page["profile"]["exists"])

		saved = api.save_profile(customer, {"do_not_contact": 1, "tone": "Firm", "notes": "Call first"})
		self.assertTrue(saved["exists"])
		self.assertTrue(saved["do_not_contact"])
		self.assertEqual(saved["tone"], "Firm")
		self.assertTrue(api.get_worklist(search=customer)[0]["do_not_contact"])

		with self.assertRaises(frappe.PermissionError):  # executives cannot change the mode here
			api.save_profile(customer, {"approval_mode": "Manual"})
		with self.assertRaises(frappe.ValidationError):  # opt-in needs its source (profile check)
			api.save_profile(customer, {"whatsapp_consent": "Opted in"})
		frappe.set_user(MANAGER)
		self.assertEqual(api.save_profile(customer, {"approval_mode": "Manual"})["approval_mode"], "Manual")

	def test_contacts_must_belong_to_the_customer(self):
		customer, other = make_customer(), make_customer()
		from due_nudge.tests.utils import make_contact

		contact = make_contact(other, email="someone@example.com")
		frappe.set_user(EXEC)
		with self.assertRaises(frappe.ValidationError):
			api.save_profile(customer, {"collections_contact": contact})

	def test_amounts_are_in_the_company_currency(self):
		customer = make_customer()
		make_invoice(customer, amount=800, days_overdue=12)
		frappe.set_user(EXEC)
		[row] = api.get_worklist(search=customer)
		company = frappe.db.get_value("Sales Invoice", {"customer": customer}, "company")
		self.assertEqual(row["currency"], frappe.db.get_value("Company", company, "default_currency"))
