import frappe

from due_nudge.tests.utils import DueNudgeTestCase, make_exec_user

PAGE = "due-nudge-tutorial"


class TestTutorialPage(DueNudgeTestCase):
	def test_page_installed_for_collections_roles(self):
		roles = {r.role for r in frappe.get_doc("Page", PAGE).roles}
		self.assertEqual(roles, {"Collections Manager", "Collections Executive", "System Manager"})

	def test_page_allowed_for_executive_not_sales_user(self):
		executive = make_exec_user("dn.tutorial.exec@example.com")
		sales = make_exec_user("dn.tutorial.sales@example.com", role="Sales User")
		frappe.set_user(executive)
		self.assertTrue(frappe.get_doc("Page", PAGE).is_permitted())
		frappe.set_user(sales)
		self.assertFalse(frappe.get_doc("Page", PAGE).is_permitted())

	def test_page_assets_load(self):
		page = frappe.get_doc("Page", PAGE)
		page.load_assets()
		self.assertIn("frappe.templates", page.script)  # the HTML template is bundled with the script
		self.assertIn("due_nudge_tutorial", page.script)

	def test_template_has_no_apostrophes(self):
		# Frappe wraps page templates in a single-quoted JS string without escaping quotes,
		# so a plain apostrophe breaks the page. Use &rsquo; in the HTML.
		path = frappe.get_app_path(
			"due_nudge", "due_nudge", "page", "due_nudge_tutorial", "due_nudge_tutorial.html"
		)
		with open(path) as f:
			self.assertNotIn("'", f.read())
