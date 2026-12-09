"""Direct gateways (Razorpay Payment Links, Paytm, Mswipe Pay-by-Link), one per company.

No network: ``due_nudge.gateways.base._send`` is replaced by FakeGatewayServer, which
answers like the three gateways and lets a test mark a link or order as paid. These tests
do not need the payments app.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import frappe
import requests
from frappe.utils import flt

from due_nudge import aging, gateways, payments, sending
from due_nudge.gateways import mswipe, paytm, razorpay
from due_nudge.tests.utils import (
	NOON,
	DueNudgeTestCase,
	approve,
	drafts_for,
	get_company,
	make_customer,
	make_invoice,
	make_rule,
	pay_invoice,
	set_settings,
)

RZP_SECRET = "rzp_test_secret_value"
RZP_WEBHOOK_SECRET = "whsec_test_value"
PAYTM_KEY = "abcdefghijklmnop"  # Paytm merchant keys are 16 characters (AES-128)
MSWIPE_PASSWORD = "mswipe-test-password"


class FakeResponse:
	def __init__(self, body, status_code=200):
		self.body = body
		self.status_code = status_code
		self.text = json.dumps(body)

	def json(self):
		return self.body


class FakeGatewayServer:
	"""Answers like Razorpay, Paytm and Mswipe. Records every call."""

	def __init__(self):
		self.calls = []
		self.down = False
		self.razorpay = {}  # link id -> {"status", "payments", "body"}
		self.paytm = {}  # order id -> status body
		self.mswipe = {}  # TransID -> status row
		self.mswipe_refuse_payment_once = False
		self.counter = 0

	def __call__(self, method, url, **kwargs):
		self.calls.append(SimpleNamespace(method=method, url=url, kwargs=kwargs))
		if self.down:
			raise requests.ConnectionError("gateway is down")
		path = urlparse(url).path
		if "api.razorpay.com" in url:
			return self.razorpay_api(method, path, kwargs)
		if "paytm" in url:
			return self.paytm_api(path, url, kwargs)
		return self.mswipe_api(path, kwargs)

	def calls_to(self, fragment):
		return [c for c in self.calls if fragment in c.url]

	# Razorpay
	def razorpay_api(self, method, path, kwargs):
		if kwargs.get("auth") != ("rzp_test_key", RZP_SECRET):
			return FakeResponse({"error": {"description": "Authentication failed"}}, 401)
		parts = path.strip("/").split("/")  # v1, payment_links, [id], [cancel]
		if method == "POST" and len(parts) == 2:
			self.counter += 1
			link_id = f"plink_{self.counter}"
			self.razorpay[link_id] = {"status": "created", "payments": [], "body": kwargs["json"]}
			return FakeResponse(
				{"id": link_id, "short_url": f"https://rzp.example.test/i/{link_id}", "status": "created"}
			)
		link = self.razorpay.get(parts[2])
		if not link:
			return FakeResponse({"error": {"description": "not found"}}, 400)
		if len(parts) == 4 and parts[3] == "cancel":
			link["status"] = "cancelled"
		return FakeResponse({"id": parts[2], "status": link["status"], "payments": link["payments"]})

	def razorpay_pay(self, link_id, payment_id="pay_TEST1", amount=None):
		link = self.razorpay[link_id]
		paise = link["body"]["amount"] if amount is None else int(amount * 100)
		link["status"] = "paid"
		link["payments"] = [{"payment_id": payment_id, "amount": paise, "status": "captured"}]

	# Paytm
	def paytm_api(self, path, url, kwargs):
		payload = json.loads(kwargs["data"])
		body = payload["body"]
		signature_ok = paytm.verify_checksum(paytm.compact(body), PAYTM_KEY, payload["head"]["signature"])
		if not signature_ok:
			return FakeResponse(
				{"body": {"resultInfo": {"resultStatus": "F", "resultMsg": "Checksum invalid"}}}
			)
		if path.endswith("initiateTransaction"):
			self.counter += 1
			return FakeResponse(
				{"body": {"resultInfo": {"resultStatus": "S"}, "txnToken": f"tok{self.counter}"}}
			)
		status = self.paytm.get(body["orderId"], {"resultInfo": {"resultStatus": "PENDING"}})
		return FakeResponse({"body": status})

	def paytm_pay(self, order_id, amount, txn_id="PAYTMTXN1"):
		self.paytm[order_id] = {
			"resultInfo": {"resultStatus": "TXN_SUCCESS"},
			"txnId": txn_id,
			"txnAmount": f"{amount:.2f}",
			"orderId": order_id,
		}

	# Mswipe
	def mswipe_api(self, path, kwargs):
		body = kwargs["json"]
		if path.endswith("CreatePBLAuthToken"):
			ok = body["password"] == MSWIPE_PASSWORD
			self.counter += 1
			return FakeResponse(
				{"status": "true", "token": f"T{self.counter}"}
				if ok
				else {"status": "false", "msg": "bad login"}
			)
		if path.endswith("MswipePayment"):
			if self.mswipe_refuse_payment_once:
				self.mswipe_refuse_payment_once = False
				return FakeResponse({"status": "false", "responsemessage": "Session expired"})
			self.counter += 1
			trans = f"TR{self.counter}"
			self.mswipe[trans] = {"Payment_Status": 2}
			return FakeResponse(
				{
					"status": "true",
					"smslink": f"https://pbl.mswipe.example.test/pay?TransID={trans}",
					"txn_id": f"X{self.counter}",
				}
			)
		row = self.mswipe.get(body["id"])
		return FakeResponse({"Data": [row] if row else []})

	def mswipe_pay(self, trans_id, amount, ipg_id="IPG1"):
		self.mswipe[trans_id] = {"Payment_Status": 1, "Amount": str(amount), "IPG_ID": ipg_id}


def make_gateway(kind: str, company: str | None = None, **values) -> str:
	company = company or get_company()
	doc = frappe.get_doc(
		{
			"doctype": "Collection Payment Gateway",
			"company": company,
			"enabled": 1,
			"gateway": kind,
			"sandbox": 1,
			"payment_account": frappe.get_cached_value("Company", company, "default_cash_account"),
			"razorpay_key_id": "rzp_test_key",
			"razorpay_key_secret": RZP_SECRET,
			"razorpay_webhook_secret": RZP_WEBHOOK_SECRET,
			"paytm_merchant_id": "TESTMID01",
			"paytm_merchant_key": PAYTM_KEY,
			"paytm_website": "WEBSTAGING",
			"mswipe_base_url": "https://pbl.mswipe.example.test/api",
			"mswipe_cust_code": "CUST1",
			"mswipe_user_id": "USER1",
			"mswipe_client_id": "CLIENT1",
			"mswipe_password": MSWIPE_PASSWORD,
			**values,
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


class GatewayCase(DueNudgeTestCase):
	gateway = "Razorpay"

	def setUp(self):
		super().setUp()
		# The test company may not be in INR; Paytm and Mswipe take INR only.
		for cls in (paytm.Paytm, mswipe.Mswipe):
			currency_patch = patch.object(cls, "currencies", None)
			currency_patch.start()
			self.addCleanup(currency_patch.stop)
		frappe.cache.delete_value(f"due_nudge:mswipe_token:{get_company()}")
		self.server = FakeGatewayServer()
		patcher = patch("due_nudge.gateways.base._send", self.server)
		patcher.start()
		self.addCleanup(patcher.stop)
		make_gateway(self.gateway)
		set_settings(payment_links_enabled=1, payment_links_in_dry_run=1, payment_link_expiry_days=7)
		make_rule("+7", 7)
		self.cash = frappe.get_cached_value("Company", get_company(), "default_cash_account")

	def sent_draft(self, amounts=(1500,), mobile="9876543210", **kw):
		customer = make_customer(mobile=mobile, **kw)
		invoices = [make_invoice(customer, amount, days_overdue=10) for amount in amounts]
		aging.run_scan(triggered_by="Manual")
		name = drafts_for(customer)[0].name
		approve(name)
		sending.send_draft(name, now=NOON)
		return name, invoices

	def link_of(self, sales_invoice):
		name = frappe.db.get_value(
			payments.DOCTYPE, {"sales_invoice": sales_invoice}, "name", order_by="creation desc"
		)
		return frappe.get_doc(payments.DOCTYPE, name)

	def settings(self):
		from due_nudge.settings import get_settings

		return get_settings()

	def assert_paid_through_request(self, link, payment_id, amount):
		link.reload()
		self.assertEqual(link.status, payments.PAID)
		self.assertEqual((link.gateway_payment_id, flt(link.paid_amount)), (payment_id, amount))
		pe = frappe.get_doc("Payment Entry", link.payment_entry)
		self.assertEqual((pe.docstatus, pe.reference_no, pe.paid_to), (1, payment_id, self.cash))
		self.assertEqual(pe.references[0].reference_name, link.sales_invoice)
		self.assertEqual(pe.references[0].payment_request, link.payment_request)
		self.assertEqual(frappe.db.get_value("Payment Request", link.payment_request, "status"), "Paid")
		return pe

	def with_request(self, raw: bytes, headers: dict):
		previous = getattr(frappe.local, "request", None)
		frappe.local.request = SimpleNamespace(get_data=lambda: raw, headers=headers)
		self.addCleanup(setattr, frappe.local, "request", previous)

	def call_endpoint(self, fn, **form):
		user = frappe.session.user
		frappe.set_user("Guest")  # clears form_dict, so set it after
		frappe.local.form_dict = frappe._dict(form)
		frappe.local.response = frappe._dict()
		try:
			result = fn(**form)
		finally:
			frappe.set_user(user)
		return result, frappe.local.response


class TestRazorpay(GatewayCase):
	def test_send_makes_one_link_per_invoice(self):
		name, invoices = self.sent_draft((1000, 2500))
		message = sending.payload_of(name)["message"]
		for si in invoices:
			link = self.link_of(si.name)
			self.assertEqual((link.status, link.gateway), (payments.ACTIVE, "Razorpay"))
			sent = self.server.razorpay[link.gateway_reference]["body"]
			self.assertEqual(sent["amount"], int(si.grand_total * 100))
			self.assertEqual(sent["reference_id"], link.name)
			self.assertFalse(sent["accept_partial"])
			self.assertEqual(sent["notify"], {"sms": False, "email": False})
			self.assertEqual(sent["customer"]["contact"], "+919876543210")
			self.assertIn(link.url, message)
			pr = frappe.get_doc("Payment Request", link.payment_request)
			self.assertEqual((pr.docstatus, pr.status, pr.payment_url), (1, "Initiated", link.url))
			self.assertFalse(pr.payment_gateway_account)
			self.assertEqual(pr.payment_account, self.cash)
		logs = frappe.get_all(
			"Integration Request",
			filters={"integration_request_service": "Razorpay", "reference_doctype": payments.DOCTYPE},
			pluck="data",
		)
		self.assertEqual(len(logs), 2)
		self.assertNotIn(RZP_SECRET, "".join(logs))

	def test_dry_run_makes_no_gateway_call_unless_allowed(self):
		set_settings(payment_links_in_dry_run=0)
		self.sent_draft((1000,))
		self.assertEqual(self.server.calls, [])

	def test_gateway_down_sends_without_link(self):
		self.server.down = True
		name, invoices = self.sent_draft((1000,))
		self.assertIn(
			"could not be reached", frappe.db.get_value("Collection Draft", name, "payment_link_note")
		)
		self.assertFalse(frappe.db.exists(payments.DOCTYPE, {"sales_invoice": invoices[0].name}))
		self.assertFalse(
			frappe.db.exists("Payment Request", {"reference_name": invoices[0].name, "docstatus": 1})
		)

	def test_webhook_needs_a_valid_signature_then_asks_razorpay(self):
		_name, invoices = self.sent_draft((1200,))
		link = self.link_of(invoices[0].name)
		raw = json.dumps(
			{
				"event": "payment_link.paid",
				"payload": {
					"payment_link": {"entity": {"id": link.gateway_reference, "reference_id": link.name}}
				},
			}
		).encode()

		# A forged notice: wrong signature. Nothing recorded even though it says "paid".
		self.server.razorpay_pay(link.gateway_reference, "pay_W1")
		self.with_request(raw, {"X-Razorpay-Signature": "forged"})
		result, response = self.call_endpoint(razorpay.webhook)
		self.assertEqual((result["ok"], response.get("http_status_code")), (False, 401))
		self.assertFalse(frappe.db.get_value(payments.DOCTYPE, link.name, "payment_entry"))

		self.with_request(raw, {"X-Razorpay-Signature": razorpay.sign(RZP_WEBHOOK_SECRET, raw)})
		result, _response = self.call_endpoint(razorpay.webhook)
		self.assertEqual(result, {"ok": True, "state": gateways.PAID})
		pe = self.assert_paid_through_request(link, "pay_W1", 1200)
		self.assertEqual(frappe.db.get_value("Sales Invoice", invoices[0].name, "outstanding_amount"), 0)

		# Razorpay retries: still one Payment Entry.
		self.call_endpoint(razorpay.webhook)
		self.assertEqual(frappe.db.count("Payment Entry", {"reference_no": "pay_W1", "docstatus": 1}), 1)
		self.assertEqual(pe.mode_of_payment, frappe.db.get_value("Payment Entry", pe.name, "mode_of_payment"))

	def test_signed_notice_is_not_enough_if_razorpay_says_unpaid(self):
		_name, invoices = self.sent_draft((1200,))
		link = self.link_of(invoices[0].name)
		raw = json.dumps(
			{
				"payload": {
					"payment_link": {"entity": {"id": link.gateway_reference, "reference_id": link.name}}
				}
			}
		).encode()
		self.with_request(raw, {"X-Razorpay-Signature": razorpay.sign(RZP_WEBHOOK_SECRET, raw)})
		result, _response = self.call_endpoint(razorpay.webhook)
		self.assertEqual(result["state"], gateways.NONE)
		self.assertFalse(frappe.db.get_value(payments.DOCTYPE, link.name, "payment_entry"))

	def test_customer_return_checks_signature_and_redirects_to_pay_page(self):
		name, invoices = self.sent_draft((800,))
		link = self.link_of(invoices[0].name)
		self.server.razorpay_pay(link.gateway_reference, "pay_R1")
		form = {
			"razorpay_payment_id": "pay_R1",
			"razorpay_payment_link_id": link.gateway_reference,
			"razorpay_payment_link_reference_id": link.name,
			"razorpay_payment_link_status": "paid",
		}
		message = "|".join([link.gateway_reference, link.name, "paid", "pay_R1"])
		token = frappe.db.get_value("Collection Draft", name, "pay_token")

		_result, response = self.call_endpoint(razorpay.callback, **form, razorpay_signature="bad")
		self.assertEqual(response["location"], f"{payments.page_url(token)}&r=failed")
		self.assertFalse(frappe.db.get_value(payments.DOCTYPE, link.name, "payment_entry"))

		_result, response = self.call_endpoint(
			razorpay.callback, **form, razorpay_signature=razorpay.sign(RZP_SECRET, message)
		)
		self.assertEqual(response["type"], "redirect")
		self.assertEqual(response["location"], f"{payments.page_url(token)}&r=paid")
		self.assert_paid_through_request(link, "pay_R1", 800)
		self.assertEqual(payments.page_context(token, result="paid")["result"], "paid")

	def test_new_amount_cancels_the_old_link_at_razorpay(self):
		si = make_invoice(make_customer(mobile="9876543210"), 1000, days_overdue=10)
		first = payments.get_or_create_link_doc(si.name, 1000, self.settings())
		second = payments.get_or_create_link_doc(si.name, 600, self.settings())
		self.assertNotEqual(first.name, second.name)
		self.assertEqual(self.server.razorpay[first.gateway_reference]["status"], "cancelled")
		self.assertEqual(frappe.db.get_value(payments.DOCTYPE, first.name, "status"), payments.CANCELLED)
		self.assertEqual(frappe.db.get_value("Payment Request", first.payment_request, "status"), "Cancelled")
		self.assertEqual(self.server.razorpay[second.gateway_reference]["body"]["amount"], 60000)

	def test_closing_a_link_that_was_already_paid_records_the_payment(self):
		si = make_invoice(make_customer(mobile="9876543210"), 1000, days_overdue=10)
		link = payments.get_or_create_link_doc(si.name, 1000, self.settings())
		self.server.razorpay_pay(link.gateway_reference, "pay_C1")
		self.assertTrue(payments.close_link(link.name, payments.EXPIRED, "Expired"))
		self.assert_paid_through_request(link, "pay_C1", 1000)
		self.assertNotEqual(self.server.razorpay[link.gateway_reference]["status"], "cancelled")

	def test_payment_after_the_link_was_closed_is_posted_and_flagged(self):
		si = make_invoice(make_customer(mobile="9876543210"), 1000, days_overdue=10)
		link = payments.get_or_create_link_doc(si.name, 1000, self.settings())
		payments.close_link(link.name, payments.CANCELLED, "Test")
		pay_invoice(si.name, 1000)  # paid in full at the bank meanwhile
		self.server.razorpay_pay(link.gateway_reference, "pay_LATE")
		errors = frappe.db.count("Error Log")
		self.assertEqual(gateways.reconcile(), 1)
		link.reload()
		self.assertEqual(link.status, payments.CANCELLED)  # stays closed, but the money is recorded
		pe = frappe.get_doc("Payment Entry", link.payment_entry)
		self.assertEqual((pe.docstatus, pe.reference_no, pe.paid_amount), (1, "pay_LATE", 1000))
		self.assertEqual(pe.unallocated_amount, 1000)  # nothing left on the invoice: an advance
		self.assertGreater(frappe.db.count("Error Log"), errors)
		self.assertTrue(
			frappe.db.exists(
				"Comment",
				{
					"reference_doctype": "Customer",
					"reference_name": link.customer,
					"content": ["like", "%pay_LATE%"],
				},
			)
			or frappe.db.exists(
				"Comment",
				{"reference_name": link.customer, "content": ["like", "%after the link was closed%"]},
			)
		)

	def test_hourly_check_records_payments(self):
		_name, invoices = self.sent_draft((700, 900))
		paid = self.link_of(invoices[0].name)
		self.server.razorpay_pay(paid.gateway_reference, "pay_H1")
		self.assertEqual(gateways.reconcile(), 1)
		self.assert_paid_through_request(paid, "pay_H1", 700)
		self.assertEqual(self.link_of(invoices[1].name).status, payments.ACTIVE)
		self.assertEqual(gateways.reconcile(), 0)  # nothing new; the paid link is not asked again
		fetched = [c for c in self.server.calls_to(paid.gateway_reference) if c.method == "GET"]
		self.assertEqual(len(fetched), 1)

	def test_gateway_switched_off_still_confirms_its_links(self):
		_name, invoices = self.sent_draft((500,))
		link = self.link_of(invoices[0].name)
		frappe.db.set_value("Collection Payment Gateway", get_company(), "enabled", 0)
		self.server.razorpay_pay(link.gateway_reference, "pay_OFF")
		self.assertEqual(gateways.reconcile(), 1)
		self.assertFalse(payments.links_enabled(self.settings(), get_company()))


class TestPaytm(GatewayCase):
	gateway = "Paytm"

	def test_reminder_links_to_the_pay_page_and_checkout_starts_on_click(self):
		name, invoices = self.sent_draft((1500,))
		self.assertEqual(self.server.calls, [])  # nothing at Paytm until the customer clicks
		token = frappe.db.get_value("Collection Draft", name, "pay_token")
		link = self.link_of(invoices[0].name)
		self.assertEqual(link.url, f"{payments.page_url(token)}&i={invoices[0].name}")
		self.assertIn(link.url, sending.payload_of(name)["message"].replace("&amp;", "&"))
		row = payments.page_context(token, invoice=invoices[0].name)["rows"][0]
		self.assertEqual((row["url"], row["can_refresh"], row["selected"]), (None, True, True))

		url = payments.refresh_link(token, invoices[0].name)["url"]
		query = parse_qs(urlparse(url).query)
		self.assertTrue(url.startswith(paytm.STAGING + "/theia/api/v1/showPaymentPage"))
		order_id = query["orderId"][0]
		self.assertTrue(order_id.startswith(link.name + "_"))
		self.assertEqual(paytm.link_for_order(order_id), link.name)
		sent = json.loads(self.server.calls[0].kwargs["data"])["body"]
		self.assertEqual(sent["txnAmount"], {"value": "1500.00", "currency": invoices[0].currency})
		self.assertEqual(sent["userInfo"]["mobile"], "9876543210")
		ireq = frappe.get_all(
			"Integration Request", filters={"request_id": order_id}, fields=["data", "output"]
		)[0]
		self.assertNotIn(query["txnToken"][0], ireq.output)  # the checkout token is not kept
		self.assertNotIn(json.loads(self.server.calls[0].kwargs["data"])["head"]["signature"], ireq.data)

		# A second click is a new order, the same link.
		again = payments.refresh_link(token, invoices[0].name)["url"]
		self.assertNotEqual(parse_qs(urlparse(again).query)["orderId"][0], order_id)
		self.assertEqual(frappe.db.count(payments.DOCTYPE, {"sales_invoice": invoices[0].name}), 1)

	def callback_params(self, order_id, key=PAYTM_KEY, **extra):
		params = {
			"ORDERID": order_id,
			"STATUS": "TXN_SUCCESS",
			"TXNID": "PAYTMTXN1",
			"TXNAMOUNT": "1500.00",
			"MID": "TESTMID01",
			**extra,
		}
		params["CHECKSUMHASH"] = paytm.generate_checksum(paytm.callback_string(params), key)
		return params

	def test_callback_checks_checksum_then_order_status(self):
		name, invoices = self.sent_draft((1500,))
		token = frappe.db.get_value("Collection Draft", name, "pay_token")
		order_id = parse_qs(urlparse(payments.refresh_link(token, invoices[0].name)["url"]).query)["orderId"][
			0
		]
		link = self.link_of(invoices[0].name)

		# Forged: signed with another key.
		_result, response = self.call_endpoint(
			paytm.callback, **self.callback_params(order_id, key="zzzzzzzzzzzzzzzz")
		)
		self.assertTrue(response["location"].endswith("&r=failed"))

		# Correct checksum, but Paytm says the order is still pending: nothing recorded.
		_result, response = self.call_endpoint(paytm.callback, **self.callback_params(order_id))
		self.assertTrue(response["location"].endswith("&r=pending"))
		self.assertFalse(frappe.db.get_value(payments.DOCTYPE, link.name, "payment_entry"))

		self.server.paytm_pay(order_id, 1500)
		_result, response = self.call_endpoint(paytm.callback, **self.callback_params(order_id))
		self.assertEqual(response["location"], f"{payments.page_url(token)}&r=paid")
		self.assert_paid_through_request(link, "PAYTMTXN1", 1500)

	def test_other_currencies_are_refused(self):
		si = make_invoice(make_customer(), 1000, days_overdue=10)
		with (
			patch.object(paytm.Paytm, "currencies", {"XYZ"}),
			self.assertRaises(payments.PaymentLinkError) as ctx,
		):
			payments.get_or_create_link_doc(si.name, 1000, self.settings())
		self.assertIn("takes XYZ only", str(ctx.exception))

	def test_paytm_link_needs_the_pay_page(self):
		si = make_invoice(make_customer(), 1000, days_overdue=10)
		with self.assertRaises(payments.PaymentLinkError):
			payments.get_or_create_link_doc(si.name, 1000, self.settings())


class TestMswipe(GatewayCase):
	gateway = "Mswipe"

	def test_link_then_return_and_backposting(self):
		name, invoices = self.sent_draft((2000,))
		link = self.link_of(invoices[0].name)
		self.assertEqual(link.gateway_reference, "TR2")  # T1 was the login token
		self.assertEqual(link.url, "https://pbl.mswipe.example.test/pay?TransID=TR2")
		sent = self.server.calls_to("MswipePayment")[0].kwargs["json"]
		self.assertEqual(
			(sent["amount"], sent["mobileno"], sent["invoice_id"]), ("2000.00", "9876543210", link.name)
		)
		self.assertFalse(sent["IsSendSMS"])
		logged = "".join(
			frappe.get_all(
				"Integration Request", filters={"integration_request_service": "Mswipe"}, pluck="data"
			)
		)
		self.assertNotIn(MSWIPE_PASSWORD, logged)
		self.assertNotIn('"sessiontoken": "T1"', logged)

		# The return carries no signature: an "approved" return is believed only if Mswipe says so.
		_result, response = self.call_endpoint(mswipe.callback, encIpgId="TR2", status="approved")
		self.assertTrue(response["location"].endswith("&r=pending"))
		self.assertFalse(frappe.db.get_value(payments.DOCTYPE, link.name, "payment_entry"))

		self.server.mswipe_pay("TR2", 2000, "IPG77")
		token = frappe.db.get_value("Collection Draft", name, "pay_token")
		_result, response = self.call_endpoint(mswipe.callback, encIpgId="TR2")
		self.assertEqual(response["location"], f"{payments.page_url(token)}&r=paid")
		self.assert_paid_through_request(link, "IPG77", 2000)

		result, _response = self.call_endpoint(mswipe.backposting, ME_InvNo=link.name, TRAN_STATUS="SUCCESS")
		self.assertEqual(result, {"ok": True, "state": gateways.PAID})
		self.assertEqual(frappe.db.count("Payment Entry", {"reference_no": "IPG77", "docstatus": 1}), 1)

	def test_login_again_when_the_token_expired(self):
		self.server.mswipe_refuse_payment_once = True
		_name, invoices = self.sent_draft((1000,))
		self.assertEqual(self.link_of(invoices[0].name).status, payments.ACTIVE)
		self.assertEqual(len(self.server.calls_to("CreatePBLAuthToken")), 2)

	def test_needs_a_mobile_number(self):
		name, invoices = self.sent_draft((1000,), mobile=None)
		note = frappe.db.get_value("Collection Draft", name, "payment_link_note")
		self.assertIn("mobile number", note)
		self.assertFalse(frappe.db.exists(payments.DOCTYPE, {"sales_invoice": invoices[0].name}))

	def test_different_amount_is_posted_against_the_invoice_and_flagged(self):
		_name, invoices = self.sent_draft((2000,))
		link = self.link_of(invoices[0].name)
		self.server.mswipe_pay(link.gateway_reference, 1500, "IPG_PART")
		self.assertEqual(gateways.reconcile(), 1)
		link.reload()
		pe = frappe.get_doc("Payment Entry", link.payment_entry)
		self.assertEqual((pe.paid_amount, pe.references[0].allocated_amount), (1500, 1500))
		self.assertEqual(frappe.db.get_value("Sales Invoice", invoices[0].name, "outstanding_amount"), 500)
		self.assertTrue(
			frappe.db.exists(
				"Comment", {"reference_name": link.customer, "content": ["like", "%which asked for%"]}
			)
		)


class TestGatewaySettings(GatewayCase):
	def test_links_enabled_per_company(self):
		self.assertTrue(payments.links_enabled(self.settings(), get_company()))
		self.assertFalse(payments.links_enabled(self.settings(), "_DN No Such Company"))
		self.assertTrue(payments.links_enabled(self.settings()))

	def test_validation(self):
		doc = frappe.get_doc("Collection Payment Gateway", get_company())
		doc.razorpay_key_id = "rzp_live_abc"
		with self.assertRaises(frappe.ValidationError):
			doc.save()
		doc.reload()
		other = frappe.db.get_value(
			"Account", {"company": ["!=", get_company()], "account_type": "Cash", "is_group": 0}
		)
		if other:
			doc.payment_account = other
			with self.assertRaises(frappe.ValidationError):
				doc.save()
		doc.reload()
		doc.gateway = "Mswipe"
		doc.mswipe_base_url = "http://insecure.example.test"
		with self.assertRaises(frappe.ValidationError):
			doc.save()

	def test_callback_urls_listed(self):
		urls = [u["url"] for u in gateways.callback_urls("Razorpay")]
		self.assertTrue(any(u.endswith("due_nudge.gateways.razorpay.webhook") for u in urls))
		self.assertEqual(len(gateways.callback_urls("Mswipe")), 2)
