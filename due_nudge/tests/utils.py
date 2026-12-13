"""Shared fixtures for Due Nudge tests. Dummy data only."""

from __future__ import annotations

import datetime as dt

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, getdate, nowdate

from due_nudge.constants import DEFAULT_EMAIL_TEMPLATE
from due_nudge.setup.install import setup as due_nudge_setup

ITEM = "_DN Test Service"

# Core/ERPNext doctypes our DocTypes link to. The Frappe test runner would otherwise try
# to build ERPNext's legacy test records for them; our tests create their own dummy data.
EXTERNAL_DOCTYPES = [
	"Communication",
	"Company",
	"Contact",
	"Currency",
	"Customer",
	"Customer Group",
	"Email Account",
	"Email Template",
	"Holiday List",
	"Language",
	"Payment Entry",
	"Payment Request",
	"Sales Invoice",
	"User",
]
NOON = dt.datetime.combine(getdate(), dt.time(12, 0))


class DueNudgeTestCase(FrappeTestCase):
	"""Each test runs inside a savepoint that is rolled back afterwards."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		due_nudge_setup()
		ensure_item()

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.savepoint("dn_test")
		clear_caches()
		frappe.db.delete("Collection Rule")
		frappe.db.delete("Collection Group Default")
		frappe.db.delete("Collection Currency Limit")
		frappe.db.delete("Collection Payment Gateway")
		set_settings(
			enabled=1,
			kill_switch=0,
			dry_run=1,
			default_mode="Manual",
			email_enabled=1,
			quiet_hours_start=None,
			quiet_hours_end=None,
			holiday_list=None,
			daily_cap_per_customer=1,
			draft_expiry_days=7,
			executives_can_approve=1,
			whatsapp_enabled=0,
			whatsapp_provider="Dry Run",
			whatsapp_require_opt_in=1,
			whatsapp_paused=0,
			whatsapp_paused_reason=None,
			default_country_code="91",
			payment_links_enabled=0,
			payment_gateway_account=None,
			payment_links_in_dry_run=0,
			payment_link_expiry_days=7,
			thank_you_enabled=0,
			thank_you_email_template=None,
			thank_you_whatsapp_template=None,
			ai_wording_enabled=0,
			ai_reply_reading_enabled=0,
			ai_confidence_threshold=70,
			promise_grace_days=2,
			payment_claim_pause_days=7,
			payment_claim_assignee=None,
			dispute_assignee=None,
		)
		frappe.flags.dn_settle_now = False
		frappe.local.dn_ai_failures = 0

	def tearDown(self):
		frappe.db.rollback(save_point="dn_test")
		clear_caches()
		frappe.set_user("Administrator")


def clear_caches():
	frappe.clear_document_cache("Collection Settings", "Collection Settings")
	frappe.clear_document_cache("Customer Collection Profile")
	frappe.local.message_log = []
	frappe.local.outgoing_email_account = {}  # Frappe caches the outgoing account per request


def get_company() -> str:
	return (
		frappe.defaults.get_global_default("company") or frappe.get_all("Company", pluck="name", limit=1)[0]
	)


def set_settings(**values):
	"""Write settings directly (bypasses controller side effects)."""
	frappe.db.set_single_value("Collection Settings", values)
	clear_caches()


def set_currency_limit(
	currency: str | None = None,
	high_value_threshold=0,
	auto_send_max_amount=0,
	minimum_outstanding=0,
	risk_alert_amount=0,
):
	"""Add a row to Collection Settings' amount limits (default: the test company's currency)."""
	currency = currency or frappe.get_cached_value("Company", get_company(), "default_currency")
	frappe.get_doc(
		{
			"doctype": "Collection Currency Limit",
			"parent": "Collection Settings",
			"parenttype": "Collection Settings",
			"parentfield": "currency_limits",
			"idx": 1 + frappe.db.count("Collection Currency Limit"),
			"currency": currency,
			"high_value_threshold": high_value_threshold,
			"auto_send_max_amount": auto_send_max_amount,
			"minimum_outstanding": minimum_outstanding,
			"risk_alert_amount": risk_alert_amount,
		}
	).db_insert()
	clear_caches()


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


def ensure_customer_group(name: str, parent: str = "All Customer Groups", is_group: int = 0) -> str:
	if not frappe.db.exists("Customer Group", name):
		frappe.get_doc(
			{
				"doctype": "Customer Group",
				"customer_group_name": name,
				"parent_customer_group": parent,
				"is_group": is_group,
			}
		).insert(ignore_permissions=True)
	return name


def make_customer(
	name: str | None = None,
	group: str | None = None,
	email: str | None = "billing@example.com",
	mobile: str | None = None,
):
	name = name or f"_DN Customer {frappe.generate_hash(length=6)}"
	customer = frappe.get_doc(
		{
			"doctype": "Customer",
			"customer_name": name,
			"customer_group": group or ensure_customer_group("_DN Default Group"),
			"territory": frappe.db.get_value("Territory", {"is_group": 0}, "name") or "All Territories",
		}
	).insert(ignore_permissions=True)
	if email or mobile:
		contact = make_contact(customer.name, email, mobile=mobile)
		customer.db_set("customer_primary_contact", contact)
	return customer.name


def set_whatsapp_consent(customer: str, consent: str = "Opted in", source: str = "Manual", **kw) -> str:
	"""Create or update the customer's profile with a WhatsApp consent."""
	from due_nudge.customer_events import profile_name

	name = profile_name(customer)
	profile = (
		frappe.get_doc("Customer Collection Profile", name)
		if name
		else frappe.get_doc({"doctype": "Customer Collection Profile", "customer": customer})
	)
	profile.update({"whatsapp_consent": consent, "whatsapp_consent_source": source, **kw})
	profile.save(ignore_permissions=True)
	clear_caches()
	return profile.name


