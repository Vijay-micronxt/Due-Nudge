"""Paytm (ported from EduConnect's paytm_integration).

Paytm's checkout token lives minutes, so the link in a reminder is the Due Nudge pay page;
the transaction is started (``initiateTransaction``) when the customer clicks Pay, with a
new order id per attempt (``<link>_<8 chars>``), logged in Integration Request
(request_id = order id). A payment is recorded only after ``/v3/order/status`` says
TXN_SUCCESS. The browser's return (POST to the callback) is checked against the merchant
key first (CHECKSUMHASH).

Checksum: AES-128-CBC( SHA256(body|salt) + salt ), IV ``@@@@&&&&####$$$$`` (Paytm's
reference PaytmChecksum, as in EduConnect).
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import string
from typing import ClassVar
from urllib.parse import urlencode

import frappe
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad
from frappe import _
from frappe.utils import flt, get_url

from due_nudge import gateways
from due_nudge.gateways.base import FAILED, NONE, PAID, PENDING, GatewayError, Payer, PaymentStatus, Provider

IV = b"@@@@&&&&####$$$$"
STAGING = "https://securestage.paytmpayments.com"
PRODUCTION = "https://securegw.paytm.com"
ATTEMPTS_CHECKED = 10


def _encrypt(text: str, key: str) -> str:
	cipher = AES.new(key.encode(), AES.MODE_CBC, IV)
	return base64.b64encode(cipher.encrypt(pad(text.encode(), AES.block_size))).decode()


def _decrypt(text: str, key: str) -> str:
	cipher = AES.new(key.encode(), AES.MODE_CBC, IV)
	return unpad(cipher.decrypt(base64.b64decode(text)), AES.block_size).decode()


def generate_checksum(body: str, key: str) -> str:
	salt = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(4))
	return _encrypt(hashlib.sha256(f"{body}|{salt}".encode()).hexdigest() + salt, key)


def verify_checksum(body: str, key: str, checksum: str) -> bool:
	try:
		plain = _decrypt(checksum, key)
	except Exception:
		return False
	salt = plain[-4:]
	return hashlib.sha256(f"{body}|{salt}".encode()).hexdigest() == plain[:-4]


def callback_string(params: dict) -> str:
	"""Checksum input of a callback: values sorted by key, joined by |, empty for null."""
	return "|".join("" if params[k] in (None, "", "null") else str(params[k]) for k in sorted(params))


def compact(value) -> str:
	return json.dumps(value, separators=(",", ":"))


class Paytm(Provider):
	name = "Paytm"
	checkout_on_click = True
	currencies: ClassVar[set[str] | None] = {"INR"}

	def __init__(self, doc):
		super().__init__(doc)
		self.base = STAGING if self.sandbox else PRODUCTION
		self.mid = (doc.paytm_merchant_id or "").strip()

	def _signed(self, body: dict) -> str:
		return compact(
			{
				"body": body,
				"head": {"signature": generate_checksum(compact(body), self.secret("paytm_merchant_key"))},
			}
		)

	def error_text(self, body) -> str:
		info = ((body or {}).get("body") or {}).get("resultInfo") or {}
		return info.get("resultMsg") or super().error_text(body)

	def create(self, link, payer: Payer) -> tuple[None, None]:
		if not self.mid or not (self.doc.paytm_website or "").strip():
			raise GatewayError(_("Paytm Merchant ID and Website must be set for {0}").format(self.company))
		self.secret("paytm_merchant_key")
		return None, None  # the pay page starts the checkout

	def checkout(self, link, payer: Payer) -> str:
		order_id = f"{link.name}_{frappe.generate_hash(length=8)}"
		user = {"custId": "".join(c for c in link.customer if c.isalnum())[:50] or "customer"}
		if payer.mobile10:
			user["mobile"] = payer.mobile10
		if payer.email:
			user["email"] = payer.email
		body = {
			"requestType": "Payment",
			"mid": self.mid,
			"websiteName": self.doc.paytm_website.strip(),
			"orderId": order_id,
			"callbackUrl": get_url("/api/method/due_nudge.gateways.paytm.callback"),
			"channelId": "WEB",
			"txnAmount": {"value": f"{flt(link.amount, 2):.2f}", "currency": link.currency},
			"userInfo": user,
		}
		data = self.request(
			"POST",
			f"{self.base}/theia/api/v1/initiateTransaction?{urlencode({'mid': self.mid, 'orderId': order_id})}",
			action="Initiate transaction",
			link=link.name,
			request_id=order_id,
			data=self._signed(body),
			headers={"Content-Type": "application/json"},
		)
		result = data.get("body") or {}
		if (result.get("resultInfo") or {}).get("resultStatus") != "S" or not result.get("txnToken"):
			raise GatewayError(_("Paytm did not start the payment: {0}").format(self.error_text(data)))
		query = urlencode(
			{"mid": self.mid, "orderId": order_id, "txnToken": result["txnToken"], "channelId": "WEB"}
		)
		return f"{self.base}/theia/api/v1/showPaymentPage?{query}"

	def order_status(self, link_name: str, order_id: str) -> dict:
		data = self.request(
			"POST",
			f"{self.base}/v3/order/status",
			action="Order status",
			link=link_name,
			request_id=order_id,
			data=self._signed({"mid": self.mid, "orderId": order_id}),
			headers={"Content-Type": "application/json"},
		)
		return data.get("body") or {}

	def status(self, link) -> PaymentStatus:
		orders = frappe.get_all(
			"Integration Request",
			filters={
				"integration_request_service": self.name,
				"reference_doctype": gateways.LINK_DOCTYPE,
				"reference_docname": link.name,
				"request_description": "Initiate transaction",
				"status": "Completed",
			},
			pluck="request_id",
			order_by="creation desc",
			limit=ATTEMPTS_CHECKED,
		)
		state = NONE
		for order_id in orders:
			body = self.order_status(link.name, order_id)
			result = (body.get("resultInfo") or {}).get("resultStatus")
			if result == "TXN_SUCCESS" and body.get("txnId"):
				return PaymentStatus(PAID, body["txnId"], flt(body.get("txnAmount")))
			if result == "PENDING":
				state = PENDING
			elif result == "TXN_FAILURE" and state == NONE:
				state = FAILED
		return PaymentStatus(state)

	def verify_callback(self, params: dict) -> bool:
		params = dict(params)
		checksum = params.pop("CHECKSUMHASH", None)
		for key in ("cmd", "csrf_token", "_lang"):
			params.pop(key, None)
		if not checksum:
			return False
		try:
			key = self.secret("paytm_merchant_key")
		except GatewayError:
			return False
		return verify_checksum(callback_string(params), key, checksum)


def link_for_order(order_id: str | None) -> str | None:
	if not order_id:
		return None
	return frappe.db.get_value(
		"Integration Request",
		{
			"integration_request_service": "Paytm",
			"request_description": "Initiate transaction",
			"request_id": order_id,
			"reference_doctype": gateways.LINK_DOCTYPE,
		},
		"reference_docname",
	)


@frappe.whitelist(allow_guest=True, methods=["POST"])
def callback(**kwargs):
	"""The customer's browser, posted back from Paytm's checkout."""
	params = dict(frappe.form_dict)
	link_name = link_for_order(params.get("ORDERID"))
	state = FAILED
	if link_name:
		link = frappe.get_doc(gateways.LINK_DOCTYPE, link_name)
		provider = gateways.provider_for_link(link)
		if provider and provider.verify_callback(params):
			state = gateways.confirm_from_return(link_name, "Paytm return")
		else:
			frappe.log_error(title=f"Due Nudge: Paytm return with a bad checksum for {link_name}")
	gateways.return_to_pay_page(link_name, state)
