"""Minimum Outstanding becomes a per-currency amount, next to the other amount limits.

The old single amount had no currency. Like the old thresholds (see
move_amount_limits_to_currency_rows), it is taken to be in the default company's
currency and moved to that currency's row; the row is added if there is none.
A minimum already set on that row is kept.
"""

import frappe
from frappe.utils import flt

OLD_FIELD = "minimum_outstanding"


def execute():
	frappe.reload_doc("due_nudge", "doctype", "collection_currency_limit")
	frappe.reload_doc("due_nudge", "doctype", "collection_settings")
	old = flt(
		frappe.db.get_value(
			"Singles", {"doctype": "Collection Settings", "field": OLD_FIELD}, "value", order_by=None
		)
	)
	if old > 0:
		company = (
			frappe.defaults.get_global_default("company")
			or (frappe.get_all("Company", pluck="name", limit=1) or [None])[0]
		)
		currency = company and frappe.get_cached_value("Company", company, "default_currency")
		if currency:
			settings = frappe.get_single("Collection Settings")
			row = next((r for r in settings.currency_limits if r.currency == currency), None)
			if row is None:
				settings.append("currency_limits", {"currency": currency, OLD_FIELD: old})
			elif not flt(row.get(OLD_FIELD)):
				row.set(OLD_FIELD, old)
			settings.flags.ignore_validate = True
			settings.flags.ignore_permissions = True
			settings.save()
	frappe.db.delete("Singles", {"doctype": "Collection Settings", "field": OLD_FIELD})
