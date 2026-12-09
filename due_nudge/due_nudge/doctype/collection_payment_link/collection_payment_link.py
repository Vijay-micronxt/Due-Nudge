# Copyright (c) 2026, MicroNXT and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class CollectionPaymentLink(Document):
	"""One ERPNext Payment Request that Due Nudge sent to a customer. Managed by due_nudge.payments."""
