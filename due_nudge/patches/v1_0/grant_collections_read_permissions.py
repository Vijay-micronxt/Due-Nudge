"""To-Do 14: Collections roles get read access to the ERPNext records they work with."""

from due_nudge.setup.install import grant_erpnext_read_permissions


def execute():
	grant_erpnext_read_permissions()
