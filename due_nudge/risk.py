"""Risk alerts: warnings about a customer for people to look at.

Alerts never pause, hold or change reminders. They are raised:

- daily (``scheduled_run``): payer rating drops, paying slower, over the ERPNext credit limit,
  and a big overdue balance passing 60 or 90 days; plus a safety sweep for the two below;
- at once: a Promise to Pay turning Broken, and a new Collection Dispute.

Each alert is raised once. While an alert with the same key is Open or Acknowledged no new one
is made; broken promises and disputes are raised once per record, ever. Credit-limit, big-balance
and paying-slower alerts resolve themselves when the condition clears.

People hear about a new alert through an ERPNext bell notification (Notification Log of type
"Alert", which never sends email itself) to the customer's Account Manager, or to Collections
Managers when none is set, and through a daily email digest. The digest follows dry run (logged
on each alert, not sent) and the kill switch (held until it is turned off).
"""

from __future__ import annotations

from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import add_days, cint, escape_html, flt, fmt_money, get_url_to_form, getdate, nowdate

from due_nudge.constants import COLLECTIONS_MANAGER

ALERT = "Collection Risk Alert"
STATE = "Collection Risk State"

OPEN, ACKNOWLEDGED, RESOLVED = "Open", "Acknowledged", "Resolved"
ACTIVE = (OPEN, ACKNOWLEDGED)

RATING_DROP = "Rating Drop"
PAYING_SLOWER = "Paying Slower"
BROKEN_PROMISE = "Broken Promise"
DISPUTE_OPENED = "Dispute Opened"
OVER_CREDIT_LIMIT = "Over Credit Limit"
BIG_BALANCE_60 = "Big Balance 60 Days"
BIG_BALANCE_90 = "Big Balance 90 Days"

HIGH, MEDIUM = "High", "Medium"
SEVERITY = {
	RATING_DROP: MEDIUM,
	PAYING_SLOWER: MEDIUM,
	BROKEN_PROMISE: HIGH,
	DISPUTE_OPENED: MEDIUM,
	OVER_CREDIT_LIMIT: HIGH,
	BIG_BALANCE_60: MEDIUM,
	BIG_BALANCE_90: HIGH,
}

GRADE_ORDER = {"A": 0, "B": 1, "C": 2, "D": 3}
SWEEP_DAYS = 7
DIGEST_DAYS = 7

DIGEST_SENT = "Sent"
DIGEST_DRY_RUN = "Dry run (not sent)"
DIGEST_NO_RECIPIENTS = "Not sent: no recipients"
DIGEST_OFF = "Not sent: digest off"


# ------------------------------------------------------------------ settings


def _settings():
	from due_nudge.settings import get_settings

	return get_settings()


def enabled(settings=None) -> bool:
	settings = settings or _settings()
	return bool(cint(settings.get("risk_alerts_enabled")))


# ------------------------------------------------------------------ raising


def _active(key: str) -> bool:
	return bool(frappe.db.exists(ALERT, {"dedupe_key": key, "status": ["in", list(ACTIVE)]}))


def _ever(key: str) -> bool:
	return bool(frappe.db.exists(ALERT, {"dedupe_key": key}))


def raise_alert(
	customer: str,
	alert_type: str,
	message: str,
	key: str,
	*,
	company: str | None = None,
	amount: float | None = None,
	currency: str | None = None,
	reference: tuple[str, str] | None = None,
	severity: str | None = None,
	once_ever: bool = False,
	settings=None,
) -> str | None:
	"""Create the alert unless one with this key is active (or ever existed, with once_ever)."""
	if _ever(key) if once_ever else _active(key):
		return None
	settings = settings or _settings()
	doc = frappe.get_doc(
		{
			"doctype": ALERT,
			"status": OPEN,
			"alert_type": alert_type,
			"severity": severity or SEVERITY[alert_type],
			"customer": customer,
			"company": company,
			"amount": amount,
			"currency": currency,
			"message": message,
			"dedupe_key": key,
			"assigned_to": _account_manager(customer),
			"reference_doctype": reference[0] if reference else None,
			"reference_name": reference[1] if reference else None,
		}
	)
	doc.insert(ignore_permissions=True)
	if cint(settings.get("risk_bell_enabled")):
		notify_bell(doc)
	return doc.name


