"""Create Collection Reminder records for drafts made before reminders were tracked per instalment."""

import frappe

from due_nudge import reminders


def execute():
	frappe.reload_doc("due_nudge", "doctype", "collection_reminder")
	for name in frappe.get_all("Collection Draft", order_by="creation asc", pluck="name"):
		reminders.backfill_draft(frappe.get_doc("Collection Draft", name))
