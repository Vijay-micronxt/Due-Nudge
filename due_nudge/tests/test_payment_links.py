"""Phase 3: payment links (ERPNext Payment Request per invoice) in emails, WhatsApp and the pay page.

No network: the gateway is a fake controller that hands out example URLs and records
the Integration Request a real gateway (Razorpay) would make for its checkout page.
"""

from __future__ import annotations

import unittest
from typing import ClassVar
from unittest.mock import patch

import frappe
from frappe.utils import add_days, now_datetime

from due_nudge import aging, payments, sending
from due_nudge.constants import CANCELLED, SENT
from due_nudge.tests.utils import (
	NOON,
	DueNudgeTestCase,
	approve,
	drafts_for,
	enable_whatsapp,
	get_company,
	make_customer,
	make_invoice,
	make_rule,
	make_whatsapp_rule,
	make_whatsapp_template,
	pay_invoice,
	set_settings,
	set_whatsapp_consent,
)

GATEWAY = "_DN Test Gateway"
PR_MODULE = "erpnext.accounts.doctype.payment_request.payment_request"


class FakeGateway:
	"""Stands in for payments.utils.get_payment_gateway_controller(...)."""

	fail = False
	calls: ClassVar[list[dict]] = []

	def validate_transaction_currency(self, currency):
		pass

	def get_payment_url(self, **kwargs):
		if FakeGateway.fail:
			raise Exception("Gateway is down")
		FakeGateway.calls.append(kwargs)
		ireq = frappe.get_doc(
			{
				"doctype": "Integration Request",
				"integration_request_service": GATEWAY,
				"reference_doctype": "Payment Request",
				"reference_docname": kwargs["reference_docname"],
				"status": "Queued",
				"data": frappe.as_json({"amount": kwargs["amount"]}),
			}
		).insert(ignore_permissions=True)
		return f"https://pay.example.test/checkout?token={ireq.name}"


def ensure_gateway_account() -> str:
	if not frappe.db.exists("Payment Gateway", GATEWAY):
		frappe.get_doc({"doctype": "Payment Gateway", "gateway": GATEWAY}).insert(ignore_permissions=True)
	company = get_company()
	currency = frappe.get_cached_value("Company", company, "default_currency")
	name = frappe.db.get_value("Payment Gateway Account", {"payment_gateway": GATEWAY, "currency": currency})
	if name:
		return name
	account = frappe.get_cached_value("Company", company, "default_cash_account")
	return (
		frappe.get_doc(
			{
				"doctype": "Payment Gateway Account",
				"payment_gateway": GATEWAY,
				"payment_account": account,
				"currency": currency,
			}
		)
		.insert(ignore_permissions=True)
		.name
	)


class PaymentLinkCase(DueNudgeTestCase):
	@classmethod
	def setUpClass(cls):
		if not frappe.db.exists("DocType", "Payment Gateway"):
			raise unittest.SkipTest("The payments app is not installed on this site")
		super().setUpClass()

	def setUp(self):
		super().setUp()
		FakeGateway.fail = False
		FakeGateway.calls = []
		self.gateway_account = ensure_gateway_account()
		set_settings(
			payment_links_enabled=1,
			payment_gateway_account=self.gateway_account,
			payment_links_in_dry_run=1,
			payment_link_expiry_days=7,
		)
		patcher = patch(f"{PR_MODULE}._get_payment_gateway_controller", return_value=FakeGateway())
		patcher.start()
		self.addCleanup(patcher.stop)
		make_rule("+7", 7)

	def approved_draft(self, amounts=(1500,), customer=None, **kw):
		customer = customer or make_customer(**kw)
		invoices = [make_invoice(customer, amount, days_overdue=10) for amount in amounts]
		aging.run_scan(triggered_by="Manual")
		name = drafts_for(customer)[0].name
		approve(name)
		return name, invoices

	def settings(self):
		from due_nudge.settings import get_settings

		return get_settings()


