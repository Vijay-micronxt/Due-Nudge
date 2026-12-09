"""WhatsApp numbers: normalising them and finding a customer's number.

The provider wants digits with the country code and no "+", e.g. 919876543210.
Indian mobiles are checked strictly (10 digits starting 6-9); other countries are
accepted when written with a "+" or "00" and 8-15 digits in all.
"""

from __future__ import annotations

import re

import frappe

INDIA = "91"
INDIAN_MOBILE = re.compile(r"[6-9]\d{9}")


def normalise(raw: str | None, default_country_code: str = INDIA) -> str | None:
	"""Digits with country code, or None if this cannot be a WhatsApp mobile number."""
	if not raw:
		return None
	text = str(raw).strip()
	digits = re.sub(r"\D", "", text)
	if text.startswith("+"):
		international = True
	elif digits.startswith("00"):
		digits, international = digits[2:], True
	else:
		international = False
	if not international:
		if len(digits) == 11 and digits.startswith("0"):  # trunk prefix: 098765 43210
			digits = digits[1:]
		if len(digits) == 10:
			digits = (re.sub(r"\D", "", default_country_code or "") or INDIA) + digits
	if digits.startswith(INDIA):
		return digits if len(digits) == 12 and INDIAN_MOBILE.fullmatch(digits[2:]) else None
	return digits if 8 <= len(digits) <= 15 else None


def contact_mobile(contact: str | None) -> str | None:
	"""The contact's mobile: its Mobile No, else a phone row marked as primary mobile."""
	if not contact:
		return None
	mobile = frappe.db.get_value("Contact", contact, "mobile_no")
	if mobile:
		return mobile
	return frappe.db.get_value(
		"Contact Phone", {"parent": contact, "parenttype": "Contact", "is_primary_mobile_no": 1}, "phone"
	)


def resolve_whatsapp_number(
	customer: str, profile=None, default_country_code: str = INDIA
) -> tuple[str | None, str | None]:
	"""(number, where it came from) for a customer.

	Order: the profile's collections contact, the customer's primary contact, then the
	mobile on the Customer itself. The first one that is a valid number is used.
	"""
	candidates = [
		("Collections contact", contact_mobile(profile.get("collections_contact") if profile else None)),
		(
			"Primary contact",
			contact_mobile(frappe.db.get_value("Customer", customer, "customer_primary_contact")),
		),
		("Customer", frappe.db.get_value("Customer", customer, "mobile_no")),
	]
	for source, raw in candidates:
		number = normalise(raw, default_country_code)
		if number:
			return number, source
	return None, None


def customers_for_number(number: str, default_country_code: str = INDIA) -> list[str]:
	"""Customers whose contacts or own record carry this number (for incoming messages)."""
	target = normalise(number, default_country_code) or re.sub(r"\D", "", number or "")
	if not target:
		return []
	tail = target[-10:]
	found: list[str] = []

	def add(customer):
		if customer and customer not in found:
			found.append(customer)

	like = f"%{tail[-4:]}"  # narrow in SQL, then compare the normalised number in Python
	contacts = {
		r.name: r.mobile_no
		for r in frappe.get_all(
			"Contact", filters={"mobile_no": ["like", like]}, fields=["name", "mobile_no"]
		)
	}
	for row in frappe.get_all(
		"Contact Phone",
		filters={"phone": ["like", like], "parenttype": "Contact"},
		fields=["parent", "phone"],
	):
		contacts.setdefault(row.parent, row.phone)
	matching = [c for c, raw in contacts.items() if normalise(raw, default_country_code) == target]
	if matching:
		for link in frappe.get_all(
			"Dynamic Link",
			filters={"parenttype": "Contact", "parent": ["in", matching], "link_doctype": "Customer"},
			pluck="link_name",
		):
			add(link)
	for row in frappe.get_all(
		"Customer", filters={"mobile_no": ["like", like]}, fields=["name", "mobile_no"]
	):
		if normalise(row.mobile_no, default_country_code) == target:
			add(row.name)
	return found