def resolve(name: str, note: str) -> None:
	"""Close an alert whose condition has cleared on its own."""
	doc = frappe.get_doc(ALERT, name)
	doc.status = RESOLVED
	doc.note = "\n".join(filter(None, [doc.note, note]))
	doc.flags.ignore_permissions = True
	doc.save()


def _resolve_cleared(alert_type: str, still: set[str], note: str) -> list[str]:
	"""Resolve active alerts of this type whose key is no longer in `still`."""
	closed = []
	for row in frappe.get_all(
		ALERT,
		filters={"alert_type": alert_type, "status": ["in", list(ACTIVE)]},
		fields=["name", "dedupe_key"],
	):
		if row.dedupe_key not in still:
			resolve(row.name, note)
			closed.append(row.name)
	return closed


def _account_manager(customer: str) -> str | None:
	user = frappe.db.get_value("Customer", customer, "account_manager")
	if user and frappe.db.get_value("User", user, "enabled"):
		return user
	return None


def managers() -> list[str]:
	"""Enabled users with the Collections Manager role (not Administrator or Guest)."""
	users = frappe.get_all(
		"Has Role", filters={"role": COLLECTIONS_MANAGER, "parenttype": "User"}, pluck="parent", distinct=True
	)
	return sorted(
		frappe.get_all(
			"User",
			filters=[
				["name", "in", users or [""]],
				["name", "not in", ["Administrator", "Guest"]],
				["enabled", "=", 1],
			],
			pluck="name",
		)
	)


def notify_bell(doc) -> list[str]:
	"""An ERPNext bell notification to the account manager, or to every Collections Manager."""
	users = [doc.assigned_to] if doc.assigned_to else managers()
	subject = _("Risk alert ({0}): {1}: {2}").format(
		_(doc.severity), doc.customer_name or doc.customer, _(doc.alert_type)
	)
	for user in users:
		frappe.get_doc(
			{
				"doctype": "Notification Log",
				# "Alert" logs never send email themselves; the digest owns email.
				"type": "Alert",
				"for_user": user,
				"subject": subject,
				"email_content": escape_html(doc.message or ""),
				"document_type": ALERT,
				"document_name": doc.name,
				"from_user": "Administrator",
			}
		).insert(ignore_permissions=True)
	if users:
		doc.db_set("notified", 1, update_modified=False)
	return users


def _money(amount: float, currency: str | None) -> str:
	return fmt_money(flt(amount), currency=currency, precision=0)


# ------------------------------------------------------------------ at once: promise and dispute


def on_promise_broken(promise) -> str | None:
	"""Called when a Promise to Pay closes as Broken. Never lets an error stop the caller."""
	try:
		settings = _settings()
		if not enabled(settings):
			return None
		return _promise_alert(promise, settings)
	except Exception:
		frappe.log_error(title=f"Due Nudge: risk alert for promise {promise.name} failed")
		return None


def _promise_message(promise, unpaid: float) -> str:
	"""A promise with no amount was for the whole balance."""
	when = frappe.format(promise.promised_date, {"fieldtype": "Date"})
	if flt(promise.amount) > 0:
		return _("Promised {0} by {1}; {2} of it is still unpaid.").format(
			_money(promise.amount, promise.currency), when, _money(unpaid, promise.currency)
		)
	return _("Promised to pay the whole balance by {0}; {1} is still unpaid.").format(
		when, _money(unpaid, promise.currency)
	)


def _promise_alert(promise, settings) -> str | None:
	amount = flt(promise.unpaid_amount) or flt(promise.amount)
	return raise_alert(
		promise.customer,
		BROKEN_PROMISE,
		_promise_message(promise, amount),
		f"promise:{promise.name}",
		company=promise.company,
		amount=amount,
		currency=promise.currency,
		reference=("Promise to Pay", promise.name),
		once_ever=True,
		settings=settings,
	)


def on_dispute_opened(dispute) -> str | None:
	"""Called after a Collection Dispute is created. Never lets an error stop the caller."""
	try:
		settings = _settings()
		if not enabled(settings):
			return None
		return _dispute_alert(dispute, settings)
	except Exception:
		frappe.log_error(title=f"Due Nudge: risk alert for dispute {dispute.name} failed")
		return None


