"""Reporting: effectiveness of reminders, Promise to Pay tracker, owner dashboard, payer rating.

Every figure comes from ERPNext data (Payment Ledger, Sales Invoice) and Due Nudge records;
nothing is estimated. Amounts are in the company's currency.

Definitions (agreed defaults; see docs/REPORTS.md):

- Collected after a reminder: a payment (Payment Entry or Journal Entry in the Payment Ledger)
  against an invoice that was in a sent reminder, posted 0 to N days after the reminder was
  sent (N = 14 by default). It counts once, for the last reminder sent before it. Credit
  notes are not money collected and are left out.
- Reply rate: the share of sent reminders with a customer reply within 7 days.
- DSO at a month end: receivables then / credit sales of the 90 days up to then x 90.
- Stuck: more than 60 days overdue, and no payment, promise or reply in the last 30 days.
- Payer rating: see ``payer_ratings``.

Dry-run sends are left out unless asked for: they never reached a customer.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date

import frappe
from frappe.utils import add_days, add_months, cint, flt, get_first_day, get_last_day, getdate, nowdate

from due_nudge.constants import SENT_STATUSES

DRAFT = "Collection Draft"
PAYMENT_VOUCHERS = ("Payment Entry", "Journal Entry")
WINDOWS = (7, 14, 30)
DEFAULT_WINDOW = 14
REPLY_DAYS = 7
DSO_DAYS = 90
STUCK_OVERDUE_DAYS = 60
STUCK_QUIET_DAYS = 30
RATING_HISTORY_DAYS = 365
BROKEN_PROMISE_DAYS = 180


# ------------------------------------------------------------------ helpers


def default_company() -> str | None:
	return frappe.defaults.get_user_default("Company") or frappe.db.get_default("company")


def company_currency(company: str | None) -> str | None:
	return (
		frappe.get_cached_value("Company", company, "default_currency") if company else None
	) or frappe.db.get_default("currency")


def _company(company: str | None) -> str:
	company = company or default_company()
	if not company or not frappe.db.exists("Company", company):
		frappe.throw(frappe._("Choose a company."))
	return company


def _dates(from_date, to_date, default_days: int = 90) -> tuple[date, date]:
	end = getdate(to_date) if to_date else getdate(nowdate())
	start = getdate(from_date) if from_date else add_days(end, -(default_days - 1))
	if start > end:
		frappe.throw(frappe._("The From date is after the To date."))
	return start, end


def _window(window) -> int:
	window = cint(window) or DEFAULT_WINDOW
	if window not in WINDOWS:
		frappe.throw(
			frappe._("Days after a reminder must be one of {0}.").format(", ".join(map(str, WINDOWS)))
		)
	return window


def payments_on(invoices: list[str], start: date | None = None, end: date | None = None) -> list[dict]:
	"""Money received against these invoices: Payment Entries and Journal Entries, company currency."""
	if not invoices:
		return []
	conditions = ""
	values: dict = {"invoices": invoices, "vouchers": PAYMENT_VOUCHERS}
	if start:
		conditions += " and posting_date >= %(start)s"
		values["start"] = start
	if end:
		conditions += " and posting_date <= %(end)s"
		values["end"] = end
	return frappe.db.sql(
		f"""
		select against_voucher_no as invoice, posting_date, voucher_no, -amount as amount
		from `tabPayment Ledger Entry`
		where against_voucher_type = 'Sales Invoice' and against_voucher_no in %(invoices)s
			and voucher_type in %(vouchers)s and amount < 0
			and delinked = 0 and docstatus = 1 and account_type = 'Receivable'
			{conditions}
		order by posting_date, creation
		""",
		values,
		as_dict=True,
	)


def _sent_filter(include_dry_run) -> str:
	return "" if cint(include_dry_run) else " and d.is_dry_run = 0"


# ------------------------------------------------------------------ effectiveness


def _sent_reminders(company: str, start: date, end: date, include_dry_run) -> list[dict]:
	return frappe.db.sql(
		f"""
		select d.name, d.customer, d.customer_name, d.stage, d.channel, d.generated_by,
			ifnull(nullif(d.email_template, ''), d.whatsapp_template) as template,
			d.sent_on, date(d.sent_on) as sent_date
		from `tabCollection Draft` d
		where d.company = %(company)s and d.status in %(sent)s
			and ifnull(d.draft_type, 'Reminder') = 'Reminder'
			and date(d.sent_on) between %(start)s and %(end)s
			{_sent_filter(include_dry_run)}
		order by d.sent_on
		""",
		{"company": company, "sent": list(SENT_STATUSES), "start": start, "end": end},
		as_dict=True,
	)


def _reminder_lines(names: list[str]) -> dict[str, list[dict]]:
	if not names:
		return {}
	rows = frappe.db.sql(
		"""
		select l.parent, l.sales_invoice,
			ifnull(nullif(l.pre_send_outstanding, 0), l.outstanding_amount)
				* ifnull(nullif(si.conversion_rate, 0), 1) as chased
		from `tabCollection Draft Invoice` l
		join `tabSales Invoice` si on si.name = l.sales_invoice
		where l.parenttype = 'Collection Draft' and l.parent in %(names)s
		""",
		{"names": names},
		as_dict=True,
	)
	out: dict[str, list[dict]] = defaultdict(list)
	for r in rows:
		out[r.parent].append(r)
	return out


def _replied(reminders: list[dict]) -> set[str]:
	"""Reminders followed by a message from the customer within REPLY_DAYS."""
	customers = sorted({r.customer for r in reminders})
	if not customers:
		return set()
	inbound: dict[str, list] = defaultdict(list)
	for m in frappe.get_all(
		"Collection Message Log",
		filters={"direction": "In", "customer": ["in", customers], "received_on": ["is", "set"]},
		fields=["customer", "received_on"],
		order_by="received_on asc",
	):
		inbound[m.customer].append(m.received_on)
	out = set()
	for r in reminders:
		limit = add_days(r.sent_on, REPLY_DAYS)
		if any(r.sent_on <= t <= limit for t in inbound.get(r.customer, [])):
			out.add(r.name)
	return out


def attribute(reminders: list[dict], lines: dict[str, list[dict]], window: int) -> dict[str, dict]:
	"""Payments counted for each reminder: once, for the last reminder before the payment.

	Returns reminder name -> {"collected": amount, "first_paid": date or None}.
	"""
	by_invoice: dict[str, list[dict]] = defaultdict(list)
	for r in reminders:
		for ln in lines.get(r.name, []):
			by_invoice[ln.sales_invoice].append(r)
	result = {r.name: {"collected": 0.0, "first_paid": None} for r in reminders}
	if not by_invoice:
		return result
	first = min(getdate(r.sent_date) for r in reminders)
	last = add_days(max(getdate(r.sent_date) for r in reminders), window)
	for p in payments_on(sorted(by_invoice), first, last):
		paid = getdate(p.posting_date)
		candidates = [r for r in by_invoice[p.invoice] if 0 <= (paid - getdate(r.sent_date)).days <= window]
		if not candidates:
			continue
		r = max(candidates, key=lambda r: r.sent_on)
		res = result[r.name]
		res["collected"] += flt(p.amount)
		if res["first_paid"] is None or paid < res["first_paid"]:
			res["first_paid"] = paid
	return result


def _group(rows: list[dict], key) -> list[dict]:
	groups: dict[str, list[dict]] = defaultdict(list)
	for row in rows:
		groups[key(row) or "-"].append(row)
	out = [{"key": k, **_summary(v)} for k, v in groups.items()]
	out.sort(key=lambda g: (-g["collected"], g["key"]))
	return out


def _summary(rows: list[dict]) -> dict:
	sent = len(rows)
	chased = sum(r["chased"] for r in rows)
	collected = sum(r["collected"] for r in rows)
	paid = [r for r in rows if r["first_paid"] is not None]
	days = sorted(r["days_to_pay"] for r in paid)
	return {
		"reminders": sent,
		"chased": flt(chased, 2),
		"collected": flt(collected, 2),
		"collection_rate": flt(collected / chased * 100, 1) if chased else None,
		"paid_share": flt(len(paid) / sent * 100, 1) if sent else None,
		"reply_rate": flt(sum(1 for r in rows if r["replied"]) / sent * 100, 1) if sent else None,
		"median_days_to_pay": days[len(days) // 2] if days else None,
		"still_open": sum(1 for r in rows if r["window_open"]),
	}


def effectiveness(
	company=None, from_date=None, to_date=None, window=DEFAULT_WINDOW, include_dry_run=0
) -> dict:
	company = _company(company)
	start, end = _dates(from_date, to_date)
	window = _window(window)
	today = getdate(nowdate())
	reminders = _sent_reminders(company, start, end, include_dry_run)
	lines = _reminder_lines([r.name for r in reminders])
	paid = attribute(reminders, lines, window)
	replied = _replied(reminders)
	rows = []
	for r in reminders:
		res = paid[r.name]
		sent = getdate(r.sent_date)
		rows.append(
			{
				"name": r.name,
				"customer": r.customer,
				"customer_name": r.customer_name or r.customer,
				"stage": r.stage or "",
				"channel": r.channel or "Email",
				"template": r.template or "",
				"wording": "AI" if r.generated_by == "AI" else "Template",
				"sent_on": str(sent),
				"chased": flt(sum(flt(ln.chased) for ln in lines.get(r.name, [])), 2),
				"collected": flt(res["collected"], 2),
				"first_paid": str(res["first_paid"]) if res["first_paid"] else None,
				"days_to_pay": (res["first_paid"] - sent).days if res["first_paid"] else None,
				"replied": r.name in replied,
				"window_open": (today - sent).days < window,
			}
		)
	return {
		"company": company,
		"currency": company_currency(company),
		"from_date": str(start),
		"to_date": str(end),
		"window": window,
		"include_dry_run": bool(cint(include_dry_run)),
		"totals": _summary(rows),
		"by_stage": _group(rows, lambda r: r["stage"]),
		"by_channel": _group(rows, lambda r: r["channel"]),
		"by_template": _group(rows, lambda r: r["template"]),
		"by_wording": _group(rows, lambda r: r["wording"]),
		"reminders": rows,
	}


# ------------------------------------------------------------------ promises


def promise_tracker(company=None, days=90) -> dict:
	company = _company(company)
	today = getdate(nowdate())
	since = add_days(today, -cint(days or 90))
	week_end = add_days(today, 6)
	fields = [
		"name",
		"status",
		"customer",
		"customer_name",
		"currency",
		"promised_date",
		"amount",
		"paid_amount",
		"unpaid_amount",
		"source",
		"closed_on",
		"creation",
	]
	open_rows = frappe.get_all(
		"Promise to Pay",
		filters={"company": company, "status": "Open"},
		fields=fields,
		order_by="promised_date asc",
	)
	closed = frappe.get_all(
		"Promise to Pay",
		filters={
			"company": company,
			"status": ["in", ["Kept", "Partly Kept", "Broken"]],
			"closed_on": [">=", since],
		},
		fields=fields,
		order_by="closed_on desc",
	)
	kept = [p for p in closed if p.status == "Kept"]

	def view(p) -> dict:
		promised = getdate(p.promised_date) if p.promised_date else None
		return {
			"name": p.name,
			"status": p.status,
			"customer": p.customer,
			"customer_name": p.customer_name or p.customer,
			"currency": p.currency,
			"promised_date": str(promised) if promised else None,
			"amount": flt(p.amount, 2),
			"paid_amount": flt(p.paid_amount, 2),
			"unpaid_amount": flt(p.unpaid_amount, 2),
			"source": p.source,
			"closed_on": str(getdate(p.closed_on)) if p.closed_on else None,
			"overdue": bool(p.status == "Open" and promised and promised < today),
		}

	# Kept-rate per customer over every closed promise, not just the recent ones.
	per_customer: dict[str, dict] = {}
	for p in frappe.get_all(
		"Promise to Pay",
		filters={"company": company, "status": ["in", ["Kept", "Partly Kept", "Broken"]]},
		fields=["customer", "customer_name", "status"],
	):
		c = per_customer.setdefault(
			p.customer,
			{
				"customer": p.customer,
				"customer_name": p.customer_name or p.customer,
				"kept": 0,
				"partly": 0,
				"broken": 0,
			},
		)
		c[{"Kept": "kept", "Partly Kept": "partly", "Broken": "broken"}[p.status]] += 1
	for c in per_customer.values():
		total = c["kept"] + c["partly"] + c["broken"]
		c["closed"] = total
		c["kept_rate"] = flt(c["kept"] / total * 100, 1)
	by_customer = sorted(per_customer.values(), key=lambda c: (c["kept_rate"], -c["closed"]))

	return {
		"company": company,
		"currency": company_currency(company),
		"days": cint(days or 90),
		"summary": {
			"open": len(open_rows),
			"open_amount": flt(sum(flt(p.unpaid_amount or p.amount) for p in open_rows), 2),
			"due_this_week": sum(
				1 for p in open_rows if p.promised_date and today <= getdate(p.promised_date) <= week_end
			),
			"overdue": sum(1 for p in open_rows if p.promised_date and getdate(p.promised_date) < today),
			"kept": len(kept),
			"partly_kept": sum(1 for p in closed if p.status == "Partly Kept"),
			"broken": sum(1 for p in closed if p.status == "Broken"),
			"kept_rate": flt(len(kept) / len(closed) * 100, 1) if closed else None,
		},
		"open": [view(p) for p in open_rows],
		"closed": [view(p) for p in closed],
		"by_customer": by_customer,
	}


# ------------------------------------------------------------------ DSO


def dso_at(company: str, month_end: date) -> dict:
	receivable = frappe.db.sql(
		"""
		select ifnull(sum(amount), 0) from `tabPayment Ledger Entry`
		where company = %(company)s and party_type = 'Customer' and account_type = 'Receivable'
			and delinked = 0 and docstatus = 1 and posting_date <= %(end)s
		""",
		{"company": company, "end": month_end},
	)[0][0]
	sales = frappe.db.sql(
		"""
		select ifnull(sum(base_grand_total), 0) from `tabSales Invoice`
		where company = %(company)s and docstatus = 1
			and posting_date between %(start)s and %(end)s
		""",
		{"company": company, "start": add_days(month_end, -(DSO_DAYS - 1)), "end": month_end},
	)[0][0]
	receivable, sales = flt(receivable, 2), flt(sales, 2)
	return {
		"month": month_end.strftime("%Y-%m"),
		"as_of": str(month_end),
		"receivable": receivable,
		"credit_sales_90d": sales,
		"dso": flt(receivable / sales * DSO_DAYS, 1) if sales > 0 else None,
	}


def dso_trend(company: str, months: int = 12) -> list[dict]:
	today = getdate(nowdate())
	out = []
	for back in range(months - 1, -1, -1):
		month_end = today if back == 0 else get_last_day(add_months(today, -back))
		out.append(dso_at(company, getdate(month_end)))
	return out


# ------------------------------------------------------------------ owner dashboard


def _payment_rows(company: str, start: date, end: date) -> list:
	"""Payments (company currency) against Sales Invoices posted from start to end."""
	return frappe.db.sql(
		"""
		select against_voucher_no as invoice, posting_date, -amount as amount
		from `tabPayment Ledger Entry`
		where company = %(company)s and against_voucher_type = 'Sales Invoice'
			and voucher_type in %(vouchers)s and amount < 0 and delinked = 0 and docstatus = 1
			and account_type = 'Receivable' and posting_date between %(start)s and %(end)s
		""",
		{"company": company, "vouchers": PAYMENT_VOUCHERS, "start": start, "end": end},
		as_dict=True,
	)


def _first_reminded(invoices, include_dry_run) -> dict:
	"""Sales Invoice -> date of the first reminder sent for it."""
	invoices = sorted(set(invoices))
	if not invoices:
		return {}
	return {
		inv: getdate(day)
		for inv, day in frappe.db.sql(
			f"""
			select l.sales_invoice, min(date(d.sent_on))
			from `tabCollection Draft Invoice` l
			join `tabCollection Draft` d on d.name = l.parent
			where l.parenttype = 'Collection Draft' and l.sales_invoice in %(invoices)s
				and d.status in %(sent)s {_sent_filter(include_dry_run)}
			group by l.sales_invoice
			""",
			{"invoices": invoices, "sent": list(SENT_STATUSES)},
		)
	}


def _after_reminder(row, first_reminded: dict) -> bool:
	reminded = first_reminded.get(row.invoice)
	return bool(reminded) and reminded <= getdate(row.posting_date)


def _recovered(company: str, start: date, end: date, include_dry_run) -> dict:
	"""Payments in the period, and the part on invoices that had been reminded before."""
	rows = _payment_rows(company, start, end)
	first = _first_reminded([r.invoice for r in rows], include_dry_run)
	recovered = [r for r in rows if _after_reminder(r, first)]
	return {
		"collected": flt(sum(flt(r.amount) for r in rows), 2),
		"recovered": flt(sum(flt(r.amount) for r in recovered), 2),
		"recovered_invoices": len({r.invoice for r in recovered}),
	}


TREND_WEEKS = 12
CHANNELS = ("Email", "WhatsApp")


def _week_starts(today: date, weeks: int = TREND_WEEKS) -> list[date]:
	"""Mondays of the last `weeks` weeks, oldest first; the last is this week."""
	this_week = add_days(today, -today.weekday())
	return [getdate(add_days(this_week, -7 * i)) for i in range(weeks - 1, -1, -1)]


def _week_of(day, starts: list[date]) -> date | None:
	day = getdate(day)
	monday = getdate(add_days(day, -day.weekday()))
	return monday if starts[0] <= monday <= starts[-1] else None


def collections_trend(company: str, include_dry_run=0, today: date | None = None) -> list[dict]:
	"""Money collected per week, split into after a reminder and other payments."""
	today = getdate(today or nowdate())
	starts = _week_starts(today)
	rows = _payment_rows(company, starts[0], today)
	first = _first_reminded([r.invoice for r in rows], include_dry_run)
	weeks = {w: {"after_reminder": 0.0, "other": 0.0} for w in starts}
	for r in rows:
		week = _week_of(r.posting_date, starts)
		if week is None:
			continue
		key = "after_reminder" if _after_reminder(r, first) else "other"
		weeks[week][key] += flt(r.amount)
	return [
		{
			"week_start": str(w),
			"after_reminder": flt(v["after_reminder"], 2),
			"other": flt(v["other"], 2),
		}
		for w, v in weeks.items()
	]


def reminders_trend(company: str, include_dry_run=0, today: date | None = None) -> list[dict]:
	"""Reminders sent per week, by channel."""
	today = getdate(today or nowdate())
	starts = _week_starts(today)
	rows = frappe.db.sql(
		f"""
		select date(d.sent_on) as day, d.channel
		from `tabCollection Draft` d
		where d.company = %(company)s and d.status in %(sent)s and d.sent_on >= %(start)s
			{_sent_filter(include_dry_run)}
		""",
		{"company": company, "sent": list(SENT_STATUSES), "start": starts[0]},
		as_dict=True,
	)
	weeks = {w: dict.fromkeys(CHANNELS, 0) for w in starts}
	for r in rows:
		week = _week_of(r.day, starts)
		if week is not None:
			channel = r.channel if r.channel in CHANNELS else "Email"
			weeks[week][channel] += 1
	return [{"week_start": str(w), "email": v["Email"], "whatsapp": v["WhatsApp"]} for w, v in weeks.items()]


def rating_mix(rows: list[dict]) -> list[dict]:
	"""Overdue amount and customers by payer rating, A to D then New."""
	out = {r: {"rating": r, "label": RATING_TEXT[r], "customers": 0, "overdue_amount": 0.0} for r in RATING_TEXT}
	for row in rows:
		bucket = out.get(row.get("rating") or "New", out["New"])
		bucket["customers"] += 1
		bucket["overdue_amount"] += flt(row.get("overdue_amount"))
	for bucket in out.values():
		bucket["overdue_amount"] = flt(bucket["overdue_amount"], 2)
	return list(out.values())


def _period(company: str, start: date, end: date, include_dry_run) -> dict:
	after = add_days(end, 1)
	promises = frappe.get_all(
		"Promise to Pay",
		filters=[["company", "=", company], ["creation", ">=", start], ["creation", "<", after]],
		fields=["amount"],
	)
	disputes = frappe.db.count(
		"Collection Dispute",
		[
			["opened_on", ">=", start],
			["opened_on", "<", after],
			["customer", "in", _company_customers(company)],
		],
	)
	return {
		"from_date": str(start),
		"to_date": str(end),
		**_recovered(company, start, end, include_dry_run),
		"promised": len(promises),
		"promised_amount": flt(sum(flt(p.amount) for p in promises), 2),
		"disputed": disputes,
	}


def _company_customers(company: str) -> list[str]:
	return frappe.get_all(
		"Sales Invoice", filters={"company": company, "docstatus": 1}, pluck="customer", distinct=True
	) or [""]


def stuck_customers(company: str, lines: list[dict] | None = None) -> list[dict]:
	"""More than 60 days overdue, and nothing from the customer in the last 30 days."""
	from due_nudge.api import _open_lines

	today = getdate(nowdate())
	quiet_since = add_days(today, -STUCK_QUIET_DAYS)
	lines = [ln for ln in (lines if lines is not None else _open_lines()) if ln["company"] == company]
	overdue: dict[str, dict] = {}
	for ln in lines:
		if ln["days_overdue"] <= 0:
			continue
		row = overdue.setdefault(
			ln["customer"],
			{
				"customer": ln["customer"],
				"customer_name": ln.get("customer_name") or ln["customer"],
				"amount": 0.0,
				"oldest_days_overdue": 0,
			},
		)
		row["amount"] += ln["base_outstanding"]
		row["oldest_days_overdue"] = max(row["oldest_days_overdue"], ln["days_overdue"])
	candidates = [c for c, r in overdue.items() if r["oldest_days_overdue"] > STUCK_OVERDUE_DAYS]
	if not candidates:
		return []
	active = set(
		frappe.db.sql_list(
			"""
			select distinct party from `tabPayment Ledger Entry`
			where party_type = 'Customer' and party in %(c)s and voucher_type in %(v)s
				and amount < 0 and delinked = 0 and docstatus = 1 and posting_date >= %(since)s
			""",
			{"c": candidates, "v": PAYMENT_VOUCHERS, "since": quiet_since},
		)
	)
	active |= set(
		frappe.get_all(
			"Promise to Pay",
			filters={"customer": ["in", candidates], "creation": [">=", quiet_since]},
			pluck="customer",
		)
	)
	active |= set(
		frappe.get_all(
			"Collection Message Log",
			filters={"direction": "In", "customer": ["in", candidates], "received_on": [">=", quiet_since]},
			pluck="customer",
		)
	)
	out = [{**overdue[c], "amount": flt(overdue[c]["amount"], 2)} for c in candidates if c not in active]
	out.sort(key=lambda r: -r["amount"])
	return out


def owner_dashboard(company=None, include_dry_run=0) -> dict:
	from due_nudge.api import _open_lines, _worklist_rows

	company = _company(company)
	today = getdate(nowdate())
	week_start = add_days(today, -today.weekday())
	month_start = getdate(get_first_day(today))
	lines = _open_lines()
	stuck = stuck_customers(company, lines)
	rows = [
		r for r in _worklist_rows([ln for ln in lines if ln["company"] == company]) if r["overdue_amount"] > 0
	]
	rows.sort(key=lambda r: -r["overdue_amount"])
	open_promises = frappe.get_all(
		"Promise to Pay", filters={"company": company, "status": "Open"}, fields=["amount", "unpaid_amount"]
	)
	customers = _company_customers(company)
	return {
		"company": company,
		"currency": company_currency(company),
		"include_dry_run": bool(cint(include_dry_run)),
		"week": _period(company, week_start, today, include_dry_run),
		"month": _period(company, month_start, today, include_dry_run),
		"now": {
			"stuck": len(stuck),
			"stuck_amount": flt(sum(r["amount"] for r in stuck), 2),
			"open_promises": len(open_promises),
			"open_promise_amount": flt(sum(flt(p.unpaid_amount or p.amount) for p in open_promises), 2),
			"open_disputes": frappe.db.count(
				"Collection Dispute", {"status": "Open", "customer": ["in", customers]}
			),
			"overdue_amount": flt(sum(r["overdue_amount"] for r in rows), 2),
			"overdue_customers": len(rows),
		},
		"stuck": stuck[:10],
		"dso": dso_trend(company),
		"collections_trend": collections_trend(company, include_dry_run, today),
		"reminders_trend": reminders_trend(company, include_dry_run, today),
		"rating_mix": rating_mix(rows),
		"top_overdue": [
			{
				"customer": r["customer"],
				"customer_name": r["customer_name"],
				"overdue_amount": r["overdue_amount"],
				"oldest_days_overdue": r["oldest_days_overdue"],
				"currency": r["currency"],
			}
			for r in rows[:10]
		],
	}


# ------------------------------------------------------------------ payer rating


RATING_TEXT = {
	"A": "Pays on time",
	"B": "Pays a little late",
	"C": "Often late",
	"D": "High risk",
	"New": "Not enough history",
}


def _grade(avg_late: float, broken: int, very_late_open: bool) -> str:
	if avg_late > 60 or broken >= 3 or very_late_open:
		return "D"
	if avg_late > 30 or broken >= 2:
		return "C"
	if avg_late > 7 or broken >= 1:
		return "B"
	return "A"


def payer_ratings(customers: list[str] | None = None) -> dict[str, dict]:
	"""A to D from the last year of invoices due, weighted by amount; "New" with under 2 invoices.

	Days late: for a paid invoice, last payment or credit date minus due date; for an open
	overdue one, days overdue so far. Also counted: promises broken (or only partly kept) in
	the last 180 days, and any invoice still open more than 90 days after its due date.
	"""
	today = getdate(nowdate())
	values: dict = {"since": add_days(today, -RATING_HISTORY_DAYS), "today": today}
	where = ""
	if customers is not None:
		if not customers:
			return {}
		where = " and customer in %(customers)s"
		values["customers"] = customers
	invoices = frappe.db.sql(
		f"""
		select name, customer, due_date, base_grand_total, outstanding_amount
		from `tabSales Invoice`
		where docstatus = 1 and is_return = 0 and due_date >= %(since)s and due_date <= %(today)s
			{where}
		""",
		values,
		as_dict=True,
	)
	settled = {}
	paid = [i.name for i in invoices if flt(i.outstanding_amount) <= 0]
	if paid:
		settled = dict(
			frappe.db.sql(
				"""
				select against_voucher_no, max(posting_date) from `tabPayment Ledger Entry`
				where against_voucher_type = 'Sales Invoice' and against_voucher_no in %(paid)s
					and voucher_no != against_voucher_no and amount < 0 and delinked = 0 and docstatus = 1
				group by against_voucher_no
				""",
				{"paid": paid},
			)
		)
	history: dict[str, list[tuple[int, float, date, bool]]] = defaultdict(list)
	for inv in invoices:
		due = getdate(inv.due_date)
		if flt(inv.outstanding_amount) > 0:
			late = (today - due).days
		else:
			when = settled.get(inv.name)
			late = (getdate(when) - due).days if when else 0
		history[inv.customer].append(
			(max(0, late), abs(flt(inv.base_grand_total)) or 1.0, due, flt(inv.outstanding_amount) > 0)
		)

	broken: dict[str, int] = defaultdict(int)
	for p in frappe.get_all(
		"Promise to Pay",
		filters={
			"status": ["in", ["Broken", "Partly Kept"]],
			"closed_on": [">=", add_days(today, -BROKEN_PROMISE_DAYS)],
			**({"customer": ["in", customers]} if customers is not None else {}),
		},
		pluck="customer",
	):
		broken[p] += 1

	out = {}
	for customer in set(history) | set(broken):
		items = history.get(customer, [])
		count = len(items)
		weight = sum(w for _l, w, _d, _o in items)
		avg = sum(late * w for late, w, _d, _o in items) / weight if weight else 0.0
		on_time = sum(1 for late, _w, _d, _o in items if late == 0)
		very_late_open = any(o and late > 90 for late, _w, _d, o in items)
		recent = [late for late, _w, d, _o in items if (today - d).days <= 90]
		older = [late for late, _w, d, _o in items if (today - d).days > 90]
		slower = bool(recent and older and (sum(recent) / len(recent)) - (sum(older) / len(older)) >= 15)
		grade = "New" if count < 2 and not broken[customer] else _grade(avg, broken[customer], very_late_open)
		reasons = []
		if count:
			reasons.append(
				f"{round(avg)} days late on average over {count} invoice{'s' if count != 1 else ''} in the last year"
			)
			reasons.append(f"{round(on_time / count * 100)}% paid on time")
		if broken[customer]:
			n = broken[customer]
			reasons.append(f"{n} promise{'s' if n != 1 else ''} broken or only partly kept in 180 days")
		if very_late_open:
			reasons.append("An invoice is more than 90 days overdue")
		if slower:
			reasons.append("Paying more slowly in the last 90 days")
		out[customer] = {
			"rating": grade,
			"label": RATING_TEXT[grade],
			"avg_days_late": round(avg, 1),
			"on_time_share": round(on_time / count * 100, 1) if count else None,
			"invoices": count,
			"broken_promises": broken[customer],
			"slower": slower,
			"reasons": reasons,
		}
	return out


# ------------------------------------------------------------------ worklist extras


def next_actions(rows: list[dict]) -> dict[str, str]:
	"""What happens next for each worklist customer, in plain words."""
	from due_nudge import rules

	today = getdate(nowdate())
	customers = sorted({r["customer"] for r in rows})
	if not customers:
		return {}
	promises = {
		p.customer: p
		for p in frappe.get_all(
			"Promise to Pay",
			filters={"customer": ["in", customers], "status": "Open"},
			fields=["customer", "promised_date"],
			order_by="promised_date desc",
		)
	}
	disputes = set(
		frappe.get_all(
			"Collection Dispute", filters={"customer": ["in", customers], "status": "Open"}, pluck="customer"
		)
	)
	enabled = rules.get_enabled_rules()
	lineages: dict[str | None, list[dict]] = {}
	out = {}
	for r in rows:
		c = r["customer"]
		if r.get("do_not_contact"):
			out[c] = "Do not contact"
		elif r.get("waiting_for_review"):
			out[c] = "Reminder waiting for approval"
		elif c in promises:
			out[c] = f"Waiting for promised payment on {promises[c].promised_date}"
		elif c in disputes:
			out[c] = "Dispute open; reminders paused"
		elif r.get("handle_personally"):
			out[c] = "Handled personally"
		else:
			group = r.get("customer_group") or None
			if group not in lineages:
				lineages[group] = rules.rule_set_for(enabled, rules.group_lineage(group))
			days = r.get("oldest_days_overdue") or 0
			upcoming = sorted(
				(
					x
					for x in lineages[group]
					if cint(x.get("days_offset")) > days
					and flt(r.get("total_outstanding")) >= flt(x.get("amount_threshold"))
				),
				key=lambda x: cint(x.get("days_offset")),
			)
			if upcoming:
				step = upcoming[0]
				when = add_days(today, cint(step.get("days_offset")) - days)
				out[c] = f"{step.get('stage_name')} around {when}"
			else:
				out[c] = "No further reminder step"
	return out


def promise_and_dispute_status(customers: list[str]) -> tuple[dict[str, str], dict[str, int]]:
	if not customers:
		return {}, {}
	promise: dict[str, str] = {}
	for p in frappe.get_all(
		"Promise to Pay",
		filters={"customer": ["in", customers], "status": ["!=", "Cancelled"]},
		fields=["customer", "status", "promised_date"],
		order_by="creation desc",
	):
		if p.customer in promise:
			continue
		promise[p.customer] = f"Open, due {p.promised_date}" if p.status == "Open" else p.status
	disputes: dict[str, int] = defaultdict(int)
	for c in frappe.get_all(
		"Collection Dispute", filters={"customer": ["in", customers], "status": "Open"}, pluck="customer"
	):
		disputes[c] += 1
	return promise, dict(disputes)


# ------------------------------------------------------------------ statement of account


def statement_of_account(customer: str, company: str | None = None) -> str:
	"""Printable HTML of every open invoice of a customer, credits on account applied."""
	from due_nudge.api import _open_lines
	from due_nudge.statement import TEMPLATE, statement_context

	lines = [ln for ln in _open_lines(customer) if not company or ln["company"] == company]
	if not lines:
		frappe.throw(frappe._("{0} has no open invoices.").format(customer))
	company = company or lines[0]["company"]
	currency = lines[0]["currency"]
	lines = [ln for ln in lines if ln["company"] == company and ln["currency"] == currency]
	pseudo = frappe._dict(
		company=company,
		customer=customer,
		customer_name=lines[0].get("customer_name") or customer,
		currency=currency,
		total_outstanding=sum(flt(ln["outstanding_amount"]) for ln in lines),
		invoices=[
			frappe._dict(
				sales_invoice=ln["sales_invoice"],
				payment_term=ln.get("payment_term"),
				posting_date=ln["posting_date"],
				due_date=ln["due_date"],
				days_overdue=max(0, ln["days_overdue"]),
				invoice_total=ln.get("grand_total"),
				ledger_outstanding=ln.get("ledger_outstanding"),
				outstanding_amount=ln["outstanding_amount"],
				credit_applied=ln.get("credit_applied"),
			)
			for ln in lines
		],
	)
	for row in pseudo.invoices:
		row.as_dict = _as_dict(row)
	context = statement_context(pseudo)
	context["heading"] = frappe._("Statement of account")
	return frappe.render_template(TEMPLATE, context)


def _as_dict(row: dict):
	return lambda: {k: v for k, v in row.items() if k != "as_dict"}
