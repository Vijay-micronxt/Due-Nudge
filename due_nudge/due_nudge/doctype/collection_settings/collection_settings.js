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
		if (frm.doc.whatsapp_paused) {
			frm.dashboard.set_headline_alert(
				__("WhatsApp is paused: {0}", [frm.doc.whatsapp_paused_reason || ""]),
				"red"
			);
		}
		const is_manager = frappe.user.has_role(["Collections Manager", "System Manager"]);
		if (is_manager && frm.doc.whatsapp_provider === "Whats91") {
			frm.add_custom_button(
				__("Test Connection"),
				() =>
					frappe
						.call("due_nudge.whatsapp_admin.test_whatsapp_connection")
						.then(({ message: r }) =>
							frappe.msgprint({
								title: __("Whats91"),
								message: r.message,
								indicator: r.ok ? "green" : "red",
							})
						),
				__("WhatsApp")
			);
			frm.add_custom_button(
				__("Register Webhook"),
				() =>
					frappe.confirm(
						__(
							"Create or update the Whats91 webhook for {0}? A new verification token is generated.",
							[frappe.urllib.get_base_url()]
						),
						() =>
							frappe
								.call("due_nudge.whatsapp_admin.register_whatsapp_webhook")
								.then(() => frm.reload_doc())
					),
				__("WhatsApp")
			);
			frm.add_custom_button(
				__("Sync Templates"),
				() =>
					frappe
						.call("due_nudge.whatsapp_templates.sync_templates")
						.then(({ message: r }) => {
							let text = __("Templates synced: {0} added, {1} updated, {2} skipped.", [
								r.added,
								r.updated,
								r.skipped,
							]);
							if (r.errors && r.errors.length)
								text +=
									"<br><br>" +
									__("Problems:") +
									"<ul>" +
									r.errors.map((e) => `<li>${frappe.utils.escape_html(e)}</li>`).join("") +
									"</ul>";
							frappe.msgprint({ title: __("WhatsApp templates"), message: text });
						}),
				__("WhatsApp")
			);
		}
		if (is_manager) {
			frm.add_custom_button(__("Create Starter Rules"), () =>
				frappe.confirm(
					__(
						"Create the usual reminder steps for all customers, by email with the template Due Nudge - Payment Reminder: Pre-due (-3 days), Due today (0), Overdue 7, Overdue 15 and Final notice (30)? Steps you already have are left alone, and you can edit or disable any rule afterwards."
					),
					() =>
						frappe
							.call({ method: "due_nudge.rules.create_starter_rules", type: "POST" })
							.then(({ message: r }) => {
								const parts = [];
								if (r.created.length)
									parts.push(__("Created {0} rule(s).", [r.created.length]));
								if (r.skipped.length)
									parts.push(
										__("Already set up, left alone: {0}.", [r.skipped.join(", ")])
									);
								frappe.msgprint({
									title: __("Starter rules"),
									message: parts.join(" "),
									indicator: r.created.length ? "green" : "blue",
									primary_action: {
										label: __("Open Collection Rules"),
										action: () => frappe.set_route("List", "Collection Rule"),
									},
								});
							})
				)
			);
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
