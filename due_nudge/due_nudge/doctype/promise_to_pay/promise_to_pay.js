// Copyright (c) 2026, MicroNXT and contributors
frappe.ui.form.on("Promise to Pay", {
	setup(frm) {
		frm.set_query("sales_invoice", "invoices", () => ({
			filters: { customer: frm.doc.customer, company: frm.doc.company, docstatus: 1, outstanding_amount: [">", 0] },
		}));
	},
	refresh(frm) {
		if (!frm.is_new() && frm.doc.status === "Open") {
			frm.add_custom_button(__("Cancel Promise"), () => {
				frappe.prompt(
					{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason") },
					(v) =>
						frappe
							.call("due_nudge.promises.cancel_promise", { name: frm.doc.name, reason: v.reason })
							.then(() => frm.reload_doc()),
					__("Cancel this promise?")
				);
			});
		}
	},
});
