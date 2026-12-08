// Copyright (c) 2026, MicroNXT and contributors
// For license information, please see license.txt

frappe.pages["due-nudge-tutorial"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Due Nudge Tutorial"),
		single_column: true,
	});

	page.add_inner_button(__("Approval Queue"), () =>
		frappe.set_route("query-report", "Collection Approval Queue")
	);
	page.add_inner_button(__("Collection Settings"), () =>
		frappe.set_route("Form", "Collection Settings")
	);

	$(frappe.render_template("due_nudge_tutorial", {})).appendTo(page.body);
	// In-page links: the desk router would treat "#section" as a route, so scroll here instead.
	$(page.body).on("click", ".dn-toc a", function (e) {
		e.preventDefault();
		e.stopPropagation();
		const target = document.getElementById($(this).attr("href").slice(1));
		if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
	});
	due_nudge_tutorial.show_status(page.body);
};

frappe.pages["due-nudge-tutorial"].on_page_show = function (wrapper) {
	due_nudge_tutorial.show_status($(wrapper).find(".layout-main-section"));
};

const due_nudge_tutorial = {
	// The live state of the safety switches, so the reader sees what applies right now.
	show_status(body) {
		const $box = $(body).find(".dn-status");
		if (!$box.length) return;
		frappe.db
			.get_doc("Collection Settings")
			.then((s) => {
				const chip = (label, on, on_color, off_color, on_text, off_text) =>
					`<span class="indicator-pill ${on ? on_color : off_color}">${__(label)}: ${
						on ? __(on_text) : __(off_text)
					}</span>`;
				$box.html(
					[
						chip("Due Nudge", s.enabled, "green", "gray", "On", "Off"),
						chip("Dry Run", s.dry_run, "orange", "blue", "On (nothing is sent)", "Off (emails are sent)"),
						chip("Kill Switch", s.kill_switch, "red", "green", "On (sending stopped)", "Off"),
						`<span class="indicator-pill blue">${__("Mode")}: ${__(s.default_mode || "Manual")}</span>`,
					].join(" ")
				);
			})
			.catch(() => $box.empty());
	},
};
