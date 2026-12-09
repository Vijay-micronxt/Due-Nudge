"""Phase 2: existing profiles start with WhatsApp consent "Unknown"."""

import frappe


def execute():
	frappe.db.sql(
		"""update `tabCustomer Collection Profile` set whatsapp_consent='Unknown'
		where ifnull(whatsapp_consent, '')=''"""
	)
