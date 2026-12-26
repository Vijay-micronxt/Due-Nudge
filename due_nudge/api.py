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
from frappe.rate_limiter import rate_limit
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

from due_nudge import channel_switch, drafts, payments, reports, times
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
		# The web app shows every time in the site's time zone, as the ERPNext desk does.
		"time_zone": times.site_time_zone(),
	}


# ------------------------------------------------------------------ my profile

PROFILE_NAME_FIELDS = ("first_name", "last_name")


def _my_profile() -> dict:
	user = frappe.session.user
	u = frappe.db.get_value(
		"User",
		user,
		[
			"email",
			"first_name",
			"last_name",
			"full_name",
			"mobile_no",
			"last_login",
			"last_password_reset_date",
		],
		as_dict=True,
	)
	from frappe.twofactor import two_factor_is_enabled

	return {
		"email": u.email or user,
		"first_name": u.first_name or "",
		"last_name": u.last_name or "",
		"full_name": u.full_name or get_fullname(user),
		"mobile_no": u.mobile_no or "",
		"role": "manager" if _is_manager() else "executive",
		"roles": sorted(_roles() & APP_ROLES),
		"last_login": _iso(u.last_login),
		"last_password_change": _iso(u.last_password_reset_date),
		"two_factor": bool(two_factor_is_enabled(user)),
	}


@frappe.whitelist(methods=["GET"])
def get_my_profile() -> dict:
	_require_app_user()
	return _my_profile()


@frappe.whitelist(methods=["POST"])
def update_my_profile(first_name: str, last_name: str | None = None, mobile_no: str | None = None) -> dict:
	"""Change your own name and mobile number (the number password-reset codes go to by
	WhatsApp). Only these fields; email and roles are changed by an administrator in ERPNext."""
	from due_nudge import phones

	_require_app_user()
	first_name = (first_name or "").strip()
	if not first_name:
		frappe.throw(_("Enter your first name."))
	mobile = (mobile_no or "").strip()
	if mobile:
		country = frappe.db.get_single_value("Collection Settings", "default_country_code") or "91"
		number = phones.normalise(mobile, country)
		if not number:
			frappe.throw(_("Enter a mobile number with country code, e.g. +91 98765 43210."))
		mobile = f"+{number}"
	doc = frappe.get_doc("User", frappe.session.user)
	doc.first_name = first_name
	doc.last_name = (last_name or "").strip() or None
	doc.mobile_no = mobile or None
	# A user may not have write access to the User DocType; this changes only their own
	# name and mobile, and the User controller's checks still run.
	doc.save(ignore_permissions=True)
	return _my_profile()


def _current_token() -> str | None:
	header = frappe.get_request_header("Authorization") or ""
	kind, _sep, token = header.partition(" ")
	return token.strip() if kind.lower() == "bearer" and token.strip() else None


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=10, seconds=60 * 60)
def change_password(old_password: str, new_password: str) -> dict:
	"""Change your own password with the current one. Signs out every other ERPNext session
	and every other web-app sign-in; this one stays signed in."""
	from frappe.core.doctype.user.user import handle_password_test_fail, test_password_strength
	from frappe.utils.password import check_password, update_password

	_require_app_user()
	user = frappe.session.user
	if not old_password or not new_password:
		frappe.throw(_("Enter your current password and a new one."))
	try:
		check_password(user, old_password, delete_tracker_cache=False)
	except frappe.AuthenticationError:
		# Not AuthenticationError: a 401 would read as "signed out" in the app.
		frappe.throw(_("Your current password is not right."))
	if new_password == old_password:
		frappe.throw(_("Choose a password different from the current one."))
	user_data = frappe.db.get_value(
		"User", user, ["first_name", "middle_name", "last_name", "email", "birth_date"]
	)
	result = test_password_strength(new_password, user_data=user_data)
	feedback = (result or {}).get("feedback") or {}
	if result and not feedback.get("password_policy_validation_passed", False):
		handle_password_test_fail(feedback)

	update_password(user=user, pwd=new_password, logout_all_sessions=True)
	frappe.db.set_value("User", user, "last_password_reset_date", frappe.utils.today())
	token = _current_token()
	frappe.db.sql(
		"""update `tabOAuth Bearer Token` set status='Revoked'
		where user=%s and status='Active' and name != %s""",
		(user, token or ""),
	)
	from due_nudge.auth_api import _log

	_log(_("Password changed from the Due Nudge web app"), user)
	return {"message": _("Your password has been changed. Other devices are signed out.")}


def _hhmm(value) -> str:
	"""HH:MM for a Time field (stored as "9:00:00" or a timedelta), "" when empty."""
	from due_nudge.guards import _to_time

	t = _to_time(value)
	return t.strftime("%H:%M") if t else ""


def _quiet_hours(s) -> tuple[str, str]:
	"""The quiet window as HH:MM; a zero-length window means none, so both are ""."""
	start, end = _hhmm(s.quiet_hours_start), _hhmm(s.quiet_hours_end)
	return ("", "") if start == end else (start, end)


LIMIT_FIELDS = ("minimum_outstanding", "high_value_threshold", "auto_send_max_amount")


