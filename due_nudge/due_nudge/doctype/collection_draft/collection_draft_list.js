// Copyright (c) 2026, MicroNXT and contributors
// For license information, please see license.txt

frappe.listview_settings["Collection Draft"] = {
	add_fields: ["status", "is_dry_run"],
	onload(listview) {
		// Frappe's bulk workflow actions cannot ask for the reason a rejection needs.
		listview.page.add_actions_menu_item(__("Reject / Cancel with reason"), () => {
			const names = listview.get_checked_items(true);
			if (!names.length) {
				frappe.msgprint(__("Select the drafts to reject or cancel."));
				return;
			}
			frappe.prompt(
				{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 },
				({ reason }) => {
					frappe
						.call("due_nudge.drafts.reject_drafts", { names, reason, freeze: true })
						.then(({ message }) => {
							let html = __("{0} draft(s) rejected or cancelled.", [message.rejected.length]);
							if (message.failed.length) {
								html +=
									"<br><br>" +
									__("Not changed:") +
									"<ul>" +
									message.failed
										.map(
											(f) =>
												`<li>${frappe.utils.escape_html(f.name)}: ${frappe.utils.escape_html(f.error)}</li>`
										)
										.join("") +
									"</ul>";
							}
							frappe.msgprint(html);
							listview.clear_checked_items();
							listview.refresh();
						});
				},
				__("Reject / Cancel {0} draft(s)", [names.length]),
				__("Confirm")
			);
		}, false);
	},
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
