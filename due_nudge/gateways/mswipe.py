"""Mswipe Pay-by-Link (ported from EduConnect's mswipe_integration).

A link (``MswipePayment``) is made per invoice; ``invoice_id`` = the Collection Payment
Link name and the link's ``TransID`` is kept as the gateway reference. Mswipe's browser
return and BackPosting carry no signature at all, so they only say *when* to ask:
``getPBLTransactionDetails`` (server to server) is the only thing believed.

Mswipe has no cancel call in the API we use: a closed link is still checked for a day
after its expiry, and a late payment is posted and flagged to staff.
"""

from __future__ import annotations

from typing import ClassVar
from urllib.parse import parse_qs, urlparse

import frappe
from frappe import _
from frappe.utils import flt, get_url

from due_nudge import gateways
from due_nudge.gateways.base import FAILED, NONE, PAID, PENDING, GatewayError, Payer, PaymentStatus, Provider

TOKEN_TTL = 20 * 60 * 60  # Mswipe tokens last about 25 hours


class Mswipe(Provider):
	name = "Mswipe"
	currencies: ClassVar[set[str] | None] = {"INR"}

	def __init__(self, doc):
		super().__init__(doc)
		self.base = (doc.mswipe_base_url or "").strip().rstrip("/")

	def _cache_key(self) -> str:
		return f"due_nudge:mswipe_token:{self.company}"

	def error_text(self, body) -> str:
		if isinstance(body, dict):
			return body.get("responsemessage") or body.get("msg") or super().error_text(body)
		return super().error_text(body)

	def _token(self, fresh: bool = False) -> str:
		if not fresh:
			cached = frappe.cache.get_value(self._cache_key())
			if cached:
				return cached
		if not self.base:
			raise GatewayError(_("Mswipe Base URL is not set for {0}").format(self.company))
		body = {
			"userId": self.doc.mswipe_user_id,
			"clientId": self.doc.mswipe_client_id,
			"password": self.secret("mswipe_password"),
			"applId": "api",
			"channelId": "pbl",
		}
		data = self.request("POST", f"{self.base}/CreatePBLAuthToken", action="Get token", json=body)
		if str(data.get("status")).lower() != "true" or not data.get("token"):
			raise GatewayError(_("Mswipe refused the login: {0}").format(self.error_text(data)))
		frappe.cache.set_value(self._cache_key(), data["token"], expires_in_sec=TOKEN_TTL)
		return data["token"]

	def create(self, link, payer: Payer) -> tuple[str, str]:
		if not payer.mobile10:
			raise GatewayError(_("Mswipe needs the customer's mobile number"))
		data = None
		for fresh in (False, True):  # a cached token may have expired: log in again once
			body = {
				"amount": f"{flt(link.amount, 2):.2f}",
				"mobileno": payer.mobile10,
				"custcode": self.doc.mswipe_cust_code,
				"user_id": self.doc.mswipe_user_id,
				"sessiontoken": self._token(fresh),
				"versionno": "VER4.0.0",
				"imeino": "",
				"email_id": payer.email or "",
				"invoice_id": link.name,
				"request_id": frappe.generate_hash(length=20),
				"device_id": "",
				**{f"addlnote{i}": "" for i in range(1, 11)},
				"LinkValidity": "",
				"paymentreason": _("Invoice {0}").format(link.sales_invoice),
				"redirect_url": get_url("/api/method/due_nudge.gateways.mswipe.callback"),
				"IsSendSMS": False,
				"ConvAllow": "false",
				"ApplicationId": "api",
				"ChannelId": "pbl",
				"ClientId": self.doc.mswipe_client_id,
			}
			data = self.request(
				"POST", f"{self.base}/MswipePayment", action="Create payment link", link=link.name, json=body
			)
			if str(data.get("status")).lower() == "true":
				break
		if str(data.get("status")).lower() != "true" or not data.get("smslink"):
			raise GatewayError(_("Mswipe did not make the link: {0}").format(self.error_text(data)))
		url = data["smslink"]
		trans_id = parse_qs(urlparse(url).query).get("TransID", [None])[0]
		if not trans_id:
			raise GatewayError(_("Mswipe returned a link without a TransID"))
		return url, trans_id

	def status(self, link) -> PaymentStatus:
		if not link.gateway_reference:
			return PaymentStatus()
		data = self.request(
			"POST",
			f"{self.base}/getPBLTransactionDetails",
			action="Transaction status",
			link=link.name,
			json={"id": link.gateway_reference},
		)
		rows = data.get("Data") or []
		row = rows[0] if rows else {}
		code = str(row.get("Payment_Status", ""))
		if code == "1" and row.get("IPG_ID"):
			return PaymentStatus(PAID, str(row["IPG_ID"]), flt(row.get("Amount")))
		if code == "2":
			return PaymentStatus(PENDING)
		if code == "0":
			return PaymentStatus(FAILED)
		return PaymentStatus(NONE)


def _link_by(**filters) -> str | None:
	if not any(filters.values()):
		return None
	return frappe.db.get_value(gateways.LINK_DOCTYPE, {"gateway": "Mswipe", **filters}, "name")


@frappe.whitelist(allow_guest=True, methods=["GET", "POST"])
def callback(**kwargs):
	"""The customer's browser, back from Mswipe (``encIpgId`` = the link's TransID)."""
	link_name = _link_by(gateway_reference=frappe.form_dict.get("encIpgId"))
	state = gateways.confirm_from_return(link_name, "Mswipe return") if link_name else FAILED
	frappe.local.flags.commit = True
	gateways.return_to_pay_page(link_name, state)


@frappe.whitelist(allow_guest=True, methods=["POST"])
def backposting(**kwargs):
	"""Mswipe's server-to-server notice (``ME_InvNo`` = the link name). Unsigned: only a trigger."""
	link_name = _link_by(name=frappe.form_dict.get("ME_InvNo"))
	if not link_name:
		return {"ok": False}
	return {"ok": True, "state": gateways.confirm_from_return(link_name, "Mswipe BackPosting")}
