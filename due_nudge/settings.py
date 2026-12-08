"""Read access to Collection Settings."""

import frappe


def get_settings():
	"""Return Collection Settings with fresh values (no document cache).

	Fresh reads matter for the kill switch: it must take effect immediately.
	"""
	frappe.clear_document_cache("Collection Settings", "Collection Settings")
	return frappe.get_single("Collection Settings")


def is_kill_switch_on() -> bool:
	"""Direct DB read so a kill switch flipped mid-run is seen at once."""
	return bool(frappe.db.get_single_value("Collection Settings", "kill_switch", cache=False))
