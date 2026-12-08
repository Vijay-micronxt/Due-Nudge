"""Keep the Customer Collection Profile with its customer when the Customer is renamed.

The profile is named after the customer. Frappe's rename updates the profile's
``customer`` link but not the profile's own name, so lookups by name would lose
do-not-contact and the other settings (To-Do 5). Lookups therefore go by the
``customer`` field, and the profile is renamed along with the customer.
"""

from __future__ import annotations

import frappe
from frappe import _

PROFILE = "Customer Collection Profile"


def profile_name(customer: str) -> str | None:
	"""Name of the customer's profile, found by its customer link (survives renames)."""
	if not customer:
		return None
	return frappe.db.get_value(PROFILE, {"customer": customer}, "name")


def before_rename(doc, method=None, old: str | None = None, new: str | None = None, merge: bool = False):
	"""On a merge where both customers have a profile, keep the target's profile.

	The profile's customer link is unique, so two profiles cannot point at the merged
	customer. Do-not-contact is kept if either profile had it, so a merge never makes
	a customer contactable again.
	"""
	if not merge or old == new:
		return
	old_profile, new_profile = profile_name(old), profile_name(new)
	if not (old_profile and new_profile):
		return
	if frappe.db.get_value(PROFILE, old_profile, "do_not_contact"):
		frappe.db.set_value(PROFILE, new_profile, "do_not_contact", 1)
	frappe.get_doc(PROFILE, new_profile).add_comment(
		"Info",
		_("Customer {0} was merged into {1}; its collection profile {2} was removed.").format(
			old, new, old_profile
		),
	)
	frappe.delete_doc(PROFILE, old_profile, ignore_permissions=True, force=True)


def after_rename(doc, method=None, old: str | None = None, new: str | None = None, merge: bool = False):
	"""Rename the profile to the customer's new name."""
	rename_profile_to_customer(new)


def rename_profile_to_customer(customer: str) -> bool:
	"""Give the customer's profile the customer's name if it has another name. True if renamed."""
	name = profile_name(customer)
	if not name or name == customer or frappe.db.exists(PROFILE, customer):
		return False
	frappe.rename_doc(PROFILE, name, customer, force=True, show_alert=False)
	frappe.clear_document_cache(PROFILE, name)
	return True
