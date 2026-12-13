// Copyright (c) 2026, MicroNXT and contributors
// For license information, please see license.txt

frappe.query_reports["Promise to Pay Tracker"] = {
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
			fieldname: "status",
			label: __("Status"),
			fieldtype: "Select",
			options: "\nOpen\nKept\nPartly Kept\nBroken",
		},
		{
			fieldname: "days",
			label: __("Closed In Last (Days)"),
			fieldtype: "Int",
			default: 90,
		},
	],
};
