"""Stop chasing when money arrives (Phase 3).

Any settlement of a customer's invoices (Payment Entry, Journal Entry, credit note,
or a cancellation of one of them) re-reads the customer's balances from the ledger,
with the same calculation as the scan and the pre-send check (instalments.live_lines):

- open drafts (Draft, Pending Approval, Approved) with nothing left to collect are
  Expired, and their reminder records released;
- open drafts with some lines paid are trimmed to what is still due (and re-rendered,
  or sent back for approval when a person edited the message);
- payment links that are paid, or that ask for more than is now due, are cancelled;
- a Sent reminder whose line was part paid is released for the same stage again only
  when its rule says so ("Remind Again After Part Payment");
- when the customer owes nothing any more, a comment on the Customer says so.

A cancelled payment needs no special step: the next scan sees the balance again and
reminds at the stage the line has reached, since Sent reminders still block earlier stages.

Work runs after the transaction commits (a background job), so a slow step never holds
up or fails the accountant's submit.
"""

from __future__ import annotations

import traceback

import frappe
from frappe import _
from frappe.utils import add_days, flt, fmt_money, now_datetime

from due_nudge import message_log
from due_nudge.constants import (
	APPROVED,
	CHANNEL_EMAIL,
	CHANNEL_WHATSAPP,
	DRAFT,
	EXPIRED,
	PENDING_APPROVAL,
)

OPEN_DRAFT_STATUSES = (DRAFT, PENDING_APPROVAL, APPROVED)
THANK_YOU = "Collection Thank You"
THANK_YOU_MAX_AGE_DAYS = 3
THANK_YOU_LOOKBACK_DAYS = 90

TY_QUEUED, TY_SENT, TY_DRY_RUN, TY_SKIPPED, TY_FAILED, TY_CANCELLED = (
	"Queued",
	"Sent",
	"Dry Run",
	"Skipped",
	"Failed",
	"Cancelled",
)


# ------------------------------------------------------------------ doc events


def _customers_and_invoices_of(doc) -> tuple[set[str], set[str]]:
	customers: set[str] = set()
	invoices: set[str] = set()
	if doc.doctype == "Payment Entry":
		if doc.party_type == "Customer" and doc.party:
			customers.add(doc.party)
		invoices |= {r.reference_name for r in doc.references if r.reference_doctype == "Sales Invoice"}
	elif doc.doctype == "Journal Entry":
		for row in doc.accounts:
			if row.party_type == "Customer" and row.party:
				customers.add(row.party)
			if row.reference_type == "Sales Invoice" and row.reference_name:
				invoices.add(row.reference_name)
	elif doc.doctype == "Sales Invoice":
		customers.add(doc.customer)
		invoices.add(doc.return_against if doc.is_return and doc.return_against else doc.name)
	return customers, invoices


def on_settlement(doc, method=None) -> None:
	"""doc_events hook: Payment Entry, Journal Entry, Sales Invoice (credit notes and cancels)."""
	if doc.doctype == "Sales Invoice" and method == "on_submit" and not doc.is_return:
		return  # a new invoice settles nothing
	customers, invoices = _customers_and_invoices_of(doc)
	if not customers:
		return
	cancelled = method == "on_cancel"
	if doc.doctype == "Payment Entry":
		if cancelled:
			cancel_thank_yous(doc.name)
		elif doc.payment_type == "Receive":
			queue_thank_you(doc, invoices)
	label = f"{doc.doctype} {doc.name}" + (" cancelled" if cancelled else "")
	for customer in sorted(customers):
		run(customer, sorted(invoices), label)


def run(customer: str, invoices: list[str], label: str) -> None:
	"""A background job after the commit. Tests run it at once when they ask for it
	(``frappe.flags.dn_settle_now``), so older tests can still model a payment that
	arrives while a send is pending."""
	if frappe.flags.in_test:
		if frappe.flags.dn_settle_now:
			reconcile_customer(customer, invoices, label)
		return
	if frappe.flags.in_migrate or frappe.flags.in_install:
		return
	frappe.enqueue(
		"due_nudge.settlement.reconcile_customer",
		queue="short",
		enqueue_after_commit=True,
		customer=customer,
		invoices=invoices,
		label=label,
	)


