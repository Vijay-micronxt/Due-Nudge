"""JSON API for the Due Nudge web app (the separate frontend).

Every method runs as the signed-in user (session cookie or OAuth bearer token)
and goes through the same workflow, controller checks and permissions as the
desk. Nothing here sends a message: approving a draft queues it, exactly as the
desk's Approve action does, and the send job applies dry run, kill switch,
quiet hours, caps and the pre-send balance check.

Amounts, invoice numbers and dates are read from ERPNext records only.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.model.workflow import apply_workflow
from frappe.utils import (
	add_days,
	cint,
	flt,
	get_datetime,
	get_fullname,
	getdate,
	nowdate,
	split_emails,
)

from due_nudge import drafts, payments
from due_nudge.constants import (
	APPROVED,
	COLLECTIONS_EXECUTIVE,
	COLLECTIONS_MANAGER,
	DRAFT,
	FAILED,
	PENDING_APPROVAL,
	SENDING,
	SENT_STATUSES,
)

DRAFT_DOCTYPE = "Collection Draft"
MANAGER_ROLES = {COLLECTIONS_MANAGER, "System Manager"}
APP_ROLES = MANAGER_ROLES | {COLLECTIONS_EXECUTIVE}
MAX_PAGE_SIZE = 500
# Workflow action that undoes an approval while the draft has not started sending.
UNDO_APPROVAL = "Undo Approval"

DRAFT_FIELDS = [
	"name",
	"status",
	"customer",
	"customer_name",
	"customer_group",
	"company",
	"currency",
	"channel",
	"language",
	"stage",
	"rule",
	"subject",
	"total_outstanding",
	"credits_applied",
	"max_days_overdue",
	"approval_mode",
	"approval_reasons",
	"recipients",
	"cc",
	"whatsapp_number",
	"is_dry_run",
	"body_edited",
	"status_reason",
	"error",
	"approved_by",
	"approved_on",
	"sent_on",
	"rejection_reason",
	"cancelled_by",
	"cancelled_on",
	"payment_link_note",
	"creation",
]


# ------------------------------------------------------------------ access


def _roles() -> set[str]:
	return set(frappe.get_roles())


def _is_manager() -> bool:
	return frappe.session.user == "Administrator" or bool(MANAGER_ROLES & _roles())


def _require_app_user() -> None:
	if frappe.session.user == "Guest":
		raise frappe.AuthenticationError(_("Please sign in."))
	if frappe.session.user != "Administrator" and not APP_ROLES & _roles():
		raise frappe.PermissionError(
			_("Due Nudge needs the Collections Manager or Collections Executive role.")
		)


def _require_manager() -> None:
	_require_app_user()
	if not _is_manager():
		raise frappe.PermissionError(_("Only a Collections Manager can do this."))


def _names(names) -> list[str]:
	if isinstance(names, str):
		names = frappe.parse_json(names)
	if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
		frappe.throw(_("Expected a list of draft names."))
	if len(names) > MAX_PAGE_SIZE:
		frappe.throw(_("At most {0} drafts at a time.").format(MAX_PAGE_SIZE))
	return names


def _error_text(e: Exception) -> str:
	return frappe.utils.strip_html(str(e)) or e.__class__.__name__


# ------------------------------------------------------------------ user and settings


@frappe.whitelist(methods=["GET"])
def me() -> dict:
	_require_app_user()
	user = frappe.session.user
	return {
		"email": frappe.db.get_value("User", user, "email") or user,
		"full_name": get_fullname(user),
		"role": "manager" if _is_manager() else "executive",
	}


def _hhmm(value) -> str:
	return str(value)[:5].rjust(5, "0") if value else ""


def settings_view() -> dict:
	"""The settings the web app shows. No secrets."""
	s = frappe.get_cached_doc("Collection Settings")
	currency = frappe.db.get_default("currency")
	limit = next((row for row in s.get("currency_limits") or [] if row.currency == currency), None)
	return {
		"enabled": bool(s.enabled),
		"kill_switch": bool(s.kill_switch),
		"dry_run": bool(s.dry_run),
		"default_mode": s.default_mode or "Manual",
		"quiet_hours_start": _hhmm(s.quiet_hours_start),
		"quiet_hours_end": _hhmm(s.quiet_hours_end),
		"holiday_list": s.holiday_list or "",
		"daily_cap_per_customer": cint(s.daily_cap_per_customer),
		"high_value_threshold": flt(limit.get("high_value_threshold")) if limit else 0,
		"auto_send_max_amount": flt(limit.get("auto_send_max_amount")) if limit else 0,
		"executive_can_approve": bool(s.executives_can_approve),
		"block_self_approval": bool(s.block_self_approval_of_edits),
		"default_email_account": s.email_account or "",
		"payment_links_enabled": bool(s.payment_links_enabled),
		"currency": currency,
	}


@frappe.whitelist(methods=["GET"])
def get_settings() -> dict:
	_require_app_user()
	return settings_view()


@frappe.whitelist(methods=["POST"])
def set_kill_switch(on) -> dict:
	"""Stop or resume all sending. Saved with the user's own permissions, so the
	settings controller runs as it does from the desk."""
	_require_manager()
	doc = frappe.get_doc("Collection Settings")
	doc.kill_switch = 1 if cint(on) else 0
	doc.save()
	frappe.clear_document_cache("Collection Settings", "Collection Settings")
	return settings_view()


# ------------------------------------------------------------------ drafts: reading


def _lines(names: list[str]) -> dict[str, list[dict]]:
	out: dict[str, list[dict]] = {n: [] for n in names}
	if not names:
		return out
	for row in frappe.get_all(
		"Collection Draft Invoice",
		filters={"parent": ["in", names], "parenttype": DRAFT_DOCTYPE},
		fields=[
			"parent",
			"sales_invoice",
			"payment_term",
			"posting_date",
			"due_date",
			"days_overdue",
			"currency",
			"invoice_total",
			"ledger_outstanding",
			"credit_applied",
			"outstanding_amount",
		],
		order_by="parent, idx",
	):
		out[row.pop("parent")].append(row)
	return out


def _allowed_amounts(d: dict, lines: list[dict]) -> list[float]:
	"""Every amount ERPNext gave this draft; a hand edit may only state these."""
	values = {flt(d.get("total_outstanding"), 2), flt(d.get("credits_applied"), 2)}
	for line in lines:
		for f in ("invoice_total", "ledger_outstanding", "credit_applied", "outstanding_amount"):
			values.add(flt(line.get(f), 2))
	return sorted(v for v in values if v > 0)


def _serialise(d: dict, lines: list[dict]) -> dict:
	currency = d.get("currency")
	return {
		"name": d["name"],
		"customer": d["customer"],
		"customer_name": d.get("customer_name") or d["customer"],
		"customer_group": d.get("customer_group"),
		"company": d.get("company"),
		"currency": currency,
		"channel": d.get("channel") or "Email",
		"language": d.get("language") or "English",
		"stage": d.get("stage") or "",
		"rule": d.get("rule") or "",
		"subject": d.get("subject") or "",
		"invoices": [
			{
				"sales_invoice": line["sales_invoice"],
				"payment_term": line.get("payment_term"),
				"posting_date": str(line.get("posting_date") or ""),
				"due_date": str(line.get("due_date") or ""),
				"days_overdue": cint(line.get("days_overdue")),
				"outstanding_amount": flt(line.get("outstanding_amount"), 2),
				"ledger_outstanding": flt(
					line.get("ledger_outstanding") or line.get("outstanding_amount"), 2
				),
				"credit_applied": flt(line.get("credit_applied"), 2),
				"currency": line.get("currency") or currency,
			}
			for line in lines
		],
		"total_outstanding": flt(d.get("total_outstanding"), 2),
		"credits_applied": flt(d.get("credits_applied"), 2),
		"status": d["status"],
		"approval_mode": d.get("approval_mode") or "Manual",
		"escalation_reasons": [r for r in (d.get("approval_reasons") or "").splitlines() if r.strip()],
		"recipients": split_emails(d.get("recipients") or ""),
		"cc": split_emails(d.get("cc") or ""),
		"whatsapp_number": d.get("whatsapp_number"),
		"is_dry_run": bool(d.get("is_dry_run")),
		"edited_by_hand": bool(d.get("body_edited")),
		"waiting_note": d.get("status_reason"),
		"error": d.get("error"),
		"approved_by": get_fullname(d["approved_by"]) if d.get("approved_by") else None,
		"approved_on": _iso(d.get("approved_on")),
		"sent_on": _iso(d.get("sent_on")),
		"rejection_reason": d.get("rejection_reason"),
		"cancelled_by": get_fullname(d["cancelled_by"]) if d.get("cancelled_by") else None,
		"payment_link_note": d.get("payment_link_note"),
		"allowed_amounts": _allowed_amounts(d, lines),
		"creation": _iso(d.get("creation")),
	}


def _iso(value) -> str | None:
	return get_datetime(value).isoformat() if value else None


def _list_filters(
	status=None, stage=None, customer_group=None, min_amount=None, max_amount=None
) -> list[list]:
	filters: list[list] = []
	if status:
		statuses = frappe.parse_json(status) if isinstance(status, str) and status.startswith("[") else status
		statuses = [statuses] if isinstance(statuses, str) else list(statuses)
		filters.append(["status", "in", statuses])
	if stage:
		filters.append(["stage", "=", stage])
	if customer_group:
		filters.append(["customer_group", "=", customer_group])
	if min_amount not in (None, ""):
		filters.append(["total_outstanding", ">=", flt(min_amount)])
	if max_amount not in (None, ""):
		filters.append(["total_outstanding", "<=", flt(max_amount)])
	return filters


def _search_filters(search: str | None) -> list[list] | None:
	search = (search or "").strip()
	if not search:
		return None
	like = f"%{search}%"
	return [
		["name", "like", like],
		["customer_name", "like", like],
		["customer", "like", like],
		["subject", "like", like],
	]


@frappe.whitelist(methods=["GET"])
def list_drafts(
	status=None,
	stage=None,
	customer_group=None,
	min_amount=None,
	max_amount=None,
	search=None,
	page=1,
	page_size=20,
) -> dict:
	_require_app_user()
	page = max(1, cint(page))
	page_size = min(MAX_PAGE_SIZE, max(1, cint(page_size) or 20))
	filters = _list_filters(status, stage, customer_group, min_amount, max_amount)
	or_filters = _search_filters(search)
	total = len(frappe.get_list(DRAFT_DOCTYPE, filters=filters, or_filters=or_filters, pluck="name", limit=0))
	rows = frappe.get_list(
		DRAFT_DOCTYPE,
		filters=filters,
		or_filters=or_filters,
		fields=DRAFT_FIELDS,
		order_by="creation desc",
		start=(page - 1) * page_size,
		page_length=page_size,
	)
	lines = _lines([r.name for r in rows])
	return {
		"items": [_serialise(r, lines[r.name]) for r in rows],
		"total": total,
		"page": page,
		"page_size": page_size,
	}


@frappe.whitelist(methods=["GET"])
def count_drafts() -> dict[str, int]:
	_require_app_user()
	rows = frappe.get_list(
		DRAFT_DOCTYPE, fields=["status", "count(name) as n"], group_by="status", limit=0, order_by=None
	)
	return {r.status: cint(r.n) for r in rows}


def _payment_links(name: str) -> list[dict]:
	return [
		{
			"sales_invoice": r.sales_invoice,
			"status": r.status,
			"gateway": r.gateway,
			"amount": flt(r.amount, 2),
			"currency": r.currency,
			"url": r.url if r.status == "Active" else None,
			"expires_on": str(r.expires_on) if r.expires_on else None,
			"paid_on": _iso(r.paid_on),
		}
		for r in frappe.get_all(
			"Collection Payment Link",
			filters={"draft": name},
			fields=[
				"sales_invoice",
				"status",
				"gateway",
				"amount",
				"currency",
				"url",
				"expires_on",
				"paid_on",
			],
			order_by="creation asc",
		)
	]


def draft_view(name: str) -> dict:
	doc = frappe.get_doc(DRAFT_DOCTYPE, name)
	doc.check_permission("read")
	d = doc.as_dict()
	out = _serialise(d, _lines([name])[name])
	out["body"] = doc.body or ""
	out["body_preview"] = payments.preview(doc.body)
	out["payment_links"] = _payment_links(name)
	return out


@frappe.whitelist(methods=["GET"])
def get_draft(name: str) -> dict:
	_require_app_user()
	return draft_view(name)


# ------------------------------------------------------------------ drafts: decisions


def _each(names: list[str], fn) -> dict:
	"""Run `fn(name)` per draft in its own savepoint; one failure does not stop the rest."""
	done: list[str] = []
	skipped: list[dict] = []
	for name in names:
		frappe.db.savepoint("dn_api")
		try:
			fn(name)
			done.append(name)
		except Exception as e:
			frappe.db.rollback(save_point="dn_api")
			frappe.clear_last_message()
			skipped.append({"name": name, "reason": _error_text(e)})
	return {"done": done, "skipped": skipped}


def _status(name: str) -> str | None:
	return frappe.db.get_value(DRAFT_DOCTYPE, name, "status")


@frappe.whitelist(methods=["POST"])
def approve_drafts(names) -> dict:
	"""Approve through the workflow. The controller checks recipients, who may
	approve and self-approval of edits; approval queues the send job."""
	_require_app_user()

	def approve(name):
		if _status(name) != PENDING_APPROVAL:
			frappe.throw(_("This reminder is no longer waiting for approval."))
		apply_workflow(frappe.get_doc(DRAFT_DOCTYPE, name), "Approve")

	return _each(_names(names), approve)


@frappe.whitelist(methods=["POST"])
def reject_drafts(names, reason: str) -> dict:
	_require_app_user()
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("A reason is required."))

	def reject(name):
		if _status(name) != PENDING_APPROVAL:
			frappe.throw(_("This reminder is no longer waiting for approval."))
		drafts.reject_draft(name, reason, "Reject")

	return _each(_names(names), reject)


@frappe.whitelist(methods=["POST"])
def undo_decision(names) -> dict:
	"""Put approved drafts back in the queue while they have not started sending.

	A rejection is final, as in the desk: the reminder for that stage is not
	recreated (reminder records keep it as rejected).
	"""
	_require_app_user()

	def undo(name):
		status = _status(name)
		if status in (SENDING, *SENT_STATUSES):
			frappe.throw(_("This reminder has already gone to the mail server."))
		if status != APPROVED:
			frappe.throw(_("Only an approved reminder can be returned to the queue."))
		apply_workflow(frappe.get_doc(DRAFT_DOCTYPE, name), UNDO_APPROVAL)

	return _each(_names(names), undo)


@frappe.whitelist(methods=["POST"])
def cancel_draft(name: str, reason: str) -> dict:
	_require_app_user()
	action = drafts.END_ACTION.get(_status(name))
	if not action:
		frappe.throw(_("This reminder can no longer be cancelled."))
	drafts.reject_draft(name, reason, action)
	return draft_view(name)


@frappe.whitelist(methods=["POST"])
def retry_draft(name: str) -> dict:
	_require_app_user()
	if _status(name) != FAILED:
		frappe.throw(_("Only a failed reminder can be retried."))
	apply_workflow(frappe.get_doc(DRAFT_DOCTYPE, name), "Retry")
	return draft_view(name)


@frappe.whitelist(methods=["POST"])
def update_draft(name: str, subject: str, body: str, recipients=None, cc=None) -> dict:
	"""Edit the wording and recipients of a draft that is not yet approved."""
	_require_app_user()
	doc = frappe.get_doc(DRAFT_DOCTYPE, name)
	if doc.status not in (DRAFT, PENDING_APPROVAL):
		frappe.throw(_("Only reminders waiting for approval can be edited."))
	recipients = frappe.parse_json(recipients) if isinstance(recipients, str) else recipients
	cc = frappe.parse_json(cc) if isinstance(cc, str) else cc
	doc.subject = subject
	doc.body = body
	if recipients is not None:
		doc.recipients = ", ".join(recipients)
	if cc is not None:
		doc.cc = ", ".join(cc)
	doc.save()
	return draft_view(name)


def aging_from_draft(doc):
	"""The draft's own lines as a CustomerAging, to re-render its template unchanged."""
	from due_nudge.aging import CustomerAging

	aging = CustomerAging(
		customer=doc.customer,
		customer_name=doc.customer_name or doc.customer,
		customer_group=doc.customer_group,
		company=doc.company,
		currency=doc.currency,
		as_of=getdate(doc.creation),
	)
	for row in doc.invoices:
		aging.invoices.append(
			{
				"sales_invoice": row.sales_invoice,
				"schedule_row": row.schedule_row or "",
				"payment_term": row.payment_term,
				"posting_date": row.posting_date,
				"due_date": row.due_date,
				"days_overdue": cint(row.days_overdue),
				"grand_total": row.invoice_total,
				"outstanding_amount": flt(row.outstanding_amount),
				"ledger_outstanding": flt(row.ledger_outstanding or row.outstanding_amount),
				"credit_applied": flt(row.credit_applied),
			}
		)
	return aging


