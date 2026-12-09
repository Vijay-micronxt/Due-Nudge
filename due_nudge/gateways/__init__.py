"""Direct payment gateways (Razorpay Payment Links, Paytm, Mswipe Pay-by-Link), one per company.

Ported from the EduConnect integrations. ERPNext stays the record:

- each link has an ERPNext Payment Request (no ERPNext gateway account on it), recorded in
  Collection Payment Link with the gateway's own reference;
- a payment is believed only after Due Nudge asked the gateway, server to server
  (``check_link``). Webhooks and browser returns only say *when* to ask;
- a confirmed payment is posted as an ERPNext Payment Entry (reference number = the
  gateway's payment id, so it is never posted twice). If the payment matches the open
  Payment Request, ERPNext's own Payment Request flow makes the entry; otherwise (the link
  was closed, or the amount differs) the entry is made against the invoice and anything
  above its outstanding stays unallocated on the customer, and staff are told;
- an hourly job asks the gateway about every recent link, so a lost webhook or a closed
  browser tab never loses a payment.

Companies without a Collection Payment Gateway keep using the ERPNext Payment Gateway
Account in Collection Settings (payments app), as in Phase 3.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import add_days, cstr, flt, get_url, now_datetime, nowdate

from due_nudge.gateways.base import (
	FAILED,
	NONE,
	PAID,
	PENDING,
	GatewayError,
	Payer,
	PaymentStatus,
	Provider,
)

__all__ = [
	"FAILED",
	"NONE",
	"PAID",
	"PENDING",
	"GatewayError",
	"Payer",
	"PaymentStatus",
	"Provider",
]

GATEWAY_DOCTYPE = "Collection Payment Gateway"
LINK_DOCTYPE = "Collection Payment Link"
PROVIDERS = {
	"Razorpay": "due_nudge.gateways.razorpay.Razorpay",
	"Paytm": "due_nudge.gateways.paytm.Paytm",
	"Mswipe": "due_nudge.gateways.mswipe.Mswipe",
}
RECONCILE_LIMIT = 500


# ------------------------------------------------------------------ lookup


def gateway_doc(company: str | None, *, enabled_only: bool = True):
	if not company:
		return None
	filters = {"company": company}
	if enabled_only:
		filters["enabled"] = 1
	name = frappe.db.get_value(GATEWAY_DOCTYPE, filters, "name")
	return frappe.get_doc(GATEWAY_DOCTYPE, name) if name else None


def make_provider(doc) -> Provider:
	return frappe.get_attr(PROVIDERS[doc.gateway])(doc)


def provider_for(company: str | None) -> Provider | None:
	"""The enabled gateway of a company, or None (then the ERPNext gateway account is used)."""
	doc = gateway_doc(company)
	return make_provider(doc) if doc else None


def provider_for_link(link) -> Provider | None:
	"""The gateway a link was made with, enabled or not: a payment must be found even after
	the gateway is switched off or changed."""
	if not link.get("gateway"):
		return None
	doc = gateway_doc(link.company, enabled_only=False)
	if not doc or doc.gateway != link.gateway:
		return None
	return make_provider(doc)


def payer_for(customer: str, draft=None, email: str | None = None) -> Payer:
	from due_nudge import phones

	cust = frappe.db.get_value("Customer", customer, ["customer_name", "email_id"], as_dict=True) or {}
	mobile = draft.get("whatsapp_number") if draft else None
	if not mobile:
		mobile, _source = phones.resolve_whatsapp_number(customer)
	return Payer(
		name=(cust.get("customer_name") or customer)[:50],
		email=email or cust.get("email_id") or None,
		mobile=mobile or None,
	)


def callback_urls(gateway: str | None) -> list[dict]:
	"""Addresses to give the gateway (shown on the Collection Payment Gateway form)."""
	base = "/api/method/due_nudge.gateways."
	urls = {
		"Razorpay": [
			(_("Webhook URL (event payment_link.paid)"), base + "razorpay.webhook"),
			(_("Customer return URL (sent with each link)"), base + "razorpay.callback"),
		],
		"Paytm": [(_("Callback URL (sent with each transaction)"), base + "paytm.callback")],
		"Mswipe": [
			(_("Redirect URL (sent with each link)"), base + "mswipe.callback"),
			(_("BackPosting URL (give it to Mswipe support)"), base + "mswipe.backposting"),
		],
	}.get(gateway or "", [])
	return [{"label": label, "url": get_url(path)} for label, path in urls]


# ------------------------------------------------------------------ confirm and record


def check_link(link_name: str, source: str) -> str:
	"""Ask the gateway whether a link was paid and record the payment if it was.

	Returns the state (PAID, PENDING, FAILED or NONE). Raises GatewayError if the gateway
	cannot be asked.
	"""
	link = frappe.get_doc(LINK_DOCTYPE, link_name)
	if link.payment_entry:
		return PAID
	provider = provider_for_link(link)
	if not provider:
		return NONE
	status = provider.status(link)
	if status.paid:
		record_payment(link_name, status, source)
	return status.state


def record_payment(link_name: str, status: PaymentStatus, source: str) -> str:
	"""Post a payment the gateway confirmed. Idempotent on the gateway's payment id."""
	txn_id = cstr(status.txn_id).strip()
	amount = flt(status.amount, 2)
	if not txn_id or amount <= 0:
		raise GatewayError(_("The gateway confirmed a payment without an id or amount"))
	link = frappe.db.get_value(
		LINK_DOCTYPE,
		link_name,
		[
			"name",
			"status",
			"customer",
			"company",
			"currency",
			"sales_invoice",
			"amount",
			"payment_request",
			"gateway",
			"payment_entry",
		],
		as_dict=True,
		for_update=True,
	)
	if link.payment_entry:
		return link.payment_entry
	pe_name = frappe.db.get_value(
		"Payment Entry",
		{"reference_no": txn_id, "docstatus": 1, "party_type": "Customer", "party": link.customer},
		"name",
	)
	if not pe_name:
		doc = gateway_doc(link.company, enabled_only=False)
		if not doc:
			raise GatewayError(_("No payment gateway is set up for {0}").format(link.company))
		from due_nudge.payments import as_administrator

		with as_administrator():
			pe_name = _post_payment(link, doc, txn_id, amount, source)
	values = {
		"payment_entry": pe_name,
		"gateway_payment_id": txn_id,
		"paid_amount": amount,
		"paid_on": now_datetime(),
	}
	was_active = link.status == "Active"
	if was_active:
		values.update(
			{
				"status": "Paid",
				"closed_on": now_datetime(),
				"reason": _("Paid through {0}").format(link.gateway),
			}
		)
	frappe.db.set_value(LINK_DOCTYPE, link.name, values)
	if not was_active or amount != flt(link.amount, 2):
		_tell_staff(link, pe_name, amount, was_active)
	return pe_name


