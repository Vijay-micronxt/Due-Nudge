"""Payment links: one ERPNext Payment Request per invoice, made when a reminder is sent.

Rules (Phase 3):

- A link is an ERPNext Payment Request for one Sales Invoice. Due Nudge records each one
  in Collection Payment Link. The gateway is the company's Collection Payment Gateway
  (Razorpay, Paytm or Mswipe, see ``due_nudge.gateways``); a company without one uses the
  ERPNext Payment Gateway Account in Collection Settings (payments app).
- The amount is what the reminder chases for that invoice now (Payment Ledger, net of
  credits). An active, unexpired link for the same amount is reused; a link for another
  amount is cancelled and a new one made, so a customer can never pay an old, higher amount.
- Cancelling a link cancels its Payment Request and its open Integration Requests (the
  gateway's checkout page then refuses the token).
- Making a link can fail (gateway down, bad settings). The reminder still goes out without
  that link; the failure is noted on the draft and logged.
- Messages never contain a link typed by a person or a model. Templates get markers
  (``https://pay-link.invalid/...``) that the sender swaps for real URLs at send time.

Customers reach the links through the email's per-invoice "Pay now" links, or through
the pay page (``/dn-pay?t=<token>``) that lists every invoice of the reminder.
"""

from __future__ import annotations

import re
import secrets
from contextlib import contextmanager
from urllib.parse import quote

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import add_days, flt, get_url, now_datetime

DOCTYPE = "Collection Payment Link"
ACTIVE, PAID, CANCELLED, EXPIRED = "Active", "Paid", "Cancelled", "Expired"

# Markers are https URLs on the reserved .invalid domain: the rich-text editor keeps them
# when a person edits a draft, and they never resolve if one ever escaped.
MARK_HOST = "https://pay-link.invalid/"
MARK_PAGE = MARK_HOST + "page"
MARK_INVOICE = MARK_HOST + "invoice/"
PAGE_ROUTE = "dn-pay"
DEFAULT_EXPIRY_DAYS = 7
PAID_OUTCOME = "paid"


class PaymentLinkError(Exception):
	"""A link could not be made; the message goes out without it."""


def links_enabled(settings, company: str | None = None) -> bool:
	"""Links are on and there is a gateway (for this company, or for any when company is None)."""
	if not settings.get("payment_links_enabled"):
		return False
	if settings.get("payment_gateway_account"):
		return True
	from due_nudge.due_nudge.doctype.collection_payment_gateway.collection_payment_gateway import (
		has_enabled_gateway,
	)

	return has_enabled_gateway(company)


def invoice_marker(sales_invoice: str) -> str:
	return f"{MARK_INVOICE}{sales_invoice}"


@contextmanager
def as_administrator():
	"""Payment Requests are made by the system, whoever approved the reminder."""
	user = frappe.session.user
	frappe.set_user("Administrator")
	try:
		yield
	finally:
		frappe.set_user(user)


# ------------------------------------------------------------------ amounts


def amounts_for_draft(draft, current: dict[str, float] | None = None) -> dict[str, float]:
	"""Amount to request per invoice: the sum of the draft's lines for that invoice.

	``current``: amounts by draft row name from the pre-send check, if it just ran.
	"""
	out: dict[str, float] = {}
	for row in draft.invoices:
		amount = flt(current.get(row.name) if current and row.name in current else row.outstanding_amount)
		out[row.sales_invoice] = flt(out.get(row.sales_invoice, 0) + amount, 2)
	return {si: amount for si, amount in out.items() if amount > 0}


def invoice_amount_now(sales_invoice: str) -> float:
	"""What is still to collect on an invoice now, net of credits (0 if paid or cancelled)."""
	from due_nudge import instalments

	inv = frappe.db.get_value(
		"Sales Invoice", sales_invoice, ["customer", "company", "currency", "docstatus"], as_dict=True
	)
	if not inv or inv.docstatus != 1:
		return 0.0
	lines = instalments.live_lines(inv.customer, inv.company, inv.currency).get(sales_invoice, {})
	return flt(sum(flt(line["outstanding_amount"]) for line in lines.values()), 2)