def _dispute_alert(dispute, settings) -> str | None:
	company = amount = currency = None
	if dispute.sales_invoice:
		company, amount, currency = frappe.db.get_value(
			"Sales Invoice", dispute.sales_invoice, ["company", "outstanding_amount", "currency"]
		)
	reason = (dispute.reason or "").strip()
	what = (
		_("Dispute opened on {0}").format(dispute.sales_invoice)
		if dispute.sales_invoice
		else _("Dispute opened for the whole account")
	)
	return raise_alert(
		dispute.customer,
		DISPUTE_OPENED,
		f"{what}: {reason[:300]}" if reason else what + ".",
		f"dispute:{dispute.name}",
		company=company or _main_company(dispute.customer),
		amount=amount,
		currency=currency,
		reference=("Collection Dispute", dispute.name),
		once_ever=True,
		settings=settings,
	)


def sweep_promises_and_disputes(settings, today=None) -> list[str]:
	"""Safety net for the two at-once alerts, for the last week only (no backfill on install)."""
	today = getdate(today or nowdate())
	since = add_days(today, -SWEEP_DAYS)
	raised = []
	for name in frappe.get_all(
		"Promise to Pay", filters={"status": "Broken", "closed_on": [">=", since]}, pluck="name"
	):
		raised.append(_promise_alert(frappe.get_doc("Promise to Pay", name), settings))
	for name in frappe.get_all(
		"Collection Dispute", filters={"status": "Open", "opened_on": [">=", since]}, pluck="name"
	):
		raised.append(_dispute_alert(frappe.get_doc("Collection Dispute", name), settings))
	return [r for r in raised if r]


# ------------------------------------------------------------------ daily checks


def _main_company(customer: str, lines: list[dict] | None = None) -> str | None:
	"""The company where the customer owes the most (company currency)."""
	if lines is not None:
		totals: dict[str, float] = defaultdict(float)
		for ln in lines:
			if ln["customer"] == customer:
				totals[ln["company"]] += flt(ln["base_outstanding"])
		if totals:
			return max(totals, key=totals.get)
	from due_nudge.reports import default_company

	return default_company()


def check_ratings(lines: list[dict], settings) -> list[str]:
	"""Compare today's payer rating with the last one seen; a first look only records it."""
	from due_nudge import reports

	customers = sorted({ln["customer"] for ln in lines})
	if not customers:
		return []
	ratings = reports.payer_ratings(customers)
	states = {
		s.name: s
		for s in frappe.get_all(
			STATE, filters={"name": ["in", customers]}, fields=["name", "rating", "paying_slower"]
		)
	}
	raised, slower_now = [], set()
	for customer in customers:
		now = ratings.get(customer)
		if not now:
			continue
		before = states.get(customer)
		new, old = now["rating"], (before.rating if before else None)
		if old in GRADE_ORDER and new in GRADE_ORDER and GRADE_ORDER[new] > GRADE_ORDER[old]:
			raised.append(
				raise_alert(
					customer,
					RATING_DROP,
					_("Payer rating fell from {0} ({1}) to {2} ({3}). {4}").format(
						old,
						_(reports.RATING_TEXT[old]),
						new,
						_(now["label"]),
						"; ".join(now["reasons"]),
					),
					f"rating:{customer}:{new}",
					company=_main_company(customer, lines),
					severity=HIGH if new == "D" else MEDIUM,
					settings=settings,
				)
			)
		if now["slower"]:
			slower_now.add(f"slower:{customer}")
			if before and not before.paying_slower:
				raised.append(
					raise_alert(
						customer,
						PAYING_SLOWER,
						_(
							"Paying more slowly: invoices due in the last 90 days were paid at least 15 days later than before. {0}"
						).format("; ".join(now["reasons"])),
						f"slower:{customer}",
						company=_main_company(customer, lines),
						settings=settings,
					)
				)
		_save_state(customer, now)
	_resolve_cleared(PAYING_SLOWER, slower_now, _("Payments are back to the usual pace."))
	return [r for r in raised if r]