def _post_payment(link, doc, txn_id: str, amount: float, source: str) -> str:
	pr = (
		frappe.get_doc("Payment Request", link.payment_request)
		if link.payment_request and frappe.db.exists("Payment Request", link.payment_request)
		else None
	)
	if (
		pr
		and pr.docstatus == 1
		and pr.status in ("Requested", "Initiated")
		and flt(pr.outstanding_amount, 2) == amount
		and flt(pr.grand_total, 2) == amount
	):
		pe = pr.create_payment_entry(submit=False)
	else:
		pe = _entry_for_invoice(link, doc, amount)
	pe.update(
		{
			"reference_no": txn_id,
			"reference_date": nowdate(),
			"mode_of_payment": doc.mode_of_payment or pe.get("mode_of_payment"),
			"remarks": _("{0} payment {1} for {2} through Due Nudge link {3} ({4})").format(
				link.gateway, txn_id, link.sales_invoice, link.name, source
			),
		}
	)
	pe.flags.ignore_permissions = True
	pe.insert()
	pe.submit()
	return pe.name


def _entry_for_invoice(link, doc, amount: float):
	"""Payment Entry for money that does not match the open Payment Request: up to the
	invoice's outstanding is allocated to it, the rest stays on the customer as an advance."""
	from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

	si = frappe.db.get_value(
		"Sales Invoice", link.sales_invoice, ["outstanding_amount", "debit_to", "docstatus"], as_dict=True
	)
	outstanding = flt(si.outstanding_amount, 2) if si and si.docstatus == 1 else 0
	if outstanding > 0:
		pe = get_payment_entry(
			"Sales Invoice",
			link.sales_invoice,
			party_amount=min(amount, outstanding),
			bank_account=doc.payment_account,
		)
		pe.paid_amount = pe.received_amount = amount
		return pe
	pe = frappe.new_doc("Payment Entry")
	pe.update(
		{
			"payment_type": "Receive",
			"company": link.company,
			"posting_date": nowdate(),
			"party_type": "Customer",
			"party": link.customer,
			"paid_from": si.debit_to if si else None,
			"paid_to": doc.payment_account,
			"paid_amount": amount,
			"received_amount": amount,
			"source_exchange_rate": 1,
			"target_exchange_rate": 1,
		}
	)
	pe.setup_party_account_field()
	pe.set_missing_values()
	return pe