class TestLinkMaking(PaymentLinkCase):
	def test_one_request_per_invoice_in_the_email(self):
		"""P3-TC-01, P3-TC-18: one Payment Request per invoice, each link in its own row."""
		name, invoices = self.approved_draft((1000, 2500))
		body = frappe.db.get_value("Collection Draft", name, "body")
		self.assertIn(payments.invoice_marker(invoices[0].name), body)
		self.assertNotIn("pay.example.test", body)  # no URL until it is sent

		result = sending.send_draft(name, now=NOON)
		self.assertEqual(result.outcome, sending.OUTCOME_DRY_RUN)

		links = frappe.get_all(
			payments.DOCTYPE,
			filters={"draft": name},
			fields=["sales_invoice", "amount", "status", "payment_request", "url"],
		)
		by_invoice = {link.sales_invoice: link for link in links}
		self.assertEqual(set(by_invoice), {si.name for si in invoices})
		for si in invoices:
			link = by_invoice[si.name]
			self.assertEqual(link.status, payments.ACTIVE)
			self.assertEqual(link.amount, si.grand_total)
			pr = frappe.get_doc("Payment Request", link.payment_request)
			self.assertEqual((pr.docstatus, pr.status), (1, "Initiated"))
			self.assertEqual((pr.reference_doctype, pr.reference_name), ("Sales Invoice", si.name))
			self.assertEqual(pr.grand_total, si.grand_total)
			self.assertEqual(pr.payment_url, link.url)

		payload = sending.payload_of(name)
		message = payload["message"]
		self.assertNotIn(payments.MARK_HOST, message)
		for si in invoices:
			self.assertIn(by_invoice[si.name].url, message)
		# Two invoices: the "Pay online" link goes to the pay page that lists both.
		token = frappe.db.get_value("Collection Draft", name, "pay_token")
		self.assertIn(payments.page_url(token), message)
		self.assertEqual(set(payload["payment_links"]["invoices"]), {si.name for si in invoices})
		self.assertIn(
			"2 payment link(s) ready", frappe.db.get_value("Collection Draft", name, "payment_link_note")
		)

	def test_single_invoice_pay_online_goes_straight_to_checkout(self):
		name, invoices = self.approved_draft((1200,))
		sending.send_draft(name, now=NOON)
		url = frappe.db.get_value(payments.DOCTYPE, {"sales_invoice": invoices[0].name}, "url")
		message = sending.payload_of(name)["message"]
		self.assertIn(f'href="{url}">Pay online', message.replace("'", '"'))

	def test_existing_link_is_reused(self):
		"""P3-TC-02: same invoice, same amount, still valid: no second Payment Request."""
		si = make_invoice(make_customer(), 900, days_overdue=10)
		first = payments.get_or_create_link(si.name, 900, self.settings())
		again = payments.get_or_create_link(si.name, 900, self.settings())
		self.assertEqual(first, again)
		self.assertEqual(frappe.db.count("Payment Request", {"reference_name": si.name, "docstatus": 1}), 1)

	def test_gateway_down_sends_without_link(self):
		"""P3-TC-03, AC-3.05: failure is logged on the draft; the reminder still goes out."""
		FakeGateway.fail = True
		name, invoices = self.approved_draft((1000,))
		errors_before = frappe.db.count("Error Log")
		result = sending.send_draft(name, now=NOON)
		self.assertEqual(result.outcome, sending.OUTCOME_DRY_RUN)
		message = sending.payload_of(name)["message"]
		self.assertNotIn(payments.MARK_HOST, message)
		self.assertNotIn("Pay now", message)
		note = frappe.db.get_value("Collection Draft", name, "payment_link_note")
		self.assertIn("No link for", note)
		self.assertIn(invoices[0].name, note)
		self.assertGreater(frappe.db.count("Error Log"), errors_before)
		self.assertFalse(frappe.db.exists(payments.DOCTYPE, {"sales_invoice": invoices[0].name}))
		# The failed Payment Request was rolled back, not left half made.
		self.assertFalse(frappe.db.exists("Payment Request", {"reference_name": invoices[0].name}))

	def test_dry_run_makes_no_request_unless_allowed(self):
		set_settings(payment_links_in_dry_run=0)
		name, invoices = self.approved_draft((1000, 2000))
		sending.send_draft(name, now=NOON)
		self.assertFalse(frappe.db.exists("Payment Request", {"reference_name": invoices[0].name}))
		self.assertEqual(FakeGateway.calls, [])
		message = sending.payload_of(name)["message"]
		token = frappe.db.get_value("Collection Draft", name, "pay_token")
		self.assertIn(payments.page_url(token), message)
		self.assertNotIn(payments.MARK_HOST, message)
		self.assertNotIn("Pay now", message)  # per-invoice links left out

	def test_links_off_leaves_no_marker(self):
		set_settings(payment_links_enabled=0)
		name, _invoices = self.approved_draft((1000,))
		body = frappe.db.get_value("Collection Draft", name, "body")
		self.assertNotIn(payments.MARK_HOST, body)
		self.assertNotIn("Pay online", body)
		sending.send_draft(name, now=NOON)
		self.assertNotIn("payment_links", sending.payload_of(name))

	def test_link_never_comes_from_free_text(self):
		"""P3-TC-12: the draft holds markers only; URLs are swapped in from Payment Requests."""
		name, invoices = self.approved_draft((1000,))
		draft = frappe.get_doc("Collection Draft", name)
		self.assertNotIn("http", draft.body.replace(payments.MARK_HOST, ""))
		sending.send_draft(name, now=NOON)
		pr_url = frappe.db.get_value(
			"Payment Request", {"reference_name": invoices[0].name, "docstatus": 1}, "payment_url"
		)
		self.assertIn(pr_url, sending.payload_of(name)["message"])

	def test_amount_change_cancels_old_link(self):
		"""P3-TC-15, AC-3.13: link for 50,000; 20,000 paid by bank; new link for 30,000."""
		si = make_invoice(make_customer(), 50000, days_overdue=10)
		old_url = payments.get_or_create_link(si.name, 50000, self.settings())
		old = frappe.get_doc(payments.DOCTYPE, {"sales_invoice": si.name})
		pay_invoice(si.name, 20000)
		self.assertEqual(payments.invoice_amount_now(si.name), 30000)

		new_url = payments.get_or_create_link(si.name, 30000, self.settings())
		self.assertNotEqual(old_url, new_url)
		old.reload()
		self.assertEqual(old.status, payments.CANCELLED)
		self.assertIn("50000", old.reason.replace(",", ""))
		self.assertEqual(frappe.db.get_value("Payment Request", old.payment_request, "docstatus"), 2)
		# The old checkout token is refused by the gateway page.
		self.assertEqual(
			frappe.db.get_value("Integration Request", {"reference_docname": old.payment_request}, "status"),
			"Cancelled",
		)
		new = frappe.db.get_value(
			payments.DOCTYPE,
			{"sales_invoice": si.name, "status": payments.ACTIVE},
			["amount", "url"],
			as_dict=True,
		)
		self.assertEqual((new.amount, new.url), (30000, new_url))

	def test_expired_link_is_replaced(self):
		"""P3-TC-09, AC-3.10."""
		si = make_invoice(make_customer(), 800, days_overdue=10)
		old_url = payments.get_or_create_link(si.name, 800, self.settings())
		name = frappe.db.get_value(payments.DOCTYPE, {"sales_invoice": si.name}, "name")
		frappe.db.set_value(payments.DOCTYPE, name, "expires_on", add_days(now_datetime(), -1))
		self.assertEqual(payments.expire_links(), 1)
		self.assertEqual(frappe.db.get_value(payments.DOCTYPE, name, "status"), payments.EXPIRED)
		new_url = payments.get_or_create_link(si.name, 800, self.settings())
		self.assertNotEqual(old_url, new_url)

	def test_payment_under_way_is_not_cancelled(self):
		si = make_invoice(make_customer(), 700, days_overdue=10)
		payments.get_or_create_link(si.name, 700, self.settings())
		link = frappe.get_doc(payments.DOCTYPE, {"sales_invoice": si.name})
		ireq = frappe.db.get_value("Integration Request", {"reference_docname": link.payment_request})
		frappe.db.set_value("Integration Request", ireq, "status", "Authorized")
		with self.assertRaises(payments.PaymentLinkError):
			payments.get_or_create_link(si.name, 500, self.settings())
		self.assertEqual(frappe.db.get_value(payments.DOCTYPE, link.name, "status"), payments.ACTIVE)

	def test_paid_before_send_makes_no_link(self):
		"""P3-TC-04, P3-TC-14: a payment races the send; no message and no link."""
		name, invoices = self.approved_draft((1000,))
		pay_invoice(invoices[0].name)  # settlement job not run: the pre-send check catches it
		result = sending.send_draft(name, now=NOON)
		self.assertEqual(result.outcome, sending.OUTCOME_CANCELLED)
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), CANCELLED)
		self.assertEqual(FakeGateway.calls, [])

	def test_part_paid_before_send_links_the_rest(self):
		"""P3-TC-07: the message and the link are for what is left."""
		name, invoices = self.approved_draft((1000,))
		pay_invoice(invoices[0].name, 400)
		sending.send_draft(name, now=NOON)
		self.assertEqual(frappe.db.get_value("Collection Draft", name, "status"), SENT)
		link = frappe.db.get_value(payments.DOCTYPE, {"sales_invoice": invoices[0].name}, "amount")
		self.assertEqual(link, 600)
		self.assertEqual(FakeGateway.calls[0]["amount"], 600)


