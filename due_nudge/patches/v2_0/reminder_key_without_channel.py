"""Phase 2: one reminder per instalment and stage across channels.

Reminder dedupe keys ended in "|Email"; the channel is no longer part of the key.
Only email existed before Phase 2, so no two live keys can collide. If one would,
the older record keeps its key and the other is kept for the audit trail without one.
"""

import frappe


def execute():
	rows = frappe.db.sql(
		"""select name, dedupe_key from `tabCollection Reminder`
		where dedupe_key like %s order by creation asc""",
		("%|Email",),
		as_dict=True,
	)
	taken = set()
	for row in rows:
		key = row.dedupe_key[: -len("|Email")]
		if key in taken or frappe.db.exists("Collection Reminder", {"dedupe_key": key}):
			key = None
		else:
			taken.add(key)
		frappe.db.set_value("Collection Reminder", row.name, "dedupe_key", key, update_modified=False)