# ------------------------------------------------------------------ links


def active_link(sales_invoice: str):
	return frappe.db.get_value(
		DOCTYPE,
		{"sales_invoice": sales_invoice, "status": ACTIVE},
		["name", "amount", "url", "payment_request", "expires_on", "gateway", "company"],
		as_dict=True,
		order_by="creation desc",
	)


def _payment_in_progress(payment_request: str) -> bool:
	"""The customer has authorised a payment on this request; do not cancel it under them."""
	return bool(
		frappe.db.exists(
			"Integration Request",
			{
				"reference_doctype": "Payment Request",
				"reference_docname": payment_request,
				"status": ["in", ["Authorized", "Completed"]],
			},
		)
	)


def close_link(link_name: str, status: str, reason: str) -> bool:
	"""Cancel (or mark paid) one link and its Payment Request. False if a payment is under way."""
	link = frappe.db.get_value(
		DOCTYPE,
		link_name,
		["name", "payment_request", "status", "gateway", "gateway_reference", "company"],
		as_dict=True,
	)
	if not link or link.status != ACTIVE:
		return False
	if link.gateway:
		outcome = _close_at_gateway(link, reason)
		if outcome is None:
			return False
		if outcome == PAID_OUTCOME:
			return True
		reason = outcome
	pr_status = None
	if link.payment_request:
		pr = frappe.db.get_value(
			"Payment Request", link.payment_request, ["docstatus", "status"], as_dict=True
		)
		pr_status = pr.status if pr else None
		if pr and pr.status == "Paid":
			status, reason = PAID, reason or _("Paid through the link")
		elif pr and pr.docstatus == 1:
			if _payment_in_progress(link.payment_request):
				return False
			with as_administrator():
				reason = _cancel_payment_request(link.payment_request, reason)
		elif pr and pr.docstatus == 0:
			with as_administrator():
				frappe.delete_doc(
					"Payment Request", link.payment_request, ignore_permissions=True, force=True
				)
		# The checkout page refuses a cancelled Integration Request's token.
		for ireq in frappe.get_all(
			"Integration Request",
			filters={
				"reference_doctype": "Payment Request",
				"reference_docname": link.payment_request,
				"status": "Queued",
			},
			pluck="name",
		):
			frappe.db.set_value("Integration Request", ireq, "status", "Cancelled")
	frappe.db.set_value(
		DOCTYPE,
		link_name,
		{"status": status, "closed_on": now_datetime(), "reason": reason or pr_status},
	)
	return True


def _close_at_gateway(link, reason: str) -> str | None:
	"""Before closing a gateway link: record a payment the gateway already took (returns PAID),
	refuse while one is under way (None), else cancel it there. Returns the reason to keep."""
	from due_nudge import gateways

	provider = gateways.provider_for_link(link)
	if not provider:
		return reason
	try:
		status = provider.status(link)
	except gateways.GatewayError as exc:
		status = gateways.PaymentStatus(detail=str(exc))
	if status.paid:
		gateways.record_payment(link.name, status, "Closing the link")
		return PAID_OUTCOME
	if status.state == gateways.PENDING:
		return None
	try:
		provider.cancel(link)
	except gateways.GatewayError as exc:
		reason = _("{0} (could not cancel it at {1}: {2})").format(reason, link.gateway, exc)
	return reason


def _cancel_payment_request(name: str, reason: str) -> str:
	"""Cancel through ERPNext. A bank Payment Entry against the invoice is linked by ERPNext
	to the open request (it becomes Partially Paid), which blocks a plain cancel; the request
	is then cancelled without that link check, since its checkout still asks for the old,
	higher amount. The Payment Entry keeps its reference; no accounting entry changes.
	"""
	doc = frappe.get_doc("Payment Request", name)
	doc.flags.ignore_permissions = True
	frappe.db.savepoint("dn_cancel_pr")
	try:
		doc.cancel()
		return reason
	except frappe.LinkExistsError:
		frappe.db.rollback(save_point="dn_cancel_pr")
		frappe.clear_last_message()
		doc = frappe.get_doc("Payment Request", name)
		doc.flags.ignore_permissions = True
		doc.flags.ignore_links = True
		doc.cancel()
		return _("{0} (the request was linked to a Payment Entry and was cancelled anyway)").format(reason)


