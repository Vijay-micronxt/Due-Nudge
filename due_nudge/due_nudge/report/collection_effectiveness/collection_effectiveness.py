# Copyright (c) 2026, MicroNXT and contributors
# For license information, please see license.txt

import frappe
from frappe import _

from due_nudge import reports

GROUPS = {
	"Reminder Step": "by_stage",
	"Channel": "by_channel",
	"Template": "by_template",
	"Wording": "by_wording",
}


def execute(filters=None):
	filters = frappe._dict(filters or {})
	data = reports.effectiveness(
		filters.company,
		filters.from_date,
		filters.to_date,
		filters.window or reports.DEFAULT_WINDOW,
		filters.include_dry_run,
	)
	group = filters.group_by or "Reminder Step"
	if group == "Reminder":
		return reminder_columns(), data["reminders"]
	rows = [{"currency": data["currency"], **row} for row in data[GROUPS[group]]]
	return group_columns(_(group)), rows


def _money(fieldname, label):
	return {
		"fieldname": fieldname,
		"label": label,
		"fieldtype": "Currency",
		"options": "currency",
		"width": 140,
	}


def group_columns(label):
	return [
		{"fieldname": "key", "label": label, "fieldtype": "Data", "width": 180},
		{"fieldname": "reminders", "label": _("Reminders Sent"), "fieldtype": "Int", "width": 120},
		_money("chased", _("Amount Chased")),
		_money("collected", _("Collected")),
		{"fieldname": "collection_rate", "label": _("Collected %"), "fieldtype": "Percent", "width": 110},
		{"fieldname": "paid_share", "label": _("Reminders Paid %"), "fieldtype": "Percent", "width": 130},
		{"fieldname": "reply_rate", "label": _("Reply Rate %"), "fieldtype": "Percent", "width": 110},
		{
			"fieldname": "median_days_to_pay",
			"label": _("Median Days to Pay"),
			"fieldtype": "Int",
			"width": 140,
		},
		{"fieldname": "still_open", "label": _("Still Counting"), "fieldtype": "Int", "width": 110},
		{
			"fieldname": "currency",
			"label": _("Currency"),
			"fieldtype": "Link",
			"options": "Currency",
			"hidden": 1,
		},
	]


def reminder_columns():
	return [
		{
			"fieldname": "name",
			"label": _("Reminder"),
			"fieldtype": "Link",
			"options": "Collection Draft",
			"width": 150,
		},
		{
			"fieldname": "customer",
			"label": _("Customer"),
			"fieldtype": "Link",
			"options": "Customer",
			"width": 160,
		},
		{"fieldname": "stage", "label": _("Step"), "fieldtype": "Data", "width": 120},
		{"fieldname": "channel", "label": _("Channel"), "fieldtype": "Data", "width": 90},
		{"fieldname": "template", "label": _("Template"), "fieldtype": "Data", "width": 160},
		{"fieldname": "wording", "label": _("Wording"), "fieldtype": "Data", "width": 90},
		{"fieldname": "sent_on", "label": _("Sent On"), "fieldtype": "Date", "width": 100},
		{"fieldname": "chased", "label": _("Amount Chased"), "fieldtype": "Float", "width": 130},
		{"fieldname": "collected", "label": _("Collected"), "fieldtype": "Float", "width": 130},
		{"fieldname": "first_paid", "label": _("First Payment"), "fieldtype": "Date", "width": 110},
		{"fieldname": "days_to_pay", "label": _("Days to Pay"), "fieldtype": "Int", "width": 100},
		{"fieldname": "replied", "label": _("Replied"), "fieldtype": "Check", "width": 80},
	]
