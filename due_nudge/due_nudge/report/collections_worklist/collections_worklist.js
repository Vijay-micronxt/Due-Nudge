// Copyright (c) 2026, MicroNXT and contributors
// For license information, please see license.txt

frappe.query_reports["Collections Worklist"] = {
	filters: [
		{ fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company" },
		{
			fieldname: "customer_group",
			label: __("Customer Group"),
			fieldtype: "Link",
			options: "Customer Group",
		},
		{ fieldname: "owner", label: __("Account Manager"), fieldtype: "Link", options: "User" },
		{
			fieldname: "rating",
			label: __("Payer Rating"),
			fieldtype: "Select",
			options: "\nA\nB\nC\nD\nNew",
		},
		{ fieldname: "stage", label: __("Last Reminder Step"), fieldtype: "Data" },
	],
};
