"""Collection Draft creation, rendering and system status changes.

All amounts, invoice numbers and dates in a draft come from ERPNext data.
Wording comes from a Frappe Email Template (no AI in Phase 1).
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import frappe
from frappe.model.document import Document
from frappe.utils import add_days, escape_html, flt, fmt_money, formatdate, getdate, now_datetime

from due_nudge import approval, reminders
from due_nudge.constants import (
	APPROVED,
	CHANNEL_EMAIL,
	CHANNEL_WHATSAPP,
	DRAFT,
	EXPIRED,
	FAILED,
	OPEN_STATUSES,
	PENDING_APPROVAL,
)

if TYPE_CHECKING:
	from due_nudge.aging import CustomerAging


# ------------------------------------------------------------------ status changes


def set_system_status(draft_name: str, status: str, reason: str | None = None, **values) -> None:
	"""Move a draft to a system-driven state (Sending, Sent, Failed, Expired, ...).

	Human transitions go through the Workflow. System transitions bypass it
	with db_set and leave a timeline comment so the audit trail stays complete.
	The draft's reminder records follow the new status.
	"""
	draft = frappe.get_doc("Collection Draft", draft_name)
	old = draft.status
	values["status"] = status
	if reason is not None:
		values["status_reason"] = reason
	draft.db_set(values, update_modified=True, notify=True)
	if status != old:
		reminders.sync_with_draft(draft_name, status, old, by_person=False)
	text = f"Status: {old} → {status}"
	if reason:
		text += f". {reason}"
	draft.add_comment("Info", text)


# ------------------------------------------------------------------ recipients


def _contact_email_and_name(contact: str | None) -> tuple[str | None, str | None]:
	if not contact:
		return None, None
	row = frappe.db.get_value("Contact", contact, ["email_id", "first_name", "last_name"], as_dict=True)
	if not row:
		return None, None
	name = " ".join(p for p in (row.first_name, row.last_name) if p) or None
	return (row.email_id or None), name


def resolve_recipients(customer: str, profile=None) -> tuple[list[str], list[str], str | None]:
	"""Return (to, cc, contact_name) for email.

	To: the profile's collections contact, else the customer's primary contact
	(the first of the two that has an email address). Nothing else is used.
	CC: only other contacts on the profile that are explicitly marked "CC on Email" (opt-in).
	Emails are read live from Contact, not from values copied onto the profile.
	"""
	candidates = [
		profile.get("collections_contact") if profile else None,
		frappe.db.get_value("Customer", customer, "customer_primary_contact"),
	]
	to: list[str] = []
	contact_name = None
	for contact in candidates:
		email, name = _contact_email_and_name(contact)
		if email:
			to.append(email)
			contact_name = name
			break

	cc: list[str] = []
	if profile:
		for row in profile.get("alt_contacts") or []:
			if not row.cc_on_email:
				continue
			email, _name = _contact_email_and_name(row.contact)
			if email and email not in to and email not in cc:
				cc.append(email)
	return to, cc, contact_name


def has_usable_email(customer: str, profile=None) -> bool:
	return bool(resolve_recipients(customer, profile)[0])


# ------------------------------------------------------------------ rendering


def invoice_label(inv: dict) -> str:
	"""Invoice number, plus the payment term when the line is one instalment of several."""
	label = inv["sales_invoice"]
	if inv.get("payment_term"):
		label += f" ({inv['payment_term']})"
	return label


def _ledger_amount(inv: dict) -> float:
	return flt(inv.get("ledger_outstanding") or inv["outstanding_amount"])


def _pay_cell(inv: dict, seen: set[str]) -> str:
	"""A "Pay now" link on the first line of each invoice; the sender swaps the marker for the URL."""
	from due_nudge import payments

	si = inv["sales_invoice"]
	if si in seen:
		return "<td></td>"
	seen.add(si)
	return f"<td><a href='{escape_html(payments.invoice_marker(si))}'>Pay now</a></td>"


def invoice_table_html(invoices: list[dict], currency: str, *, pay_links: bool = False) -> str:
	"""Invoice lines at their ledger amount; with credits on account, a "Less" row and the net total.

	``pay_links``: add a "Pay" column with one link per invoice, for what is due on it now.
	"""
	seen: set[str] = set()
	rows = "".join(
		"<tr>"
		f"<td>{escape_html(invoice_label(inv))}</td>"
		f"<td>{formatdate(inv['posting_date'])}</td>"
		f"<td>{formatdate(inv['due_date'])}</td>"
		f"<td style='text-align:right'>{fmt_money(_ledger_amount(inv), currency=currency)}</td>"
		+ (_pay_cell(inv, seen) if pay_links else "")
		+ "</tr>"
		for inv in invoices
	)
	extra = "<td></td>" if pay_links else ""
	credits = flt(sum(flt(inv.get("credit_applied")) for inv in invoices), 2)
	if credits > 0:
		net = flt(sum(flt(inv["outstanding_amount"]) for inv in invoices), 2)
		rows += (
			"<tr><td colspan='3'>Less: credit notes and payments on account</td>"
			f"<td style='text-align:right'>-{fmt_money(credits, currency=currency)}</td>{extra}</tr>"
			"<tr><td colspan='3'><b>Total due</b></td>"
			f"<td style='text-align:right'><b>{fmt_money(net, currency=currency)}</b></td>{extra}</tr>"
		)
	pay_head = "<th>Pay</th>" if pay_links else ""
	return (
		"<table border='1' cellpadding='6' cellspacing='0' style='border-collapse:collapse'>"
		"<thead><tr><th>Invoice</th><th>Invoice Date</th><th>Due Date</th><th>Amount Due</th>"
		f"{pay_head}</tr></thead>"
		f"<tbody>{rows}</tbody></table>"
	)


def build_context(
	aging: CustomerAging, stage: str, contact_name: str | None, *, html: bool, pay_links: bool | None = None
) -> dict:
	"""Template context. Values come from ERPNext data only. Escaped when rendering HTML.

	``payment_link`` and each invoice's ``payment_link`` are markers, not URLs: the sender
	replaces them with real Payment Request links at send time (empty when links are off).
	"""
	from due_nudge import payments

	if pay_links is None:
		from due_nudge.settings import get_settings

		pay_links = payments.links_enabled(get_settings(), aging.company)

	def esc(v):
		return escape_html(v) if (html and isinstance(v, str)) else v

	invoices = [
		{
			**inv,
			"label": invoice_label(inv),
			"posting_date_formatted": formatdate(inv["posting_date"]),
			"due_date_formatted": formatdate(inv["due_date"]),
			"outstanding_formatted": fmt_money(inv["outstanding_amount"], currency=aging.currency),
			"payment_link": payments.invoice_marker(inv["sales_invoice"]) if pay_links else "",
		}
		for inv in aging.invoices
	]
	return {
		"customer": esc(aging.customer),
		"customer_name": esc(aging.customer_name),
		"contact_name": esc(contact_name),
		"company": esc(aging.company),
		"currency": aging.currency,
		"stage": esc(stage),
		"invoices": invoices,
		"invoice_count": len(invoices),
		"invoice_table": invoice_table_html(aging.invoices, aging.currency, pay_links=pay_links),
		"payment_link": payments.MARK_PAGE if pay_links else "",
		"total_outstanding": aging.total_outstanding,
		"total_outstanding_formatted": fmt_money(aging.total_outstanding, currency=aging.currency),
		"credits_applied": aging.credits_applied,
		"credits_applied_formatted": fmt_money(aging.credits_applied, currency=aging.currency),
		"max_days_overdue": aging.key_days,
		"today": formatdate(aging.as_of),
	}


# Variables an Email Template may use. Keep in sync with build_context (a test checks this).
CONTEXT_KEYS = frozenset(
	{
		"customer",
		"customer_name",
		"contact_name",
		"company",
		"currency",
		"stage",
		"invoices",
		"invoice_count",
		"invoice_table",
		"payment_link",
		"total_outstanding",
		"total_outstanding_formatted",
		"credits_applied",
		"credits_applied_formatted",
		"max_days_overdue",
		"today",
	}
)


class TemplateVariableError(frappe.ValidationError):
	pass


def template_variables(source: str) -> list[str]:
	"""Names a template text uses (excluding Jinja's own globals). Raises TemplateSyntaxError."""
	from jinja2 import meta

	jenv = frappe.get_jenv()
	return sorted(meta.find_undeclared_variables(jenv.parse(source or "")) - set(jenv.globals))


def _unknown_variables(template_name: str, subject: str, body: str) -> list[str]:
	from jinja2 import TemplateSyntaxError

	unknown: set[str] = set()
	for source in (subject or "", body or ""):
		try:
			unknown |= set(template_variables(source)) - CONTEXT_KEYS
		except TemplateSyntaxError as e:
			frappe.throw(
				frappe._("Email Template {0} has a syntax error: {1}").format(template_name, e),
				TemplateVariableError,
			)
	return sorted(unknown)


def unknown_template_variables(template_name: str) -> list[str]:
	"""Variables used by an Email Template that Due Nudge does not provide.

	Frappe renders an unknown variable as literal ``{{ name }}`` text, which would
	reach the customer; such templates are rejected instead.
	"""
	template = frappe.get_doc("Email Template", template_name)
	return _unknown_variables(template_name, template.subject, template.response_)


def render_strict(source: str, context: dict, template_name: str = "") -> str:
	"""Render with StrictUndefined: any unknown name or field is an error, never literal text.

	Covers what the variable check cannot see, such as a wrong field inside the
	invoice loop (``{{ i.amount_due }}``) (To-Do 17).
	"""
	from jinja2 import StrictUndefined, TemplateError

	try:
		jenv = frappe.get_jenv().overlay(undefined=StrictUndefined)
		return jenv.from_string(source or "").render(context)
	except TemplateError as e:
		frappe.throw(
			frappe._("Email Template {0} cannot be rendered: {1}").format(template_name, e),
			TemplateVariableError,
		)


def sample_aging() -> CustomerAging:
	"""Made-up data, only for checking that a template renders."""
	from due_nudge.aging import CustomerAging

	company = frappe.defaults.get_global_default("company") or "Sample Company"
	currency = (
		frappe.get_cached_value("Company", company, "default_currency")
		if frappe.db.exists("Company", company)
		else "INR"
	)
	today = getdate()
	line = {
		"sales_invoice": "SINV-SAMPLE-0001",
		"schedule_row": "",
		"payment_term": "Sample term",
		"posting_date": add_days(today, -40),
		"due_date": add_days(today, -10),
		"days_overdue": 10,
		"grand_total": 1000.0,
		"outstanding_amount": 600.0,
		"ledger_outstanding": 1000.0,
		"credit_applied": 400.0,
	}
	return CustomerAging(
		customer="Sample Customer",
		customer_name="Sample Customer",
		customer_group=None,
		company=company,
		currency=currency or "INR",
		as_of=today,
		invoices=[line],
	)


def check_template_source(template_name: str, subject: str, body: str) -> None:
	"""Unknown variables or a failed trial render (sample data) are errors. Works on text
	not yet saved, so the web app can check before saving."""
	unknown = _unknown_variables(template_name, subject, body)
	if unknown:
		frappe.throw(
			frappe._("Email Template {0} uses unknown variables: {1}. Allowed: {2}").format(
				template_name, ", ".join(unknown), ", ".join(sorted(CONTEXT_KEYS))
			),
			TemplateVariableError,
		)
	# A trial render with sample data catches wrong fields inside loops and conditions.
	aging = sample_aging()
	render_strict(subject, build_context(aging, "Sample stage", "Sample", html=False), template_name)
	render_strict(body, build_context(aging, "Sample stage", "Sample", html=True), template_name)


def validate_template(template_name: str) -> None:
	template = frappe.get_doc("Email Template", template_name)
	check_template_source(template_name, template.subject, template.response_)


def render_email(
	template_name: str, aging: CustomerAging, stage: str, contact_name: str | None
) -> tuple[str, str]:
	validate_template(template_name)
	template = frappe.get_doc("Email Template", template_name)
	subject = render_strict(
		template.subject, build_context(aging, stage, contact_name, html=False), template_name
	)
	body = render_strict(
		template.response_, build_context(aging, stage, contact_name, html=True), template_name
	)
	return subject.strip(), body


# ------------------------------------------------------------------ creation


def render_whatsapp(rule, aging: CustomerAging, stage: str, contact_name: str | None) -> dict:
	"""Template values and a readable preview for a WhatsApp draft. Values come from ERPNext data."""
	from due_nudge import payments, whatsapp_templates

	rule_doc = rule if isinstance(rule, Document) else frappe.get_doc("Collection Rule", rule["name"])
	template = rule_doc.get("whatsapp_template")
	parameters = whatsapp_templates.placeholder_values(rule_doc, aging, stage, contact_name)
	return {
		"template": template,
		"attach_statement": int(rule_doc.get("attach_statement") or 0),
		"parameters": parameters,
		"parameters_json": json.dumps(parameters, ensure_ascii=False),
		"subject": f"WhatsApp: {template}",
		"body": escape_html(payments.preview(whatsapp_templates.preview(template, parameters))).replace(
			"\n", "<br>"
		),
	}


def whatsapp_parameters(draft) -> list[str]:
	return json.loads(draft.whatsapp_parameters or "[]")


def _ai_wording(channel, subject, body, aging, stage, contact_name, profile, settings):
	"""AI wording for an email reminder; the plain template text for WhatsApp or when AI is off."""
	from due_nudge.ai import drafting

	if channel != CHANNEL_EMAIL:
		return drafting.Wording(subject=subject, body=body)
	return drafting.reword(
		subject=subject,
		body=body,
		aging=aging,
		stage=stage,
		contact_name=contact_name,
		context=build_context(aging, stage, contact_name, html=True),
		profile=profile,
		language=profile.get("preferred_language") if profile else None,
		settings=settings,
	)


def open_drafts_of(aging: CustomerAging) -> list[str]:
	"""Drafts of this customer, company and currency that are not yet sending or final."""
	return frappe.get_all(
		"Collection Draft",
		filters={
			"customer": aging.customer,
			"company": aging.company,
			"currency": aging.currency,
			"status": ["in", OPEN_STATUSES],
			"draft_type": ["!=", "Reply"],
		},
		pluck="name",
		order_by="creation asc",
	)


def supersede_open_drafts(names: list[str], new_stage: str) -> int:
	"""Expire older open drafts; the new draft takes their lines over.

	Each draft is re-read under a row lock, so a draft that a send job moved to
	Sending or Sent in the meantime is never expired (the scan may be working
	from an older snapshot).
	"""
	expired = 0
	for name in names:
		current = frappe.db.sql(
			"select status from `tabCollection Draft` where name=%s for update", name, pluck=True
		)
		if not current or current[0] not in OPEN_STATUSES:
			continue
		set_system_status(name, EXPIRED, f"Superseded by a new draft for stage '{new_stage}'")
		expired += 1
	return expired


def create_draft(
	aging: CustomerAging,
	rule: dict,
	settings,
	*,
	profile=None,
	lineage=(),
	run: str | None = None,
	reminder_lines: list[tuple[dict, dict]] | None = None,
	choice=None,
):
	"""Create a draft and a Pending reminder record for each line it reminds about.

	``reminder_lines``: (instalment, rule) pairs that need a reminder now. Defaults to
	every line at the draft's stage. Other due lines are listed for context only.
	``choice``: the channel picked for this customer (due_nudge.channels); email if none.
	"""
	channel = (choice.channel if choice else None) or CHANNEL_EMAIL
	to, cc, contact_name = resolve_recipients(aging.customer, profile)
	if channel == CHANNEL_WHATSAPP:
		message = render_whatsapp(rule, aging, rule["stage_name"], contact_name)
		subject, body = message["subject"], message["body"]
	else:
		message = {}
		subject, body = render_email(rule["email_template"], aging, rule["stage_name"], contact_name)
	wording = _ai_wording(channel, subject, body, aging, rule["stage_name"], contact_name, profile, settings)
	subject, body = wording.subject, wording.body

	draft = frappe.new_doc("Collection Draft")
	draft.update(
		{
			"customer": aging.customer,
			"company": aging.company,
			"currency": aging.currency,
			"channel": channel,
			"language": (profile.get("preferred_language") if profile else None),
			"stage": rule["stage_name"],
			"rule": rule["name"],
			"collection_run": run,
			"total_outstanding": aging.total_outstanding,
			"credits_applied": aging.credits_applied,
			"max_days_overdue": aging.key_days,
			"trigger_invoice": aging.trigger_invoice,
			"trigger_due_date": aging.trigger_due_date,
			"recipients": ", ".join(to) if channel == CHANNEL_EMAIL else None,
			"cc": ", ".join(cc) if channel == CHANNEL_EMAIL else None,
			"email_template": rule.get("email_template") if channel == CHANNEL_EMAIL else None,
			"whatsapp_number": choice.whatsapp_number if channel == CHANNEL_WHATSAPP else None,
			"whatsapp_number_source": choice.number_source if channel == CHANNEL_WHATSAPP else None,
			"whatsapp_template": message.get("template"),
			"attach_statement": message.get("attach_statement", 0),
			"whatsapp_parameters": message.get("parameters_json"),
			"subject": subject,
			"body": body,
			"generated_by": wording.generated_by,
			"validation_status": wording.validation_status,
			"validation_notes": wording.notes or None,
			"ai_call": wording.ai_call,
		}
	)
	for inv in aging.invoices:
		draft.append(
			"invoices",
			{
				"sales_invoice": inv["sales_invoice"],
				"payment_term": inv.get("payment_term"),
				"schedule_row": inv.get("schedule_row") or "",
				"posting_date": inv["posting_date"],
				"due_date": inv["due_date"],
				"days_overdue": inv["days_overdue"],
				"currency": aging.currency,
				"invoice_total": inv["grand_total"],
				"outstanding_amount": inv["outstanding_amount"],
				"ledger_outstanding": _ledger_amount(inv),
				"credit_applied": flt(inv.get("credit_applied")),
			},
		)

	decision = approval.decide(
		settings=settings,
		profile=profile,
		rule=rule,
		lineage=lineage,
		total_outstanding=aging.total_outstanding,
		currency=aging.currency,
		customer=aging.customer,
	)
	if wording.approval_reason:
		decision.reasons.append(wording.approval_reason)
		decision.requires_approval = True
	draft.approval_mode = decision.mode
	draft.approval_source = decision.source
	draft.approval_reasons = "\n".join(decision.reasons)
	draft.flags.ignore_permissions = True
	draft.insert()
	if wording.ai_call:
		from due_nudge.ai import client as ai_client

		ai_client.link_draft(wording.ai_call, draft.name)
	reminders.create_records(draft, reminder_lines or [(inv, rule) for inv in aging.invoices])

	if decision.requires_approval:
		set_system_status(draft.name, PENDING_APPROVAL, f"Approval mode {decision.mode} ({decision.source})")
	else:  # pragma: no cover - Phase 5
		set_system_status(draft.name, APPROVED, f"Auto-approved: {decision.mode} ({decision.source})")
	return frappe.get_doc("Collection Draft", draft.name)


# ------------------------------------------------------------------ expiry


def expire_stale_drafts(settings=None, now=None) -> int:
	from due_nudge.settings import get_settings

	settings = settings or get_settings()
	days = int(settings.draft_expiry_days or 0)
	if days <= 0:
		return 0
	cutoff = add_days(now or now_datetime(), -days)
	names = frappe.get_all(
		"Collection Draft",
		filters={"status": ["in", OPEN_STATUSES], "creation": ["<", cutoff]},
		pluck="name",
	)
	for name in names:
		set_system_status(name, EXPIRED, f"Not sent within {days} days")
	return len(names)


# ------------------------------------------------------------------ reject / cancel with a reason

CANCELLABLE = (DRAFT, PENDING_APPROVAL, APPROVED, FAILED)


@frappe.whitelist()
def set_cancel_reason(draft: str, reason: str) -> None:
	"""Store the reason before a Reject or Cancel workflow action.

	Frappe's apply_workflow reloads the document from the database, so the reason
	is written first; the controller then requires it for the move to Cancelled.
	"""
	doc = frappe.get_doc("Collection Draft", draft)
	doc.check_permission("write")
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(frappe._("A reason is required."))
	if doc.status not in CANCELLABLE:
		frappe.throw(frappe._("A draft in status {0} cannot be rejected or cancelled.").format(doc.status))
	doc.db_set("rejection_reason", reason, update_modified=False)


@frappe.whitelist()
def reject_draft(draft: str, reason: str, action: str = "Reject"):
	"""Reject (or cancel) a draft with a reason in one call."""
	from frappe.model.workflow import apply_workflow

	set_cancel_reason(draft, reason)
	return apply_workflow(frappe.get_doc("Collection Draft", draft), action)


# Workflow action that ends a draft in each status, for bulk rejection from the list.
END_ACTION = {DRAFT: "Cancel", PENDING_APPROVAL: "Reject", APPROVED: "Cancel", FAILED: "Cancel"}


@frappe.whitelist()
def reject_drafts(names, reason: str) -> dict:
	"""Reject (Pending Approval) or cancel (other open states) several drafts with one reason.

	Used by the list view (To-Do 38): Frappe's own bulk workflow actions cannot ask
	for the reason the controller requires. Each draft goes through the workflow
	separately, with the user's own permissions; one failing does not stop the rest.
	"""
	names = frappe.parse_json(names) if isinstance(names, str) else list(names or [])
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(frappe._("A reason is required."))
	done: list[str] = []
	failed: list[dict] = []
	for name in names:
		frappe.db.savepoint("dn_reject")
		try:
			status = frappe.db.get_value("Collection Draft", name, "status")
			action = END_ACTION.get(status)
			if not action:
				frappe.throw(
					frappe._("A draft in status {0} cannot be rejected or cancelled.").format(status)
				)
			reject_draft(name, reason, action)
			done.append(name)
		except Exception as e:
			frappe.db.rollback(save_point="dn_reject")
			frappe.clear_last_message()
			failed.append({"name": name, "error": frappe.utils.strip_html(str(e))})
	return {"rejected": done, "failed": failed}


def payload_json(data: dict) -> str:
	return json.dumps(data, indent=1, default=str)
