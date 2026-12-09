frappe.listview_settings["Customer Collection Profile"] = {
	onload(listview) {
		due_nudge.add_opt_in_action(listview, (row) => row.customer);
	},
};
