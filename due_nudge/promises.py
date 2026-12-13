"""Promise to Pay lifecycle (Phase 4).

Open -> Kept         paid in full (on a payment, or checked when the date passes)
Open -> Partly Kept  some paid by the promised date plus grace; the rest is followed up
Open -> Broken       nothing paid by the promised date plus grace; followed up
Open -> Cancelled    by a person

"Paid" is how far each invoice's outstanding fell since the promise (payments, credit
notes and journal entries all count), capped at the promised amount. A follow-up is a
reminder draft at the next stage after the last reminder sent, for the invoices still
open; it needs approval like any reminder.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, getdate, now_datetime, nowdate

from due_nudge.holds import PROMISE

OPEN = "Open"
KEPT = "Kept"
PARTLY_KEPT = "Partly Kept"
BROKEN = "Broken"
CANCELLED = "Cancelled"
CLOSED = (KEPT, PARTLY_KEPT, BROKEN, CANCELLED)

TOLERANCE = 0.005


def _outstanding(sales_invoice: str) -> float:
	return flt(frappe.db.get_value("Sales Invoice", sales_invoice, "outstanding_amount"), 2)


def promised_amount(doc) -> float:
	return flt(doc.amount, 2) or flt(sum(flt(r.outstanding_at_promise) for r in doc.invoices), 2)


def refresh_amounts(doc) -> tuple[float, float]:
	"""Update each line's outstanding now; return (paid since promise, still unpaid of the promise)."""
	paid = 0.0
	for row in doc.invoices:
		now = max(0.0, _outstanding(row.sales_invoice))
		row.outstanding_now = now
		paid += max(0.0, flt(row.outstanding_at_promise) - now)
	promised = promised_amount(doc)
	paid = flt(min(paid, promised), 2)
	return paid, flt(promised - paid, 2)


def _close(doc, status: str, paid: float, unpaid: float, note: str | None = None) -> None:
	doc.status = status
	doc.paid_amount = paid
	doc.unpaid_amount = unpaid if status != KEPT else 0
	doc.closed_on = now_datetime()
	doc.flags.ignore_permissions = True
	doc.flags.system_update = True
	doc.save()
	if note:
		doc.add_comment("Info", note)
	if status == BROKEN:
		from due_nudge import risk

		risk.on_promise_broken(doc)


# ------------------------------------------------------------------ payments


def on_payment(customer: str, invoices: list[str] | None = None) -> list[str]:
	"""After a settlement: Open promises paid in full become Kept; a cancelled payment reopens one.

	Runs from settlement.reconcile_customer (after the accountant's commit).
	"""
	changed = []
	for name in frappe.get_all(
		PROMISE, filters={"customer": customer, "status": ["in", [OPEN, KEPT]]}, pluck="name"
	):
		doc = frappe.get_doc(PROMISE, name)
		if invoices and not {r.sales_invoice for r in doc.invoices} & set(invoices):
			continue
		paid, unpaid = refresh_amounts(doc)
		if doc.status == OPEN and unpaid <= TOLERANCE:
			_close(doc, KEPT, paid, 0, _("Kept: the promised amount was paid."))
			changed.append(name)
		elif doc.status == KEPT and unpaid > TOLERANCE and not _deadline_passed(doc):
			# A payment behind the promise was cancelled before the date: open again.
			doc.status = OPEN
			doc.paid_amount, doc.unpaid_amount, doc.closed_on = paid, unpaid, None
			doc.flags.ignore_permissions = True
			doc.flags.system_update = True
			doc.save()
			doc.add_comment("Info", _("Open again: a payment was cancelled before the promised date."))
			changed.append(name)
		else:
			doc.paid_amount = paid
			doc.db_update()
	return changed


def _deadline(doc):
	from due_nudge.settings import get_settings

	return add_days(getdate(doc.promised_date), cint(get_settings().get("promise_grace_days") or 0))


def _deadline_passed(doc, today=None) -> bool:
	return getdate(today or nowdate()) > getdate(_deadline(doc))


# ------------------------------------------------------------------ daily check


def check_due_promises(today=None) -> dict[str, list[str]]:
	"""Daily: close Open promises whose date plus grace has passed, and follow up what is unpaid."""
	from due_nudge.settings import get_settings

	today = getdate(today or nowdate())
	grace = cint(get_settings().get("promise_grace_days") or 0)
	out: dict[str, list[str]] = {KEPT: [], PARTLY_KEPT: [], BROKEN: []}
	for name in frappe.get_all(
		PROMISE,
		filters={"status": OPEN, "promised_date": ["<", add_days(today, -grace)]},
		pluck="name",
		order_by="promised_date asc",
	):
		frappe.db.savepoint("dn_promise")
		try:
			status = close_due_promise(name)
			out[status].append(name)
		except Exception:
			frappe.db.rollback(save_point="dn_promise")
			frappe.log_error(title=f"Due Nudge: promise check failed for {name}")
		if not frappe.flags.in_test:
			frappe.db.commit()
	return out


def close_due_promise(name: str) -> str:
	doc = frappe.get_doc(PROMISE, name, for_update=True)
	paid, unpaid = refresh_amounts(doc)
	if unpaid <= TOLERANCE:
		_close(doc, KEPT, paid, 0, _("Kept: the promised amount was paid."))
		return KEPT
	status = PARTLY_KEPT if paid > TOLERANCE else BROKEN
	note = (
		_("Partly kept: {0} paid, {1} not paid by the promised date.").format(
			frappe.format(paid, {"fieldtype": "Currency", "options": doc.currency}),
			frappe.format(unpaid, {"fieldtype": "Currency", "options": doc.currency}),
		)
		if status == PARTLY_KEPT
		else _("Broken: nothing was paid by the promised date.")
	)
	_close(doc, status, paid, unpaid, note)
	follow_up(doc)
	return status