@frappe.whitelist(methods=["POST"])
def reset_draft_to_template(name: str) -> dict:
	"""Replace hand edits with the template wording for the draft's own lines."""
	_require_app_user()
	doc = frappe.get_doc(DRAFT_DOCTYPE, name)
	doc.check_permission("write")
	if doc.status not in (DRAFT, PENDING_APPROVAL):
		frappe.throw(_("Only reminders waiting for approval can be reset."))
	if (
		doc.get("draft_type") == "Reply"
		or doc.channel != "Email"
		or not doc.email_template
		or not doc.invoices
	):
		frappe.throw(_("This reminder has no email template to reset to."))
	contact_name = drafts.resolve_recipients(doc.customer)[2]
	doc.subject, doc.body = drafts.render_email(
		doc.email_template, aging_from_draft(doc), doc.stage, contact_name
	)
	doc.generated_by, doc.validation_status = "Rule", "Not Required"
	doc.save()
	# The save marked the text as edited; it now matches the template again.
	doc.db_set("body_edited", 0, update_modified=False)
	return draft_view(name)


# ------------------------------------------------------------------ rules and dashboard


@frappe.whitelist(methods=["GET"])
def list_rules() -> list[dict]:
	_require_app_user()
	return [
		{
			"name": r.name,
			"stage_name": r.stage_name,
			"customer_group": r.applies_to_group,
			"days_offset": cint(r.days_offset),
			"channel": r.channel,
			"email_template": r.email_template,
			"approval_mode": r.approval_mode or None,
			"amount_threshold": flt(r.amount_threshold) or None,
			"priority": cint(r.priority),
			"enabled": bool(r.enabled),
		}
		for r in frappe.get_all(
			"Collection Rule",
			fields=[
				"name",
				"stage_name",
				"applies_to_group",
				"days_offset",
				"channel",
				"email_template",
				"approval_mode",
				"amount_threshold",
				"priority",
				"enabled",
			],
			order_by="days_offset asc, priority asc",
		)
	]