def settings_view() -> dict:
	"""The settings the web app shows. No secrets.

	The top-level high_value_threshold and auto_send_max_amount are the row for
	the site's default currency, kept for older screens; currency_limits has every row.
	"""
	s = frappe.get_cached_doc("Collection Settings")
	currency = frappe.db.get_default("currency")
	limit = next((row for row in s.get("currency_limits") or [] if row.currency == currency), None)
	return {
		"enabled": bool(s.enabled),
		"kill_switch": bool(s.kill_switch),
		"dry_run": bool(s.dry_run),
		"default_mode": s.default_mode or "Manual",
		"draft_expiry_days": cint(s.draft_expiry_days),
		"quiet_hours_start": _quiet_hours(s)[0],
		"quiet_hours_end": _quiet_hours(s)[1],
		"holiday_list": s.holiday_list or "",
		"daily_cap_per_customer": cint(s.daily_cap_per_customer),
		"high_value_threshold": flt(limit.get("high_value_threshold")) if limit else 0,
		"auto_send_max_amount": flt(limit.get("auto_send_max_amount")) if limit else 0,
		"currency_limits": [
			{"currency": row.currency, **{f: flt(row.get(f)) for f in LIMIT_FIELDS}}
			for row in s.get("currency_limits") or []
		],
		"executive_can_approve": bool(s.executives_can_approve),
		"block_self_approval": bool(s.block_self_approval_of_edits),
		"email_enabled": bool(s.email_enabled),
		"default_email_account": s.email_account or "",
		"whatsapp_enabled": bool(s.whatsapp_enabled),
		"whatsapp_provider": s.whatsapp_provider or "",
		"payment_links_enabled": bool(s.payment_links_enabled),
		"currency": currency,
		"modified": str(s.modified) if s.modified else None,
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


# Web app field -> Collection Settings field. The kill switch has its own
# method; WhatsApp, payment gateway, AI and secrets stay in the desk.
SETTINGS_EDITABLE = {
	"enabled": "enabled",
	"dry_run": "dry_run",
	"default_mode": "default_mode",
	"draft_expiry_days": "draft_expiry_days",
	"quiet_hours_start": "quiet_hours_start",
	"quiet_hours_end": "quiet_hours_end",
	"holiday_list": "holiday_list",
	"daily_cap_per_customer": "daily_cap_per_customer",
	"executive_can_approve": "executives_can_approve",
	"block_self_approval": "block_self_approval_of_edits",
	"email_enabled": "email_enabled",
	"default_email_account": "email_account",
	"payment_links_enabled": "payment_links_enabled",
}
SETTINGS_CHECKS = {
	"enabled",
	"dry_run",
	"executives_can_approve",
	"block_self_approval_of_edits",
	"email_enabled",
	"payment_links_enabled",
}
SETTINGS_INTS = {"draft_expiry_days", "daily_cap_per_customer"}
SETTINGS_TIMES = {"quiet_hours_start", "quiet_hours_end"}


def _settings_value(fieldname: str, value):
	if fieldname in SETTINGS_CHECKS:
		return 1 if cint(value) or value is True else 0
	if fieldname in SETTINGS_INTS:
		return cint(value)
	if fieldname in SETTINGS_TIMES:
		value = (value or "").strip()
		if not value:
			return None
		parts = value.split(":")
		if len(parts) not in (2, 3) or not all(p.isdigit() for p in parts):
			frappe.throw(_("Enter quiet hours as HH:MM, e.g. 20:00."))
		hour, minute = int(parts[0]), int(parts[1])
		if not (0 <= hour <= 23 and 0 <= minute <= 59):
			frappe.throw(_("Enter quiet hours as HH:MM, e.g. 20:00."))
		return f"{hour:02d}:{minute:02d}:00"
	return value or None


@frappe.whitelist(methods=["GET"])
def settings_options() -> dict:
	"""Choices for the settings screen."""
	_require_manager()
	return {
		"holiday_lists": frappe.get_all("Holiday List", pluck="name", order_by="name"),
		"email_accounts": frappe.get_all(
			"Email Account", filters={"enable_outgoing": 1}, pluck="name", order_by="name"
		),
		"currencies": frappe.get_all("Currency", filters={"enabled": 1}, pluck="name", order_by="name"),
		"approval_modes": ["Manual", "Semi-auto", "Autopilot"],
	}


@frappe.whitelist(methods=["POST"])
def save_settings(settings) -> dict:
	"""Save the fields the web app edits. Saved with the user's own permissions,
	so the settings controller's checks run as they do from the desk.

	Pass ``modified`` from get_settings: if someone saved the settings since,
	the save is refused instead of overwriting their change.
	"""
	_require_manager()
	values = _parse(settings)
	doc = frappe.get_doc("Collection Settings")
	seen = values.get("modified")
	if seen and doc.modified and get_datetime(seen) != get_datetime(doc.modified):
		frappe.throw(
			_("Someone changed the settings after you opened them. Reload and make your change again."),
			frappe.TimestampMismatchError,
		)
	for key, fieldname in SETTINGS_EDITABLE.items():
		if key in values:
			doc.set(fieldname, _settings_value(fieldname, values[key]))
	if isinstance(values.get("currency_limits"), list):
		doc.set("currency_limits", [])
		for row in values["currency_limits"]:
			if not (row or {}).get("currency"):
				continue
			doc.append(
				"currency_limits",
				{"currency": row["currency"], **{f: flt(row.get(f)) for f in LIMIT_FIELDS}},
			)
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


WAITING = (DRAFT, PENDING_APPROVAL)
NO_EMAIL = "No email address. Add one on this reminder, or on the customer's contact in ERPNext."
NO_NUMBER = (
	"No WhatsApp number. Add one on this reminder, or a mobile number on the customer's contact in ERPNext."
)


def _blockers(d: dict) -> list[str]:
	"""Why a waiting reminder cannot be approved yet. Approving checks the same things."""
	if d.get("status") not in WAITING:
		return []
	if (d.get("channel") or "Email") == "WhatsApp":
		return [] if d.get("whatsapp_number") else [_(NO_NUMBER)]
	return [] if split_emails(d.get("recipients") or "") else [_(NO_EMAIL)]


def _needing_contact() -> list[str]:
	"""Waiting reminders with no recipient (made for customers with no email or number)."""
	waiting = ["status", "in", list(WAITING)]
	email = frappe.get_list(
		DRAFT_DOCTYPE,
		filters=[waiting, ["channel", "!=", "WhatsApp"], ["recipients", "is", "not set"]],
		pluck="name",
		limit=0,
	)
	whatsapp = frappe.get_list(
		DRAFT_DOCTYPE,
		filters=[waiting, ["channel", "=", "WhatsApp"], ["whatsapp_number", "is", "not set"]],
		pluck="name",
		limit=0,
	)
	return email + whatsapp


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
		"blockers": _blockers(d),
	}


def _iso(value) -> str | None:
	return times.iso(value)


CHANNELS = ("Email", "WhatsApp")
# Queue sort orders; the newest first is the default.
SORTS = {
	"newest": "creation desc",
	"oldest": "creation asc",
	"amount": "total_outstanding desc, creation desc",
	"overdue": "max_days_overdue desc, creation desc",
}