class TestPayPage(PaymentLinkCase):
	def sent_draft(self, amounts=(1000, 2000)):
		name, invoices = self.approved_draft(amounts)
		sending.send_draft(name, now=NOON)
		return name, invoices, frappe.db.get_value("Collection Draft", name, "pay_token")

	def test_page_lists_invoices_with_their_links(self):
		_name, invoices, token = self.sent_draft()
		context = payments.page_context(token)
		self.assertTrue(context["valid"])
		rows = {row["invoice"]: row for row in context["rows"]}
		self.assertEqual(set(rows), {si.name for si in invoices})
		for si in invoices:
			self.assertEqual(rows[si.name]["due"], si.grand_total)
			self.assertTrue(rows[si.name]["url"].startswith("https://pay.example.test/"))

	def test_bad_or_old_token_shows_nothing(self):
		self.assertFalse(payments.page_context("nope")["valid"])
		self.assertFalse(payments.page_context("x" * 32)["valid"])
		name, _invoices, token = self.sent_draft((500,))
		frappe.db.set_value("Collection Draft", name, "sent_on", add_days(now_datetime(), -60))
		self.assertEqual(payments.page_context(token), {"valid": False, "expired": True, "result": None})

	def test_part_payment_then_refresh_makes_new_link(self):
		_name, invoices, token = self.sent_draft((1000,))
		pay_invoice(invoices[0].name, 300)
		row = payments.page_context(token)["rows"][0]
		self.assertEqual(row["due"], 700)
		self.assertIsNone(row["url"])  # the old link asks for 1,000
		self.assertTrue(row["can_refresh"])
		result = payments.refresh_link(token, invoices[0].name)
		self.assertTrue(result["url"].startswith("https://pay.example.test/"))
		self.assertEqual(payments.page_context(token)["rows"][0]["url"], result["url"])
		self.assertEqual(FakeGateway.calls[-1]["amount"], 700)

	def test_refresh_refuses_other_invoices_and_kill_switch(self):
		_name, invoices, token = self.sent_draft((1000,))
		other = make_invoice(make_customer(), 300, days_overdue=10)
		with self.assertRaises(frappe.PermissionError):
			payments.refresh_link(token, other.name)
		set_settings(kill_switch=1)
		with self.assertRaises(frappe.ValidationError):
			payments.refresh_link(token, invoices[0].name)

	def test_page_renders(self):
		_name, invoices, token = self.sent_draft((1000,))
		from frappe.website.serve import get_response_content

		frappe.form_dict.t = token
		try:
			html = get_response_content("dn-pay")
		finally:
			frappe.form_dict.pop("t", None)
		self.assertIn(invoices[0].name, html)
		self.assertIn("Pay now", html)


