"""Web app API for the Scans, Activity, Customers, Rules, Templates and Settings screens."""

from unittest.mock import patch

import frappe

from due_nudge import api
from due_nudge.aging import run_scan
from due_nudge.constants import DEFAULT_EMAIL_TEMPLATE
from due_nudge.tests.utils import (
	DueNudgeTestCase,
	drafts_for,
	make_customer,
	make_exec_user,
	make_invoice,
	make_rule,
	set_settings,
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


class TestRulesAndTemplates(ScreensCase):
	def test_managers_save_rules_with_the_rule_checks(self):
		frappe.set_user(EXEC)
		with self.assertRaises(frappe.PermissionError):
			api.save_rule({"stage_name": "Web step", "days_offset": 21, "channel": "Email"})
		frappe.set_user(MANAGER)
		with self.assertRaises(frappe.ValidationError):  # email rules need a template
			api.save_rule({"stage_name": "Web step", "days_offset": 21, "channel": "Email", "priority": 77})
		saved = api.save_rule(
			{
				"stage_name": "Web step",
				"days_offset": 21,
				"channel": "Email",
				"email_template": DEFAULT_EMAIL_TEMPLATE,
				"priority": 77,
				"enabled": True,
			}
		)
		self.assertEqual(saved["days_offset"], 21)
		updated = api.save_rule({**saved, "days_offset": 22})
		self.assertEqual(updated["name"], saved["name"])
		self.assertEqual(updated["days_offset"], 22)
		self.assertEqual(api.delete_rule(saved["name"]), {"deleted": saved["name"]})

	def test_rules_with_reminders_are_kept(self):
		rule = make_rule("Overdue", 7)
		customer = make_customer()
		make_invoice(customer, amount=1000, days_overdue=10)
		run_scan()
		frappe.set_user(MANAGER)
		with self.assertRaises(frappe.ValidationError):
			api.delete_rule(rule)

	def test_preview_counts_what_the_rule_would_pick(self):
		make_rule("Overdue", 7)
		customer = make_customer()
		make_invoice(customer, amount=1000, days_overdue=40)
		frappe.set_user(EXEC)
		preview = api.preview_rule_matches(
			{
				"stage_name": "Late",
				"days_offset": 30,
				"channel": "Email",
				"email_template": DEFAULT_EMAIL_TEMPLATE,
				"priority": 3,
				"enabled": 1,
			}
		)
		self.assertGreaterEqual(preview["invoices"], 1)
		# A step later than every open invoice picks nothing.
		none = api.preview_rule_matches(
			{
				"stage_name": "Never",
				"days_offset": 3000,
				"channel": "Email",
				"email_template": DEFAULT_EMAIL_TEMPLATE,
			}
		)
		self.assertEqual(none["invoices"], 0)

	def test_template_check_preview_and_save_permissions(self):
		make_rule("Overdue", 7)
		customer = make_customer()
		make_invoice(customer, amount=1234, days_overdue=10)
		frappe.set_user(EXEC)
		listed = api.list_templates()
		self.assertIn(DEFAULT_EMAIL_TEMPLATE, [t["name"] for t in listed["templates"]])
		self.assertIn("customer_name", listed["allowed_variables"])

		bad = api.validate_template({"name": "_DN Web Tpl", "subject": "Hi {{ nobody }}", "body": "x"})
		self.assertFalse(bad["valid"])
		self.assertIn("nobody", bad["errors"][0])
		good = api.validate_template(
			{"name": "_DN Web Tpl", "subject": "Dear {{ customer_name }}", "body": "{{ invoice_table }}"}
		)
		self.assertTrue(good["valid"], good)

		preview = api.preview_template(
			{
				"name": "_DN Web Tpl",
				"subject": "Dear {{ customer_name }}",
				"body": "{{ total_outstanding_formatted }}",
			},
			customer=customer,
		)
		self.assertIn("1,234", preview["body"])
		self.assertNotIn("{{", preview["subject"])

		# Executives (and Collections Managers) cannot write Email Templates in ERPNext.
		with self.assertRaises(frappe.PermissionError):
			api.save_template({"name": "_DN Web Tpl", "subject": "Dear {{ customer_name }}", "body": "x"})
		frappe.set_user("Administrator")
		with self.assertRaises(frappe.ValidationError):  # checked before saving
			api.save_template({"name": "_DN Web Tpl", "subject": "{{ nope }}", "body": "x"})
		saved = api.save_template({"name": "_DN Web Tpl", "subject": "Dear {{ customer_name }}", "body": "x"})
		self.assertEqual(saved["name"], "_DN Web Tpl")


class TestSettings(ScreensCase):
	def test_only_managers_read_options_and_save(self):
		frappe.set_user(EXEC)
		with self.assertRaises(frappe.PermissionError):
			api.settings_options()
		with self.assertRaises(frappe.PermissionError):
			api.save_settings({"daily_cap_per_customer": 3})
		frappe.set_user(MANAGER)
		options = api.settings_options()
		self.assertIn("Manual", options["approval_modes"])
		self.assertIn("INR", options["currencies"])

	def test_save_settings_maps_fields_and_keeps_kill_switch(self):
		set_settings(kill_switch=1, dry_run=1)
		frappe.set_user(MANAGER)
		view = api.get_settings()
		saved = api.save_settings(
			{
				"modified": view["modified"],
				"daily_cap_per_customer": 2,
				"quiet_hours_start": "21:30",
				"quiet_hours_end": "8:00",
				"executive_can_approve": False,
				"block_self_approval": True,
				"draft_expiry_days": 5,
				"kill_switch": False,
				"currency_limits": [
					{"currency": "INR", "minimum_outstanding": 100, "high_value_threshold": 50000},
					{"currency": ""},
				],
			}
		)
		self.assertEqual(saved["daily_cap_per_customer"], 2)
		self.assertEqual(saved["quiet_hours_start"], "21:30")
		self.assertEqual(saved["quiet_hours_end"], "08:00")
		self.assertFalse(saved["executive_can_approve"])
		self.assertTrue(saved["block_self_approval"])
		self.assertEqual(saved["draft_expiry_days"], 5)
		self.assertTrue(saved["kill_switch"], "the kill switch has its own method")
		self.assertTrue(saved["dry_run"])
		[limit] = saved["currency_limits"]
		self.assertEqual(limit["currency"], "INR")
		self.assertEqual(limit["high_value_threshold"], 50000)
		self.assertEqual(limit["auto_send_max_amount"], 0)

	def test_controller_checks_and_stale_saves_are_refused(self):
		frappe.set_user(MANAGER)
		view = api.get_settings()
		with self.assertRaises(frappe.ValidationError):
			api.save_settings({"quiet_hours_start": "25:00"})
		with self.assertRaises(frappe.ValidationError):
			api.save_settings({"quiet_hours_start": "20:00", "quiet_hours_end": ""})
		with self.assertRaises(frappe.ValidationError):
			api.save_settings({"daily_cap_per_customer": -1})
		api.save_settings({"modified": view["modified"], "daily_cap_per_customer": 4})
		with self.assertRaises(frappe.TimestampMismatchError):
			api.save_settings({"modified": view["modified"], "daily_cap_per_customer": 5})
		self.assertEqual(api.get_settings()["daily_cap_per_customer"], 4)

	def test_quiet_hours_read_back_as_hh_mm(self):
		set_settings(quiet_hours_start="9:05:00", quiet_hours_end="21:00:00")
		frappe.set_user(MANAGER)
		view = api.get_settings()
		self.assertEqual((view["quiet_hours_start"], view["quiet_hours_end"]), ("09:05", "21:00"))
		frappe.set_user("Administrator")
		set_settings(quiet_hours_start="0:00:00", quiet_hours_end="0:00:00")
		frappe.set_user(MANAGER)
		view = api.get_settings()
		self.assertEqual((view["quiet_hours_start"], view["quiet_hours_end"]), ("", ""))
		# Saving the form as shown keeps "no quiet hours".
		saved = api.save_settings(view)
		self.assertEqual((saved["quiet_hours_start"], saved["quiet_hours_end"]), ("", ""))
