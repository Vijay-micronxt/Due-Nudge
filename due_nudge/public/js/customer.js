// Due Nudge: link from Customer to its Customer Collection Profile.
frappe.ui.form.on("Customer", {
	refresh(frm) {
		if (frm.is_new()) return;
		frm.add_custom_button(
			__("Collection Profile"),
			() => {
				// Look up by the customer link, which follows a Customer rename.
				frappe.db.get_value("Customer Collection Profile", { customer: frm.doc.name }, "name").then((r) => {
					const name = r.message && r.message.name;
					if (name) {
						frappe.set_route("Form", "Customer Collection Profile", name);
					} else {
						frappe.new_doc("Customer Collection Profile", { customer: frm.doc.name });
					}
				});
			},
			__("Collections")
		);
		frm.add_custom_button(
			__("Collection Drafts"),
			() => frappe.set_route("List", "Collection Draft", { customer: frm.doc.name }),
			__("Collections")
		);
	},
});
