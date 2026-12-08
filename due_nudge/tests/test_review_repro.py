"""Reproductions of the external review findings (8 Dec 2026).

Each test asserts the behaviour the review asks for, so it fails until the item is fixed.
These become the regression tests for the rework. Until an item is fixed its test is marked
@unittest.expectedFailure; the fix removes the marker.
"""

import unittest

import frappe
from frappe.utils import add_days, getdate, nowdate

from due_nudge import approval, drafts
from due_nudge.aging import run_scan
from due_nudge.constants import FAILED, SENT
from due_nudge.sending import send_draft
from due_nudge.tests.utils import (
	NOON,
	DueNudgeTestCase,
	approve,
	drafts_for,
	ensure_customer_group,
	ensure_outgoing_email_account,
	get_company,
	make_customer,
	make_exec_user,
	make_invoice,
	make_rule,
	pay_invoice,
	set_settings,
)

TODAY = getdate(nowdate())


def mark_sent(name, dry_run=0):
	drafts.set_system_status(name, SENT, "test", is_dry_run=dry_run, sent_on=frappe.utils.now_datetime())


def make_advance(customer, amount):
	company = get_company()
	receivable, cash = frappe.get_cached_value(
		"Company", company, ["default_receivable_account", "default_cash_account"]
	)
	pe = frappe.get_doc(
		{
			"doctype": "Payment Entry",
			"payment_type": "Receive",
			"company": company,
			"posting_date": nowdate(),
			"party_type": "Customer",
			"party": customer,
			"paid_from": receivable,
			"paid_to": cash,
			"paid_amount": amount,
			"received_amount": amount,
			"source_exchange_rate": 1,
			"target_exchange_rate": 1,
			"reference_no": "DN-ADV",
			"reference_date": nowdate(),
		}
	)
	pe.insert(ignore_permissions=True)
	pe.submit()
	return pe


class TestReminderRecordRepro(DueNudgeTestCase):
	@unittest.expectedFailure
	def test_todo01_new_invoice_after_final_is_reminded(self):
		make_rule("Overdue 7", 7)
		make_rule("Final", 30)
		c = make_customer()
		make_invoice(c, 1000, days_overdue=100)
		run_scan(as_of=add_days(TODAY, -40))
		(first,) = drafts_for(c)
		self.assertEqual(first.stage, "Final")
		mark_sent(first.name)
		big = make_invoice(c, 500000, days_overdue=60)
		run_scan()
		later = [d for d in drafts_for(c) if d.name != first.name]
		self.assertTrue(later, "a new 500,000 invoice at 60 days got no reminder")
		rows = frappe.get_all(
			"Collection Draft Invoice", filters={"parent": later[0].name}, pluck="sales_invoice"
		)
		self.assertIn(big.name, rows)

	@unittest.expectedFailure
	def test_todo02_paid_line_does_not_rechase_other_line_at_same_stage(self):
		make_rule("Overdue 7", 7)
		make_rule("Overdue 15", 15)
		c = make_customer()
		a = make_invoice(c, 1000, days_overdue=10)
		make_invoice(c, 2000, days_overdue=8)
		run_scan()
		(first,) = drafts_for(c)
		self.assertEqual(first.stage, "Overdue 7")
		mark_sent(first.name)
		pay_invoice(a.name)
		run_scan(as_of=add_days(TODAY, 1))
		self.assertEqual(len(drafts_for(c)), 1, "invoice B was reminded again at Overdue 7")

	@unittest.expectedFailure
	def test_todo03_failed_email_is_not_redrafted(self):
		make_rule("Overdue 7", 7)
		c = make_customer()
		make_invoice(c, 1000, days_overdue=10)
		run_scan()
		(first,) = drafts_for(c)
		drafts.set_system_status(first.name, FAILED, "smtp down", error="smtp down")
		run_scan()
		self.assertEqual(len(drafts_for(c)), 1, "a failed draft was followed by a second draft")

	@unittest.expectedFailure
	def test_todo11_dry_run_send_does_not_count(self):
		make_rule("Final", 30)
		c = make_customer()
		make_invoice(c, 1000, days_overdue=40)
		run_scan()
		(first,) = drafts_for(c)
		mark_sent(first.name, dry_run=1)
		set_settings(dry_run=0)
		run_scan()
		self.assertEqual(len(drafts_for(c)), 2, "real Final was not created after a dry-run Final")

	@unittest.expectedFailure
	def test_todo12_stage_repicked_after_refresh(self):
		make_rule("Due", 0)
		make_rule("Overdue 7", 7)
		make_rule("Final", 30)
		c = make_customer()
		old = make_invoice(c, 1000, days_overdue=40)
		make_invoice(c, 2000, days_overdue=3)
		run_scan()
		(d,) = drafts_for(c)
		self.assertEqual(d.stage, "Final")
		approve(d.name)
		pay_invoice(old.name)
		send_draft(d.name, now=NOON)
		doc = frappe.get_doc("Collection Draft", d.name)
		self.assertEqual(doc.status, SENT)
		self.assertNotEqual(
			doc.stage, "Final", "message still sent as Final after the 40-day invoice was paid"
		)

	@unittest.expectedFailure
	def test_d3_general_rules_apply_to_group_with_own_rules(self):
		group = ensure_customer_group("_DN Own Rules")
		make_rule("Overdue 15", 15)
		make_rule("Group Overdue 10", 10, group=group)
		c = make_customer(group=group)
		make_invoice(c, 1000, days_overdue=20)
		run_scan()
		(d,) = drafts_for(c)
		self.assertEqual(d.stage, "Overdue 15")


