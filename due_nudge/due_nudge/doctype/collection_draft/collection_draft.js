// Copyright (c) 2026, MicroNXT and contributors
// For license information, please see license.txt

const REASON_ACTIONS = ["Reject", "Cancel"];

frappe.ui.form.on("Collection Draft", {
	before_workflow_action(frm) {
		const action = frm.selected_workflow_action;
		if (!REASON_ACTIONS.includes(action)) return;
		// Frappe freezes the screen before this hook; release it while we ask.
		frappe.dom.unfreeze();
		return new Promise((resolve, reject) => {
			frappe.prompt(
				{
					fieldname: "reason",
					fieldtype: "Small Text",
					label: __("Reason"),
					reqd: 1,
				},
				({ reason }) => {
					frappe
						.call("due_nudge.drafts.set_cancel_reason", { draft: frm.doc.name, reason })
						.then(() => {
							frappe.dom.freeze();
							resolve();
						}, reject);
				},
				action === "Reject" ? __("Reject Draft") : __("Cancel Draft"),
				__(action)
			);
		});
	},
	refresh(frm) {
		frm.add_custom_button(__("Tutorial"), () => frappe.set_route("due-nudge-tutorial"));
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
