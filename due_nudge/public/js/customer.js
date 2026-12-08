// Due Nudge: link from Customer to its Customer Collection Profile.
frappe.ui.form.on("Customer", {
	refresh(frm) {
		if (frm.is_new()) return;
		frm.add_custom_button(
			__("Collection Profile"),
			() => {
				frappe.db.exists("Customer Collection Profile", frm.doc.name).then((exists) => {
					if (exists) {
						frappe.set_route("Form", "Customer Collection Profile", frm.doc.name);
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
