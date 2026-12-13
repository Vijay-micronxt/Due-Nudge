# Copyright (c) 2026, MicroNXT and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class CollectionRiskState(Document):
	"""Last payer rating seen per customer; written by due_nudge.risk."""
