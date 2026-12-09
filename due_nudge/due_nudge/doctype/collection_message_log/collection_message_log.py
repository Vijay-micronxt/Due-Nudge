# Copyright (c) 2026, MicroNXT and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class CollectionMessageLog(Document):
	"""One message in or out. Written by the system only (no create or write permission)."""
