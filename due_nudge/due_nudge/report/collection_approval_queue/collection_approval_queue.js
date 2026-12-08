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
		{ fieldname: "stage", label: __("Stage"), fieldtype: "Data" },
	],
};
