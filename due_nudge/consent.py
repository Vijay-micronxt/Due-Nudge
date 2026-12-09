"""WhatsApp consent: bulk "mark opted in" for customers whose consent was collected outside Due Nudge."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import get_datetime

from due_nudge.constants import COLLECTIONS_MANAGER
from due_nudge.customer_events import PROFILE, profile_name

SOURCES = ("Manual", "Customer message", "Signed form", "Website", "Imported", "Other")


def _require_manager() -> None:
	if frappe.session.user == "Administrator":
		return
	if not {COLLECTIONS_MANAGER, "System Manager"} & set(frappe.get_roles()):
		frappe.throw(
			_("Only a Collections Manager can record WhatsApp consent in bulk."), frappe.PermissionError
		)


def _profile_for(customer: str):
	name = profile_name(customer)
	if name:
		return frappe.get_doc(PROFILE, name)
	return frappe.get_doc({"doctype": PROFILE, "customer": customer})


@frappe.whitelist()
def mark_whatsapp_opt_in(customers, source: str, consent_date=None, note: str | None = None) -> dict:
	"""Record a WhatsApp opt-in for each customer (creating its profile if needed).

	Customers already opted in are left as they are. Customers who opted out stay opted out
	unless a person opts them in one by one on the profile, so a bulk action never
	overrides a customer's own STOP.
	"""
	_require_manager()
	if source not in SOURCES:
		frappe.throw(_("Choose where the opt-in came from."))
	customers = frappe.parse_json(customers) if isinstance(customers, str) else customers
	consent_on = get_datetime(consent_date) if consent_date else None
	done, skipped = [], []
	for customer in customers or []:
		if not frappe.db.exists("Customer", customer):
			skipped.append({"customer": customer, "reason": _("Customer not found")})
			continue
		profile = _profile_for(customer)
		if profile.get("whatsapp_consent") == "Opted in":
			skipped.append({"customer": customer, "reason": _("Already opted in")})
			continue
		if profile.get("whatsapp_consent") == "Opted out":
			skipped.append({"customer": customer, "reason": _("Opted out: change it on the profile")})
			continue
		profile.whatsapp_consent = "Opted in"
		profile.whatsapp_consent_source = source
		profile.whatsapp_consent_note = note
		profile.flags.consent_on = consent_on
		profile.save()
		done.append(customer)
	return {"updated": done, "skipped": skipped}