class TestSettledMoneyRepro(DueNudgeTestCase):
	@unittest.expectedFailure
	def test_todo04_credit_note_settles_invoice(self):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		make_rule("Overdue 7", 7)
		c = make_customer()
		si = make_invoice(c, 1000, days_overdue=10)
		cn = make_sales_return(si.name)
		cn.insert(ignore_permissions=True)
		cn.submit()
		run_scan()
		self.assertEqual(drafts_for(c), [], "an invoice fully returned by a credit note was chased")

	@unittest.expectedFailure
	def test_todo04_unlinked_advance_reduces_amount(self):
		make_rule("Overdue 7", 7)
		c = make_customer()
		make_invoice(c, 1000, days_overdue=10)
		make_advance(c, 400)
		run_scan()
		(d,) = drafts_for(c)
		self.assertEqual(d.total_outstanding, 600)


class TestProfileRenameRepro(DueNudgeTestCase):
	@unittest.expectedFailure
	def test_todo05_do_not_contact_survives_rename(self):
		make_rule("Overdue 7", 7)
		c = make_customer()
		frappe.get_doc({"doctype": "Customer Collection Profile", "customer": c, "do_not_contact": 1}).insert(
			ignore_permissions=True
		)
		make_invoice(c, 1000, days_overdue=10)
		new = frappe.rename_doc("Customer", c, f"{c} Renamed", force=True)
		run_scan()
		self.assertEqual(drafts_for(new), [], "do-not-contact lost after the Customer was renamed")


class TestSendingRepro(DueNudgeTestCase):
	def _approved_draft(self):
		make_rule("Overdue 7", 7)
		c = make_customer(email="old@example.com")
		make_invoice(c, 1000, days_overdue=10)
		run_scan()
		(d,) = drafts_for(c)
		approve(d.name)
		return c, d.name

	@unittest.expectedFailure
	def test_todo06_queued_email_is_not_shown_as_sent(self):
		ensure_outgoing_email_account()
		set_settings(dry_run=0)
		_c, name = self._approved_draft()
		send_draft(name, now=NOON)
		self.assertNotEqual(
			frappe.db.get_value("Collection Draft", name, "status"),
			SENT,
			"draft shown as Sent while the email is only queued",
		)

	@unittest.expectedFailure
	def test_todo07_recipient_reread_at_send_time(self):
		c, name = self._approved_draft()
		contact = frappe.get_doc("Contact", frappe.db.get_value("Customer", c, "customer_primary_contact"))
		contact.email_ids[0].email_id = "new@example.com"
		contact.save(ignore_permissions=True)
		send_draft(name, now=NOON)
		payload = frappe.parse_json(frappe.db.get_value("Collection Draft", name, "sent_payload"))
		self.assertEqual(payload["recipients"], ["new@example.com"])

	@unittest.expectedFailure
	def test_todo39_kill_switch_does_not_touch_sent_note(self):
		_c, name = self._approved_draft()
		send_draft(name, now=NOON)
		before = frappe.db.get_value("Collection Draft", name, "status_reason")
		set_settings(kill_switch=1)
		send_draft(name, now=NOON)
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status_reason"), before)