def _save_state(customer: str, rating: dict) -> None:
	values = {
		"rating": rating["rating"],
		"avg_days_late": rating["avg_days_late"],
		"paying_slower": 1 if rating["slower"] else 0,
		"checked_on": frappe.utils.now_datetime(),
	}
	if frappe.db.exists(STATE, customer):
		frappe.db.set_value(STATE, customer, values, update_modified=False)
	else:
		frappe.get_doc({"doctype": STATE, "customer": customer, **values}).insert(ignore_permissions=True)


def _balance_thresholds(settings) -> dict[str, float]:
	return {
		row.currency: flt(row.risk_alert_amount)
		for row in settings.get("currency_limits") or []
		if row.currency and flt(row.risk_alert_amount) > 0
	}


def check_balances(lines: list[dict], settings) -> list[str]:
	"""A big overdue balance (company currency) whose oldest invoice passes 60 or 90 days."""
	thresholds = _balance_thresholds(settings)
	pairs: dict[tuple[str, str], dict] = {}
	for ln in lines:
		if ln["days_overdue"] <= 0:
			continue
		p = pairs.setdefault(
			(ln["customer"], ln["company"]), {"amount": 0.0, "oldest": 0, "currency": ln["base_currency"]}
		)
		p["amount"] += flt(ln["base_outstanding"])
		p["oldest"] = max(p["oldest"], ln["days_overdue"])
	raised, still60, still90 = [], set(), set()
	for (customer, company), p in pairs.items():
		limit = thresholds.get(p["currency"])
		if not limit or p["amount"] < limit or p["oldest"] < 60:
			continue
		alert_type, keys = (BIG_BALANCE_90, still90) if p["oldest"] >= 90 else (BIG_BALANCE_60, still60)
		days = 90 if alert_type == BIG_BALANCE_90 else 60
		key = f"balance{days}:{customer}:{company}"
		keys.add(key)
		raised.append(
			raise_alert(
				customer,
				alert_type,
				_(
					"{0} overdue; the oldest invoice is {1} days past due (alert level {2}, past {3} days)."
				).format(_money(p["amount"], p["currency"]), p["oldest"], _money(limit, p["currency"]), days),
				key,
				company=company,
				amount=flt(p["amount"], 2),
				currency=p["currency"],
				settings=settings,
			)
		)
	_resolve_cleared(BIG_BALANCE_90, still90, _("The overdue balance is below the alert level or newer now."))
	# A 60-day alert that grew into a 90-day one is closed by the newer alert.
	_resolve_cleared(BIG_BALANCE_60, still60, _("Cleared, or now past 90 days (see that alert)."))
	return [r for r in raised if r]


def check_credit_limits(lines: list[dict], settings) -> list[str]:
	"""Outstanding above the ERPNext credit limit, measured the way ERPNext's credit check does."""
	try:
		from erpnext.selling.doctype.customer.customer import get_credit_limit, get_customer_outstanding
	except ImportError:
		return []
	raised, still = [], set()
	currencies: dict[str, str] = {}
	for customer, company in sorted({(ln["customer"], ln["company"]) for ln in lines}):
		limit = flt(get_credit_limit(customer, company))
		if limit <= 0:
			continue
		outstanding = flt(get_customer_outstanding(customer, company))
		if outstanding <= limit:
			continue
		if company not in currencies:
			currencies[company] = frappe.get_cached_value("Company", company, "default_currency")
		currency = currencies[company]
		key = f"credit:{customer}:{company}"
		still.add(key)
		raised.append(
			raise_alert(
				customer,
				OVER_CREDIT_LIMIT,
				_(
					"Outstanding {0} is over the credit limit of {1} by {2}. As in ERPNext's credit check, unbilled sales orders count."
				).format(
					_money(outstanding, currency),
					_money(limit, currency),
					_money(outstanding - limit, currency),
				),
				key,
				company=company,
				amount=flt(outstanding, 2),
				currency=currency,
				settings=settings,
			)
		)
	_resolve_cleared(OVER_CREDIT_LIMIT, still, _("Outstanding is back within the credit limit."))
	return [r for r in raised if r]


