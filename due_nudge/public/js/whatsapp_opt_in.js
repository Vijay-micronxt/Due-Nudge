// Due Nudge: bulk "Mark WhatsApp Opt-in" list action (Customer and Customer Collection Profile).
frappe.provide("due_nudge");

due_nudge.add_opt_in_action = function (listview, customer_of) {
	if (!frappe.user.has_role(["Collections Manager", "System Manager"])) return;
	listview.page.add_actions_menu_item(__("Mark WhatsApp Opt-in"), () => {
		const rows = listview.get_checked_items();
		if (!rows.length) return;
		const customers = rows.map(customer_of);
		const d = new frappe.ui.Dialog({
			title: __("Record WhatsApp opt-in for {0} customer(s)", [customers.length]),
			fields: [
				{
					fieldname: "source",
					label: __("Consent Source"),
					fieldtype: "Select",
					options: "Manual\nCustomer message\nSigned form\nWebsite\nImported\nOther",
					reqd: 1,
				},
				{ fieldname: "consent_date", label: __("Consent Given On"), fieldtype: "Datetime" },
				{ fieldname: "note", label: __("Note"), fieldtype: "Small Text" },
				{
					fieldtype: "HTML",
					options: `<p class="text-muted small">${__(
						"Customers who opted out stay opted out; change those one by one on the profile."
					)}</p>`,
				},
			],
			primary_action_label: __("Mark Opted In"),
			primary_action(values) {
				frappe
					.call("due_nudge.consent.mark_whatsapp_opt_in", { customers, ...values })
					.then((r) => {
						d.hide();
						const res = r.message || {};
						let msg = __("Opted in: {0}", [(res.updated || []).length]);
						if ((res.skipped || []).length) {
							msg +=
								"<br>" +
								__("Skipped:") +
								"<br>" +
								res.skipped
									.map((s) => `${frappe.utils.escape_html(s.customer)}: ${frappe.utils.escape_html(s.reason)}`)
									.join("<br>");
						}
						frappe.msgprint(msg);
						listview.refresh();
					});
			},
		});
		d.show();
	});
};
