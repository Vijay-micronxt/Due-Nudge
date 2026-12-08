"""To-Do 13: Collection Rule.customer_group -> applies_to_group.

ERPNext fills any blank Link field named ``customer_group`` with the user's or the
site's default customer group, which turned "all customers" rules into group rules.
The new name gets no such default. A rule on the top group of the tree is general,
so that value is cleared.
"""

import frappe
from frappe.model.utils.rename_field import (
	update_property_setters,
	update_reports,
	update_user_settings,
	update_users_report_view_settings,
)

from due_nudge.rules import is_root_group

DOCTYPE, OLD, NEW = "Collection Rule", "customer_group", "applies_to_group"


def execute():
	frappe.reload_doc("due_nudge", "doctype", "collection_rule")
	if frappe.db.has_column(DOCTYPE, OLD):
		# Frappe keeps the old column, so copy only into empty values: safe to run again.
		frappe.db.sql(
			f"""update `tab{DOCTYPE}` set `{NEW}` = `{OLD}`
			where ifnull(`{NEW}`, '') = '' and ifnull(`{OLD}`, '') != ''"""
		)
		update_reports(DOCTYPE, OLD, NEW)
		update_users_report_view_settings(DOCTYPE, OLD, NEW)
		update_property_setters(DOCTYPE, OLD, NEW)
		update_user_settings(DOCTYPE, OLD, NEW)
	for rule in frappe.get_all("Collection Rule", fields=["name", "applies_to_group"]):
		if rule.applies_to_group and is_root_group(rule.applies_to_group):
			frappe.db.set_value("Collection Rule", rule.name, "applies_to_group", None, update_modified=False)
