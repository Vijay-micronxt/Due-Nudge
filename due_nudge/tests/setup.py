"""Test-site bootstrap: reuse ERPNext's test setup (company, fiscal year, defaults)."""

import frappe
from frappe.utils import getdate


def before_tests():
	from erpnext.setup.utils import before_tests as erpnext_before_tests

	erpnext_before_tests()
	# ERPNext creates only the current fiscal year; tests post invoices up to ~2 months back.
	ensure_fiscal_year(getdate().year - 1)
	frappe.db.commit()


def ensure_fiscal_year(year: int) -> None:
	start, end = f"{year}-01-01", f"{year}-12-31"
	if frappe.db.exists("Fiscal Year", {"year_start_date": ["<=", start], "year_end_date": [">=", end]}):
		return
	frappe.get_doc(
		{"doctype": "Fiscal Year", "year": str(year), "year_start_date": start, "year_end_date": end}
	).insert(ignore_permissions=True)
