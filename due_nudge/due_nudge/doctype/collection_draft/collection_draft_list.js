// Copyright (c) 2026, MicroNXT and contributors
// For license information, please see license.txt

frappe.listview_settings["Collection Draft"] = {
	add_fields: ["status", "is_dry_run"],
	has_indicator_for_draft: true,
	get_indicator(doc) {
		const colors = {
			Draft: "gray",
			"Pending Approval": "orange",
			Approved: "blue",
			Sending: "cyan",
			Sent: "green",
			Failed: "red",
			Cancelled: "darkgrey",
			Expired: "darkgrey",
		};
		let label = __(doc.status);
		if (doc.status === "Sent" && doc.is_dry_run) label = __("Sent (Dry Run)");
		return [label, colors[doc.status] || "gray", "status,=," + doc.status];
	},
};