def _direct_payment_request(sales_invoice: str, amount: float, provider, email: str | None):
	"""A submitted Payment Request with no ERPNext gateway: Due Nudge's gateway makes the link,
	and ERPNext posts the Payment Entry to the gateway's receiving account when it is paid."""
	from erpnext.accounts.doctype.payment_request.payment_request import make_payment_request

	with as_administrator():
		pr = make_payment_request(
			dt="Sales Invoice", dn=sales_invoice, recipient_id=email, mute_email=1, return_doc=1
		)
		pr.update(
			{
				"payment_gateway_account": None,
				"payment_gateway": None,
				"payment_channel": None,
				"payment_account": provider.doc.payment_account,
				"mode_of_payment": provider.doc.mode_of_payment,
				"grand_total": flt(amount, 2),
			}
		)
		pr.flags.mute_email = True
		pr.flags.ignore_permissions = True
		if pr.is_new():
			pr.insert()
		else:
			pr.save()
		pr.submit()
	return pr


def _create_payment_request(sales_invoice: str, amount: float, settings, email: str | None):
	from erpnext.accounts.doctype.payment_request.payment_request import make_payment_request

	with as_administrator():
		pr = make_payment_request(
			dt="Sales Invoice",
			dn=sales_invoice,
			payment_gateway_account=settings.payment_gateway_account,
			recipient_id=email,
			mute_email=1,
			return_doc=1,
		)
		pr.grand_total = flt(amount, 2)
		pr.flags.mute_email = True  # the reminder carries the link; ERPNext must not email it too
		pr.flags.ignore_permissions = True
		if pr.is_new():
			pr.insert()
		pr.submit()
		url = pr.get_payment_url()
		if not url:
			raise PaymentLinkError(_("The payment gateway returned no URL"))
		pr.db_set({"payment_url": url, "status": "Initiated"})
	return pr, url


def get_or_create_link(sales_invoice: str, amount: float, settings, *, draft=None, email=None) -> str:
	"""URL of an active link for this invoice and amount, made if needed. Raises PaymentLinkError."""
	return get_or_create_link_doc(sales_invoice, amount, settings, draft=draft, email=email).url


def get_or_create_link_doc(sales_invoice: str, amount: float, settings, *, draft=None, email=None):
	"""The active Collection Payment Link for this invoice and amount, made if needed."""
	amount = flt(amount, 2)
	if amount <= 0:
		raise PaymentLinkError(_("Nothing to pay on {0}").format(sales_invoice))
	link = active_link(sales_invoice)
	if link:
		expired = link.expires_on and link.expires_on <= now_datetime()
		if not expired and flt(link.amount, 2) == amount:
			return frappe.get_doc(DOCTYPE, link.name)
		reason = (
			_("Expired")
			if expired
			else _("Amount changed from {0} to {1}").format(flt(link.amount, 2), amount)
		)
		if not close_link(link.name, EXPIRED if expired else CANCELLED, reason):
			raise PaymentLinkError(_("A payment on {0} is in progress").format(sales_invoice))
	inv = frappe.db.get_value(
		"Sales Invoice", sales_invoice, ["customer", "company", "currency"], as_dict=True
	)
	from due_nudge import gateways

	provider = gateways.provider_for(inv.company)
	if provider:
		return _create_gateway_link(provider, inv, sales_invoice, amount, settings, draft, email)
	if not settings.get("payment_gateway_account"):
		raise PaymentLinkError(_("No payment gateway is set up for {0}").format(inv.company))
	try:
		pr, url = _create_payment_request(sales_invoice, amount, settings, email)
	except Exception as exc:
		raise PaymentLinkError(frappe.utils.strip_html(str(exc)) or exc.__class__.__name__) from exc
	expiry = int(settings.get("payment_link_expiry_days") or DEFAULT_EXPIRY_DAYS)
	doc = frappe.get_doc(
		{
			"doctype": DOCTYPE,
			"status": ACTIVE,
			"customer": inv.customer,
			"company": inv.company,
			"currency": inv.currency,
			"sales_invoice": sales_invoice,
			"amount": amount,
			"payment_request": pr.name,
			"url": url,
			"draft": draft.name if draft else None,
			"expires_on": add_days(now_datetime(), expiry),
		}
	)
	doc.flags.ignore_permissions = True
	doc.insert()
	return doc


