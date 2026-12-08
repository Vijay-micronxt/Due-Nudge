"""Test data for the Phase 1 ticket (docs/tickets/PHASE1_TICKET.md, section 7).

Dummy data only, for a development or test site. It refuses to run unless the site
has developer_mode or allow_tests on, so it cannot be pointed at a live site by mistake.

    bench --site duenudge.test execute due_nudge.tests.ticket_data.create
    bench --site duenudge.test execute due_nudge.tests.ticket_data.create_bulk --kwargs "{'invoices': 5000}"

Both are safe to run again: existing records are reused, not duplicated.
Settings are left in Manual mode with dry-run on, so nothing is ever sent.
Rules that are not in the ticket are disabled, not deleted.
"""

from __future__ import annotations

import frappe
from frappe.utils import add_days, add_months, get_first_day, getdate, nowdate

from due_nudge.constants import DEFAULT_EMAIL_TEMPLATE
from due_nudge.setup.install import setup as due_nudge_setup

COMPANY = "Due Nudge Demo Pvt Ltd"
ABBR = "DND"
ITEM = "DN Demo Service"
HOLIDAY_LIST = "DN Demo Holidays"
DEALERS = "Dealers"
RETAIL = "Retail"
BULK_GROUP = "DN Bulk"

# Ticket section 7. Invoices are (days overdue, outstanding); negative days = not yet due.
CUSTOMERS = [
	{"key": "C1", "name": "Alpha Traders", "group": DEALERS, "invoices": [(10, 50000)]},
	{"key": "C2", "name": "Beta Stores", "group": DEALERS, "invoices": [(3, 20000), (40, 10000)]},
	{"key": "C3", "name": "Gamma Retail", "group": RETAIL, "invoices": [(15, 15000)], "do_not_contact": 1},
	{"key": "C4", "name": "Delta Corp", "group": DEALERS, "invoices": [(8, 8000)], "email": None},
	{"key": "C5", "name": "Epsilon Mart", "group": RETAIL, "invoices": [(20, 30000)]},
	{"key": "C6", "name": "Zeta Agency", "group": DEALERS, "invoices": [(12, 5000)], "disable": 1},
	{"key": "C7", "name": "Eta Supplies", "group": DEALERS, "invoices": [(-5, 12000)]},
	{
		"key": "C8",
		"name": "Theta Co",
		"group": DEALERS,
		# 30 invoices spread evenly from D-1 to D-90
		"invoices": [(1 + round(i * 89 / 29), 1000 + 250 * i) for i in range(30)],
	},
]

# Scenarios from the Phase 1 review (docs/PHASE1_FIXES_PROMPT.md, section D).
REVIEW_CUSTOMERS = [
	# Several invoices at different stages: one draft at the most advanced stage, every line listed.
	{
		"key": "RV1",
		"name": "Iota Wholesale",
		"group": DEALERS,
		"invoices": [(45, 20000), (20, 15000), (8, 6000)],
	},
	# Credit note of 10,000 against a 25,000 invoice: 15,000 is chased.
	{
		"key": "RV2",
		"name": "Kappa Retail Hub",
		"group": DEALERS,
		"invoices": [(12, 25000)],
		"credit_note": 10000,
	},
	# Unlinked advance of 10,000: clears the older 8,000 invoice and 2,000 of the newer one.
	{
		"key": "RV3",
		"name": "Lambda Distributors",
		"group": DEALERS,
		"invoices": [(25, 8000), (10, 12000)],
		"advance": 10000,
	},
	# Do-not-contact customer that is then renamed: still not contacted.
	{
		"key": "RV4",
		"name": "Mu Enterprises",
		"group": DEALERS,
		"invoices": [(9, 7000)],
		"do_not_contact": 1,
		"rename_to": "Mu Enterprises (Renamed)",
	},
]

USERS = [
	("dn.manager@example.com", "Collections Manager"),
	("dn.executive@example.com", "Collections Executive"),
	("dn.sales@example.com", "Sales User"),
]

