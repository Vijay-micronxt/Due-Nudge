// Copyright (c) 2026, MicroNXT and contributors
// For license information, please see license.txt

frappe.ui.form.on("Collection Settings", {
	refresh(frm) {
		if (frm.doc.kill_switch) {
			frm.dashboard.set_headline_alert(__("Kill switch is ON: nothing will be sent."), "red");
		} else if (frm.doc.dry_run) {
			frm.dashboard.set_headline_alert(
				__("Dry run is ON: messages are logged on the draft, never sent."),
				"orange"
			);
		}
		if (frappe.user.has_role(["Collections Manager", "System Manager"])) {
			frm.add_custom_button(__("Run Scan Now"), () => {
				if (frm.is_dirty()) {
					frappe.msgprint(__("Save the settings first."));
					return;
				}
				frappe.call("due_nudge.aging.run_scan_now").then(({ message: run }) => {
					const link = frappe.utils.get_form_link("Collection Run", run, true);
					frappe.msgprint({
						title: __("Scan queued"),
						message: __("The scan runs in the background. Follow it here: {0}", [link]),
						indicator: "green",
					});
				});
			});
		}
		frm.add_custom_button(__("Tutorial"), () => frappe.set_route("due-nudge-tutorial"));
		frm.add_custom_button(__("Approval Queue"), () =>
			frappe.set_route("query-report", "Collection Approval Queue")
		);
		if (frm.doc.last_run) {
			frm.add_custom_button(__("Last Run"), () =>
				frappe.set_route("Form", "Collection Run", frm.doc.last_run)
			);
		}
	},
});
