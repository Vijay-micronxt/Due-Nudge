"""AI wording for email reminders (Phase 4).

The template is rendered first, exactly as without AI. Every fact in it is then masked
(``validator.Masker``), the model rewrites only the words around the markers, the
result is checked, and code puts the facts back. If the AI is off, slow, down, or its
text fails the check, the plain template text is kept: the scan never waits on the AI
and a customer never gets a number the AI wrote.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import frappe
from frappe.utils import add_days, escape_html, fmt_money, getdate, nowdate

from due_nudge.ai import client, config, validator
from due_nudge.ai.providers import AIError

GENERATED_RULE = "Rule"
GENERATED_AI = "AI"
CHECK_NOT_REQUIRED = "Not Required"
CHECK_PASSED = "Passed"
CHECK_FAILED = "Failed"

# After this many provider errors in one job, stop asking the AI for the rest of it.
MAX_FAILURES_PER_JOB = 3

TONES = {
	"Friendly": "warm and friendly, like a helpful account manager; never pushy",
	"Neutral": "polite, clear and businesslike",
	"Firm": "firm and direct but always respectful; make clear that payment is now expected",
}

SCHEMA = {
	"type": "object",
	"properties": {
		"subject": {"type": "string", "description": "The email subject."},
		"body": {"type": "string", "description": "The email body, simple HTML."},
	},
	"required": ["subject", "body"],
	"additionalProperties": False,
}

SYSTEM_PROMPT = """You rewrite payment reminder emails for a company's accounts team.

You get a reminder that is already correct. Rewrite only its wording, in the tone asked for, so it reads naturally for this customer. The meaning and every fact must stay the same.