def run_checks(today=None) -> dict[str, list[str]]:
	"""All daily checks. Each runs on its own, so one failing does not stop the others."""
	settings = _settings()
	out: dict[str, list[str]] = {}
	if not enabled(settings):
		return out
	from due_nudge.api import _open_lines

	lines = _open_lines()
	steps = {
		"ratings": lambda: check_ratings(lines, settings),
		"balances": lambda: check_balances(lines, settings),
		"credit": lambda: check_credit_limits(lines, settings),
		"promises_disputes": lambda: sweep_promises_and_disputes(settings, today),
	}
	for name, step in steps.items():
		frappe.db.savepoint(f"dn_risk_{name}")
		try:
			out[name] = step()
		except Exception:
			frappe.db.rollback(save_point=f"dn_risk_{name}")
			frappe.log_error(title=f"Due Nudge: risk check '{name}' failed")
			out[name] = []
		if not frappe.flags.in_test:
			frappe.db.commit()
	return out


def scheduled_run() -> None:
	"""daily_long: the checks, then the digest."""
	run_checks()
	send_digest()


# ------------------------------------------------------------------ daily digest


def _digest_recipients(settings) -> list[str]:
	raw = (settings.get("risk_digest_recipients") or "").replace(";", ",").replace("\n", ",")
	listed = [e.strip() for e in raw.split(",") if e.strip()]
	if listed:
		return listed
	return [
		e for e in frappe.get_all("User", filters={"name": ["in", managers() or [""]]}, pluck="email") if e
	]


def send_digest(today=None) -> dict:
	"""Email new alerts once. Dry run logs it on each alert; the kill switch holds it."""
	from due_nudge.settings import is_kill_switch_on

	settings = _settings()
	if not enabled(settings):
		return {"status": "off", "alerts": []}
	today = getdate(today or nowdate())
	alerts = frappe.get_all(
		ALERT,
		filters={
			"digest_status": ["in", ["", None]],
			"creation": [">=", add_days(today, -DIGEST_DAYS)],
		},
		fields=[
			"name",
			"customer",
			"customer_name",
			"company",
			"alert_type",
			"severity",
			"message",
			"status",
		],
		order_by="severity asc, creation asc",
	)
	if not alerts:
		return {"status": "nothing new", "alerts": []}
	names = [a.name for a in alerts]
	if not cint(settings.get("risk_digest_enabled")):
		return _mark(names, DIGEST_OFF)
	if is_kill_switch_on():
		return {"status": "held: kill switch", "alerts": names}
	recipients = _digest_recipients(settings)
	if not recipients:
		return _mark(names, DIGEST_NO_RECIPIENTS)
	if cint(settings.get("dry_run")):
		return _mark(names, DIGEST_DRY_RUN, recipients)
	from due_nudge.sending import _sender_address

	frappe.sendmail(
		recipients=recipients,
		sender=_sender_address(settings.get("email_account")),
		subject=_("Due Nudge: {0} new risk alert(s)").format(len(alerts)),
		message=_digest_html(alerts),
		reference_doctype=ALERT,
		reference_name=names[0],
	)
	return _mark(names, DIGEST_SENT, recipients)


def _mark(names: list[str], status: str, recipients: list[str] | None = None) -> dict:
	for name in names:
		frappe.db.set_value(ALERT, name, "digest_status", status, update_modified=False)
	return {"status": status, "alerts": names, "recipients": recipients or []}


def _digest_html(alerts) -> str:
	rows = "".join(
		"<tr>"
		f"<td style='padding:6px 8px;border-bottom:1px solid #ddd'>{escape_html(_(a.severity))}</td>"
		f"<td style='padding:6px 8px;border-bottom:1px solid #ddd'>"
		f"<a href='{get_url_to_form(ALERT, a.name)}'>{escape_html(a.customer_name or a.customer)}</a></td>"
		f"<td style='padding:6px 8px;border-bottom:1px solid #ddd'>{escape_html(_(a.alert_type))}</td>"
		f"<td style='padding:6px 8px;border-bottom:1px solid #ddd'>{escape_html(a.message or '')}</td>"
		"</tr>"
		for a in alerts
	)
	return (
		f"<p>{escape_html(_('New risk alerts from Due Nudge. They do not pause any reminders.'))}</p>"
		"<table style='border-collapse:collapse;font-size:13px'>"
		"<thead><tr>"
		+ "".join(
			f"<th style='text-align:left;padding:6px 8px;border-bottom:2px solid #222'>{escape_html(_(h))}</th>"
			for h in ("Severity", "Customer", "Alert", "Why")
		)
		+ f"</tr></thead><tbody>{rows}</tbody></table>"
	)
