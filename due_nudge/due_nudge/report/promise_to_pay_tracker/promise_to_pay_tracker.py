# Copyright (c) 2026, MicroNXT and contributors
# For license information, please see license.txt

import frappe
from frappe import _

from due_nudge import reports


def execute(filters=None):
	filters = frappe._dict(filters or {})
	data = reports.promise_tracker(filters.company, filters.days or 90)
	rows = data["open"] + data["closed"]
	if filters.status:
		rows = [r for r in rows if r["status"] == filters.status]
	summary = data["summary"]
	report_summary = [
		{"label": _("Open"), "value": summary["open"], "indicator": "Blue"},
		{"label": _("Due This Week"), "value": summary["due_this_week"], "indicator": "Orange"},
		{"label": _("Past Promised Date"), "value": summary["overdue"], "indicator": "Red"},
		{"label": _("Kept"), "value": summary["kept"], "indicator": "Green"},
		{"label": _("Broken"), "value": summary["broken"], "indicator": "Red"},
		{
			"label": _("Kept Rate"),
			"value": f"{summary['kept_rate']}%" if summary["kept_rate"] is not None else "-",
			"indicator": "Green",
		},
	]
	return columns(), rows, None, None, report_summary


def columns():
	return [
		{
			"fieldname": "name",
			"label": _("Promise"),
			"fieldtype": "Link",
			"options": "Promise to Pay",
			"width": 140,
		},
		{"fieldname": "status", "label": _("Status"), "fieldtype": "Data", "width": 100},
		{
			"fieldname": "customer",
			"label": _("Customer"),
			"fieldtype": "Link",
			"options": "Customer",
			"width": 160,
		},
		{"fieldname": "promised_date", "label": _("Promised Date"), "fieldtype": "Date", "width": 120},
		{
			"fieldname": "amount",
			"label": _("Amount"),
			"fieldtype": "Currency",
			"options": "currency",
			"width": 120,
		},
		{
			"fieldname": "paid_amount",
			"label": _("Paid"),
			"fieldtype": "Currency",
			"options": "currency",
			"width": 120,
		},
		{
			"fieldname": "unpaid_amount",
			"label": _("Unpaid"),
			"fieldtype": "Currency",
			"options": "currency",
			"width": 120,
		},
		{"fieldname": "source", "label": _("Source"), "fieldtype": "Data", "width": 120},
		{"fieldname": "closed_on", "label": _("Closed On"), "fieldtype": "Date", "width": 110},
		{
			"fieldname": "currency",
			"label": _("Currency"),
			"fieldtype": "Link",
			"options": "Currency",
			"hidden": 1,
		},
	]