# ------------------------------------------------------------------ reconcile


def reconcile_customer(customer: str, invoices: list[str] | None = None, label: str = "") -> dict:
	"""Bring one customer's open drafts, links and reminders in line with the ledger."""
	from due_nudge import payments, reminders

	out = {"expired": [], "trimmed": [], "links_closed": [], "released": []}
	frappe.db.savepoint("dn_settlement")
	try:
		frappe.db.sql("select name from `tabCustomer` where name = %s for update", customer)
		for name in frappe.get_all(
			"Collection Draft",
			# Replies (Phase 4) answer the customer; they are not trimmed like reminders.
			filters={
				"customer": customer,
				"status": ["in", OPEN_DRAFT_STATUSES],
				"draft_type": ["!=", "Reply"],
			},
			pluck="name",
		):
			result = _reconcile_draft(name, label)
			if result:
				out[result].append(name)
		touched = set(invoices or [])
		touched |= set(
			frappe.get_all(
				payments.DOCTYPE,
				filters={"customer": customer, "status": payments.ACTIVE},
				pluck="sales_invoice",
			)
		)
		for si in sorted(touched):
			out["links_closed"] += payments.sync_invoice_links(si)
		out["released"] = reminders.release_after_part_payment(invoices or [])
		# Phase 4: promises paid in full are kept; "already paid" claims are confirmed.
		from due_nudge import holds, promises

		out["promises"] = promises.on_payment(customer, invoices or None)
		out["claims_confirmed"] = holds.confirm_paid_claims(customer)
		_note_if_settled(customer, label)
	except Exception:
		# Never fail the accountant's document; the pre-send check still protects every send.
		frappe.db.rollback(save_point="dn_settlement")
		frappe.log_error(title=f"Due Nudge: settlement check failed for {customer}")
		out["error"] = True
	if not frappe.flags.in_test:
		frappe.db.commit()
	return out


def _reconcile_draft(name: str, label: str) -> str | None:
	from due_nudge import drafts, sending

	draft = frappe.get_doc("Collection Draft", name, for_update=True)
	if draft.status not in OPEN_DRAFT_STATUSES:
		return None
	check = sending.pre_send_check(draft)
	frappe.db.set_value("Collection Draft", name, "pre_send_outstanding", check.total, update_modified=False)
	if check.all_paid:
		drafts.set_system_status(
			name, EXPIRED, _("Paid: nothing left to collect after {0}").format(label or _("a settlement"))
		)
		return "expired"
	if check.changed:
		result = sending.refresh_draft_after_change(draft, check, at_send=False)
		if result == sending.REFRESH_CANCELLED:
			return "expired"
		return "trimmed"
	return None


def customer_balance(customer: str) -> float:
	"""What the customer owes across companies, net of advances (Payment Ledger)."""
	return flt(
		frappe.db.sql(
			"""
			select sum(amount) from `tabPayment Ledger Entry`
			where party_type = 'Customer' and party = %s and delinked = 0
			and account_type = 'Receivable'
			""",
			customer,
		)[0][0],
		2,
	)


def _note_if_settled(customer: str, label: str) -> None:
	if not frappe.db.exists("Collection Reminder", {"customer": customer}):
		return  # never chased: nothing to say
	if customer_balance(customer) > 0:
		return
	frappe.get_doc("Customer", customer).add_comment(
		"Info",
		_("Due Nudge: nothing left to collect after {0}; reminders stop.").format(label or _("a settlement")),
	)


# ------------------------------------------------------------------ thank-you


