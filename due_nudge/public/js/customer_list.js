// Due Nudge: add "Mark WhatsApp Opt-in" to the Customer list, keeping ERPNext's own list settings.
frappe.listview_settings["Customer"] = frappe.listview_settings["Customer"] || {};
(function (settings) {
	const original_onload = settings.onload;
	settings.onload = function (listview) {
		if (original_onload) original_onload.apply(this, arguments);
		due_nudge.add_opt_in_action(listview, (row) => row.name);
	};
})(frappe.listview_settings["Customer"]);
