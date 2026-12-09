"""Razorpay Payment Links (ported from EduConnect's razorpay_integration).

A link is made per invoice with ``accept_partial: false``, ``reference_id`` = the
Collection Payment Link name and ``expire_by`` = the link's expiry, and Razorpay's own
SMS/email are off (the reminder carries the link). Closing a link cancels it at Razorpay,
so an old amount can no longer be paid.

Webhook (event ``payment_link.paid``): checked against the webhook secret
(``X-Razorpay-Signature`` = HMAC-SHA256 of the raw body). Customer return: checked against
the key secret (HMAC-SHA256 of ``link_id|reference_id|status|payment_id``). Either way the
link is then fetched from Razorpay before anything is recorded.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.utils import flt, get_datetime, get_url
from frappe.utils.data import get_system_timezone

from due_nudge import gateways
from due_nudge.gateways.base import NONE, PAID, PENDING, GatewayError, Payer, PaymentStatus, Provider

API = "https://api.razorpay.com/v1"


def paise(amount: float) -> int:
	return round(flt(amount, 2) * 100)


def sign(secret: str, message: str | bytes) -> str:
	if isinstance(message, str):
		message = message.encode()
	return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


class Razorpay(Provider):
	name = "Razorpay"

	def _auth(self) -> tuple[str, str]:
		key_id = (self.doc.razorpay_key_id or "").strip()
		if not key_id:
			raise GatewayError(_("Razorpay Key ID is not set for {0}").format(self.company))
		return key_id, self.secret("razorpay_key_secret")

	def error_text(self, body) -> str:
		if isinstance(body, dict) and isinstance(body.get("error"), dict):
			return body["error"].get("description") or body["error"].get("code") or ""
		return super().error_text(body)

	def create(self, link, payer: Payer) -> tuple[str, str]:
		expires = get_datetime(link.expires_on).replace(tzinfo=ZoneInfo(get_system_timezone()))
		customer = {"name": payer.name}
		if payer.email:
			customer["email"] = payer.email
		if payer.mobile:
			customer["contact"] = f"+{payer.mobile}"
		body = {
			"amount": paise(link.amount),
			"currency": link.currency,
			"accept_partial": False,
			"reference_id": link.name,
			"description": _("Invoice {0}").format(link.sales_invoice),
			"expire_by": int(expires.timestamp()),
			"customer": customer,
			"notify": {"sms": False, "email": False},
			"reminder_enable": False,
			"notes": {"sales_invoice": link.sales_invoice, "due_nudge_link": link.name},
			"callback_url": get_url("/api/method/due_nudge.gateways.razorpay.callback"),
			"callback_method": "get",
		}
		data = self.request(
			"POST",
			f"{API}/payment_links",
			action="Create payment link",
			link=link.name,
			json=body,
			auth=self._auth(),
		)
		if not data.get("id") or not data.get("short_url"):
			raise GatewayError(_("Razorpay returned no payment link"))
		return data["short_url"], data["id"]

	def fetch(self, link) -> dict:
		return self.request(
			"GET",
			f"{API}/payment_links/{link.gateway_reference}",
			action="Fetch payment link",
			link=link.name,
			auth=self._auth(),
		)

	def status(self, link) -> PaymentStatus:
		if not link.gateway_reference:
			return PaymentStatus()
		data = self.fetch(link)
		payments = data.get("payments") or []
		for p in payments:
			if p.get("status") == "captured" and p.get("payment_id"):
				return PaymentStatus(PAID, p["payment_id"], flt(p.get("amount")) / 100)
		if any(p.get("status") == "authorized" for p in payments) or data.get("status") == "paid":
			return PaymentStatus(PENDING, detail=data.get("status"))
		return PaymentStatus(NONE, detail=data.get("status"))

	def cancel(self, link) -> None:
		if link.gateway_reference:
			self.request(
				"POST",
				f"{API}/payment_links/{link.gateway_reference}/cancel",
				action="Cancel payment link",
				link=link.name,
				auth=self._auth(),
			)


def _link_by_reference(reference_id: str | None, plink_id: str | None = None):
	if not reference_id:
		return None
	filters = {"name": reference_id, "gateway": "Razorpay"}
	if plink_id:
		filters["gateway_reference"] = plink_id
	name = frappe.db.get_value(gateways.LINK_DOCTYPE, filters, "name")
	return frappe.get_doc(gateways.LINK_DOCTYPE, name) if name else None


@frappe.whitelist(allow_guest=True, methods=["POST"])
def webhook():
	"""Razorpay webhook. Answers 200 to anything it cannot use, so Razorpay stops retrying."""
	raw = frappe.request.get_data() or b""
	signature = frappe.get_request_header("X-Razorpay-Signature") or ""
	try:
		payload = json.loads(raw or b"{}")
	except ValueError:
		return {"ok": False}
	entity = (((payload.get("payload") or {}).get("payment_link") or {}).get("entity")) or {}
	link = _link_by_reference(entity.get("reference_id"), entity.get("id"))
	if not link:
		return {"ok": False}
	provider = gateways.provider_for_link(link)
	secret = provider.doc.get_password("razorpay_webhook_secret", raise_exception=False) if provider else None
	if not secret or not hmac.compare_digest(sign(secret, raw), signature):
		frappe.local.response["http_status_code"] = 401
		return {"ok": False}
	state = gateways.check_link(link.name, "Razorpay webhook")  # raises: Razorpay retries
	return {"ok": True, "state": state}


@frappe.whitelist(allow_guest=True, methods=["GET"])
def callback(**kwargs):
	"""The customer's browser, back from Razorpay's checkout."""
	form = frappe.form_dict
	plink = form.get("razorpay_payment_link_id")
	reference = form.get("razorpay_payment_link_reference_id")
	link = _link_by_reference(reference, plink)
	state = gateways.FAILED
	if link:
		provider = gateways.provider_for_link(link)
		message = "|".join(
			[
				plink or "",
				reference or "",
				form.get("razorpay_payment_link_status") or "",
				form.get("razorpay_payment_id") or "",
			]
		)
		try:
			valid = provider and hmac.compare_digest(
				sign(provider.secret("razorpay_key_secret"), message), form.get("razorpay_signature") or ""
			)
		except GatewayError:
			valid = False
		if valid:
			state = gateways.confirm_from_return(link.name, "Razorpay return")
			frappe.local.flags.commit = True
	gateways.return_to_pay_page(link.name if link else None, state)