def _create_gateway_link(provider, inv, sales_invoice: str, amount: float, settings, draft, email):
	"""Payment Request, then the link record (its name is the gateway's reference), then the
	link at the gateway. Any failure raises PaymentLinkError; the caller rolls back."""
	from due_nudge import gateways

	if provider.currencies and inv.currency not in provider.currencies:
		raise PaymentLinkError(
			_("{0} takes {1} only; {2} is in {3}").format(
				provider.name, ", ".join(sorted(provider.currencies)), sales_invoice, inv.currency
			)
		)
	if provider.checkout_on_click and not draft:
		raise PaymentLinkError(_("{0} links are opened from a reminder's pay page").format(provider.name))
	expiry = int(settings.get("payment_link_expiry_days") or DEFAULT_EXPIRY_DAYS)
	try:
		pr = _direct_payment_request(sales_invoice, amount, provider, email)
		doc = frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"status": ACTIVE,
				"customer": inv.customer,
				"company": inv.company,
				"currency": inv.currency,
				"sales_invoice": sales_invoice,
				"amount": amount,
				"payment_request": pr.name,
				"gateway": provider.name,
				"draft": draft.name if draft else None,
				"expires_on": add_days(now_datetime(), expiry),
			}
		)
		doc.flags.ignore_permissions = True
		doc.insert()
		url, reference = provider.create(doc, gateways.payer_for(inv.customer, draft, email))
	except gateways.GatewayError as exc:
		raise PaymentLinkError(str(exc)) from exc
	except PaymentLinkError:
		raise
	except Exception as exc:
		raise PaymentLinkError(frappe.utils.strip_html(str(exc)) or exc.__class__.__name__) from exc
	if not url:  # checkout on click: the reminder links to the pay page
		url = f"{page_url(ensure_pay_token(draft))}&i={quote(sales_invoice)}"
	doc.db_set({"url": url, "gateway_reference": reference})
	pr.db_set({"payment_url": url, "status": "Initiated"})
	return doc


def sync_invoice_links(sales_invoice: str) -> list[str]:
	"""After a settlement: close links that are paid or ask for more than is now due."""
	link = active_link(sales_invoice)
	if not link:
		return []
	now_due = invoice_amount_now(sales_invoice)
	pr_status = (
		frappe.db.get_value("Payment Request", link.payment_request, "status")
		if link.payment_request
		else None
	)
	if pr_status == "Paid":
		close_link(link.name, PAID, _("Paid through the link"))
		return [link.name]
	if now_due <= 0:
		close_link(link.name, CANCELLED, _("Invoice settled"))
		return [link.name]
	if flt(link.amount, 2) > now_due:
		close_link(
			link.name, CANCELLED, _("Amount due fell from {0} to {1}").format(flt(link.amount, 2), now_due)
		)
		return [link.name]
	return []


def expire_links() -> int:
	"""Daily: links past their expiry are cancelled and never reused."""
	count = 0
	for name in frappe.get_all(
		DOCTYPE, filters={"status": ACTIVE, "expires_on": ["<", now_datetime()]}, pluck="name"
	):
		if close_link(name, EXPIRED, _("Expired")):
			count += 1
	return count


# ------------------------------------------------------------------ send time