def enable_whatsapp(**kw):
	set_settings(whatsapp_enabled=1, whatsapp_provider="Dry Run", **kw)


def make_exec_user(email: str, role: str = "Collections Executive") -> str:
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": email.split("@")[0],
				"send_welcome_email": 0,
				"roles": [{"role": role}],
			}
		).insert(ignore_permissions=True)
	return email


def make_contact(
	customer: str, email: str | None, first_name: str = "Asha", mobile: str | None = None
) -> str:
	contact = frappe.get_doc(
		{
			"doctype": "Contact",
			"first_name": first_name,
			"last_name": "Test",
			"email_ids": [{"email_id": email, "is_primary": 1}] if email else [],
			"phone_nos": [{"phone": mobile, "is_primary_mobile_no": 1}] if mobile else [],
			"links": [{"link_doctype": "Customer", "link_name": customer}],
		}
	).insert(ignore_permissions=True)
	return contact.name


def make_invoice(
	customer: str,
	amount: float = 1000,
	days_overdue: int = 10,
	submit: bool = True,
	as_of=None,
	instalments: list[tuple] | None = None,
):
	"""Sales Invoice whose due date is `days_overdue` days before as_of (negative = due in future).

	`instalments`: optional Payment Schedule as (portion_percent, days_overdue[, payment_term]) tuples.
	"""
	as_of = getdate(as_of or nowdate())
	offsets = [i[1] for i in instalments] if instalments else [days_overdue]
	posting = add_days(as_of, -max(*offsets, 0) - 5)
	company = get_company()
	doc = {
		"doctype": "Sales Invoice",
		"customer": customer,
		"company": company,
		"set_posting_time": 1,
		"posting_date": posting,
		"due_date": add_days(as_of, -min(offsets)),
		"currency": frappe.get_cached_value("Company", company, "default_currency"),
		"items": [{"item_code": ITEM, "qty": 1, "rate": amount}],
	}
	if instalments:
		doc["payment_schedule"] = [
			{
				"due_date": add_days(as_of, -inst[1]),
				"invoice_portion": inst[0],
				"payment_amount": amount * inst[0] / 100,
				"payment_term": inst[2] if len(inst) > 2 else None,
			}
			for inst in instalments
		]
	si = frappe.get_doc(doc)
	si.insert(ignore_permissions=True)
	if submit:
		si.submit()
	return si


def ensure_payment_term(name: str) -> str:
	if not frappe.db.exists("Payment Term", name):
		frappe.get_doc(
			{
				"doctype": "Payment Term",
				"payment_term_name": name,
				"invoice_portion": 50,
				"due_date_based_on": "Day(s) after invoice date",
				"credit_days": 0,
			}
		).insert(ignore_permissions=True)
	return name


def ensure_outgoing_email_account() -> str:
	"""Dummy outgoing account so frappe.sendmail can queue. Never connects (no password, fake host)."""
	name = "_DN Test Outgoing"
	if not frappe.db.exists("Email Account", name):
		frappe.get_doc(
			{
				"doctype": "Email Account",
				"email_account_name": name,
				"email_id": "collections@example.com",
				"smtp_server": "smtp.example.invalid",
				"enable_outgoing": 1,
				"default_outgoing": 1,
				"no_smtp_authentication": 1,
				"enable_incoming": 0,
			}
		).insert(ignore_permissions=True)
	return name


def pay_invoice(sales_invoice: str, amount: float | None = None):
	from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

	pe = get_payment_entry("Sales Invoice", sales_invoice, party_amount=amount)
	pe.reference_no = "DN-TEST"
	pe.reference_date = nowdate()
	pe.insert(ignore_permissions=True)
	pe.submit()
	return pe


