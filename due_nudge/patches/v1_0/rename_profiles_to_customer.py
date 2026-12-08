"""Rename collection profiles left behind by Customer renames made before To-Do 5."""

import frappe

from due_nudge.customer_events import PROFILE, rename_profile_to_customer


def execute():
	for p in frappe.get_all(PROFILE, fields=["name", "customer"]):
		if p.customer and p.name != p.customer:
			rename_profile_to_customer(p.customer)
