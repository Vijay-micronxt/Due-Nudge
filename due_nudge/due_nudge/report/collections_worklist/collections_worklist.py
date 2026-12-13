# Copyright (c) 2026, MicroNXT and contributors
# For license information, please see license.txt

import frappe
from frappe import _

from due_nudge.api import _open_lines, _worklist_rows


def execute(filters=None):
	filters = frappe._dict(filters or {})
	lines = [ln for ln in _open_lines() if not filters.company or ln["company"] == filters.company]
	rows = [r for r in _worklist_rows(lines) if r["overdue_amount"] > 0]
	if filters.customer_group:
		rows = [r for r in rows if r["customer_group"] == filters.customer_group]
	if filters.owner:
		rows = [r for r in rows if r["owner"] == filters.owner]
	if filters.rating:
		rows = [r for r in rows if r["rating"] == filters.rating]
	if filters.stage:
		rows = [r for r in rows if r["last_stage"] == filters.stage]
	rows.sort(key=lambda r: -r["overdue_amount"])
	out = []
	for r in rows:
		aging = r["aging"]
		out.append(
			{
				**{k: v for k, v in r.items() if k not in ("aging", "rating_reasons")},
				"bucket_30": aging.get("b0_30", 0),
				"bucket_60": aging.get("b31_60", 0),
				"bucket_90": aging.get("b61_90", 0),
				"bucket_90_plus": aging.get("b90_plus", 0),
				"rating_reasons": "; ".join(r["rating_reasons"]),
			}
		)
	return columns(), out


def _money(fieldname, label, width=120):
	return {
		"fieldname": fieldname,
		"label": label,
		"fieldtype": "Currency",
		"options": "currency",
		"width": width,
	}


def columns():
	return [
		{
			"fieldname": "customer",
			"label": _("Customer"),
			"fieldtype": "Link",
			"options": "Customer",
			"width": 160,
		},
		{"fieldname": "customer_group", "label": _("Customer Group"), "fieldtype": "Data", "width": 120},
		{
			"fieldname": "owner",
			"label": _("Account Manager"),
			"fieldtype": "Link",
			"options": "User",
			"width": 140,
		},
		{"fieldname": "rating", "label": _("Payer Rating"), "fieldtype": "Data", "width": 100},
		_money("overdue_amount", _("Overdue"), 130),
		_money("bucket_30", _("1-30")),
		_money("bucket_60", _("31-60")),
		_money("bucket_90", _("61-90")),
		_money("bucket_90_plus", _("90+")),
		_money("total_outstanding", _("Total Outstanding"), 140),
		{"fieldname": "oldest_days_overdue", "label": _("Oldest (Days)"), "fieldtype": "Int", "width": 100},
		{"fieldname": "last_action", "label": _("Last Action"), "fieldtype": "Data", "width": 170},
		{"fieldname": "next_action", "label": _("Next Action"), "fieldtype": "Data", "width": 220},
		{"fieldname": "promise_status", "label": _("Promise"), "fieldtype": "Data", "width": 140},
		{"fieldname": "open_disputes", "label": _("Open Disputes"), "fieldtype": "Int", "width": 110},
		{"fieldname": "effective_mode", "label": _("Approval Mode"), "fieldtype": "Data", "width": 120},
		{"fieldname": "rating_reasons", "label": _("Rating Reasons"), "fieldtype": "Data", "width": 300},
		{
			"fieldname": "currency",
			"label": _("Currency"),
			"fieldtype": "Link",
			"options": "Currency",
			"hidden": 1,
		},
	]
