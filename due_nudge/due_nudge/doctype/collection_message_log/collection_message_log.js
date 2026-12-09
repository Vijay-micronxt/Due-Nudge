// Copyright (c) 2026, MicroNXT and contributors
// For license information, please see license.txt

frappe.ui.form.on("Collection Message Log", {
	refresh(frm) {
		const doc = frm.doc;
		if (doc.direction !== "In" || doc.channel !== "WhatsApp") return;
		if (!frappe.user.has_role(["Collections Manager", "Collections Executive", "System Manager"])) return;
		const hours = doc.received_on ? frappe.datetime.get_hour_diff(frappe.datetime.now_datetime(), doc.received_on) : 99;
		if (hours >= 24) {
			frm.dashboard.set_headline(
				__("More than 24 hours since this message: only approved templates can be sent now.")
			);
			return;
		}
		frm.add_custom_button(__("Reply on WhatsApp"), () => {
			const d = new frappe.ui.Dialog({
				title: __("Reply to {0}", [doc.customer_name || doc.phone]),
				fields: [
					{
						fieldname: "text",
						fieldtype: "Small Text",
						label: __("Message"),
						reqd: 1,
						description: __(
							"Free text is allowed for 24 hours after the customer's last message. Do not type amounts or invoice numbers from memory; check them in ERPNext."
						),
					},
				],
				primary_action_label: __("Send"),
				primary_action(values) {
					frappe
						.call("due_nudge.inbound.reply_on_whatsapp", {
							message_log_name: doc.name,
							text: values.text,
						})
						.then((r) => {
							d.hide();
							frappe.show_alert({
								message: __("Reply logged as {0} ({1})", [r.message.message_log, r.message.status]),
								indicator: "green",
							});
							frm.reload_doc();
						});
				},
			});
			d.show();
		});
	},
});
