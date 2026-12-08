"""To-Do 40: the single high-value threshold and auto-send maximum become a row per currency.

The old values had no currency. They are taken to be in the default company's
currency (the currency most drafts are in) and moved to a row for it.
"""

import frappe

OLD_FIELDS = ("high_value_threshold", "auto_send_max_amount")


def execute():
	frappe.reload_doc("due_nudge", "doctype", "collection_currency_limit")
	frappe.reload_doc("due_nudge", "doctype", "collection_settings")
	old = dict(
		frappe.db.sql(
			"select field, value from `tabSingles` where doctype = 'Collection Settings' and field in %s",
			(OLD_FIELDS,),
		)
	)
	values = {f: frappe.utils.flt(old.get(f)) for f in OLD_FIELDS}
	if any(values.values()):
		company = (
			frappe.defaults.get_global_default("company")
			or (frappe.get_all("Company", pluck="name", limit=1) or [None])[0]
		)
		currency = company and frappe.get_cached_value("Company", company, "default_currency")
		if currency:
			settings = frappe.get_single("Collection Settings")
			if not any(row.currency == currency for row in settings.currency_limits):
				settings.append("currency_limits", {"currency": currency, **values})
				settings.flags.ignore_validate = True
				settings.flags.ignore_permissions = True
				settings.save()
	frappe.db.delete("Singles", {"doctype": "Collection Settings", "field": ["in", OLD_FIELDS]})