AGING_BUCKETS = (("1-30 days", 1, 30), ("31-60 days", 31, 60), ("61-90 days", 61, 90), ("90+ days", 91, None))


@frappe.whitelist(methods=["GET"])
def dashboard_stats() -> dict:
	"""Headline figures. Overdue amounts are in company currency (base amounts)."""
	_require_app_user()
	today = getdate(nowdate())
	overdue = frappe.db.sql(
		"""
		select customer, datediff(%(today)s, due_date) as days,
			outstanding_amount * ifnull(nullif(conversion_rate, 0), 1) as base_amount
		from `tabSales Invoice`
		where docstatus = 1 and is_return = 0 and outstanding_amount > 0 and due_date < %(today)s
		""",
		{"today": today},
		as_dict=True,
	)
	aging = []
	for label, low, high in AGING_BUCKETS:
		amount = sum(
			flt(r.base_amount) for r in overdue if r.days >= low and (high is None or r.days <= high)
		)
		aging.append({"label": label, "amount": flt(amount, 2)})

	counts = count_drafts()
	start_of_day = get_datetime(today)
	sent_today = frappe.db.count(
		DRAFT_DOCTYPE, {"status": ["in", list(SENT_STATUSES)], "sent_on": [">=", start_of_day]}
	)
	failed = frappe.get_all(
		DRAFT_DOCTYPE,
		filters={"status": FAILED},
		fields=["name", "customer_name"],
		order_by="modified desc",
		limit=3,
	)
	flagged = frappe.get_all(
		DRAFT_DOCTYPE,
		filters={"status": PENDING_APPROVAL, "approval_reasons": ["is", "set"]},
		fields=["name", "customer_name"],
		order_by="total_outstanding desc",
		limit=3,
	)
	collected = frappe.db.sql(
		"""
		select ifnull(sum(pe.base_received_amount), 0)
		from `tabPayment Entry` pe
		where pe.docstatus = 1 and pe.payment_type = 'Receive' and pe.party_type = 'Customer'
			and pe.posting_date >= %(since)s
			and exists (
				select 1 from `tabCollection Draft` d
				where d.customer = pe.party and d.status in ('Sent', 'Delivered', 'Read')
					and d.is_dry_run = 0 and d.sent_on >= %(chased_since)s
			)
		""",
		{"since": add_days(today, -6), "chased_since": add_days(today, -60)},
	)[0][0]
	return {
		"currency": frappe.db.get_default("currency"),
		"total_overdue": flt(sum(flt(r.base_amount) for r in overdue), 2),
		"overdue_customers": len({r.customer for r in overdue}),
		"aging": aging,
		"pending_approval": counts.get(PENDING_APPROVAL, 0),
		"sent_today": sent_today,
		"failed_today": counts.get(FAILED, 0),
		"collected_7d": flt(collected, 2),
		"trend": [],
		"attention": [
			*(
				{"type": "failed", "title": f"Sending failed: {r.customer_name}", "target": r.name}
				for r in failed
			),
			*(
				{"type": "review", "title": f"Needs a closer look: {r.customer_name}", "target": r.name}
				for r in flagged
			),
		],
	}
