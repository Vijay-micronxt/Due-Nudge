# Copyright (c) 2026, MicroNXT and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class CollectionThankYou(Document):
	"""A thank-you owed for a payment; sent hourly within the send rules (due_nudge.settlement)."""
