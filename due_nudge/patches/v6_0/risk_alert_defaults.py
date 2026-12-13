"""Turn on risk alerts, the bell and the daily digest on sites installed before they existed."""

import frappe


def execute():
	frappe.reload_doc("due_nudge", "doctype", "collection_settings")
	for field in ("risk_alerts_enabled", "risk_bell_enabled", "risk_digest_enabled"):
		# get_single_value reads a never-saved Check as 0, so look for the row itself.
		if not frappe.db.exists("Singles", {"doctype": "Collection Settings", "field": field}):
			frappe.db.set_single_value("Collection Settings", field, 1)
