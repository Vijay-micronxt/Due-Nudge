# Copyright (c) 2026, MicroNXT and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

TEXT_FIELDS = (
	"razorpay_key_id",
	"paytm_merchant_id",
	"paytm_website",
	"mswipe_base_url",
	"mswipe_cust_code",
	"mswipe_user_id",
	"mswipe_client_id",
)


class CollectionPaymentGateway(Document):
	"""The payment gateway (Razorpay, Paytm or Mswipe) one company collects through.

	Keys are Password fields: Frappe stores them encrypted, outside the document.
	"""

	def validate(self):
		for field in TEXT_FIELDS:
			if self.get(field):
				self.set(field, self.get(field).strip())
		self.validate_account()
		if self.gateway == "Mswipe" and self.mswipe_base_url:
			if not self.mswipe_base_url.startswith("https://"):
				frappe.throw(_("The Mswipe Base URL must start with https://"))
			self.mswipe_base_url = self.mswipe_base_url.rstrip("/")
		if self.gateway == "Razorpay" and self.razorpay_key_id:
			live = self.razorpay_key_id.startswith("rzp_live_")
			if self.sandbox and live:
				frappe.throw(_("Sandbox is on but the Razorpay Key ID is a live key (rzp_live_...)."))
			if not self.sandbox and self.razorpay_key_id.startswith("rzp_test_"):
				frappe.throw(_("Sandbox is off but the Razorpay Key ID is a test key (rzp_test_...)."))

	def validate_account(self):
		acc = frappe.db.get_value(
			"Account",
			self.payment_account,
			["company", "is_group", "account_type", "account_currency"],
			as_dict=True,
		)
		if not acc:
			return
		if acc.company != self.company:
			frappe.throw(_("Account {0} does not belong to {1}.").format(self.payment_account, self.company))
		if acc.is_group or acc.account_type not in ("Bank", "Cash"):
			frappe.throw(_("The Receiving Account must be a Bank or Cash ledger account."))
		from due_nudge.gateways import PROVIDERS

		allowed = frappe.get_attr(PROVIDERS[self.gateway]).currencies if self.gateway in PROVIDERS else None
		currency = acc.account_currency or frappe.get_cached_value(
			"Company", self.company, "default_currency"
		)
		if allowed and currency not in allowed:
			frappe.throw(
				_("{0} collects in {1} only; choose an account in that currency.").format(
					self.gateway, ", ".join(sorted(allowed))
				)
			)

	def onload(self):
		from due_nudge.gateways import callback_urls

		self.set_onload("callback_urls", callback_urls(self.gateway))


def has_enabled_gateway(company: str | None = None) -> bool:
	filters = {"enabled": 1}
	if company:
		filters["company"] = company
	return bool(frappe.db.exists("Collection Payment Gateway", filters))
