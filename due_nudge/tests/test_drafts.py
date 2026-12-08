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


def make_template(name, body, subject="Reminder"):
	return frappe.get_doc(
		{"doctype": "Email Template", "name": name, "subject": subject, "use_html": 1, "response_html": body}
	).insert(ignore_permissions=True)


class TestStrictTemplates(DueNudgeTestCase):
	def test_wrong_field_in_condition_is_an_error(self):
		make_template("_DN If Typo", "{% for i in invoices %}{% if i.is_paid %}x{% endif %}{% endfor %}")
		self.assertRaises(drafts.TemplateVariableError, drafts.validate_template, "_DN If Typo")

	def test_loop_over_real_fields_is_valid(self):
		make_template(
			"_DN Loop OK",
			"{% for i in invoices %}{{ i.label }} {{ i.due_date_formatted }} {{ i.outstanding_formatted }}"
			"{% endfor %}{% if credits_applied %}{{ credits_applied_formatted }}{% endif %}",
		)
		drafts.validate_template("_DN Loop OK")

	def test_template_broken_after_rule_saved_is_recorded_on_the_run(self):
		from due_nudge.aging import run_scan
		from due_nudge.tests.utils import drafts_for, make_customer, make_invoice, make_rule

		make_template("_DN Later Typo", "{{ total_outstanding_formatted }}")
		make_rule("Overdue 7", 7, email_template="_DN Later Typo")
		frappe.db.set_value(
			"Email Template",
			"_DN Later Typo",
			"response_html",
			"{% for i in invoices %}{{ i.amount_due }}{% endfor %}",
		)
		c = make_customer()
		make_invoice(c, 1000, days_overdue=10)
		run = frappe.get_doc("Collection Run", run_scan())
		self.assertEqual(drafts_for(c), [])
		self.assertGreaterEqual(run.errors_count, 1)
		(entry,) = [e for e in frappe.parse_json(run.log) if e.get("customer") == c]
		self.assertIn("amount_due", entry["result"])