# ------------------------------------------------------------------ follow-up


def follow_up(doc) -> str | None:
	"""A reminder draft at the next stage for the promise's invoices still open, or a task."""
	from due_nudge import aging as aging_mod
	from due_nudge import drafts, guards, reminders, rules
	from due_nudge.settings import get_settings

	settings = get_settings()
	invoices = {r.sales_invoice for r in doc.invoices}
	today = getdate(nowdate())
	lines = [
		line
		for line in aging_mod.fetch_open_lines(today, 0)
		if line["customer"] == doc.customer
		and line["company"] == doc.company
		and line["sales_invoice"] in invoices
	]
	customers = aging_mod.group_by_customer(lines, today)
	if not customers:
		return None  # paid in the meantime, or not due any more
	aging = customers[0]
	aging.customer_group = frappe.db.get_value("Customer", doc.customer, "customer_group")
	rule_set = rules.rule_set_for(rules.get_enabled_rules(), rules.group_lineage(aging.customer_group))
	records = reminders.records_for_lines(aging.invoices)
	offsets = {r.get("stage_name"): int(r.get("days_offset") or 0) for r in rule_set}
	needing = []
	for line in aging.invoices:
		sent = [
			offsets[r.stage]
			for r in records
			if reminders.line_key(r) == reminders.line_key(line)
			and r.status == reminders.R_SENT
			and not r.released_after_part_payment
			and r.stage in offsets
		]
		rule = _next_rule(
			rule_set, max(sent) if sent else None, line["days_overdue"], aging.total_outstanding
		)
		if rule:
			needing.append((line, rule))
	if not needing:
		_task(
			doc,
			_(
				"Promise {0} was not kept and there is no further reminder stage. Please follow up personally."
			).format(doc.name),
		)
		return None

	stage_line, rule = max(
		needing, key=lambda lr: (int(lr[1].get("days_offset") or 0), lr[0]["days_overdue"])
	)
	aging.stage_line = stage_line
	profile = guards.get_profile(doc.customer)
	from due_nudge import channels

	choice = channels.choose(rule.get("channel"), doc.customer, profile, settings)
	if not choice.channel:
		_task(
			doc,
			_("Promise {0} was not kept, but no reminder can be sent: {1}").format(doc.name, choice.reason),
		)
		return None
	frappe.db.savepoint("dn_follow_up")
	try:
		drafts.supersede_open_drafts(drafts.open_drafts_of(aging), rule["stage_name"])
		draft = drafts.create_draft(
			aging,
			rule,
			settings,
			profile=profile,
			lineage=rules.group_lineage(aging.customer_group),
			reminder_lines=needing,
			choice=choice,
		)
	except reminders.DuplicateReminder as e:
		frappe.db.rollback(save_point="dn_follow_up")
		_task(doc, _("Promise {0} was not kept; the next reminder already exists ({1}).").format(doc.name, e))
		return None
	draft.add_comment("Info", _("Follow-up after promise {0} ({1}).").format(doc.name, doc.status))
	frappe.db.set_value(
		"Collection Draft",
		draft.name,
		"approval_reasons",
		"\n".join(
			filter(None, [draft.approval_reasons, f"Follow-up after promise {doc.name} ({doc.status})"])
		),
		update_modified=False,
	)
	frappe.db.set_value(PROMISE, doc.name, "follow_up_draft", draft.name, update_modified=False)
	return draft.name


def _next_rule(rule_set, last_sent_offset: int | None, days_overdue: int, total: float):
	"""The stage after the last one sent; with none sent, the stage the line has reached."""
	from due_nudge import rules

	if last_sent_offset is None:
		return rules.pick_rule(rule_set, days_overdue, total)
	later = [
		r
		for r in rule_set
		if int(r.get("days_offset") or 0) > last_sent_offset and flt(total) >= flt(r.get("amount_threshold"))
	]
	if not later:
		return None
	return min(later, key=lambda r: (int(r.get("days_offset") or 0), -int(r.get("priority") or 0)))


def _task(doc, description: str) -> None:
	from due_nudge import holds

	doc.add_comment("Info", description)
	holds.assign(doc, None, description)


# ------------------------------------------------------------------ actions


@frappe.whitelist(methods=["POST"])
def cancel_promise(name: str, reason: str = "") -> None:
	doc = frappe.get_doc(PROMISE, name)
	doc.check_permission("write")
	if doc.status != OPEN:
		frappe.throw(_("Only an open promise can be cancelled."))
	doc.status = CANCELLED
	doc.closed_on = now_datetime()
	doc.flags.system_update = True
	doc.save()
	doc.add_comment("Info", _("Cancelled") + (f": {reason}" if reason else ""))


def create_promise(
	*,
	customer: str,
	company: str,
	invoices: list[str],
	promised_date,
	amount: float | None = None,
	source: str = "Manual",
	message_log: str | None = None,
	notes: str | None = None,
):
	doc = frappe.get_doc(
		{
			"doctype": PROMISE,
			"customer": customer,
			"company": company,
			"promised_date": getdate(promised_date),
			"amount": flt(amount) or None,
			"source": source,
			"message_log": message_log,
			"notes": notes,
			"invoices": [{"sales_invoice": si} for si in invoices],
		}
	)
	doc.flags.ignore_permissions = True
	doc.insert()
	return doc