def queue_thank_you(pe, invoices: set[str]) -> str | None:
	"""Queue a thank-you for a payment from a customer we reminded (setting, off by default)."""
	from due_nudge.settings import get_settings

	settings = get_settings()
	if not settings.get("thank_you_enabled") or pe.party_type != "Customer":
		return None
	since = add_days(now_datetime(), -THANK_YOU_LOOKBACK_DAYS)
	filters = {"customer": pe.party, "status": "Sent", "sent_on": [">=", since]}
	if invoices:
		filters["sales_invoice"] = ["in", sorted(invoices)]
	if not frappe.db.exists("Collection Reminder", filters):
		return None
	if frappe.db.exists(THANK_YOU, {"payment_entry": pe.name, "status": ["!=", TY_CANCELLED]}):
		return None
	doc = frappe.get_doc(
		{
			"doctype": THANK_YOU,
			"status": TY_QUEUED,
			"customer": pe.party,
			"customer_name": frappe.db.get_value("Customer", pe.party, "customer_name"),
			"company": pe.company,
			"payment_entry": pe.name,
			"currency": pe.paid_from_account_currency,
			"amount": pe.paid_amount,
		}
	)
	doc.flags.ignore_permissions = True
	doc.insert()
	return doc.name


def cancel_thank_yous(payment_entry: str) -> None:
	for name in frappe.get_all(
		THANK_YOU, filters={"payment_entry": payment_entry, "status": TY_QUEUED}, pluck="name"
	):
		_finish(name, TY_CANCELLED, _("The payment was cancelled"))


def _finish(name: str, status: str, reason: str | None = None, **values) -> None:
	frappe.db.set_value(
		THANK_YOU, name, {"status": status, "reason": reason, "processed_on": now_datetime(), **values}
	)


def thank_you_context(ty) -> dict:
	from due_nudge import drafts

	contact_name = drafts.resolve_recipients(ty.customer, None)[2]
	return {
		"customer": ty.customer,
		"customer_name": ty.customer_name or ty.customer,
		"contact_name": contact_name or ty.customer_name or ty.customer,
		"company": ty.company,
		"amount_received": flt(ty.amount, 2),
		"amount_received_formatted": fmt_money(ty.amount, currency=ty.currency),
		"currency": ty.currency,
		"payment_entry": ty.payment_entry,
	}


def process_thank_yous(now=None) -> dict:
	"""Hourly: send queued thank-yous within the send rules. Never counted in the daily cap."""
	from due_nudge import guards
	from due_nudge.settings import get_settings

	now = now or now_datetime()
	settings = get_settings()
	counts: dict[str, int] = {}
	for name in frappe.get_all(THANK_YOU, filters={"status": TY_QUEUED}, pluck="name", order_by="creation"):
		ty = frappe.get_doc(THANK_YOU, name)
		if not settings.get("thank_you_enabled"):
			outcome = (TY_SKIPPED, _("Thank-you messages were turned off"))
		elif ty.creation < add_days(now, -THANK_YOU_MAX_AGE_DAYS):
			outcome = (TY_SKIPPED, _("Not sent within {0} days").format(THANK_YOU_MAX_AGE_DAYS))
		else:
			gate = guards.sending_allowed(settings, now, channel=None)
			if not gate.ok:
				counts["waiting"] = counts.get("waiting", 0) + 1
				continue  # kill switch, disabled, holiday, quiet hours: try next hour
			cap = int(settings.daily_cap_per_customer or 0)
			if guards.is_daily_cap_reached(ty.customer, cap, now):
				counts["waiting"] = counts.get("waiting", 0) + 1
				continue
			try:
				outcome = _send_thank_you(ty, settings, now)
			except Exception:
				frappe.log_error(title=f"Due Nudge: thank-you failed for {ty.name}")
				outcome = (TY_FAILED, traceback.format_exc(limit=-3))
		if outcome:
			_finish(ty.name, outcome[0], outcome[1], **(outcome[2] if len(outcome) > 2 else {}))
			counts[outcome[0]] = counts.get(outcome[0], 0) + 1
		if not frappe.flags.in_test:
			frappe.db.commit()
	return counts


def _channel_for(ty, settings) -> tuple[str | None, str]:
	"""WhatsApp when a template is set and the customer may get WhatsApp; else email."""
	from due_nudge import drafts, guards, phones

	reasons = []
	if (
		settings.get("thank_you_whatsapp_template")
		and settings.whatsapp_enabled
		and not settings.whatsapp_paused
	):
		block = guards.customer_contact_block(ty.customer, CHANNEL_WHATSAPP, settings)
		number = phones.resolve_whatsapp_number(
			ty.customer, guards.get_profile(ty.customer), settings.default_country_code or "91"
		)[0]
		if block.ok and number:
			return CHANNEL_WHATSAPP, number
		reasons.append(block.reason if not block.ok else _("no WhatsApp number"))
	if settings.get("thank_you_email_template") and settings.email_enabled:
		block = guards.customer_contact_block(ty.customer, CHANNEL_EMAIL, settings)
		emails = drafts.resolve_recipients(ty.customer, guards.get_profile(ty.customer))[0]
		if block.ok and emails:
			return CHANNEL_EMAIL, ", ".join(emails)
		reasons.append(block.reason if not block.ok else _("no email address"))
	return None, "; ".join(reasons) or _("No channel set up for thank-you messages")


