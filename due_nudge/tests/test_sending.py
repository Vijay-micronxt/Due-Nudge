import frappe
from frappe.utils import add_days, getdate

from due_nudge import aging, sending
from due_nudge.constants import APPROVED, CANCELLED, FAILED, PENDING_APPROVAL, SENDING, SENT
from due_nudge.tests.utils import (
	NOON,
	DueNudgeTestCase,
	approve,
	drafts_for,
	ensure_outgoing_email_account,
	make_customer,
	make_invoice,
	make_rule,
	pay_invoice,
	set_settings,
)


def email_queue_for(draft_name):
	return frappe.get_all(
		"Email Queue",
		filters={"reference_doctype": "Collection Draft", "reference_name": draft_name},
		fields=["name", "status", "error"],
	)


class TestSending(DueNudgeTestCase):
	def setUp(self):
		super().setUp()
		make_rule("+7", 7)

	def approved_draft(self, amount=1000, days_overdue=10, customer=None):
		customer = customer or make_customer()
		si = make_invoice(customer, amount, days_overdue=days_overdue)
		aging.run_scan(triggered_by="Manual")
		name = drafts_for(customer)[0].name
		approve(name)
		return name, si

	def test_dry_run_logs_but_never_sends(self):
		name, _si = self.approved_draft()
		result = sending.send_draft(name, now=NOON)
		self.assertEqual(result.outcome, sending.OUTCOME_DRY_RUN)
		draft = frappe.get_doc("Collection Draft", name)
		self.assertEqual(draft.status, SENT)
		self.assertTrue(draft.is_dry_run)
		self.assertEqual(draft.provider_message_id, sending.DRY_RUN_MESSAGE_ID)
		self.assertIn(draft.subject, draft.sent_payload)
		self.assertEqual(email_queue_for(name), [])
		self.assertEqual(draft.pre_send_outstanding, 1000)

	def test_real_send_goes_to_email_queue(self):
		ensure_outgoing_email_account()
		set_settings(dry_run=0)
		name, _si = self.approved_draft()
		result = sending.send_draft(name, now=NOON)
		self.assertEqual(
			result.outcome, sending.OUTCOME_QUEUED, frappe.db.get_value("Collection Draft", name, "error")
		)
		draft = frappe.get_doc("Collection Draft", name)
		# Queued is not sent: the draft waits in Sending for the mail server (To-Do 6).
		self.assertEqual(draft.status, SENDING)
		self.assertFalse(draft.is_dry_run)
		queue = email_queue_for(name)
		self.assertEqual(len(queue), 1)
		self.assertEqual(draft.provider_message_id, queue[0].name)
		self.assertEqual(draft.sent_to, draft.recipients)

	def test_unapproved_draft_is_not_sent(self):
		customer = make_customer()
		make_invoice(customer, 1000, days_overdue=10)
		aging.run_scan(triggered_by="Manual")
		name = drafts_for(customer)[0].name
		result = sending.send_draft(name, now=NOON)
		self.assertEqual(result.outcome, sending.OUTCOME_SKIPPED)
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), PENDING_APPROVAL)

	def test_pre_send_check_cancels_when_paid(self):
		name, si = self.approved_draft()
		pay_invoice(si.name)
		result = sending.send_draft(name, now=NOON)
		self.assertEqual(result.outcome, sending.OUTCOME_CANCELLED)
		draft = frappe.get_doc("Collection Draft", name)
		self.assertEqual(draft.status, CANCELLED)
		self.assertEqual(draft.pre_send_outstanding, 0)
		self.assertEqual(email_queue_for(name), [])

	def test_pre_send_partial_payment_refreshes_and_sends(self):
		# D1: message not edited by hand -> re-rendered with new amounts and sent.
		customer = make_customer()
		si1 = make_invoice(customer, 1000, days_overdue=10)
		si2 = make_invoice(customer, 400, days_overdue=8)
		aging.run_scan(triggered_by="Manual")
		name = drafts_for(customer)[0].name
		approve(name)
		pay_invoice(si2.name)  # fully paid -> dropped
		pay_invoice(si1.name, 300)  # partially paid -> refreshed

		result = sending.send_draft(name, now=NOON)
		self.assertEqual(result.outcome, sending.OUTCOME_DRY_RUN)
		draft = frappe.get_doc("Collection Draft", name)
		self.assertEqual(draft.status, SENT)
		self.assertEqual([r.sales_invoice for r in draft.invoices], [si1.name])
		self.assertEqual(draft.total_outstanding, 700)
		self.assertNotIn(si2.name, draft.body)
		self.assertIn("700", draft.subject)
		payload = sending.payload_of(name)
		self.assertEqual(payload["invoices"], [si1.name])
		self.assertEqual(payload["total_outstanding"], 700)
		self.assertEqual(draft.approved_by, "Administrator")

	def test_pre_send_change_with_hand_edit_needs_reapproval(self):
		customer = make_customer()
		si = make_invoice(customer, 1000, days_overdue=10)
		aging.run_scan(triggered_by="Manual")
		name = drafts_for(customer)[0].name
		doc = frappe.get_doc("Collection Draft", name)
		doc.body = doc.body.replace("Thank you", "Thanks a lot")
		doc.save()
		approve(name)
		pay_invoice(si.name, 300)

		result = sending.send_draft(name, now=NOON)
		self.assertEqual(result.outcome, sending.OUTCOME_REAPPROVAL)
		draft = frappe.get_doc("Collection Draft", name)
		self.assertEqual(draft.status, PENDING_APPROVAL)
		self.assertEqual(draft.total_outstanding, 700)
		self.assertIn("Thanks a lot", draft.body)  # hand edit kept, not re-rendered
		self.assertIsNone(draft.approved_by)

	def test_pre_send_check_per_instalment(self):
		customer = make_customer()
		si = make_invoice(customer, 1000, instalments=[(50, 10), (50, -20)])
		aging.run_scan(triggered_by="Manual")
		name = drafts_for(customer)[0].name
		approve(name)
		pay_invoice(si.name, 200)  # reduces the overdue first instalment to 300

		self.assertEqual(sending.send_draft(name, now=NOON).outcome, sending.OUTCOME_DRY_RUN)
		draft = frappe.get_doc("Collection Draft", name)
		self.assertEqual(draft.total_outstanding, 300)
		self.assertEqual(draft.invoices[0].outstanding_amount, 300)

	def test_paid_instalment_cancels_draft_while_invoice_still_open(self):
		customer = make_customer()
		si = make_invoice(customer, 1000, instalments=[(50, 10), (50, -20)])
		aging.run_scan(triggered_by="Manual")
		name = drafts_for(customer)[0].name
		approve(name)
		pay_invoice(si.name, 500)
		self.assertEqual(sending.send_draft(name, now=NOON).outcome, sending.OUTCOME_CANCELLED)
		self.assertGreater(frappe.db.get_value("Sales Invoice", si.name, "outstanding_amount"), 0)

	def test_send_is_idempotent(self):
		ensure_outgoing_email_account()
		set_settings(dry_run=0)
		name, _si = self.approved_draft()
		self.assertEqual(sending.send_draft(name, now=NOON).outcome, sending.OUTCOME_QUEUED)
		self.assertEqual(sending.send_draft(name, now=NOON).outcome, sending.OUTCOME_SKIPPED)
		self.assertEqual(sending.process_send_queue(), {})
		self.assertEqual(len(email_queue_for(name)), 1)

	def test_reconcile_fails_sending_draft_with_nothing_queued(self):
		name, _si = self.approved_draft()
		frappe.db.set_value("Collection Draft", name, {"status": "Sending"}, update_modified=False)
		frappe.db.set_value(
			"Collection Draft", name, "modified", add_days(getdate(), -1), update_modified=False
		)
		self.assertEqual(sending.reconcile_email_status()[FAILED], 1)
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), FAILED)

	def _queued_draft(self):
		ensure_outgoing_email_account()
		set_settings(dry_run=0)
		name, _si = self.approved_draft()
		self.assertEqual(sending.send_draft(name, now=NOON).outcome, sending.OUTCOME_QUEUED)
		return name, email_queue_for(name)[0].name

	def test_reconcile_marks_sent_when_mail_server_accepts(self):
		name, queue = self._queued_draft()
		self.assertEqual(sending.reconcile_email_status(), {SENT: 0, FAILED: 0})
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), SENDING)
		frappe.db.set_value("Email Queue", queue, "status", "Sent")
		sending.reconcile_email_status()
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), SENT)
		self.assertEqual(
			frappe.get_all("Collection Reminder", filters={"draft": name}, pluck="status"), ["Sent"]
		)

	def test_reconcile_fails_draft_when_mail_fails(self):
		# TC-061: simulated mail failure.
		name, queue = self._queued_draft()
		frappe.db.set_value("Email Queue", queue, {"status": "Error", "error": "550 mailbox unavailable"})
		sending.reconcile_email_status()
		draft = frappe.get_doc("Collection Draft", name)
		self.assertEqual(draft.status, FAILED)
		self.assertIn("550 mailbox unavailable", draft.error)
		self.assertEqual(
			frappe.get_all("Collection Reminder", filters={"draft": name}, pluck="status"), ["Failed"]
		)

	def test_unsubscribed_recipient_fails_without_queueing(self):
		ensure_outgoing_email_account()
		set_settings(dry_run=0)
		name, _si = self.approved_draft()
		email = frappe.db.get_value("Collection Draft", name, "recipients")
		frappe.get_doc({"doctype": "Email Unsubscribe", "email": email, "global_unsubscribe": 1}).insert(
			ignore_permissions=True
		)
		self.assertEqual(sending.send_draft(name, now=NOON).outcome, sending.OUTCOME_FAILED)
		draft = frappe.get_doc("Collection Draft", name)
		self.assertEqual(draft.status, FAILED)
		self.assertIn("unsubscribed", draft.status_reason)
		self.assertEqual(email_queue_for(name), [])

	def test_queued_email_counts_toward_daily_cap(self):
		set_settings(daily_cap_per_customer=1)
		customer = make_customer()
		self._send_one_queued(customer)
		make_invoice(customer, 500, days_overdue=40)
		make_rule("+30", 30)
		aging.run_scan(triggered_by="Manual")
		second = drafts_for(customer, status=PENDING_APPROVAL)[0].name
		approve(second)
		self.assertEqual(sending.send_draft(second, now=NOON).outcome, sending.OUTCOME_DEFERRED)

	def _send_one_queued(self, customer):
		ensure_outgoing_email_account()
		set_settings(dry_run=0)
		name, _si = self.approved_draft(customer=customer)
		self.assertEqual(sending.send_draft(name, now=NOON).outcome, sending.OUTCOME_QUEUED)

	def test_hand_edited_recipients_are_kept_at_send_time(self):
		customer = make_customer()
		make_invoice(customer, 1000, days_overdue=10)
		aging.run_scan(triggered_by="Manual")
		name = drafts_for(customer)[0].name
		doc = frappe.get_doc("Collection Draft", name)
		doc.recipients = "accounts@example.com"
		doc.save()
		self.assertTrue(doc.recipients_edited)
		approve(name)
		sending.send_draft(name, now=NOON)
		self.assertEqual(sending.payload_of(name)["recipients"], ["accounts@example.com"])
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "sent_to"), "accounts@example.com")

	def test_email_removed_after_approval_fails(self):
		name, _si = self.approved_draft()
		customer = frappe.db.get_value("Collection Draft", name, "customer")
		contact = frappe.db.get_value("Customer", customer, "customer_primary_contact")
		c = frappe.get_doc("Contact", contact)
		c.set("email_ids", [])
		c.save()
		result = sending.send_draft(name, now=NOON)
		self.assertEqual(result.outcome, sending.OUTCOME_FAILED)
		self.assertIn("no usable email", frappe.db.get_value("Collection Draft", name, "error"))

	def test_kill_switch_blocks_send(self):
		name, _si = self.approved_draft()
		set_settings(kill_switch=1)
		result = sending.send_draft(name, now=NOON)
		self.assertEqual(result.outcome, sending.OUTCOME_DEFERRED)
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), APPROVED)

	def test_quiet_hours_defer(self):
		name, _si = self.approved_draft()
		set_settings(quiet_hours_start="11:00:00", quiet_hours_end="13:00:00")
		result = sending.send_draft(name, now=NOON)
		self.assertEqual(result.outcome, sending.OUTCOME_DEFERRED)
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), APPROVED)

	def test_daily_cap(self):
		customer = make_customer()
		name1, _ = self.approved_draft(customer=customer)
		self.assertEqual(sending.send_draft(name1, now=NOON).outcome, sending.OUTCOME_DRY_RUN)

		# A second approved draft for the same customer on the same day waits.
		make_rule("+30", 30)
		make_invoice(customer, 200, days_overdue=40)
		aging.run_scan(triggered_by="Manual")
		name2 = drafts_for(customer, status=PENDING_APPROVAL)[0].name
		approve(name2)
		result = sending.send_draft(name2, now=NOON)
		self.assertEqual(result.outcome, sending.OUTCOME_DEFERRED)
		self.assertIn("Daily cap", result.reason)

	def test_do_not_contact_after_approval_cancels(self):
		name, _si = self.approved_draft()
		customer = frappe.db.get_value("Collection Draft", name, "customer")
		frappe.get_doc(
			{"doctype": "Customer Collection Profile", "customer": customer, "do_not_contact": 1}
		).insert()
		result = sending.send_draft(name, now=NOON)
		self.assertEqual(result.outcome, sending.OUTCOME_CANCELLED)

	def test_send_failure_marks_failed(self):
		# No outgoing email account on the site: frappe.sendmail raises; the draft must be Failed.
		frappe.db.set_value("Email Account", {"default_outgoing": 1}, "default_outgoing", 0)
		frappe.db.set_value("Email Account", {"enable_outgoing": 1}, "enable_outgoing", 0)
		set_settings(dry_run=0)
		name, _si = self.approved_draft()
		result = sending.send_draft(name, now=NOON)
		self.assertEqual(result.outcome, sending.OUTCOME_FAILED)
		draft = frappe.get_doc("Collection Draft", name)
		self.assertEqual(draft.status, FAILED)
		self.assertTrue(draft.error)
		self.assertTrue(draft.sent_payload)

	def test_kill_switch_halts_queued_emails(self):
		ensure_outgoing_email_account()
		set_settings(dry_run=0)
		name, _si = self.approved_draft()
		sending.send_draft(name, now=NOON)
		self.assertEqual(email_queue_for(name)[0].status, "Not Sent")

		settings = frappe.get_single("Collection Settings")
		settings.kill_switch = 1
		settings.save()
		queue = email_queue_for(name)[0]
		self.assertEqual(queue.status, "Error")
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), FAILED)

	def test_process_send_queue(self):
		name, _si = self.approved_draft()
		results = sending.process_send_queue()
		# Real clock may fall in quiet hours; with none configured, it sends (dry run).
		self.assertEqual(results.get(sending.OUTCOME_DRY_RUN), 1)
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), SENT)

	def test_expire_stale_drafts(self):
		from due_nudge.drafts import expire_stale_drafts

		customer = make_customer()
		make_invoice(customer, 1000, days_overdue=10)
		aging.run_scan(triggered_by="Manual")
		name = drafts_for(customer)[0].name
		self.assertEqual(expire_stale_drafts(now=add_days(getdate(), 1)), 0)
		self.assertGreaterEqual(expire_stale_drafts(now=add_days(getdate(), 8)), 1)
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), "Expired")

	def test_process_send_queue_stops_at_its_budget(self):
		set_settings(daily_cap_per_customer=0)
		first, _ = self.approved_draft()
		second, _ = self.approved_draft()
		self.assertEqual(sending.process_send_queue(limit=1), {sending.OUTCOME_DRY_RUN: 1})
		self.assertEqual(frappe.db.get_value("Collection Draft", second, "status"), APPROVED)
		self.assertEqual(sending.process_send_queue(time_budget=-1), {})
		self.assertEqual(sending.process_send_queue(), {sending.OUTCOME_DRY_RUN: 1})
		self.assertEqual(frappe.db.get_value("Collection Draft", first, "status"), SENT)
