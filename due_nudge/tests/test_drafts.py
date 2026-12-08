import frappe

from due_nudge import drafts
from due_nudge.aging import CustomerAging
from due_nudge.tests.utils import DueNudgeTestCase


class TestDraftRendering(DueNudgeTestCase):
	def test_context_keys_match_build_context(self):
		aging = CustomerAging("C", "C", None, "Co", "INR", frappe.utils.getdate())
		aging.invoices.append(
			dict(
				sales_invoice="SI-1",
				posting_date=frappe.utils.getdate(),
				due_date=frappe.utils.getdate(),
				days_overdue=0,
				grand_total=10,
				outstanding_amount=10,
			)
		)
		self.assertEqual(set(drafts.build_context(aging, "s", None, html=True)), drafts.CONTEXT_KEYS)

	def test_default_template_is_valid(self):
		from due_nudge.constants import DEFAULT_EMAIL_TEMPLATE

		self.assertEqual(drafts.unknown_template_variables(DEFAULT_EMAIL_TEMPLATE), [])

	def test_unknown_variables_reported(self):
		frappe.get_doc(
			{
				"doctype": "Email Template",
				"name": "_DN Vars",
				"subject": "{{ company }} {{ bogus }}",
				"response": "{% for i in invoices %}{{ i.label }}{% endfor %}{{ _('Thanks') }} {{ amount_due }}",
			}
		).insert()
		self.assertEqual(drafts.unknown_template_variables("_DN Vars"), ["amount_due", "bogus"])