def _list_filters(
	status=None,
	stage=None,
	customer_group=None,
	min_amount=None,
	max_amount=None,
	channel=None,
	min_days_overdue=None,
	escalated=0,
	from_date=None,
	to_date=None,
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
	if channel:
		if channel not in CHANNELS:
			frappe.throw(_("Unknown channel: {0}").format(channel))
		filters.append(["channel", "=", channel])
	if cint(min_days_overdue) > 0:
		filters.append(["max_days_overdue", ">=", cint(min_days_overdue)])
	if cint(escalated):
		filters.append(["approval_reasons", "is", "set"])
	start, end = _date(from_date), _date(to_date)
	if start and end and start > end:
		frappe.throw(_("The From date is after the To date."))
	# Prepared on: the day the scan made the reminder. Both ends are included.
	if start:
		filters.append(["creation", ">=", start])
	if end:
		filters.append(["creation", "<", add_days(end, 1)])
	return filters


def _date(value):
	if value in (None, ""):
		return None
	try:
		return getdate(value)
	except Exception:
		frappe.throw(_("Not a date: {0}").format(value))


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
	needs_contact=0,
	channel=None,
	min_days_overdue=None,
	escalated=0,
	from_date=None,
	to_date=None,
	sort=None,
) -> dict:
	"""``needs_contact=1``: only waiting reminders with no email or WhatsApp number.

	``escalated=1``: only reminders with a reason to look closer. ``from_date`` / ``to_date``
	filter on the day the reminder was prepared. ``sort``: newest (default), oldest, amount
	(highest outstanding first) or overdue (most days overdue first).
	"""
	_require_app_user()
	page = max(1, cint(page))
	page_size = min(MAX_PAGE_SIZE, max(1, cint(page_size) or 20))
	order_by = SORTS.get(sort or "newest")
	if not order_by:
		frappe.throw(_("Unknown sort order: {0}").format(sort))
	filters = _list_filters(
		status,
		stage,
		customer_group,
		min_amount,
		max_amount,
		channel,
		min_days_overdue,
		escalated,
		from_date,
		to_date,
	)
	missing = _needing_contact()
	if cint(needs_contact):
		filters.append(["name", "in", missing or ["__none__"]])
	or_filters = _search_filters(search)
	total = len(frappe.get_list(DRAFT_DOCTYPE, filters=filters, or_filters=or_filters, pluck="name", limit=0))
	rows = frappe.get_list(
		DRAFT_DOCTYPE,
		filters=filters,
		or_filters=or_filters,
		fields=DRAFT_FIELDS,
		order_by=order_by,
		start=(page - 1) * page_size,
		page_length=page_size,
	)
	lines = _lines([r.name for r in rows])
	return {
		"items": [_serialise(r, lines[r.name]) for r in rows],
		"total": total,
		"page": page,
		"page_size": page_size,
		# Across the whole queue, for the "needs a contact" notice.
		"needs_contact": len(missing),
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
	out["whatsapp_switch"] = channel_switch.availability(doc)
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
def update_draft(
	name: str, subject: str, body: str, recipients=None, cc=None, whatsapp_number: str | None = None
) -> dict:
	"""Edit the wording and recipients (or WhatsApp number) of a draft that is not yet approved."""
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
	if whatsapp_number is not None and doc.channel == "WhatsApp":
		doc.whatsapp_number = whatsapp_number.strip() or None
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
def switch_draft_to_whatsapp(name: str) -> dict:
	"""Move an email reminder waiting for approval to WhatsApp (due_nudge.channel_switch)."""
	_require_app_user()
	channel_switch.switch_to_whatsapp(name)
	return draft_view(name)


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


RULE_VIEW_FIELDS = [
	"name",
	"stage_name",
	"applies_to_group",
	"days_offset",
	"channel",
	"email_template",
	"whatsapp_template",
	"attach_statement",
	"remind_again_after_part_payment",
	"approval_mode",
	"amount_threshold",
	"priority",
	"enabled",
]


def _rule_view(r) -> dict:
	return {
		"name": r.name,
		"stage_name": r.stage_name,
		"customer_group": r.applies_to_group or None,
		"days_offset": cint(r.days_offset),
		"channel": r.channel,
		"email_template": r.email_template or None,
		"whatsapp_template": r.whatsapp_template or None,
		"attach_statement": bool(r.attach_statement),
		"remind_again_after_part_payment": bool(r.remind_again_after_part_payment),
		"approval_mode": r.approval_mode or None,
		"amount_threshold": flt(r.amount_threshold) or None,
		"priority": cint(r.priority),
		"enabled": bool(r.enabled),
	}


@frappe.whitelist(methods=["GET"])
def list_rules() -> list[dict]:
	_require_app_user()
	return [
		_rule_view(r)
		for r in frappe.get_all(
			"Collection Rule", fields=RULE_VIEW_FIELDS, order_by="days_offset asc, priority asc"
		)
	]


AGING_BUCKETS = (("1-30 days", 1, 30), ("31-60 days", 31, 60), ("61-90 days", 61, 90), ("90+ days", 91, None))


@frappe.whitelist(methods=["GET"])
def dashboard_stats(company: str | None = None) -> dict:
	"""Headline figures for one company (the default one if not given), in its currency."""
	_require_app_user()
	company = reports._company(company)
	today = getdate(nowdate())
	overdue = frappe.db.sql(
		"""
		select customer, datediff(%(today)s, due_date) as days,
			outstanding_amount * ifnull(nullif(conversion_rate, 0), 1) as base_amount
		from `tabSales Invoice`
		where docstatus = 1 and is_return = 0 and outstanding_amount > 0 and due_date < %(today)s
			and company = %(company)s
		""",
		{"today": today, "company": company},
		as_dict=True,
	)
	aging = []
	for label, low, high in AGING_BUCKETS:
		amount = sum(
			flt(r.base_amount) for r in overdue if r.days >= low and (high is None or r.days <= high)
		)
		aging.append({"label": label, "amount": flt(amount, 2)})

	start_of_day = get_datetime(today)
	sent_today = frappe.db.count(
		DRAFT_DOCTYPE,
		{"status": ["in", list(SENT_STATUSES)], "sent_on": [">=", start_of_day], "company": company},
	)
	failed = frappe.get_all(
		DRAFT_DOCTYPE,
		filters={"status": FAILED, "company": company},
		fields=["name", "customer_name"],
		order_by="modified desc",
		limit=3,
	)
	flagged = frappe.get_all(
		DRAFT_DOCTYPE,
		filters={"status": PENDING_APPROVAL, "approval_reasons": ["is", "set"], "company": company},
		fields=["name", "customer_name"],
		order_by="total_outstanding desc",
		limit=3,
	)
	collected = frappe.db.sql(
		"""
		select ifnull(sum(pe.base_received_amount), 0)
		from `tabPayment Entry` pe
		where pe.docstatus = 1 and pe.payment_type = 'Receive' and pe.party_type = 'Customer'
			and pe.company = %(company)s
			and pe.posting_date >= %(since)s
			and exists (
				select 1 from `tabCollection Draft` d
				where d.customer = pe.party and d.company = pe.company
					and d.status in ('Sent', 'Delivered', 'Read')
					and d.is_dry_run = 0 and d.sent_on >= %(chased_since)s
			)
		""",
		{"since": add_days(today, -6), "chased_since": add_days(today, -60), "company": company},
	)[0][0]
	return {
		"company": company,
		"currency": reports.company_currency(company),
		"total_overdue": flt(sum(flt(r.base_amount) for r in overdue), 2),
		"overdue_customers": len({r.customer for r in overdue}),
		"aging": aging,
		"pending_approval": frappe.db.count(DRAFT_DOCTYPE, {"status": PENDING_APPROVAL, "company": company}),
		"sent_today": sent_today,
		"failed_today": frappe.db.count(DRAFT_DOCTYPE, {"status": FAILED, "company": company}),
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


# ------------------------------------------------------------------ scans

RUN_FIELDS = [
	"name",
	"status",
	"triggered_by",
	"run_date",
	"dry_run",
	"kill_switch_on",
	"started_on",
	"finished_on",
	"skip_reason",
	"invoices_scanned",
	"customers_scanned",
	"drafts_created",
	"drafts_superseded",
	"errors_count",
	"creation",
	"owner",
]
RUN_SKIPS = (
	("skipped_do_not_contact", "Do not contact"),
	("skipped_paused", "Paused (promise, dispute or hold)"),
	("skipped_no_rule", "No rule matched"),
	("skipped_duplicate", "Already reminded at this step"),
	("skipped_below_minimum", "Below the minimum amount"),
	("skipped_disabled", "Customer disabled"),
	("skipped_no_email", "No email or WhatsApp number (reminder made, needs a contact)"),
)


def _run_view(r: dict, full: bool = False) -> dict:
	view = {
		"name": r["name"],
		"status": r.get("status") or "Queued",
		"triggered_by": r.get("triggered_by") or "Scheduler",
		"run_by": get_fullname(r["owner"]) if r.get("triggered_by") == "Manual" else None,
		"run_date": str(r["run_date"]) if r.get("run_date") else None,
		"started_on": _iso(r.get("started_on") or r.get("creation")),
		"finished_on": _iso(r.get("finished_on")),
		"dry_run": bool(r.get("dry_run")),
		"kill_switch_on": bool(r.get("kill_switch_on")),
		"skip_reason": r.get("skip_reason") or None,
		"invoices_read": cint(r.get("invoices_scanned")),
		"customers_seen": cint(r.get("customers_scanned")),
		"drafts_created": cint(r.get("drafts_created")),
		"drafts_superseded": cint(r.get("drafts_superseded")),
		"errors_count": cint(r.get("errors_count")),
		"skipped": [
			{"reason": label, "count": cint(r.get(field))} for field, label in RUN_SKIPS if cint(r.get(field))
		],
	}
	if full:
		view["errors"] = [line for line in (r.get("error") or "").splitlines() if line.strip()]
		view["log"] = r.get("log") or ""
	return view


@frappe.whitelist(methods=["GET"])
def list_runs(limit=50) -> list[dict]:
	_require_app_user()
	rows = frappe.get_all(
		"Collection Run",
		fields=RUN_FIELDS + [f for f, _label in RUN_SKIPS],
		order_by="creation desc",
		limit=min(max(cint(limit), 1), 200),
	)
	return [_run_view(r) for r in rows]


@frappe.whitelist(methods=["GET"])
def get_run(name: str) -> dict:
	_require_app_user()
	doc = frappe.get_doc("Collection Run", name)
	doc.check_permission("read")
	return _run_view(doc.as_dict(), full=True)


@frappe.whitelist(methods=["POST"])
def run_scan_now() -> dict:
	"""Queue a scan now, as the button on Collection Settings does. Managers only.
	The scan only makes drafts; it never sends."""
	from due_nudge import aging

	_require_manager()
	return get_run(aging.run_scan_now())


# ------------------------------------------------------------------ risk alerts

RISK_ALERT = "Collection Risk Alert"
RISK_ACTIVE = ("Open", "Acknowledged")
RISK_STATUSES = ("Open", "Acknowledged", "Resolved")
RISK_FIELDS = [
	"name",
	"status",
	"alert_type",
	"severity",
	"customer",
	"customer_name",
	"company",
	"amount",
	"currency",
	"message",
	"raised_on",
	"assigned_to",
	"reference_doctype",
	"reference_name",
	"acknowledged_by",
	"acknowledged_on",
	"resolved_by",
	"resolved_on",
	"note",
	"notified",
	"digest_status",
]
RISK_ACTIONS = {"acknowledge": "Acknowledged", "resolve": "Resolved", "reopen": "Open"}


def _risk_filters(status=None, alert_type=None, severity=None, company=None, customer=None) -> list:
	statuses = _names(status) if status else list(RISK_ACTIVE)
	bad = set(statuses) - set(RISK_STATUSES)
	if bad:
		frappe.throw(_("Unknown alert status: {0}").format(", ".join(sorted(bad))))
	filters = [[RISK_ALERT, "status", "in", statuses]]
	if alert_type:
		filters.append([RISK_ALERT, "alert_type", "in", _names(alert_type)])
	if severity:
		filters.append([RISK_ALERT, "severity", "=", severity])
	if company:
		filters.append([RISK_ALERT, "company", "=", company])
	if customer:
		filters.append([RISK_ALERT, "customer", "=", customer])
	return filters


@frappe.whitelist(methods=["GET"])
def list_risk_alerts(
	status=None, alert_type=None, severity=None, company=None, customer=None, page=1, page_size=50
) -> dict:
	"""Risk alerts the user may read, high severity first, newest first. Open and
	Acknowledged unless a status is given."""
	_require_app_user()
	filters = _risk_filters(status, alert_type, severity, company, customer)
	page = max(1, cint(page) or 1)
	page_size = min(MAX_PAGE_SIZE, max(1, cint(page_size) or 50))
	items = frappe.get_list(
		RISK_ALERT,
		filters=filters,
		fields=RISK_FIELDS,
		order_by="severity asc, raised_on desc",
		start=(page - 1) * page_size,
		page_length=page_size,
	)
	return {
		"items": items,
		"total": len(frappe.get_list(RISK_ALERT, filters=filters, pluck="name")),
		"page": page,
		"page_size": page_size,
	}


@frappe.whitelist(methods=["GET"])
def risk_alert_counts(company=None, customer=None) -> dict:
	"""Open and acknowledged alerts, and how many open ones are high severity."""
	_require_app_user()
	rows = frappe.get_list(
		RISK_ALERT,
		filters=_risk_filters(list(RISK_ACTIVE), company=company, customer=customer),
		fields=["status", "severity"],
	)
	return {
		"open": sum(1 for r in rows if r.status == "Open"),
		"acknowledged": sum(1 for r in rows if r.status == "Acknowledged"),
		"high_open": sum(1 for r in rows if r.status == "Open" and r.severity == "High"),
	}


@frappe.whitelist(methods=["POST"])
def update_risk_alert(name: str, action: str, note: str | None = None) -> dict:
	"""Acknowledge, resolve or reopen an alert, with an optional note. It changes no reminder."""
	_require_app_user()
	if action not in RISK_ACTIONS:
		frappe.throw(_("Unknown action: {0}").format(action))
	doc = frappe.get_doc(RISK_ALERT, name)
	doc.check_permission("write")
	doc.status = RISK_ACTIONS[action]
	note = (note or "").strip()
	if note:
		stamp = f"{frappe.utils.format_datetime(frappe.utils.now_datetime())}, {frappe.session.user}"
		doc.note = "\n".join(filter(None, [doc.note, f"{stamp}: {note}"]))
	doc.save()
	return {f: doc.get(f) for f in RISK_FIELDS}


@frappe.whitelist(methods=["POST"])
def run_risk_checks_now() -> dict:
	"""Queue today's risk checks (not the digest). Managers only."""
	_require_manager()
	frappe.enqueue(
		"due_nudge.risk.run_checks",
		queue="long",
		job_id="due_nudge_risk_checks",
		deduplicate=True,
	)
	return {"queued": True}


# ------------------------------------------------------------------ notification bell


@frappe.whitelist(methods=["GET"])
def notifications(limit=None) -> dict:
	"""The signed-in user's bell: recent alerts and tasks, unread count, and what waits for approval."""
	_require_app_user()
	from due_nudge import notifications as bell

	return bell.feed(limit=limit or bell.DEFAULT_LIMIT)


@frappe.whitelist(methods=["POST"])
def mark_notifications_read(names=None) -> dict:
	"""Mark the user's own bell items read: the given names, or every one when none are given."""
	_require_app_user()
	from due_nudge import notifications as bell

	if names is not None:
		names = _names(names)
	return {"marked": bell.mark_read(names)}


# ------------------------------------------------------------------ activity

# Records whose history the activity page shows, with the name the page uses.
ACTIVITY_DOCTYPES = {
	DRAFT_DOCTYPE: "Reminder",
	"Collection Rule": "Rule",
	"Collection Settings": "Settings",
	"Customer Collection Profile": "Customer",
	"Promise to Pay": "Promise",
	"Collection Dispute": "Dispute",
	"Collection Payment Claim": "Payment claim",
	"Collection WhatsApp Template": "WhatsApp template",
}
ACTIVITY_LIMIT = 200


def _readable_doctypes(target_type: str | None) -> list[str]:
	wanted = [d for d, label in ACTIVITY_DOCTYPES.items() if not target_type or label == target_type]
	return [d for d in wanted if frappe.has_permission(d, "read")]


def _version_summary(data: str) -> tuple[str, str | None]:
	"""What changed in a Version record: an action and a short list of fields."""
	try:
		parsed = frappe.parse_json(data) or {}
	except Exception:
		return "Changed", None
	changed = parsed.get("changed") or []
	if parsed.get("comment_type") or not (changed or parsed.get("added") or parsed.get("removed")):
		return "Changed", None
	status = next((c for c in changed if c and c[0] in ("status", "workflow_state")), None)
	if status:
		return f"Status: {status[1] or '—'} → {status[2] or '—'}", None
	labels = []
	for c in changed[:6]:
		if c and c[0] not in ("modified", "modified_by"):
			labels.append(c[0].replace("_", " "))
	for key in ("added", "removed", "row_changed"):
		for row in (parsed.get(key) or [])[:3]:
			if row and row[0]:
				labels.append(str(row[0]).replace("_", " "))
	return "Changed", ", ".join(dict.fromkeys(labels)) or None


def _activity(
	doctypes: list[str], search: str | None = None, records: dict[str, list[str]] | None = None
) -> list[dict]:
	"""Notes on records and changed fields, newest first. ``records`` limits it to
	those names per DocType (a customer's page)."""
	like = f"%{search.strip()}%" if search and search.strip() else None
	comments, versions = [], []
	for doctype in doctypes:
		names = (records or {}).get(doctype) if records is not None else None
		if records is not None and not names:
			continue
		comment_filters = [
			["reference_doctype", "=", doctype],
			["comment_type", "in", ["Info", "Comment", "Workflow", "Edit", "Created", "Cancelled"]],
		]
		version_filters = [["ref_doctype", "=", doctype]]
		if names:
			comment_filters.append(["reference_name", "in", names])
			version_filters.append(["docname", "in", names])
		if like:
			comment_filters.append(["reference_name", "like", like])
			version_filters.append(["docname", "like", like])
		comments += frappe.get_all(
			"Comment",
			filters=comment_filters,
			fields=[
				"name",
				"creation",
				"owner",
				"comment_type",
				"reference_doctype",
				"reference_name",
				"content",
			],
			order_by="creation desc",
			limit=ACTIVITY_LIMIT,
		)
		versions += frappe.get_all(
			"Version",
			filters=version_filters,
			fields=["name", "creation", "owner", "ref_doctype", "docname", "data"],
			order_by="creation desc",
			limit=ACTIVITY_LIMIT,
		)

	names: dict[str, str] = {}

	def who(user: str) -> str:
		if user not in names:
			names[user] = get_fullname(user) if user not in ("Administrator", "Guest") else user
		return names[user]

	entries = [
		{
			"name": f"c-{c.name}",
			"when": _iso(c.creation),
			"who": who(c.owner),
			"action": c.comment_type if c.comment_type != "Info" else "Note",
			"target_type": ACTIVITY_DOCTYPES[c.reference_doctype],
			"doctype": c.reference_doctype,
			"target": c.reference_name,
			"details": frappe.utils.strip_html(c.content or "").strip()[:500] or None,
		}
		for c in comments
	]
	for v in versions:
		action, details = _version_summary(v.data)
		entries.append(
			{
				"name": f"v-{v.name}",
				"when": _iso(v.creation),
				"who": who(v.owner),
				"action": action,
				"target_type": ACTIVITY_DOCTYPES[v.ref_doctype],
				"doctype": v.ref_doctype,
				"target": v.docname,
				"details": details,
			}
		)
	entries.sort(key=lambda e: e["when"] or "", reverse=True)
	return entries[:ACTIVITY_LIMIT]


@frappe.whitelist(methods=["GET"])
def list_activity(search: str | None = None, target_type: str | None = None) -> list[dict]:
	"""Who did what to Due Nudge records: notes on records and changed fields.
	Only records the user may read; newest first."""
	_require_app_user()
	return _activity(_readable_doctypes(target_type), search)


# ------------------------------------------------------------------ customers

PROFILE = "Customer Collection Profile"
AGING_KEYS = (("b0_30", 0, 30), ("b31_60", 31, 60), ("b61_90", 61, 90), ("b90_plus", 91, None))
PROFILE_FIELDS = (
	"preferred_channel",
	"preferred_language",
	"tone",
	"collections_contact",
	"approval_mode",
	"handle_personally",
	"do_not_contact",
	"do_not_contact_email",
	"do_not_contact_whatsapp",
	"whatsapp_consent",
	"whatsapp_consent_source",
	"whatsapp_consent_note",
	"notes",
)
# Only managers change these from the web app: they decide how much a person checks.
MANAGER_ONLY_PROFILE_FIELDS = ("approval_mode",)


def _default_company_currency() -> str | None:
	company = frappe.defaults.get_user_default("Company") or frappe.db.get_default("company")
	return (
		frappe.get_cached_value("Company", company, "default_currency") if company else None
	) or frappe.db.get_default("currency")


def _open_lines(customer: str | None = None) -> list[dict]:
	from due_nudge import instalments

	lines = instalments.open_lines({"customer": customer} if customer else None)
	rates = {}
	if lines:
		rates = dict(
			frappe.get_all(
				"Sales Invoice",
				filters={"name": ["in", list({ln["sales_invoice"] for ln in lines})]},
				fields=["name", "conversion_rate"],
				as_list=True,
			)
		)
	today = getdate(nowdate())
	company_currency: dict[str, str] = {}
	for ln in lines:
		ln["days_overdue"] = (today - getdate(ln["due_date"])).days
		ln["base_outstanding"] = flt(ln["outstanding_amount"]) * (flt(rates.get(ln["sales_invoice"])) or 1)
		company = ln["company"]
		if company not in company_currency:
			company_currency[company] = frappe.get_cached_value("Company", company, "default_currency")
		ln["base_currency"] = company_currency[company] or ln["currency"]
	return [ln for ln in lines if flt(ln["outstanding_amount"]) > 0]


def _modes(settings, profiles: dict[str, dict]):
	from due_nudge import approval, rules

	lineages: dict[str | None, list[str]] = {}

	def mode_for(customer: str, group: str | None) -> tuple[str, str]:
		if group not in lineages:
			lineages[group] = rules.group_lineage(group)
		profile = profiles.get(customer) or {}
		return approval.resolve_mode(
			profile.get("approval_mode"),
			None,
			approval.group_default_mode(settings, lineages[group]),
			settings.get("default_mode"),
		)

	return mode_for


def _worklist_rows(lines: list[dict]) -> list[dict]:
	settings = frappe.get_cached_doc("Collection Settings")
	customers = sorted({ln["customer"] for ln in lines})
	profiles = (
		{
			p.name: p
			for p in frappe.get_all(
				PROFILE,
				filters={"name": ["in", customers]},
				fields=["name", "approval_mode", "do_not_contact", "handle_personally"],
			)
		}
		if customers
		else {}
	)
	owners = (
		dict(
			frappe.get_all(
				"Customer",
				filters={"name": ["in", customers]},
				fields=["name", "account_manager"],
				as_list=True,
			)
		)
		if customers
		else {}
	)
	last_sent = {}
	if customers:
		for d in frappe.get_all(
			DRAFT_DOCTYPE,
			filters={"customer": ["in", customers], "status": ["in", list(SENT_STATUSES)]},
			fields=["customer", "stage", "channel", "sent_on", "is_dry_run"],
			order_by="sent_on desc",
		):
			last_sent.setdefault(d.customer, d)
	waiting = {}
	if customers:
		waiting = dict(
			frappe.get_all(
				DRAFT_DOCTYPE,
				filters={"customer": ["in", customers], "status": PENDING_APPROVAL},
				fields=["customer", "count(name) as n"],
				group_by="customer",
				as_list=True,
			)
		)
	mode_for = _modes(settings, profiles)
	# One row per customer and company currency: amounts in different currencies are never added.
	rows: dict[tuple[str, str], dict] = {}
	for ln in lines:
		c = ln["customer"]
		key = (c, ln["base_currency"])
		row = rows.get(key)
		if not row:
			profile = profiles.get(c) or {}
			mode, source = mode_for(c, ln.get("customer_group"))
			sent = last_sent.get(c)
			row = rows[key] = {
				"customer": c,
				"customer_name": ln.get("customer_name") or c,
				"customer_group": ln.get("customer_group") or "",
				"currency": ln["base_currency"],
				"total_outstanding": 0.0,
				"overdue_amount": 0.0,
				"oldest_days_overdue": 0,
				"open_invoice_count": 0,
				"aging": {bucket: 0.0 for bucket, _lo, _hi in AGING_KEYS},
				"last_action": (f"{sent.stage} by {sent.channel}" + (" (dry run)" if sent.is_dry_run else ""))
				if sent
				else None,
				"last_action_on": _iso(sent.sent_on) if sent else None,
				"last_stage": sent.stage if sent else None,
				"owner": owners.get(c) or None,
				"owner_name": get_fullname(owners[c]) if owners.get(c) else None,
				"waiting_for_review": cint(waiting.get(c)),
				"do_not_contact": bool(profile.get("do_not_contact")),
				"handle_personally": bool(profile.get("handle_personally")),
				"effective_mode": mode,
				"mode_source": source,
				"_invoices": set(),
			}
		amount = ln["base_outstanding"]
		row["total_outstanding"] += amount
		row["_invoices"].add(ln["sales_invoice"])
		days = ln["days_overdue"]
		if days > 0:
			row["overdue_amount"] += amount
			row["oldest_days_overdue"] = max(row["oldest_days_overdue"], days)
			for bucket, low, high in AGING_KEYS:
				if days >= max(low, 1) and (high is None or days <= high):
					row["aging"][bucket] += amount
	out = []
	names = sorted({r["customer"] for r in rows.values()})
	ratings = reports.payer_ratings(names)
	promises, disputes = reports.promise_and_dispute_status(names)
	for row in rows.values():
		c = row["customer"]
		rating = ratings.get(c) or {"rating": "New", "label": reports.RATING_TEXT["New"], "reasons": []}
		row["rating"] = rating["rating"]
		row["rating_label"] = rating["label"]
		row["rating_reasons"] = rating["reasons"]
		row["promise_status"] = promises.get(c)
		row["open_disputes"] = disputes.get(c, 0)
		row["open_invoice_count"] = len(row.pop("_invoices"))
		row["total_outstanding"] = flt(row["total_outstanding"], 2)
		row["overdue_amount"] = flt(row["overdue_amount"], 2)
		row["aging"] = {k: flt(v, 2) for k, v in row["aging"].items()}
		out.append(row)
	actions = reports.next_actions(out)
	for row in out:
		row["next_action"] = actions.get(row["customer"])
	return out


RATINGS = ("A", "B", "C", "D", "New")


@frappe.whitelist(methods=["GET"])
def get_worklist(
	search=None,
	customer_group=None,
	sort="outstanding",
	overdue_only=1,
	owner=None,
	rating=None,
	stage=None,
) -> list[dict]:
	"""Customers with an open balance, in company currency, credits on account applied.

	``owner``: the customer's account manager in ERPNext. ``rating``: payer rating A to D
	or New. ``stage``: the last reminder step sent.
	"""
	_require_app_user()
	if rating and rating not in RATINGS:
		frappe.throw(_("Unknown payer rating: {0}").format(rating))
	rows = _worklist_rows(_open_lines())
	if cint(overdue_only):
		rows = [r for r in rows if r["overdue_amount"] > 0]
	if customer_group:
		rows = [r for r in rows if r["customer_group"] == customer_group]
	if owner:
		rows = [r for r in rows if r["owner"] == owner]
	if rating:
		rows = [r for r in rows if r["rating"] == rating]
	if stage:
		rows = [r for r in rows if r["last_stage"] == stage]
	if search and search.strip():
		q = search.strip().lower()
		rows = [r for r in rows if q in r["customer"].lower() or q in r["customer_name"].lower()]
	if sort == "oldest":
		rows.sort(key=lambda r: (-r["oldest_days_overdue"], -r["overdue_amount"]))
	elif sort == "name":
		rows.sort(key=lambda r: r["customer_name"].lower())
	else:
		rows.sort(key=lambda r: (-r["overdue_amount"], -r["total_outstanding"]))
	return rows


def _contacts_of(customer: str) -> list[dict]:
	from due_nudge.phones import contact_mobile

	names = frappe.get_all(
		"Dynamic Link",
		filters={"parenttype": "Contact", "link_doctype": "Customer", "link_name": customer},
		pluck="parent",
	)
	out = []
	for c in frappe.get_all(
		"Contact",
		filters={"name": ["in", names or [""]]},
		fields=["name", "first_name", "last_name", "email_id", "is_primary_contact"],
		order_by="is_primary_contact desc, first_name asc",
	):
		out.append(
			{
				"name": c.name,
				"full_name": " ".join(filter(None, [c.first_name, c.last_name])) or c.name,
				"email_id": c.email_id or None,
				"mobile_no": contact_mobile(c.name) or None,
			}
		)
	return out


def profile_view(customer: str) -> dict:
	if not frappe.db.exists("Customer", customer):
		raise frappe.DoesNotExistError(_("Customer {0} not found.").format(customer))
	cust = frappe.db.get_value("Customer", customer, ["customer_name", "customer_group"], as_dict=True)
	exists = frappe.db.exists(PROFILE, customer)
	doc = frappe.get_doc(PROFILE, customer) if exists else frappe.new_doc(PROFILE)
	if exists:
		doc.check_permission("read")
	view = {
		"customer": customer,
		"customer_name": cust.customer_name,
		"customer_group": cust.customer_group,
		"exists": bool(exists),
		**{f: doc.get(f) or None for f in PROFILE_FIELDS},
		"contact_email": doc.get("contact_email") or None,
		"alt_contacts": [
			{
				"contact": r.contact,
				"email_id": r.email_id or None,
				"mobile_no": r.mobile_no or None,
				"cc_on_email": bool(r.cc_on_email),
			}
			for r in doc.get("alt_contacts") or []
		],
		"whatsapp_consent_on": _iso(doc.get("whatsapp_consent_on")),
		"whatsapp_consent_by": get_fullname(doc.whatsapp_consent_by)
		if doc.get("whatsapp_consent_by")
		else None,
		"whatsapp_opted_out_by_keyword": bool(doc.get("whatsapp_opted_out_by_keyword")),
		"contacts": _contacts_of(customer),
		"can_change_mode": _is_manager(),
	}
	for f in ("handle_personally", "do_not_contact", "do_not_contact_email", "do_not_contact_whatsapp"):
		view[f] = bool(view[f])
	view["whatsapp_consent"] = view["whatsapp_consent"] or "Unknown"
	return view


@frappe.whitelist(methods=["GET"])
def get_profile(customer: str) -> dict:
	_require_app_user()
	return profile_view(customer)


@frappe.whitelist(methods=["POST"])
def save_profile(customer: str, profile) -> dict:
	"""Create or update the customer's collection profile with the user's own permissions,
	so the profile's checks (contacts belong to the customer, consent source) apply."""
	_require_app_user()
	values = frappe.parse_json(profile) if isinstance(profile, str) else (profile or {})
	if not frappe.db.exists("Customer", customer):
		raise frappe.DoesNotExistError(_("Customer {0} not found.").format(customer))
	exists = frappe.db.exists(PROFILE, customer)
	doc = frappe.get_doc(PROFILE, customer) if exists else frappe.new_doc(PROFILE)
	doc.customer = customer
	for f in PROFILE_FIELDS:
		if f not in values:
			continue
		new = values.get(f)
		if f in MANAGER_ONLY_PROFILE_FIELDS and (new or None) != (doc.get(f) or None) and not _is_manager():
			raise frappe.PermissionError(_("Only a Collections Manager can change the approval mode."))
		if f in ("handle_personally", "do_not_contact", "do_not_contact_email", "do_not_contact_whatsapp"):
			new = 1 if new else 0
		doc.set(f, new if new not in ("",) else None)
	if "alt_contacts" in values:
		doc.set(
			"alt_contacts",
			[
				{"contact": r.get("contact"), "cc_on_email": 1 if r.get("cc_on_email") else 0}
				for r in values.get("alt_contacts") or []
				if r.get("contact")
			],
		)
	doc.save() if exists else doc.insert()
	return profile_view(customer)


def _customer_records(customer: str) -> dict[str, list[str]]:
	records = {
		DRAFT_DOCTYPE: frappe.get_all(
			DRAFT_DOCTYPE, filters={"customer": customer}, pluck="name", order_by="creation desc", limit=100
		),
		PROFILE: [customer] if frappe.db.exists(PROFILE, customer) else [],
	}
	for doctype in ("Promise to Pay", "Collection Dispute", "Collection Payment Claim"):
		records[doctype] = frappe.get_all(doctype, filters={"customer": customer}, pluck="name", limit=100)
	return records


@frappe.whitelist(methods=["GET"])
def get_customer_360(customer: str) -> dict:
	"""One customer: open invoices, reminders, profile and history."""
	_require_app_user()
	profile = profile_view(customer)
	lines = _open_lines(customer)
	rows = sorted(_worklist_rows(lines), key=lambda r: -r["total_outstanding"])
	row = (
		rows[0]
		if rows
		else {
			"customer": customer,
			"customer_name": profile["customer_name"],
			"customer_group": profile["customer_group"] or "",
			"currency": _default_company_currency(),
			"total_outstanding": 0.0,
			"overdue_amount": 0.0,
			"oldest_days_overdue": 0,
			"open_invoice_count": 0,
			"aging": {key: 0.0 for key, _lo, _hi in AGING_KEYS},
			"last_action": None,
			"last_action_on": None,
			"waiting_for_review": 0,
			"do_not_contact": profile["do_not_contact"],
			"handle_personally": profile["handle_personally"],
			"effective_mode": settings_view()["default_mode"],
			"mode_source": "Global",
		}
	)
	invoices = [
		{
			"sales_invoice": ln["sales_invoice"],
			"payment_term": ln.get("payment_term"),
			"posting_date": str(ln["posting_date"]),
			"due_date": str(ln["due_date"]),
			"days_overdue": ln["days_overdue"],
			"outstanding_amount": flt(ln["outstanding_amount"], 2),
			"ledger_outstanding": flt(ln.get("ledger_outstanding"), 2),
			"credit_applied": flt(ln.get("credit_applied"), 2),
			"currency": ln["currency"],
			"company": ln["company"],
			"customer": customer,
		}
		for ln in sorted(lines, key=lambda x: (getdate(x["due_date"]), x["sales_invoice"]))
	]
	draft_rows = frappe.get_list(
		DRAFT_DOCTYPE,
		filters={"customer": customer},
		fields=DRAFT_FIELDS,
		order_by="creation desc",
		limit=20,
	)
	draft_lines = _lines([r.name for r in draft_rows])
	readable = set(_readable_doctypes(None))
	records = {k: v for k, v in _customer_records(customer).items() if k in readable}
	return {
		"row": row,
		# A customer billed by companies in different currencies has one row per currency.
		"rows": rows or [row],
		"invoices": invoices,
		"drafts": [_serialise(r, draft_lines[r.name]) for r in draft_rows],
		"activity": _activity(list(records), records=records)[:50],
		"profile": profile,
		"companies": sorted({ln["company"] for ln in lines}),
	}


# ------------------------------------------------------------------ rules: editing

RULE_EDITABLE = {
	"stage_name": "stage_name",
	"customer_group": "applies_to_group",
	"days_offset": "days_offset",
	"channel": "channel",
	"email_template": "email_template",
	"whatsapp_template": "whatsapp_template",
	"attach_statement": "attach_statement",
	"remind_again_after_part_payment": "remind_again_after_part_payment",
	"approval_mode": "approval_mode",
	"amount_threshold": "amount_threshold",
	"priority": "priority",
	"enabled": "enabled",
}
RULE_CHECKS = ("attach_statement", "remind_again_after_part_payment", "enabled")


def _parse(value) -> dict:
	value = frappe.parse_json(value) if isinstance(value, str) else value
	if not isinstance(value, dict):
		frappe.throw(_("Expected an object."))
	return value


def _rule_doc(values: dict):
	"""A Collection Rule with the given values: the saved rule when it has a name, else a new one.
	WhatsApp variable mapping is kept as it is (edited in the desk)."""
	name = values.get("name")
	doc = frappe.get_doc("Collection Rule", name) if name else frappe.new_doc("Collection Rule")
	for key, field in RULE_EDITABLE.items():
		if key not in values:
			continue
		value = values[key]
		if key in RULE_CHECKS:
			value = 1 if value else 0
		elif key in ("days_offset", "priority"):
			value = cint(value)
		elif key == "amount_threshold":
			value = flt(value)
		elif value == "":
			value = None
		doc.set(field, value)
	return doc


@frappe.whitelist(methods=["GET"])
def rule_options() -> dict:
	"""Choices for the rule editor."""
	_require_app_user()
	return {
		"customer_groups": frappe.get_all("Customer Group", pluck="name", order_by="lft asc"),
		"email_templates": frappe.get_all("Email Template", pluck="name", order_by="name asc"),
		"whatsapp_templates": frappe.get_all(
			"Collection WhatsApp Template",
			filters={"status": "APPROVED"},
			pluck="name",
			order_by="name asc",
		),
	}


@frappe.whitelist(methods=["POST"])
def save_rule(rule) -> dict:
	"""Create or update a rule with the user's own permissions (Collections Manager),
	so the rule's own checks run as in the desk."""
	_require_manager()
	doc = _rule_doc(_parse(rule))
	doc.save() if not doc.is_new() else doc.insert()
	return _rule_view(frappe.get_doc("Collection Rule", doc.name))


@frappe.whitelist(methods=["POST"])
def delete_rule(name: str) -> dict:
	"""Delete a rule no reminder uses yet. Rules with reminders are switched off instead."""
	_require_manager()
	if frappe.db.exists(DRAFT_DOCTYPE, {"rule": name}):
		frappe.throw(
			_(
				"Reminders were already made with rule {0}, so it is kept for the record. Switch it off instead."
			).format(name)
		)
	frappe.delete_doc("Collection Rule", name)
	return {"deleted": name}


@frappe.whitelist(methods=["POST"])
def preview_rule_matches(rule) -> dict:
	"""Which open instalments this rule would pick today if saved, with every other enabled
	rule as it is. Reminders already sent for a step are not taken off here."""
	from due_nudge import aging, rules

	_require_app_user()
	values = _parse(rule)
	candidate = _rule_doc(values)
	key = candidate.name or "__preview__"
	others = [r for r in rules.get_enabled_rules() if r.name != candidate.name]
	mine = frappe._dict({field: candidate.get(field) for field in rules.RULE_FIELDS})
	mine.name = key
	mine.applies_to_group = candidate.applies_to_group or None
	rule_list = [*others, mine]
	today = getdate(nowdate())
	lines = aging.fetch_open_lines(today, rules.max_lookahead_days(rule_list))
	customers, invoices, amounts = set(), set(), {}
	for group in aging.group_by_customer(lines, today):
		rule_set = rules.rule_set_for(rule_list, rules.group_lineage(group.customer_group))
		if not any(r.name == key for r in rule_set):
			continue
		for inv in group.invoices:
			picked = rules.pick_rule(rule_set, inv["days_overdue"], group.total_outstanding)
			if picked and picked.name == key:
				customers.add(group.customer_name)
				invoices.add(inv["sales_invoice"])
				amounts[group.currency] = amounts.get(group.currency, 0) + flt(inv["outstanding_amount"])
	ordered = sorted(amounts.items(), key=lambda kv: -kv[1])
	return {
		"customers": len(customers),
		"invoices": len(invoices),
		"amount": flt(ordered[0][1], 2) if ordered else 0,
		"currency": ordered[0][0] if ordered else None,
		"amounts": [{"currency": c, "amount": flt(a, 2)} for c, a in ordered],
		"sample": sorted(customers)[:5],
	}


# ------------------------------------------------------------------ email templates


def _template_users() -> dict[str, list[str]]:
	"""Email Template -> what in Due Nudge uses it."""
	used: dict[str, list[str]] = {}
	for r in frappe.get_all("Collection Rule", fields=["email_template", "stage_name"]):
		if r.email_template:
			used.setdefault(r.email_template, []).append(_("Rule: {0}").format(r.stage_name))
	settings = frappe.get_cached_doc("Collection Settings")
	if settings.get("thank_you_email_template"):
		used.setdefault(settings.thank_you_email_template, []).append(_("Thank-you email"))
	return used


def _template_view(doc, used: dict[str, list[str]]) -> dict:
	from due_nudge import drafts

	try:
		variables = sorted(
			set(drafts.template_variables(doc.subject or ""))
			| set(drafts.template_variables(doc.response_ or ""))
		)
	except Exception:
		variables = []
	return {
		"name": doc.name,
		"subject": doc.subject or "",
		"body": doc.response_ or "",
		"use_html": bool(doc.use_html),
		"variables_used": variables,
		"used_by": used.get(doc.name, []),
		"can_edit": bool(frappe.has_permission("Email Template", "write", doc=doc if doc.name else None)),
	}


@frappe.whitelist(methods=["GET"])
def list_templates(all=0) -> dict:
	"""Email Templates Due Nudge uses (or every one with all=1), and the variables a template may use."""
	from due_nudge import drafts

	_require_app_user()
	used = _template_users()
	names = frappe.get_all("Email Template", pluck="name", order_by="name asc")
	if not cint(all):
		names = [n for n in names if n in used]
	return {
		"templates": [_template_view(frappe.get_doc("Email Template", n), used) for n in names],
		"allowed_variables": sorted(drafts.CONTEXT_KEYS),
		"can_create": bool(frappe.has_permission("Email Template", "create")),
	}


def _template_doc(values: dict):
	name = (values.get("name") or "").strip()
	if not name:
		frappe.throw(_("Give the template a name."))
	if frappe.db.exists("Email Template", name) and not values.get("is_new"):
		doc = frappe.get_doc("Email Template", name)
	else:
		doc = frappe.new_doc("Email Template")
		doc.name = name
	doc.subject = values.get("subject") or ""
	doc.use_html = 1 if values.get("use_html", doc.use_html if not doc.is_new() else 1) else 0
	if doc.use_html:
		doc.response_html = values.get("body") or ""
	else:
		doc.response = values.get("body") or ""
	return doc


@frappe.whitelist(methods=["POST"])
def validate_template(template) -> dict:
	"""Check variables and render with sample data, without saving."""
	from due_nudge import drafts

	_require_app_user()
	doc = _template_doc(_parse(template))
	errors: list[str] = []
	try:
		drafts.check_template_source(doc.name, doc.subject, doc.response_)
	except frappe.ValidationError as e:
		errors.append(_error_text(e))
	frappe.clear_messages()
	try:
		variables = sorted(
			set(drafts.template_variables(doc.subject or ""))
			| set(drafts.template_variables(doc.response_ or ""))
		)
	except Exception:
		variables = []
	return {"valid": not errors, "errors": errors, "variables": variables}


@frappe.whitelist(methods=["POST"])
def save_template(template) -> dict:
	"""Save with the user's own ERPNext permissions on Email Template (System Manager by
	default). The Due Nudge checks run first, so a template that would fail at send time is
	never saved."""
	from due_nudge import drafts

	_require_app_user()
	values = _parse(template)
	doc = _template_doc(values)
	drafts.check_template_source(doc.name, doc.subject, doc.response_)
	if doc.is_new():
		doc.insert()
	else:
		doc.save()
	return _template_view(frappe.get_doc("Email Template", doc.name), _template_users())


@frappe.whitelist(methods=["POST"])
def preview_template(template, customer: str | None = None, stage: str | None = None) -> dict:
	"""Subject and body as a customer would get them, from ERPNext data for that customer's
	open invoices (or made-up sample data when none is given or nothing is open)."""
	from due_nudge import aging, drafts, instalments

	_require_app_user()
	values = _parse(template)
	doc = (
		_template_doc(values)
		if values.get("subject") is not None
		else frappe.get_doc("Email Template", values.get("name"))
	)
	group = None
	contact_name = "Sample"
	if customer:
		lines = instalments.open_lines({"customer": customer})
		groups = aging.group_by_customer(lines, getdate(nowdate()))
		group = max(groups, key=lambda g: g.total_outstanding) if groups else None
		contact_name = drafts.resolve_recipients(customer)[2] or contact_name
	group = group or drafts.sample_aging()
	stage = stage or _("Sample stage")
	drafts.check_template_source(doc.name, doc.subject, doc.response_)
	subject = drafts.render_strict(
		doc.subject, drafts.build_context(group, stage, contact_name, html=False, pay_links=False), doc.name
	)
	body = drafts.render_strict(
		doc.response_, drafts.build_context(group, stage, contact_name, html=True, pay_links=False), doc.name
	)
	return {"subject": subject.strip(), "body": body, "sample": group.customer_name}


# ------------------------------------------------------------------ reports


@frappe.whitelist(methods=["GET"])
def report_companies() -> dict:
	"""Companies to report on, with the default first."""
	_require_app_user()
	default = reports.default_company()
	names = frappe.get_list("Company", pluck="name", order_by="name asc")
	names.sort(key=lambda n: n != default)
	return {
		"default": default if default in names else (names[0] if names else None),
		"companies": [{"name": n, "currency": reports.company_currency(n)} for n in names],
	}


@frappe.whitelist(methods=["GET"])
def report_dashboard(company=None, include_dry_run=0) -> dict:
	_require_app_user()
	return reports.owner_dashboard(company, include_dry_run)


@frappe.whitelist(methods=["GET"])
def report_effectiveness(company=None, from_date=None, to_date=None, window=14, include_dry_run=0) -> dict:
	_require_app_user()
	return reports.effectiveness(company, from_date, to_date, window, include_dry_run)


@frappe.whitelist(methods=["GET"])
def report_promises(company=None, days=90) -> dict:
	_require_app_user()
	return reports.promise_tracker(company, days)


@frappe.whitelist(methods=["GET"])
def statement_of_account(customer: str, company=None) -> dict:
	"""Printable statement of a customer's open invoices (HTML)."""
	_require_app_user()
	frappe.has_permission("Customer", "read", customer, throw=True)
	return {"customer": customer, "html": reports.statement_of_account(customer, company)}