def _send_thank_you(ty, settings, now):
	from due_nudge.settings import is_kill_switch_on

	channel, to = _channel_for(ty, settings)
	if not channel:
		return (TY_SKIPPED, to)
	if is_kill_switch_on():
		return None  # stays Queued
	dry_run = bool(frappe.db.get_single_value("Collection Settings", "dry_run", cache=False))
	context = thank_you_context(ty)
	who = frappe._dict(customer=ty.customer, customer_name=ty.customer_name, name=None)
	if channel == CHANNEL_WHATSAPP:
		return _send_thank_you_whatsapp(ty, settings, context, who, to, dry_run)
	template = frappe.get_doc("Email Template", settings.thank_you_email_template)
	subject = frappe.render_template(template.subject or "", context).strip()
	body = frappe.render_template(template.response_ or "", context)
	request = {"channel": CHANNEL_EMAIL, "recipients": to, "subject": subject, "message": body}
	if dry_run:
		log = message_log.log_outbound(
			who,
			message_log.L_DRY_RUN,
			channel=CHANNEL_EMAIL,
			email=to,
			content=body,
			is_dry_run=True,
			request=request,
		)
		return (TY_DRY_RUN, _("Dry run: logged only, not sent"), {"channel": channel, "message_log": log})
	frappe.sendmail(
		recipients=[e.strip() for e in to.split(",")],
		subject=subject,
		message=body,
		reference_doctype=THANK_YOU,
		reference_name=ty.name,
		delayed=True,
	)
	log = message_log.log_outbound(
		who, message_log.L_QUEUED, channel=CHANNEL_EMAIL, email=to, content=body, request=request
	)
	return (TY_SENT, _("Queued by email"), {"channel": channel, "message_log": log})


def _send_thank_you_whatsapp(ty, settings, context, who, to, dry_run):
	from due_nudge import whatsapp_sending, whatsapp_templates
	from due_nudge.providers import base, get_provider
	from due_nudge.providers.dry_run import DryRunProvider

	template = settings.thank_you_whatsapp_template
	parameters = [
		whatsapp_templates.clean_parameter(context["customer_name"]),
		whatsapp_templates.clean_parameter(context["amount_received_formatted"]),
	]
	dry = dry_run or whatsapp_sending.provider_is_dry_run(settings)
	provider = DryRunProvider() if dry else get_provider(settings)
	target = (None if dry else whatsapp_sending.test_number()) or to
	language = frappe.db.get_value("Collection WhatsApp Template", template, "language")
	result = provider.send_template(target, template, parameters, language=language, document=None)
	ok = result.status in (base.ACCEPTED, base.QUEUED)
	status = (
		message_log.L_DRY_RUN
		if dry
		else (message_log.L_SENT if result.status == base.ACCEPTED else message_log.L_QUEUED)
		if ok
		else message_log.L_FAILED
	)
	log = message_log.log_outbound(
		who,
		status,
		channel=CHANNEL_WHATSAPP,
		phone=target,
		template=template,
		parameters=parameters,
		content=whatsapp_templates.preview(template, parameters),
		provider=settings.whatsapp_provider,
		result=result,
		is_dry_run=dry,
		error=None if ok else result.error_message,
		request=result.request or {"template": template, "parameters": parameters},
	)
	values = {"channel": CHANNEL_WHATSAPP, "message_log": log}
	if dry:
		return (TY_DRY_RUN, _("Dry run: logged only, not sent"), values)
	if ok:
		return (TY_SENT, _("Accepted by WhatsApp provider"), values)
	return (TY_FAILED, result.error_message or result.status, values)
