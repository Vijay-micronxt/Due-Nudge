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
	due_nudge_tutorial.show_setup(page.body);
};

frappe.pages["due-nudge-tutorial"].on_page_show = function (wrapper) {
	const body = $(wrapper).find(".layout-main-section");
	due_nudge_tutorial.show_status(body);
	due_nudge_tutorial.show_setup(body);
};

const due_nudge_tutorial = {
	// "Your setup so far": what is already in place, read live. A count the user may not read shows as unknown.
	async show_setup(body) {
		const $box = $(body).find(".dn-setup-check");
		if (!$box.length) return;
		const count = (doctype, filters) => frappe.db.count(doctype, { filters }).catch(() => null);
		const s = await frappe.db.get_doc("Collection Settings").catch(() => null);
		if (!s) {
			$box.html(`<li class="text-muted">${__("Open Collection Settings to see your setup.")}</li>`);
			return;
		}
		const [rules, outgoing, profiles, gateways] = await Promise.all([
			count("Collection Rule", { enabled: 1 }),
			count("Email Account", { enable_outgoing: 1 }),
			count("Customer Collection Profile", {}),
			count("Collection Payment Gateway", { enabled: 1 }),
		]);
		const row = (state, text) => {
			const pill = { done: ["green", __("Done")], todo: ["orange", __("To do")], optional: ["gray", __("Optional")], unknown: ["gray", __("Check")] }[state];
			return `<li><span class="indicator-pill ${pill[0]}">${pill[1]}</span> ${text}</li>`;
		};
		const known = (n, ok) => (n === null ? "unknown" : ok ? "done" : "todo");
		$box.html(
			[
				row(known(outgoing, s.email_account || outgoing > 0), __("A: outgoing email account")),
				row(s.enabled ? "done" : "todo", __("B: Due Nudge enabled in Collection Settings")),
				row(
					(s.currency_limits || []).length ? "done" : "optional",
					__("B: amount limits per currency (smallest balance worth chasing, high-value approval)")
				),
				row(known(rules, rules > 0), rules ? __("C: {0} enabled reminder steps (Collection Rules)", [rules]) : __("C: reminder steps (Collection Rules)")),
				row(profiles ? "done" : profiles === null ? "unknown" : "optional", profiles ? __("D: {0} customer collection profiles", [profiles]) : __("D: customer collection profiles (only for exceptions)")),
				row(s.whatsapp_enabled ? "done" : "optional", __("E: WhatsApp")),
				row(s.payment_links_enabled ? "done" : gateways ? "todo" : "optional", gateways ? __("E: payment links ({0} company gateway(s))", [gateways]) : __("E: payment links")),
				row(s.dry_run ? "todo" : "done", s.dry_run ? __("F: still in Dry Run (go live when the drafts look right)") : __("F: live (Dry Run is off)")),
			].join("")
		);
	},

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