class TestWhatsAppLink(PaymentLinkCase):
	def setUp(self):
		super().setUp()
		frappe.db.delete("Collection Rule")
		enable_whatsapp()
		make_whatsapp_template("_dn_pay_link", body="Dear {{1}}, please pay here: {{2}}")
		make_whatsapp_rule("+7", 7, template="_dn_pay_link", mapping=["Customer Name", "Payment Link"])

	def whatsapp_draft(self, amounts):
		customer = make_customer(mobile="+91 98765 43210")
		set_whatsapp_consent(customer)
		return self.approved_draft(amounts, customer=customer)

	def test_payment_link_parameter_is_the_pay_page(self):
		name, _invoices = self.whatsapp_draft((1000, 2000))
		draft = frappe.get_doc("Collection Draft", name)
		self.assertIn(payments.MARK_PAGE, draft.whatsapp_parameters)
		self.assertIn("link added when sent", draft.body)
		sending.send_draft(name, now=NOON)
		payload = sending.payload_of(name)
		token = frappe.db.get_value("Collection Draft", name, "pay_token")
		self.assertEqual(payload["parameters"][1], payments.page_url(token))

	def test_one_invoice_goes_straight_to_checkout(self):
		name, invoices = self.whatsapp_draft((1000,))
		sending.send_draft(name, now=NOON)
		url = frappe.db.get_value(payments.DOCTYPE, {"sales_invoice": invoices[0].name}, "url")
		self.assertEqual(sending.payload_of(name)["parameters"][1], url)

	def test_no_link_sends_a_dash(self):
		FakeGateway.fail = True
		set_settings(payment_links_enabled=0)
		name, _invoices = self.whatsapp_draft((1000,))
		sending.send_draft(name, now=NOON)
		self.assertEqual(sending.payload_of(name)["parameters"][1], "-")


class TestMarkers(DueNudgeTestCase):
	def test_apply_to_html(self):
		links = {
			"invoices": {"SI-1": "https://pay.example.test/a?x=1&y=2"},
			"page": "https://site/dn-pay?t=T",
		}
		html = (
			f"<a href='{payments.invoice_marker('SI-1')}'>Pay now</a> | "
			f'<a href="{payments.invoice_marker("SI-2")}">Pay now</a> | '
			f'<a href="{payments.MARK_PAGE}">Pay online</a> {payments.MARK_PAGE}'
		)
		out = payments.apply_to_html(html, links)
		self.assertIn("https://pay.example.test/a?x=1&amp;y=2", out)
		self.assertEqual(out.count("Pay now"), 1)  # SI-2 had no link: removed
		self.assertEqual(out.count("https://site/dn-pay?t=T"), 2)
		self.assertNotIn(payments.MARK_HOST, out)

	def test_preview(self):
		text = f"<a href='{payments.MARK_PAGE}'>Pay online</a> or {payments.MARK_PAGE}"
		out = payments.preview(text)
		self.assertNotIn(payments.MARK_HOST, out)
		self.assertIn("link added when sent", out)