# (stage, days offset, customer group, priority)
RULES = [
	("Pre-due", -3, None, 0),
	("Due", 0, None, 0),
	("Overdue 7", 7, None, 0),
	("Overdue 15", 15, None, 0),
	("Final", 30, None, 0),
	("Retail Overdue 10", 10, RETAIL, 10),
]


def create() -> dict:
	"""Create the ticket's company, customers, invoices, rules and settings. Returns a summary."""
	_check_site()
	due_nudge_setup()
	company = ensure_company()
	ensure_item()
	for group in (DEALERS, RETAIL):
		ensure_customer_group(group)

	summary = {"company": company, "customers": {}}
	for spec in CUSTOMERS:
		customer = ensure_customer(spec["name"], spec["group"], spec.get("email", "default"))
		if not frappe.db.exists("Sales Invoice", {"customer": customer, "company": company, "docstatus": 1}):
			for days_overdue, amount in spec["invoices"]:
				make_invoice(customer, company, amount, days_overdue)
		if spec.get("do_not_contact"):
			ensure_profile(customer, do_not_contact=1)
		if spec.get("disable"):
			# disabled after invoicing, as the ticket asks
			frappe.db.set_value("Customer", customer, "disabled", 1)
		summary["customers"][spec["key"]] = customer

	for spec in REVIEW_CUSTOMERS:
		summary["customers"][spec["key"]] = ensure_review_customer(spec, company)

	summary["rules"] = ensure_rules()
	summary["users"] = ensure_users()
	ensure_holiday_list()
	apply_settings()
	frappe.db.commit()
	return summary


def create_bulk(invoices: int = 5000, per_customer: int = 10, worker: int = 0, workers: int = 1) -> dict:
	"""Extra invoices for the performance case (TC-027), spread over D-1 to D-120.

	Commits after each invoice, so an interrupted run resumes where it stopped.
	`worker`/`workers` split the customers between parallel processes.
	"""
	_check_site()
	company = ensure_company()
	ensure_item()
	ensure_customer_group(BULK_GROUP)
	frappe.db.commit()
	made = 0
	for index in range(-(-invoices // per_customer)):
		if index % workers != worker:
			continue
		customer = ensure_customer(f"DN Bulk {index + 1:04d}", BULK_GROUP)
		first = index * per_customer
		wanted = min(per_customer, invoices - first)
		have = frappe.db.count("Sales Invoice", {"customer": customer, "docstatus": 1})
		for n in range(first + have, first + wanted):
			make_invoice(customer, company, 500 + (n * 37) % 20000, 1 + (n * 7) % 120, commit=True)
			made += 1
			frappe.db.commit()
		frappe.db.commit()
	total = frappe.db.count("Sales Invoice", {"customer": ("like", "DN Bulk %"), "docstatus": 1})
	return {"created": made, "total": total}


# helpers


def _check_site():
	if not (frappe.conf.get("developer_mode") or frappe.conf.get("allow_tests")):
		frappe.throw(
			"Ticket test data is for development or test sites only (developer_mode or allow_tests)."
		)


def ensure_company() -> str:
	if not frappe.db.exists("Company", COMPANY):
		frappe.get_doc(
			{
				"doctype": "Company",
				"company_name": COMPANY,
				"abbr": ABBR,
				"country": "India",
				"default_currency": "INR",
				"chart_of_accounts": "Standard",
			}
		).insert(ignore_permissions=True)
	ensure_fiscal_year(COMPANY)
	return COMPANY


def ensure_fiscal_year(company: str):
	"""Invoices are posted up to about 4 months back; make sure fiscal years cover that range."""
	from erpnext.accounts.utils import FiscalYearError, get_fiscal_year

	for date in (add_months(nowdate(), -5), nowdate()):
		try:
			get_fiscal_year(date, company=company)
		except FiscalYearError:
			year = getdate(date).year
			frappe.get_doc(
				{
					"doctype": "Fiscal Year",
					"year": f"{year} ({ABBR})",
					"year_start_date": f"{year}-01-01",
					"year_end_date": f"{year}-12-31",
					"companies": [{"company": company}],
				}
			).insert(ignore_permissions=True)


def ensure_item():
	if not frappe.db.exists("Item", ITEM):
		frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": ITEM,
				"item_name": ITEM,
				"item_group": "Services" if frappe.db.exists("Item Group", "Services") else "All Item Groups",
				"stock_uom": "Nos",
				"is_stock_item": 0,
			}
		).insert(ignore_permissions=True)