def ensure_pay_token(draft) -> str:
	if not draft.get("pay_token"):
		draft.pay_token = secrets.token_urlsafe(24)
		frappe.db.set_value(
			"Collection Draft", draft.name, "pay_token", draft.pay_token, update_modified=False
		)
	return draft.pay_token


def page_url(token: str) -> str:
	return get_url(f"/{PAGE_ROUTE}?t={token}")


def prepare_links(draft, settings, current: dict[str, float] | None = None, *, dry_run: bool = False) -> dict:
	"""Make or reuse a link per invoice of the draft. Never raises.

	Returns {"invoices": {si: url}, "page": url or None, "single": url or None, "failed": {si: reason}}.
	In dry run no Payment Request is made unless the settings allow it: markers become the
	pay page address and per-invoice links are left out.
	"""
	out = {"invoices": {}, "page": None, "single": None, "failed": {}}
	if not links_enabled(settings, draft.company):
		return out
	out["page"] = page_url(ensure_pay_token(draft))
	if dry_run and not settings.get("payment_links_in_dry_run"):
		_set_note(draft, _("Dry run: no payment links made (pay page address only)"))
		return out
	email = (draft.get("recipients") or "").split(",")[0].strip() or None
	for si, amount in amounts_for_draft(draft, current).items():
		savepoint = "dn_payment_link"
		frappe.db.savepoint(savepoint)
		try:
			out["invoices"][si] = get_or_create_link(si, amount, settings, draft=draft, email=email)
		except Exception as exc:
			frappe.db.rollback(save_point=savepoint)
			out["failed"][si] = str(exc) if isinstance(exc, PaymentLinkError) else exc.__class__.__name__
			frappe.log_error(title=f"Due Nudge: payment link failed for {si} ({draft.name})")
	if len(out["invoices"]) == 1 and not out["failed"]:
		out["single"] = next(iter(out["invoices"].values()))
	note = _("{0} payment link(s) ready").format(len(out["invoices"]))
	if out["failed"]:
		note += ". " + _("No link for: {0}").format(
			"; ".join(f"{si} ({reason})" for si, reason in out["failed"].items())
		)
	_set_note(draft, note)
	return out


def _set_note(draft, note: str) -> None:
	frappe.db.set_value("Collection Draft", draft.name, "payment_link_note", note, update_modified=False)
	draft.payment_link_note = note


def payload_summary(links: dict | None) -> dict | None:
	"""What the audit trail records about the links of one message (None when links are off)."""
	if not links or not links.get("page"):
		return None
	return {
		"page": links.get("page"),
		"invoices": links.get("invoices") or {},
		"failed": links.get("failed") or {},
	}


_MARK = re.escape(MARK_HOST)
_ANCHOR = re.compile(rf"<a\b[^>]*href=[\"']({_MARK}[^\"']*)[\"'][^>]*>(.*?)</a>", re.I | re.S)
_BARE = re.compile(rf"{_MARK}(?:page|invoice/[^\s<\"'&]+)")


def _url_for(marker: str, links: dict) -> str | None:
	if marker == MARK_PAGE:
		return links.get("single") or links.get("page")
	if marker.startswith(MARK_INVOICE):
		return links.get("invoices", {}).get(marker[len(MARK_INVOICE) :])
	return None


def apply_to_html(html: str | None, links: dict) -> str:
	"""Swap link markers for real URLs; drop a link that could not be made."""
	if not html:
		return html or ""

	def anchor(m):
		url = _url_for(m.group(1), links)
		if not url:
			return ""
		return m.group(0).replace(m.group(1), frappe.utils.escape_html(url), 1)

	html = _ANCHOR.sub(anchor, html)
	return _BARE.sub(lambda m: frappe.utils.escape_html(_url_for(m.group(0), links) or ""), html)


def apply_to_parameters(parameters: list[str], links: dict) -> list[str]:
	return [
		(_url_for(p, links) or "-") if isinstance(p, str) and p.startswith(MARK_HOST) else p
		for p in parameters
	]


