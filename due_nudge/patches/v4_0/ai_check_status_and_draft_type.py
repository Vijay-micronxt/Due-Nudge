"""Phase 4: the AI check status is called Failed (was Flagged); existing drafts are reminders."""

import frappe


def execute():
	frappe.db.sql(
		"update `tabCollection Draft` set validation_status = 'Failed' where validation_status = 'Flagged'"
	)
	frappe.db.sql(
		"update `tabCollection Draft` set draft_type = 'Reminder' where ifnull(draft_type, '') = ''"
	)
