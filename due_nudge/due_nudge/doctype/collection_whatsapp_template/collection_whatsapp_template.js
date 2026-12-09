// Copyright (c) 2026, MicroNXT and contributors
// For license information, please see license.txt

frappe.ui.form.on("Collection WhatsApp Template", {
	refresh(frm) {
		if (frm.doc.synced_from_provider) {
			frm.set_intro(
				__("Synced from the WhatsApp provider. Change the template there and sync again."),
				"blue"
			);
		}
	},
});
