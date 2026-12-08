// Copyright (c) 2026, MicroNXT and contributors
// For license information, please see license.txt

frappe.query_reports["Collection Approval Queue"] = {
	filters: [
		{
			fieldname: "status",
			label: __("Status"),
			fieldtype: "MultiSelectList",
			get_data: () =>
				["Draft", "Pending Approval", "Approved", "Failed"].map((s) => ({
					value: s,
					description: "",
				})),
			default: ["Pending Approval"],
		},
		{ fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company" },
		{ fieldname: "customer", label: __("Customer"), fieldtype: "Link", options: "Customer" },
		{
			fieldname: "customer_group",
			label: __("Customer Group"),
			fieldtype: "Link",
			options: "Customer Group",
		},
		{ fieldname: "stage", label: __("Stage"), fieldtype: "Data" },
		{ fieldname: "min_amount", label: __("Min Outstanding"), fieldtype: "Currency" },
		{ fieldname: "max_amount", label: __("Max Outstanding"), fieldtype: "Currency" },
	],
	onload(report) {
		report.page.add_inner_button(__("Tutorial"), () => frappe.set_route("due-nudge-tutorial"));
	},
};
