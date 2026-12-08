"""Collection Draft creation, rendering and system status changes.

All amounts, invoice numbers and dates in a draft come from ERPNext data.
Wording comes from a Frappe Email Template (no AI in Phase 1).
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import frappe
from frappe.utils import add_days, escape_html, fmt_money, formatdate, now_datetime

from due_nudge import approval
from due_nudge.constants import (
	APPROVED,
	CHANNEL_EMAIL,
	DEDUPE_STATUSES,
	EXPIRED,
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
	"""
	draft = frappe.get_doc("Collection Draft", draft_name)
	old = draft.status
	values["status"] = status
	if reason is not None:
		values["status_reason"] = reason
	draft.db_set(values, update_modified=True, notify=True)
	text = f"Status: {old} → {status}"
	if reason:
		text += f". {reason}"
	draft.add_comment("Info", text)


# ------------------------------------------------------------------ recipients


def resolve_recipients(customer: str, profile=None) -> tuple[list[str], list[str], str | None]:
	"""Return (to, cc, contact_name) for email.

	Order: profile collections contact -> customer's primary contact -> customer email.
	CC: profile's other contacts marked "CC on Email".
	"""
	to: list[str] = []
	contact_name = None

	contact = profile.get("collections_contact") if profile else None
	if not contact:
		contact = frappe.db.get_value("Customer", customer, "customer_primary_contact")
	if contact:
		email, first, last = frappe.db.get_value(
			"Contact", contact, ["email_id", "first_name", "last_name"]
		) or (
			None,
			None,
			None,
		)
		if email:
			to.append(email)
		contact_name = " ".join(p for p in (first, last) if p) or None
	if not to:
		email = frappe.db.get_value("Customer", customer, "email_id")
		if email:
			to.append(email)

	cc: list[str] = []
	if profile:
		for row in profile.get("alt_contacts") or []:
			if row.cc_on_email and row.email_id and row.email_id not in to and row.email_id not in cc:
				cc.append(row.email_id)
	return to, cc, contact_name


# ------------------------------------------------------------------ rendering


def invoice_label(inv: dict) -> str:
	"""Invoice number, plus the payment term when the line is one instalment of several."""
	label = inv["sales_invoice"]
	if inv.get("payment_term"):
		label += f" ({inv['payment_term']})"
	return label


def invoice_table_html(invoices: list[dict], currency: str) -> str:
	rows = "".join(
		"<tr>"
		f"<td>{escape_html(invoice_label(inv))}</td>"
		f"<td>{formatdate(inv['posting_date'])}</td>"
		f"<td>{formatdate(inv['due_date'])}</td>"
		f"<td style='text-align:right'>{fmt_money(inv['outstanding_amount'], currency=currency)}</td>"
		"</tr>"
		for inv in invoices
	)
	return (
		"<table border='1' cellpadding='6' cellspacing='0' style='border-collapse:collapse'>"
		"<thead><tr><th>Invoice</th><th>Invoice Date</th><th>Due Date</th><th>Amount Due</th></tr></thead>"
		f"<tbody>{rows}</tbody></table>"
	)


def build_context(aging: CustomerAging, stage: str, contact_name: str | None, *, html: bool) -> dict:
	"""Template context. Values come from ERPNext data only. Escaped when rendering HTML."""

	def esc(v):
		return escape_html(v) if (html and isinstance(v, str)) else v

	invoices = [
		{
			**inv,
			"label": invoice_label(inv),
			"posting_date_formatted": formatdate(inv["posting_date"]),
			"due_date_formatted": formatdate(inv["due_date"]),
			"outstanding_formatted": fmt_money(inv["outstanding_amount"], currency=aging.currency),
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
		"invoice_table": invoice_table_html(aging.invoices, aging.currency),
		"total_outstanding": aging.total_outstanding,
		"total_outstanding_formatted": fmt_money(aging.total_outstanding, currency=aging.currency),
		"max_days_overdue": aging.key_days,
		"today": formatdate(aging.as_of),
	}


def render_email(
	template_name: str, aging: CustomerAging, stage: str, contact_name: str | None
) -> tuple[str, str]:
	template = frappe.get_doc("Email Template", template_name)
	subject = frappe.render_template(template.subject, build_context(aging, stage, contact_name, html=False))
	body = frappe.render_template(template.response_, build_context(aging, stage, contact_name, html=True))
	return subject.strip(), body


# ------------------------------------------------------------------ creation


def find_duplicate(aging: CustomerAging, rule_name: str) -> str | None:
	"""Existing live draft for the same customer, rule and trigger instalment.

	Keyed on the instalment (invoice + due date) so a later instalment of the same
	invoice can reach the same stage and be chased again.
	"""
	return frappe.db.get_value(
		"Collection Draft",
		{
			"customer": aging.customer,
			"company": aging.company,
			"currency": aging.currency,
			"rule": rule_name,
			"trigger_invoice": aging.trigger_invoice,
			"trigger_due_date": aging.trigger_due_date,
			"status": ["in", DEDUPE_STATUSES],
		},
		"name",
	)


def supersede_open_drafts(aging: CustomerAging, new_stage: str) -> int:
	"""Expire older open drafts for the customer; a newer stage replaces them."""
	names = frappe.get_all(
		"Collection Draft",
		filters={
			"customer": aging.customer,
			"company": aging.company,
			"currency": aging.currency,
			"status": ["in", OPEN_STATUSES],
		},
		pluck="name",
	)
	for name in names:
		set_system_status(name, EXPIRED, f"Superseded by a new draft for stage '{new_stage}'")
	return len(names)


def create_draft(
	aging: CustomerAging,
	rule: dict,
	settings,
	*,
	profile=None,
	lineage=(),
	run: str | None = None,
):
	to, cc, contact_name = resolve_recipients(aging.customer, profile)
	subject, body = render_email(rule["email_template"], aging, rule["stage_name"], contact_name)

	draft = frappe.new_doc("Collection Draft")
	draft.update(
		{
			"customer": aging.customer,
			"company": aging.company,
			"currency": aging.currency,
			"channel": CHANNEL_EMAIL,
			"language": (profile.get("preferred_language") if profile else None),
			"stage": rule["stage_name"],
			"rule": rule["name"],
			"collection_run": run,
			"total_outstanding": aging.total_outstanding,
			"max_days_overdue": aging.key_days,
			"trigger_invoice": aging.trigger_invoice,
			"trigger_due_date": aging.trigger_due_date,
			"recipients": ", ".join(to),
			"cc": ", ".join(cc),
			"email_template": rule["email_template"],
			"subject": subject,
			"body": body,
			"generated_by": "Rule",
			"validation_status": "Not Required",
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
			},
		)

	decision = approval.decide(
		settings=settings,
		profile=profile,
		rule=rule,
		lineage=lineage,
		total_outstanding=aging.total_outstanding,
		customer=aging.customer,
	)
	draft.approval_mode = decision.mode
	draft.approval_source = decision.source
	reasons = list(decision.reasons)
	if not to:
		reasons.append("No email address found for this customer; add one before approving")
	draft.approval_reasons = "\n".join(reasons)
	draft.flags.ignore_permissions = True
	draft.insert()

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


def payload_json(data: dict) -> str:
	return json.dumps(data, indent=1, default=str)