Facts appear as markers in double square brackets, for example [[TOTAL]], [[INVOICE_TABLE]], [[DUE_DATE]], [[LINK]]. Rules:
- Keep every marker exactly as written: same spelling, same capitals, both brackets. Do not translate, explain, merge or split them.
- Use each marker the same number of times as the original or fewer, but never leave one out entirely. Do not invent new markers.
- Never write a number, amount, date, percentage, count, discount, phone number, email address or link yourself. If a sentence needs a fact, use the marker the original used.
- Do not add facts, promises, offers, discounts, deadlines, penalties, interest or legal threats that the original does not contain.
- Keep the email in English and about the same length as the original.
- The body is simple HTML. Keep the paragraph structure. You may use only these tags: p, br, b, strong, i, em, u, ul, ol, li, span, div, plus any tag the original already uses. No links, images or attributes such as href or style that the original does not have.
- Answer with JSON only: {"subject": "...", "body": "..."}."""


@dataclass
class Wording:
	subject: str
	body: str
	generated_by: str = GENERATED_RULE
	validation_status: str = CHECK_NOT_REQUIRED
	notes: str = ""
	ai_call: str | None = None
	approval_reason: str | None = None
	problems: list[str] = field(default_factory=list)


def wording_enabled(settings) -> bool:
	return bool(settings.get("ai_wording_enabled")) and config.try_config() is not None


def _failures() -> int:
	return int(getattr(frappe.local, "dn_ai_failures", 0) or 0)


def _note_failure() -> None:
	frappe.local.dn_ai_failures = _failures() + 1


# ------------------------------------------------------------------ inputs


def facts(aging, stage: str, contact_name: str | None, context: dict) -> dict[str, str]:
	"""Marker name -> the fact as it appears in the rendered template (raw and HTML-escaped)."""
	named: dict[str, str] = {
		"CUSTOMER_NAME": aging.customer_name,
		"CUSTOMER": aging.customer,
		"CONTACT_NAME": contact_name or "",
		"COMPANY": aging.company,
		"TOTAL": context.get("total_outstanding_formatted") or "",
		"CREDITS": context.get("credits_applied_formatted") or "",
		"TODAY": context.get("today") or "",
		"PAY_PAGE": context.get("payment_link") or "",
	}
	for i, inv in enumerate(context.get("invoices") or [], start=1):
		named[f"INVOICE_{i}"] = inv.get("label") or ""
		named[f"INVOICE_NO_{i}"] = inv.get("sales_invoice") or ""
		named[f"DUE_DATE_{i}"] = inv.get("due_date_formatted") or ""
		named[f"INVOICE_DATE_{i}"] = inv.get("posting_date_formatted") or ""
		named[f"AMOUNT_{i}"] = inv.get("outstanding_formatted") or ""
		named[f"LEDGER_AMOUNT_{i}"] = fmt_money(inv.get("ledger_outstanding") or 0, currency=aging.currency)
		named[f"PAY_LINK_{i}"] = inv.get("payment_link") or ""
	# The body is HTML-escaped: names with & or quotes appear escaped there.
	for key in ("CUSTOMER_NAME", "CONTACT_NAME", "COMPANY", "CUSTOMER"):
		escaped = escape_html(named[key] or "")
		if escaped and escaped != named[key]:
			named[f"{key}_HTML"] = escaped
	return {k: v for k, v in named.items() if v}


def payment_history(customer: str) -> str:
	"""How the customer usually pays, in words (no numbers reach the prompt from here)."""
	rows = frappe.db.sql(
		"""
		select si.due_date, max(ple.posting_date) as paid_on
		from `tabSales Invoice` si
		join `tabPayment Ledger Entry` ple
			on ple.against_voucher_type = 'Sales Invoice' and ple.against_voucher_no = si.name
			and ple.voucher_no != si.name and ple.delinked = 0 and ple.amount < 0
		where si.customer = %s and si.docstatus = 1 and si.is_return = 0
			and si.outstanding_amount <= 0 and si.posting_date >= %s
		group by si.name, si.due_date
		""",
		(customer, add_days(getdate(nowdate()), -365)),
		as_dict=True,
	)
	if not rows:
		history = "No payment history in the last year."
	else:
		late = sorted(max(0, (getdate(r.paid_on) - getdate(r.due_date)).days) for r in rows)
		typical = late[len(late) // 2]
		if typical <= 2:
			history = "Usually pays on time."
		elif typical <= 7:
			history = "Usually pays a little late (within a week of the due date)."
		elif typical <= 30:
			history = "Often pays late (one to four weeks after the due date)."
		else:
			history = "Usually pays very late (more than a month after the due date)."
	promise = frappe.db.get_value(
		"Promise to Pay",
		{"customer": customer, "status": ["in", ["Kept", "Partly Kept", "Broken"]]},
		"status",
		order_by="promised_date desc",
	)
	if promise == "Kept":
		history += " Kept their last promise to pay."
	elif promise in ("Broken", "Partly Kept"):
		history += " Did not fully keep their last promise to pay."
	return history


def tone_for(profile, days_overdue: int) -> str:
	tone = (profile.get("tone") if profile else None) or ""
	if tone in TONES:
		return tone
	return "Firm" if days_overdue > 30 else "Friendly" if days_overdue <= 0 else "Neutral"


def build_prompt(
	masked_subject: str, masked_body: str, *, tone: str, stage: str, history: str, days: int
) -> str:
	when = (
		"not yet due"
		if days < 0
		else "due today"
		if days == 0
		else "overdue by a few days"
		if days <= 7
		else "overdue by some weeks"
		if days <= 30
		else "long overdue"
	)
	return (
		f"Tone: {tone}: {TONES[tone]}.\n"
		f"Reminder stage: {stage} (the oldest amount is {when}).\n"
		f"Customer's payment habits (for tone only, do not mention): {history}\n\n"
		"Original subject:\n"
		f"{masked_subject}\n\n"
		"Original body (HTML):\n"
		f"{masked_body}"
	)


# ------------------------------------------------------------------ main entry


def reword(
	*,
	subject: str,
	body: str,
	aging,
	stage: str,
	contact_name: str | None,
	context: dict,
	profile,
	language: str | None,
	settings,
) -> Wording:
	"""AI wording for one rendered reminder, or the plain template text with a note why."""
	plain = Wording(subject=subject, body=body)
	if not wording_enabled(settings):
		return plain
	if language and not str(language).lower().startswith("en"):
		plain.notes = f"AI wording is English only in this version; the template text is used ({language})."
		return plain
	if _failures() >= MAX_FAILURES_PER_JOB:
		plain.notes = "AI skipped: the provider failed several times in this run; the template text is used."
		return plain

	masker = validator.Masker()
	named = facts(aging, stage, contact_name, context)
	masked_subject = masker.mask(subject, named, html=False)
	masked_body = masker.mask(body, named, html=True)
	days = int(aging.key_days)
	tone = tone_for(profile, days)
	try:
		answer = client.ask(
			config.PURPOSE_DRAFT,
			system=SYSTEM_PROMPT,
			user=build_prompt(
				masked_subject,
				masked_body,
				tone=tone,
				stage=stage,
				history=payment_history(aging.customer),
				days=days,
			),
			schema=SCHEMA,
			max_tokens=16000,
			customer=aging.customer,
		)
	except (AIError, config.AIConfigError) as e:
		_note_failure()
		plain.notes = f"AI wording unavailable ({e}); the template text is used."
		return plain

	new_subject = str(answer.data.get("subject") or "")
	new_body = str(answer.data.get("body") or "")
	source_tags = {t for t, _a in validator.parse_html(masked_body)[0]}
	problems = validator.check_text(
		new_subject,
		validator.markers_in(masked_subject),
		html=False,
		what="Subject",
		source_text=None,
		max_chars=validator.MAX_SUBJECT,
	) + validator.check_text(
		new_body,
		validator.markers_in(masked_body),
		html=True,
		what="Body",
		source_text=masked_body,
		allowed_tags=validator.BASIC_TAGS | frozenset(source_tags),
	)
	ai_call = getattr(answer, "log_name", None)
	if problems:
		note = "AI text failed the check, so the plain template text is used: " + "; ".join(problems)
		client.set_outcome(ai_call, "Checker failed: " + "; ".join(problems))
		return Wording(
			subject=subject,
			body=body,
			generated_by=GENERATED_RULE,
			validation_status=CHECK_FAILED,
			notes=note,
			ai_call=ai_call,
			approval_reason="AI text failed the check; plain template used (manual approval required)",
			problems=problems,
		)
	client.set_outcome(ai_call, f"Checker passed; tone {tone}")
	return Wording(
		subject=masker.unmask(new_subject).strip(),
		body=masker.unmask(new_body),
		generated_by=GENERATED_AI,
		validation_status=CHECK_PASSED,
		notes=f"Worded by AI in a {tone.lower()} tone; every amount, date, invoice number and link was put in by code.",
		ai_call=ai_call,
	)