def _tell_staff(link, pe_name: str, amount: float, was_active: bool) -> None:
	if was_active:
		text = _("{0} received {1} on payment link {2} for {3}, which asked for {4}. See {5}.").format(
			link.gateway, amount, link.name, link.sales_invoice, flt(link.amount, 2), pe_name
		)
	else:
		text = _(
			"{0} received {1} on payment link {2} for {3} after the link was closed ({4}). "
			"It is posted as {5}; anything above the invoice's outstanding is unallocated. Please check."
		).format(link.gateway, amount, link.name, link.sales_invoice, link.status, pe_name)
	frappe.get_doc(
		{
			"doctype": "Comment",
			"comment_type": "Comment",
			"reference_doctype": "Customer",
			"reference_name": link.customer,
			"content": text,
		}
	).insert(ignore_permissions=True)
	frappe.log_error(title=f"Due Nudge: check payment on {link.name}", message=text)


# ------------------------------------------------------------------ hourly


def reconcile() -> int:
	"""Hourly: ask the gateway about recent links that have no payment recorded."""
	names = frappe.get_all(
		LINK_DOCTYPE,
		filters={
			"gateway": ["is", "set"],
			"payment_entry": ["is", "not set"],
			"expires_on": [">", add_days(now_datetime(), -1)],
		},
		pluck="name",
		order_by="creation desc",
		limit=RECONCILE_LIMIT,
	)
	recorded = 0
	for name in names:
		frappe.db.savepoint("dn_gateway_check")
		try:
			if check_link(name, "Hourly check") == PAID:
				recorded += 1
		except Exception:
			frappe.db.rollback(save_point="dn_gateway_check")
			frappe.log_error(title=f"Due Nudge: payment check failed for {name}")
		if not frappe.flags.in_test:
			frappe.db.commit()
	return recorded


# ------------------------------------------------------------------ browser return


def return_to_pay_page(link_name: str | None, state: str) -> None:
	"""Send the customer's browser back to the pay page of the reminder, with the result."""
	from due_nudge.payments import page_url

	result = {PAID: "paid", PENDING: "pending"}.get(state, "failed")
	draft = frappe.db.get_value(LINK_DOCTYPE, link_name, "draft") if link_name else None
	token = frappe.db.get_value("Collection Draft", draft, "pay_token") if draft else None
	location = f"{page_url(token)}&r={result}" if token else get_url(f"/dn-pay?r={result}")
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = location


def confirm_from_return(link_name: str | None, source: str) -> str:
	"""Browser returns and webhooks: ask the gateway; never fail the customer's page."""
	if not link_name:
		return FAILED
	frappe.db.savepoint("dn_gateway_return")
	try:
		return check_link(link_name, source)
	except Exception:
		frappe.db.rollback(save_point="dn_gateway_return")
		frappe.log_error(title=f"Due Nudge: {source} for {link_name}")
		return PENDING
