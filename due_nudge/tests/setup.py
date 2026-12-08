"""Test-site bootstrap: reuse ERPNext's test setup (company, fiscal year, defaults)."""


def before_tests():
	from erpnext.setup.utils import before_tests as erpnext_before_tests

	erpnext_before_tests()
