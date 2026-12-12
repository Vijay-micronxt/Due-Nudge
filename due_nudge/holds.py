"""Pauses: invoices that must not be chased right now (Phase 4).

- Promise to Pay (Open): its invoices pause until the promised date plus the grace days.
- Collection Dispute (Open): its invoice pauses; with no invoice, the whole customer.
  An open dispute also forces manual approval for every draft of the customer.
- Collection Payment Claim (Open, "I have already paid"): its invoice pauses (with no
  invoice, the whole customer) until accounts checks it, or for the configured days.

The scan leaves paused invoices out of new drafts. When a pause starts, open reminder
drafts that contain a paused invoice are cancelled (their reminders are released, so
the next scan drafts the other invoices again). When a pause ends, the next scan
reminds again as usual.
"""

from __future__ import annotations

import frappe
from frappe.utils import add_days, cint, getdate, nowdate

from due_nudge.constants import CANCELLED, OPEN_STATUSES

ALL = "*"

PROMISE = "Promise to Pay"
DISPUTE = "Collection Dispute"
CLAIM = "Collection Payment Claim"


def _settings():
	from due_nudge.settings import get_settings

	return get_settings()


def paused_invoices(customer: str, as_of=None, settings=None) -> dict[str, str]:
	"""Invoice -> why it is paused. Key ``ALL`` means every invoice of the customer."""
	as_of = getdate(as_of or nowdate())
	settings = settings or _settings()
	grace = cint(settings.get("promise_grace_days") or 0)
	claim_days = cint(settings.get("payment_claim_pause_days") or 0)
	out: dict[str, str] = {}

	for p in frappe.db.sql(
		"""
		select p.name, p.promised_date, i.sales_invoice
		from `tabPromise to Pay` p join `tabCollection Promise Invoice` i on i.parent = p.name
		where p.customer = %s and p.status = 'Open' and p.promised_date >= %s
		""",
		(customer, add_days(as_of, -grace)),
		as_dict=True,
	):
		out.setdefault(
			p.sales_invoice, f"Promise to pay {p.name} (by {frappe.format(p.promised_date, 'Date')})"
		)

	for d in frappe.get_all(
		DISPUTE, filters={"customer": customer, "status": "Open"}, fields=["name", "sales_invoice"]
	):
		out[d.sales_invoice or ALL] = f"Open dispute {d.name}"

	for c in frappe.get_all(
		CLAIM,
		filters={"customer": customer, "status": "Open"},
		fields=["name", "sales_invoice", "claimed_on", "creation"],
	):
		started = getdate(c.claimed_on or c.creation)
		if claim_days and add_days(started, claim_days) < as_of:
			continue  # checked by nobody in time: reminders resume
		out.setdefault(c.sales_invoice or ALL, f"Payment claim {c.name} being checked")
	return out


def is_paused(holds: dict[str, str], sales_invoice: str) -> str | None:
	return holds.get(ALL) or holds.get(sales_invoice)


def remove_paused_lines(aging, holds: dict[str, str]) -> list[str]:
	"""Drop paused instalments from a customer's aging; returns the reasons for what was dropped."""
	if not holds:
		return []
	reasons: list[str] = []
	keep = []
	for line in aging.invoices:
		why = is_paused(holds, line["sales_invoice"])
		if why:
			if why not in reasons:
				reasons.append(why)
		else:
			keep.append(line)
	aging.invoices = keep
	return reasons


def has_open_dispute(customer: str | None) -> bool:
	return bool(customer) and bool(frappe.db.exists(DISPUTE, {"customer": customer, "status": "Open"}))


def cancel_open_drafts(customer: str, invoices: list[str] | None, reason: str) -> list[str]:
	"""Cancel the customer's open reminder drafts that contain any of ``invoices`` (None: all)."""
	from due_nudge import drafts

	cancelled = []
	for name in frappe.get_all(
		"Collection Draft",
		filters={"customer": customer, "status": ["in", OPEN_STATUSES], "draft_type": ["!=", "Reply"]},
		pluck="name",
	):
		if invoices is not None:
			lines = set(
				frappe.get_all("Collection Draft Invoice", filters={"parent": name}, pluck="sales_invoice")
			)
			if not lines & set(invoices):
				continue
		drafts.set_system_status(name, CANCELLED, f"Paused: {reason}")
		cancelled.append(name)
	return cancelled


def assign(doc, user: str | None, description: str) -> None:
	"""Give the record to ``user``, or to every Collections Manager when empty (a ToDo each)."""
	from due_nudge.constants import COLLECTIONS_MANAGER

	try:  # the system makes these assignments, also from webhooks (Guest) and jobs
		from frappe.desk.form.assign_to import _add

		def assign_to(args):
			return _add(args, ignore_permissions=True)
	except ImportError:  # pragma: no cover - older Frappe
		from frappe.desk.form.assign_to import add as assign_to

	users = [user] if user else _users_with_role(COLLECTIONS_MANAGER)
	users = [u for u in users if u and frappe.db.get_value("User", u, "enabled")]
	if not users:
		return
	assign_to(
		{
			"doctype": doc.doctype,
			"name": doc.name,
			"assign_to": users,
			"description": description,
		}
	)


def _users_with_role(role: str) -> list[str]:
	return frappe.get_all(
		"Has Role",
		filters={"role": role, "parenttype": "User", "parent": ["not in", ["Administrator", "Guest"]]},
		pluck="parent",
		distinct=True,
	)


def confirm_paid_claims(customer: str) -> list[str]:
	"""Open payment claims whose invoice (or, with no invoice, whole account) is now paid."""
	from frappe.utils import flt

	done = []
	for c in frappe.get_all(
		CLAIM, filters={"customer": customer, "status": "Open"}, fields=["name", "sales_invoice"]
	):
		if c.sales_invoice:
			paid = flt(frappe.db.get_value("Sales Invoice", c.sales_invoice, "outstanding_amount")) <= 0
		else:
			from due_nudge.settlement import customer_balance

			paid = customer_balance(customer) <= 0
		if not paid:
			continue
		doc = frappe.get_doc(CLAIM, c.name)
		doc.status = "Confirmed Paid"
		doc.notes = "\n".join(filter(None, [doc.notes, "The payment is now recorded in ERPNext."]))
		doc.flags.ignore_permissions = True
		doc.save()
		done.append(c.name)
	return done
