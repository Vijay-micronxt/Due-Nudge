// Copyright (c) 2026, MicroNXT and contributors
// For license information, please see license.txt

frappe.ui.form.on("Collection Draft", {
	refresh(frm) {
		if (frm.doc.approval_reasons && ["Draft", "Pending Approval"].includes(frm.doc.status)) {
			frm.dashboard.set_headline_alert(
				frappe.utils.escape_html(frm.doc.approval_reasons).replace(/\n/g, "<br>"),
				"orange"
			);
		}
		if (frm.doc.is_dry_run && frm.doc.status === "Sent") {
			frm.dashboard.set_headline_alert(__("Dry run: this message was logged, not sent."), "blue");
		}
		if (frm.doc.status_reason && !["Draft", "Pending Approval"].includes(frm.doc.status)) {
			frm.dashboard.add_comment(frappe.utils.escape_html(frm.doc.status_reason), "blue", true);
		}
	},
});