class TestRecordsAndApprovalRepro(DueNudgeTestCase):
	def _draft(self):
		make_rule("Overdue 7", 7)
		c = make_customer()
		make_invoice(c, 1000, days_overdue=10)
		run_scan()
		return drafts_for(c)[0].name

	@unittest.expectedFailure
	def test_todo08_sent_draft_cannot_be_changed(self):
		name = self._draft()
		mark_sent(name)
		frappe.set_user(make_exec_user("dn.review.mgr@example.com", "Collections Manager"))
		doc = frappe.get_doc("Collection Draft", name)
		doc.total_outstanding = 1
		with self.assertRaises(frappe.ValidationError):
			doc.save()

	@unittest.expectedFailure
	def test_todo08_sent_draft_cannot_be_deleted(self):
		name = self._draft()
		mark_sent(name)
		frappe.set_user(make_exec_user("dn.review.mgr@example.com", "Collections Manager"))
		with self.assertRaises(frappe.PermissionError):
			frappe.delete_doc("Collection Draft", name)

	@unittest.expectedFailure
	def test_todo09_edit_and_approve_in_one_save_is_blocked(self):
		set_settings(block_self_approval_of_edits=1)
		name = self._draft()
		frappe.set_user(make_exec_user("dn.review.exec@example.com"))
		doc = frappe.get_doc("Collection Draft", name)
		doc.body = "<p>changed</p>"
		doc.status = "Approved"
		with self.assertRaises(frappe.PermissionError):
			doc.save()

	@unittest.expectedFailure
	def test_todo13_blank_rule_group_stays_blank(self):
		group = ensure_customer_group("_DN Default Leaf")
		old = frappe.defaults.get_global_default("customer_group")
		frappe.defaults.set_global_default("customer_group", group)
		try:
			rule = frappe.get_doc("Collection Rule", make_rule("Overdue 7", 7))
		finally:
			frappe.defaults.set_global_default("customer_group", old)
		self.assertFalse(rule.customer_group, f"blank group was filled with {rule.customer_group}")

	@unittest.expectedFailure
	def test_todo14_collections_roles_can_read_erpnext_records(self):
		user = make_exec_user("dn.review.only.exec@example.com")
		for doctype in ("Customer", "Customer Group", "Holiday List", "Sales Invoice", "Contact"):
			self.assertTrue(frappe.has_permission(doctype, "read", user=user), doctype)
		self.assertTrue(frappe.has_permission("Customer Collection Profile", "create", user=user))

	@unittest.expectedFailure
	def test_todo15_migrate_does_not_restore_removed_approval(self):
		from due_nudge.setup.install import ensure_workflow

		wf = frappe.get_doc("Workflow", "Collection Draft Approval")
		wf.transitions = [
			t for t in wf.transitions if not (t.action == "Approve" and t.allowed == "Collections Executive")
		]
		wf.save(ignore_permissions=True)
		ensure_workflow()
		wf.reload()
		self.assertFalse(
			[t for t in wf.transitions if t.action == "Approve" and t.allowed == "Collections Executive"]
		)

	@unittest.expectedFailure
	def test_todo17_wrong_field_in_invoice_loop_is_an_error(self):
		tpl = frappe.get_doc(
			{
				"doctype": "Email Template",
				"name": "_DN Loop Typo",
				"subject": "Reminder",
				"use_html": 1,
				"response_html": "{% for i in invoices %}{{ i.amount_due }}{% endfor %}",
			}
		).insert(ignore_permissions=True)
		with self.assertRaises(drafts.TemplateVariableError):
			drafts.validate_template(tpl.name)

	@unittest.expectedFailure
	def test_todo37_daily_scan_in_long_queue(self):
		events = frappe.get_hooks("scheduler_events")
		self.assertIn("due_nudge.aging.scheduled_scan", events.get("daily_long", []))

	@unittest.expectedFailure
	def test_todo38_bulk_reject_from_list(self):
		name = self._draft()
		from unittest.mock import patch

		from frappe.model.workflow import bulk_workflow_approval

		# Frappe's bulk action commits or rolls back the whole transaction; keep the test isolated.
		with patch.object(frappe.db, "commit"), patch.object(frappe.db, "rollback"):
			bulk_workflow_approval(frappe.as_json([name]), "Collection Draft", "Reject")
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), "Cancelled")

	@unittest.expectedFailure
	def test_todo40_threshold_knows_currency(self):
		import inspect

		self.assertIn("currency", inspect.signature(approval.decide).parameters)

	@unittest.expectedFailure
	def test_d6_setting_for_executive_approval(self):
		self.assertTrue(frappe.get_meta("Collection Settings").has_field("executives_can_approve"))
