"""The web app's notification bell.

The bell lists the signed-in user's own ERPNext notifications (Notification Log) about Due Nudge
records: risk alerts (type Alert, see ``risk.notify_bell``) and tasks assigned by
``holds.assign`` (disputes, "already paid" claims, broken promises; type Assignment). Read state
is ERPNext's own ``read`` flag, so reading an item in the web app also clears it in the ERPNext
bell, and the other way round.

It also counts what waits in the approval queue (reminders and reply drafts), which has no
notification of its own. Nothing here sends anything or changes a reminder.
"""

from __future__ import annotations

from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.utils import add_days, cint, get_datetime, get_system_timezone, now_datetime, strip_html

from due_nudge.constants import PENDING_APPROVAL

NOTIFICATION_LOG = "Notification Log"
DRAFT = "Collection Draft"

# Records the bell shows, with the label used in the title.
DOCTYPES = {
	"Collection Risk Alert": "Risk alert",
	"Collection Dispute": "Dispute",
	"Collection Payment Claim": "Payment claim",
	"Promise to Pay": "Promise to pay",
}
KINDS = {"Alert": "alert", "Assignment": "task"}

DAYS = 30
DEFAULT_LIMIT = 20
MAX_LIMIT = 50
MAX_TEXT = 240


def _filters(user: str, unread_only: bool = False) -> list[list]:
	filters = [
		["for_user", "=", user],
		["document_type", "in", list(DOCTYPES)],
		["type", "in", list(KINDS)],
		["creation", ">=", add_days(now_datetime(), -DAYS)],
	]
	if unread_only:
		filters.append(["read", "=", 0])
	return filters


def _plain(value: str | None) -> str:
	text = " ".join(strip_html(value or "").split())
	return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1].rstrip() + "…"


def _targets(logs: list[dict]) -> dict[tuple[str, str], dict]:
	"""Customer, severity and alert type of each record, read in one query per DocType."""
	by_type: dict[str, set[str]] = {}
	for log in logs:
		by_type.setdefault(log.document_type, set()).add(log.document_name)
	out: dict[tuple[str, str], dict] = {}
	for doctype, names in by_type.items():
		meta = frappe.get_meta(doctype)
		fields = ["name"] + [
			f for f in ("customer", "customer_name", "severity", "alert_type") if meta.has_field(f)
		]
		for row in frappe.get_all(doctype, filters={"name": ["in", list(names)]}, fields=fields):
			out[(doctype, row.name)] = row
	return out


def _title(log: dict, target: dict | None) -> str:
	who = (target or {}).get("customer_name") or (target or {}).get("customer")
	if log.document_type == "Collection Risk Alert" and target and target.get("alert_type"):
		label = _(target.alert_type)
	else:
		label = _(DOCTYPES[log.document_type])
		if log.type == "Assignment":
			label = _("{0} to handle").format(label)
	return f"{label}: {who}" if who else label


def _iso(value) -> str | None:
	"""ERPNext stores times in the site's time zone without one; send it with its offset, so a
	browser in another time zone shows "5 min ago", not hours off."""
	if not value:
		return None
	moment = get_datetime(value)
	if moment.tzinfo is None:
		moment = moment.replace(tzinfo=ZoneInfo(get_system_timezone()))
	return moment.isoformat()


def _item(log: dict, target: dict | None) -> dict:
	kind = KINDS.get(log.type, "other")
	# Assignments: the task text; alerts: the alert message (the subject only repeats the title).
	detail = _plain(log.email_content) or (_plain(log.subject) if kind != "alert" else "")
	return {
		"name": log.name,
		"kind": kind,
		"title": _title(log, target),
		"detail": detail or None,
		"severity": (target or {}).get("severity") or None,
		"document_type": log.document_type,
		"document_name": log.document_name,
		"customer": (target or {}).get("customer") or None,
		"read": bool(cint(log.read)),
		"time": _iso(log.creation),
	}


def _pending(draft_type: str) -> int:
	# get_list applies the user's own permissions, as the queue does.
	rows = frappe.get_list(
		DRAFT,
		filters={"status": PENDING_APPROVAL, "draft_type": draft_type},
		fields=["count(name) as n"],
		order_by=None,
	)
	return cint(rows[0].n) if rows else 0


def feed(user: str | None = None, limit: int = DEFAULT_LIMIT) -> dict:
	user = user or frappe.session.user
	limit = max(1, min(cint(limit) or DEFAULT_LIMIT, MAX_LIMIT))
	logs = frappe.get_all(
		NOTIFICATION_LOG,
		filters=_filters(user),
		fields=[
			"name",
			"type",
			"subject",
			"email_content",
			"document_type",
			"document_name",
			"read",
			"creation",
		],
		order_by="creation desc",
		limit=limit,
	)
	targets = _targets(logs)
	return {
		"unread": frappe.db.count(NOTIFICATION_LOG, _filters(user, unread_only=True)),
		"items": [_item(log, targets.get((log.document_type, log.document_name))) for log in logs],
		"pending_approval": _pending("Reminder"),
		"pending_replies": _pending("Reply"),
	}


def mark_read(names: list[str] | None = None, user: str | None = None) -> int:
	"""Mark the user's own bell items read: the given ones, or all of them. Returns how many."""
	user = user or frappe.session.user
	filters = _filters(user, unread_only=True)
	if names is not None:
		if not names:
			return 0
		filters.append(["name", "in", names])
	todo = frappe.get_all(NOTIFICATION_LOG, filters=filters, pluck="name")
	for name in todo:
		frappe.db.set_value(NOTIFICATION_LOG, name, "read", 1, update_modified=False)
	return len(todo)
