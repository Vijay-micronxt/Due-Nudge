# Copyright (c) 2026, MicroNXT and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import flt
from frappe.utils.nestedset import get_descendants_of

from due_nudge.constants import APPROVED, DRAFT, FAILED, PENDING_APPROVAL

DEFAULT_STATUSES = (PENDING_APPROVAL,)
ALLOWED_STATUSES = (DRAFT, PENDING_APPROVAL, APPROVED, FAILED)


def execute(filters=None):
	filters = frappe._dict(filters or {})
	return get_columns(), get_data(filters)


def get_columns():
	return [
		{
			"fieldname": "name",
			"label": _("Draft"),
			"fieldtype": "Link",
			"options": "Collection Draft",
			"width": 150,
		},
		{"fieldname": "status", "label": _("Status"), "fieldtype": "Data", "width": 130},
		{
			"fieldname": "customer",
			"label": _("Customer"),
			"fieldtype": "Link",
			"options": "Customer",
			"width": 160,
		},
		{"fieldname": "customer_name", "label": _("Customer Name"), "fieldtype": "Data", "width": 180},
		{
			"fieldname": "company",
			"label": _("Company"),
			"fieldtype": "Link",
			"options": "Company",
			"width": 140,
		},
		{
			"fieldname": "customer_group",
			"label": _("Customer Group"),
			"fieldtype": "Link",
			"options": "Customer Group",
			"width": 130,
		},
		{"fieldname": "stage", "label": _("Stage"), "fieldtype": "Data", "width": 110},
		{"fieldname": "invoice_count", "label": _("Invoices"), "fieldtype": "Int", "width": 80},
		{"fieldname": "max_days_overdue", "label": _("Max Days Overdue"), "fieldtype": "Int", "width": 120},
		{
			"fieldname": "total_outstanding",
			"label": _("Total Outstanding"),
			"fieldtype": "Currency",
			"options": "currency",
			"width": 140,
		},
		{
			"fieldname": "currency",
			"label": _("Currency"),
			"fieldtype": "Link",
			"options": "Currency",
			"hidden": 1,
		},
		{"fieldname": "approval_mode", "label": _("Mode"), "fieldtype": "Data", "width": 90},
		{"fieldname": "approval_reasons", "label": _("Why Manual"), "fieldtype": "Data", "width": 220},
		{"fieldname": "recipients", "label": _("Recipients"), "fieldtype": "Data", "width": 180},
		{"fieldname": "creation", "label": _("Created"), "fieldtype": "Datetime", "width": 150},
	]


def get_data(filters):
	status_filter = filters.get("status") or []
	if isinstance(status_filter, str):
		status_filter = frappe.parse_json(status_filter) if status_filter.startswith("[") else [status_filter]
	statuses = [s for s in status_filter if s in ALLOWED_STATUSES] or list(DEFAULT_STATUSES)
	conditions = {"status": ["in", statuses]}
	for key in ("company", "customer", "stage"):
		if filters.get(key):
			conditions[key] = filters[key]
	if filters.get("customer_group"):
		conditions["customer_group"] = ["in", group_and_descendants(filters.customer_group)]
	amount = []
	if flt(filters.get("min_amount")):
		amount.append(["total_outstanding", ">=", flt(filters.min_amount)])
	if flt(filters.get("max_amount")):
		amount.append(["total_outstanding", "<=", flt(filters.max_amount)])

	rows = frappe.get_list(
		"Collection Draft",
		filters=[
			["Collection Draft", k, *(v if isinstance(v, list) else ["=", v])] for k, v in conditions.items()
		]
		+ [["Collection Draft", *a] for a in amount],
		fields=[
			"name",
			"status",
			"customer",
			"customer_name",
			"customer_group",
			"company",
			"stage",
			"max_days_overdue",
			"total_outstanding",
			"currency",
			"approval_mode",
			"approval_reasons",
			"recipients",
			"creation",
		],
		order_by="max_days_overdue desc, total_outstanding desc",
	)
	if not rows:
		return rows
	counts = dict(
		frappe.get_all(
			"Collection Draft Invoice",
			filters={"parent": ["in", [r.name for r in rows]], "parenttype": "Collection Draft"},
			fields=["parent", "count(name) as n"],
			group_by="parent",
			as_list=True,
		)
	)
	for r in rows:
		r["invoice_count"] = counts.get(r.name, 0)
		r["approval_reasons"] = (r.get("approval_reasons") or "").replace("\n", "; ")
	return rows


def group_and_descendants(customer_group: str) -> list[str]:
	return [customer_group, *get_descendants_of("Customer Group", customer_group, ignore_permissions=True)]
