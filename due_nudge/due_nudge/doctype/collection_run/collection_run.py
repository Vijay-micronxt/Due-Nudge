# Copyright (c) 2026, MicroNXT and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class CollectionRun(Document):
	"""Log of one aging scan. Created by due_nudge.aging.run_scan."""
