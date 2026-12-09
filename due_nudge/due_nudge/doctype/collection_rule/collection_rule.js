// Copyright (c) 2026, MicroNXT and contributors
// For license information, please see license.txt

frappe.ui.form.on("Collection Rule", {
	onload(frm) {
		// New rules default to WhatsApp with email fallback once WhatsApp is switched on.
		if (frm.is_new() && frm.doc.channel === "Email") {
			frappe.db
				.get_single_value("Collection Settings", "whatsapp_enabled")
				.then((on) => on && frm.set_value("channel", "WhatsApp, else Email"));
		}
	},
	whatsapp_template(frm) {
		if (!frm.doc.whatsapp_template) return;
		frappe.db
			.get_value("Collection WhatsApp Template", frm.doc.whatsapp_template, [
				"body_parameter_count",
				"header_format",
			])
			.then(({ message: t }) => {
				if (!t) return;
				frm.set_value("attach_statement", t.header_format === "Document" ? 1 : 0);
				const have = new Set((frm.doc.whatsapp_variables || []).map((r) => r.position));
				for (let n = 1; n <= (t.body_parameter_count || 0); n++) {
					if (!have.has(n)) frm.add_child("whatsapp_variables", { position: n });
				}
				frm.refresh_field("whatsapp_variables");
			});
	},
});