def preview(text: str | None) -> str:
	"""Draft preview: markers read as a note, since links are made at send time."""
	if not text:
		return text or ""
	text = _ANCHOR.sub(lambda m: f"<u>{m.group(2)}</u> <i>(link added when sent)</i>", text)
	return _BARE.sub("[payment link added when sent]", text)


# ------------------------------------------------------------------ pay page


def draft_for_token(token: str | None):
	if not token or len(token) < 16:
		return None
	name = frappe.db.get_value("Collection Draft", {"pay_token": token}, "name")
	return frappe.get_doc("Collection Draft", name) if name else None


RESULTS = {"paid", "pending", "failed"}


def page_context(token: str | None, result: str | None = None, invoice: str | None = None) -> dict:
	"""What the pay page shows: the reminder's invoices, what is due now, and their links.

	``result``: set when the customer comes back from a gateway (paid, pending or failed).
	"""
	result = result if result in RESULTS else None
	draft = draft_for_token(token)
	if not draft:
		return {"valid": False, "result": result}
	from due_nudge.settings import get_settings

	settings = get_settings()
	expiry = int(settings.get("payment_link_expiry_days") or DEFAULT_EXPIRY_DAYS)
	if not draft.sent_on or add_days(draft.sent_on, expiry * 4) < now_datetime():
		return {"valid": False, "expired": True, "result": result}
	enabled = links_enabled(settings, draft.company)
	rows = []
	for si in dict.fromkeys(r.sales_invoice for r in draft.invoices):
		due = invoice_amount_now(si)
		link = active_link(si) if due > 0 else None
		usable = (
			link
			and not _checkout_on_click(link)
			and flt(link.amount, 2) <= due
			and (not link.expires_on or link.expires_on > now_datetime())
		)
		rows.append(
			{
				"invoice": si,
				"due": due,
				"due_formatted": frappe.utils.fmt_money(due, currency=draft.currency),
				"url": link.url if usable else None,
				"can_refresh": due > 0 and not usable and enabled,
				"selected": si == invoice,
			}
		)
	return {
		"valid": True,
		"result": result,
		"token": token,
		"company": draft.company,
		"customer_name": draft.customer_name or draft.customer,
		"rows": rows,
		"total_due": frappe.utils.fmt_money(sum(r["due"] for r in rows), currency=draft.currency),
	}


def _checkout_on_click(link) -> bool:
	"""Links whose gateway checkout is started from the pay page (Paytm)."""
	if not link.get("gateway"):
		return False
	from due_nudge import gateways

	cls = gateways.PROVIDERS.get(link.gateway)
	return bool(cls and frappe.get_attr(cls).checkout_on_click)


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=20, seconds=60 * 60)
def refresh_link(token: str, invoice: str) -> dict:
	"""Pay page: the address to pay an invoice at. Makes a new link when the old one expired or
	no longer matches the amount; for Paytm, starts the gateway checkout."""
	from due_nudge.settings import get_settings

	draft = draft_for_token(token)
	if not draft or invoice not in {r.sales_invoice for r in draft.invoices}:
		frappe.throw(_("This payment page is not valid."), frappe.PermissionError)
	context = page_context(token)
	if not context.get("valid"):
		frappe.throw(_("This payment page has expired. Please contact us."))
	settings = get_settings()
	if not links_enabled(settings) or settings.kill_switch:
		frappe.throw(_("Online payment is not available. Please contact us."))
	due = invoice_amount_now(invoice)
	if due <= 0:
		return {"paid": True}
	from due_nudge import gateways

	try:
		link = get_or_create_link_doc(invoice, due, settings, draft=draft)
		url = link.url
		if _checkout_on_click(link):
			provider = gateways.provider_for_link(link)
			if not provider:
				raise PaymentLinkError(_("The payment gateway is not available"))
			url = provider.checkout(link, gateways.payer_for(link.customer, draft))
	except (PaymentLinkError, gateways.GatewayError) as exc:
		frappe.log_error(title=f"Due Nudge: pay page link failed for {invoice}", message=str(exc))
		frappe.throw(_("Online payment is not available right now. Please try later or contact us."))
	return {"url": url}  # a POST request commits when it ends
