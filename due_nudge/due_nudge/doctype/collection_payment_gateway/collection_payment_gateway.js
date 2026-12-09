// Copyright (c) 2026, MicroNXT and contributors
// For license information, please see license.txt

frappe.ui.form.on("Collection Payment Gateway", {
	setup(frm) {
		frm.set_query("payment_account", () => ({
			filters: { company: frm.doc.company, is_group: 0, account_type: ["in", ["Bank", "Cash"]] },
		}));
	},
	refresh(frm) {
		const urls = (frm.doc.__onload || {}).callback_urls || [];
		const rows = urls
			.map((u) => `<tr><td>${frappe.utils.escape_html(u.label)}</td><td><code>${frappe.utils.escape_html(u.url)}</code></td></tr>`)
			.join("");
		frm.get_field("callback_urls").$wrapper.html(
			rows
				? `<table class="table table-bordered small">${rows}</table>`
				: `<p class="text-muted small">${__("Save to see the addresses for this gateway.")}</p>`
		);
	},
	gateway(frm) {
		frm.trigger("refresh");
	},
});