def make_advance(customer: str, amount: float):
	"""Unallocated customer payment (an advance), received in cash."""
	company = get_company()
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
			"reference_no": "DN-ADV",
			"reference_date": nowdate(),
		}
	)
	pe.insert(ignore_permissions=True)
	pe.submit()
	return pe


def make_credit_note(sales_invoice: str, amount: float | None = None):
	"""Credit note (sales return) against an invoice, for its full value or `amount`."""
	from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

	cn = make_sales_return(sales_invoice)
	if amount is not None:
		cn.items[0].rate = amount
		cn.items[0].qty = -1
	cn.insert(ignore_permissions=True)
	cn.submit()
	return cn


def make_rule(stage: str, offset: int, group: str | None = None, **kw) -> str:
	rule = frappe.get_doc(
		{
			"doctype": "Collection Rule",
			"enabled": 1,
			"stage_name": stage,
			"days_offset": offset,
			"applies_to_group": group,
			"channel": "Email",
			"email_template": DEFAULT_EMAIL_TEMPLATE,
			**kw,
		}
	).insert(ignore_permissions=True)
	return rule.name


def drafts_for(customer: str, **filters) -> list:
	return frappe.get_all(
		"Collection Draft",
		filters={"customer": customer, **filters},
		fields=["name", "status", "stage", "rule", "total_outstanding", "trigger_invoice"],
		order_by="creation asc",
	)


def approve(draft_name: str):
	from frappe.model.workflow import apply_workflow

	doc = frappe.get_doc("Collection Draft", draft_name)
	return apply_workflow(doc, "Approve")


WA_TEMPLATE = "_dn_payment_reminder"
WA_BODY = "Dear {{1}}, {{2}} invoice(s) totalling {{3}} are overdue. Please pay at the earliest. - {{4}}"
WA_MAPPING = ["Customer Name", "Invoice Count", "Total Outstanding", "Company"]


def make_whatsapp_template(
	name: str = WA_TEMPLATE, body: str = WA_BODY, header: str = "None", status: str = "APPROVED", **kw
) -> str:
	if frappe.db.exists("Collection WhatsApp Template", name):
		frappe.delete_doc("Collection WhatsApp Template", name, force=True, ignore_permissions=True)
	frappe.get_doc(
		{
			"doctype": "Collection WhatsApp Template",
			"template_name": name,
			"language": "en",
			"category": "UTILITY",
			"status": status,
			"header_format": header,
			"body_text": body,
			**kw,
		}
	).insert(ignore_permissions=True)
	return name


def make_whatsapp_rule(
	stage: str,
	offset: int,
	group: str | None = None,
	channel: str = "WhatsApp, else Email",
	template: str | None = None,
	mapping: list[str] | None = None,
	**kw,
) -> str:
	template = template or (
		WA_TEMPLATE
		if frappe.db.exists("Collection WhatsApp Template", WA_TEMPLATE)
		else make_whatsapp_template()
	)
	return make_rule(
		stage,
		offset,
		group,
		channel=channel,
		email_template=kw.pop("email_template", None if channel == "WhatsApp" else DEFAULT_EMAIL_TEMPLATE),
		whatsapp_template=template,
		whatsapp_variables=[
			{"position": i, "source": source} for i, source in enumerate(mapping or WA_MAPPING, start=1)
		],
		**kw,
	)


# ------------------------------------------------------------------ fake AI (mocked LLM)

FAKE_AI_CONFIG = {
	"provider": "claude",
	"model": "fake-model",
	"api_key": "test-key-not-real",
	"max_retries": 1,
}


class FakeAI:
	"""Stands in for the AI provider. ``respond(system, user, schema, model)`` returns a dict
	or raises an AIError; every request is kept in ``calls``."""

	def __init__(self, respond, provider: str = "claude"):
		self.respond = respond
		self.calls: list[dict] = []
		self.provider = provider

	def __enter__(self):
		from unittest.mock import patch

		from due_nudge.ai import providers

		fake = self

		class _Provider(providers.Provider):
			name = fake.provider
			retries_itself = False

			def complete_json(self, *, system, user, schema, model, max_tokens):
				fake.calls.append({"system": system, "user": user, "schema": schema, "model": model})
				data = fake.respond(system, user, schema, model)
				return providers.AIAnswer(
					data=data, text=str(data), model=model, input_tokens=10, output_tokens=5
				)

		self._old_conf = frappe.local.conf.get("due_nudge_ai")
		frappe.local.conf["due_nudge_ai"] = {**FAKE_AI_CONFIG, "provider": self.provider}
		self._patch = patch.object(providers, "get_provider", lambda config: _Provider(config))
		self._patch.start()
		return self

	def __exit__(self, *exc):
		self._patch.stop()
		if self._old_conf is None:
			frappe.local.conf.pop("due_nudge_ai", None)
		else:
			frappe.local.conf["due_nudge_ai"] = self._old_conf
		return False