def ensure_customer_group(name: str) -> str:
	if not frappe.db.exists("Customer Group", name):
		frappe.get_doc(
			{
				"doctype": "Customer Group",
				"customer_group_name": name,
				"parent_customer_group": "All Customer Groups",
				"is_group": 0,
			}
		).insert(ignore_permissions=True)
	return name


def ensure_customer(name: str, group: str, email: str | None = "default") -> str:
	"""Customer with a primary contact. email="default" derives a dummy address; None gives a phone-only contact."""
	existing = frappe.db.get_value("Customer", {"customer_name": name})
	if existing:
		return existing
	customer = frappe.get_doc(
		{
			"doctype": "Customer",
			"customer_name": name,
			"customer_group": group,
			"customer_type": "Company",
			"territory": frappe.db.get_value("Territory", {"is_group": 0}, "name") or "All Territories",
		}
	).insert(ignore_permissions=True)
	if email == "default":
		email = f"accounts.{frappe.scrub(name).replace('_', '.')}@example.com"
	contact = {
		"doctype": "Contact",
		"first_name": "Accounts",
		"last_name": name,
		"links": [{"link_doctype": "Customer", "link_name": customer.name}],
	}
	if email:
		contact["email_ids"] = [{"email_id": email, "is_primary": 1}]
	else:
		contact["phone_nos"] = [{"phone": "+910000000000", "is_primary_phone": 1}]
	contact_name = frappe.get_doc(contact).insert(ignore_permissions=True).name
	customer.db_set("customer_primary_contact", contact_name)
	return customer.name


def make_invoice(customer: str, company: str, amount: float, days_overdue: int, commit: bool = False):
	due = add_days(nowdate(), -days_overdue)
	posting = add_days(nowdate(), -max(days_overdue, 0) - 15)
	si = frappe.get_doc(
		{
			"doctype": "Sales Invoice",
			"customer": customer,
			"company": company,
			"set_posting_time": 1,
			"posting_date": posting,
			"due_date": due,
			"currency": "INR",
			"items": [{"item_code": ITEM, "qty": 1, "rate": amount}],
		}
	)
	si.insert(ignore_permissions=True)
	if commit:
		frappe.db.commit()  # release the naming-series lock before the slower submit
	si.submit()
	return si.name


def ensure_review_customer(spec: dict, company: str) -> str:
	"""One review scenario customer; created once, then left as it is."""
	if spec.get("rename_to") and frappe.db.exists("Customer", spec["rename_to"]):
		return spec["rename_to"]
	customer = ensure_customer(spec["name"], spec["group"])
	if frappe.db.exists("Sales Invoice", {"customer": customer, "company": company, "docstatus": 1}):
		return customer
	invoices = [make_invoice(customer, company, amount, days) for days, amount in spec["invoices"]]
	if spec.get("credit_note"):
		make_credit_note(invoices[0], spec["credit_note"])
	if spec.get("advance"):
		make_advance(customer, company, spec["advance"])
	if spec.get("do_not_contact"):
		ensure_profile(customer, do_not_contact=1)
	if spec.get("rename_to"):
		customer = frappe.rename_doc("Customer", customer, spec["rename_to"], force=True)
	return customer


def make_credit_note(sales_invoice: str, amount: float) -> str:
	from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

	cn = make_sales_return(sales_invoice)
	cn.items[0].qty = -1
	cn.items[0].rate = amount
	cn.insert(ignore_permissions=True)
	cn.submit()
	return cn.name


