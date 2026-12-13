// Copyright (c) 2026, MicroNXT and contributors
// For license information, please see license.txt

frappe.query_reports["Collection Effectiveness"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
			default: frappe.defaults.get_user_default("Company"),
			reqd: 1,
		},
		{
			fieldname: "from_date",
			label: __("Sent From"),
			fieldtype: "Date",
			default: frappe.datetime.add_days(frappe.datetime.get_today(), -89),
		},
		{ fieldname: "to_date", label: __("Sent To"), fieldtype: "Date", default: frappe.datetime.get_today() },
		{
			fieldname: "window",
			label: __("Days After Reminder"),
			fieldtype: "Select",
			options: "7\n14\n30",
			default: "14",
		},
		{
			fieldname: "group_by",
			label: __("Group By"),
			fieldtype: "Select",
			options: "Reminder Step\nChannel\nTemplate\nWording\nReminder",
			default: "Reminder Step",
		},
		{ fieldname: "include_dry_run", label: __("Include Dry-Run Sends"), fieldtype: "Check" },
	],
};