def make_advance(customer: str, company: str, amount: float) -> str:
	"""A customer payment not allocated to any invoice."""
	receivable, cash = frappe.get_cached_value(
		"Company", company, ["default_receivable_account", "default_cash_account"]
	)
	pe = frappe.get_doc(
		{
			"doctype": "Payment Entry",
			"payment_type": "Receive",
			"company": company,
			"posting_date": nowdate(),
			"party_type": "Customer",
			"party": customer,
			"paid_from": receivable,
			"paid_to": cash,
			"paid_amount": amount,
			"received_amount": amount,
			"source_exchange_rate": 1,
			"target_exchange_rate": 1,
			"reference_no": "DN-DEMO-ADVANCE",
			"reference_date": nowdate(),
		}
	)
	pe.insert(ignore_permissions=True)
	pe.submit()
	return pe.name


def ensure_profile(customer: str, **values) -> str:
	name = frappe.db.get_value("Customer Collection Profile", {"customer": customer})
	doc = (
		frappe.get_doc("Customer Collection Profile", name)
		if name
		else frappe.new_doc("Customer Collection Profile").update({"customer": customer})
	)
	doc.update(values)
	doc.save(ignore_permissions=True)
	return doc.name


def ensure_users() -> list[str]:
	"""Dummy users for the role test cases. No passwords: set one with `bench set-password`."""
	for email, role in USERS:
		if not frappe.db.exists("User", email):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": email.split("@")[0].replace(".", " ").title(),
					"send_welcome_email": 0,
					"roles": [{"role": role}],
				}
			).insert(ignore_permissions=True)
	return [email for email, _role in USERS]


def ensure_rules() -> list[str]:
	"""The ticket's rules only: any other enabled rule is disabled (not deleted) so results match the ticket."""
	frappe.db.set_value("Collection Rule", {"enabled": 1}, "enabled", 0)
	names = [ensure_rule(*rule) for rule in RULES]
	frappe.db.set_value("Collection Rule", {"name": ("in", names)}, "enabled", 1)
	return names


def ensure_rule(stage: str, offset: int, group: str | None, priority: int) -> str:
	name = frappe.db.get_value(
		"Collection Rule", {"stage_name": stage, "applies_to_group": group or ("is", "not set")}
	)
	if name:
		return name
	return (
		frappe.get_doc(
			{
				"doctype": "Collection Rule",
				"enabled": 1,
				"stage_name": stage,
				"days_offset": offset,
				"applies_to_group": group,
				"priority": priority,
				"channel": "Email",
				"email_template": DEFAULT_EMAIL_TEMPLATE,
			}
		)
		.insert(ignore_permissions=True)
		.name
	)


def ensure_holiday_list() -> str:
	"""Holiday list with one holiday: tomorrow."""
	tomorrow = getdate(add_days(nowdate(), 1))
	doc = (
		frappe.get_doc("Holiday List", HOLIDAY_LIST)
		if frappe.db.exists("Holiday List", HOLIDAY_LIST)
		else frappe.new_doc("Holiday List").update({"holiday_list_name": HOLIDAY_LIST})
	)
	doc.from_date = get_first_day(add_months(tomorrow, -6))
	doc.to_date = add_days(get_first_day(add_months(tomorrow, 7)), -1)
	doc.set("holidays", [{"holiday_date": tomorrow, "description": "Ticket test holiday"}])
	doc.save(ignore_permissions=True)
	return doc.name


def apply_settings():
	"""Ticket settings: Manual, dry-run on, kill switch off, quiet hours 21:00-08:00, cap 1."""
	settings = frappe.get_single("Collection Settings")
	settings.update(
		{
			"enabled": 1,
			"kill_switch": 0,
			"dry_run": 1,
			"default_mode": "Manual",
			"email_enabled": 1,
			"quiet_hours_start": "21:00:00",
			"quiet_hours_end": "08:00:00",
			"daily_cap_per_customer": 1,
			"holiday_list": HOLIDAY_LIST,
		}
	)
	settings.save(ignore_permissions=True)
