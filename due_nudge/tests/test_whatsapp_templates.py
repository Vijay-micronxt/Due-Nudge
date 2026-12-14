"""WhatsApp templates: structure, sync, a rule's placeholder map and filling it from ERPNext data."""

import json
from unittest.mock import patch

import frappe
from frappe.utils import add_days, getdate

from due_nudge import whatsapp_templates as wt
from due_nudge.aging import CustomerAging
from due_nudge.providers.base import ApiResult
from due_nudge.tests.utils import (
	WA_TEMPLATE,
	DueNudgeTestCase,
	make_rule,
	make_whatsapp_rule,
	make_whatsapp_template,
)


def aging_with(n_invoices: int, amount: float = 1000.0) -> CustomerAging:
	today = getdate()
	a = CustomerAging("C-1", "Acme Traders", None, "Test Co", "INR", today)
	for i in range(n_invoices):
		a.invoices.append(
			{
				"sales_invoice": f"SINV-{i + 1:04d}",
				"due_date": add_days(today, -(10 + i)),
				"posting_date": add_days(today, -(40 + i)),
				"days_overdue": 10 + i,
				"outstanding_amount": amount,
				"grand_total": amount,
			}
		)
	return a


class TestTemplateStructure(DueNudgeTestCase):
	def test_placeholder_count_and_gaps(self):
		self.assertEqual(wt.placeholder_count("Hi {{1}}, pay {{2}} by {{ 3 }}; {{1}} again"), 3)
		self.assertEqual(wt.placeholder_count("No variables"), 0)
		self.assertRaises(frappe.ValidationError, wt.placeholder_count, "Hi {{1}} and {{3}}")

	def test_parse_meta_component_list(self):
		parsed = wt.parse_components(
			[
				{"type": "HEADER", "format": "DOCUMENT"},
				{"type": "BODY", "text": "Hi {{1}}"},
				{"type": "BUTTONS", "buttons": [{"type": "URL", "url": "https://x/pay/{{1}}"}]},
			]
		)
		self.assertEqual(
			parsed,
			{
				"header_format": "Document",
				"header_text": None,
				"body_text": "Hi {{1}}",
				"button_urls": ["https://x/pay/{{1}}"],
			},
		)

	def test_parse_object_form(self):
		parsed = wt.parse_components(
			{"header": {"type": "TEXT", "text": "Reminder"}, "body": {"text": "Hi {{1}}"}, "buttons": []}
		)
		self.assertEqual(
			(parsed["header_format"], parsed["header_text"], parsed["body_text"]),
			("Text", "Reminder", "Hi {{1}}"),
		)

	def test_rule_refuses_template_without_body(self):
		from due_nudge.tests.utils import make_whatsapp_rule

		make_whatsapp_template("_dn_no_text", body=wt.MISSING_BODY)
		with self.assertRaisesRegex(frappe.ValidationError, "is missing"):
			make_whatsapp_rule("_no_text", 5, template="_dn_no_text", mapping=[])

	def test_whats91_detail_shape(self):
		# As Whats91 returned it for an approved template (ids left out).
		detail = {
			"templateName": "dn_payment_due_today",
			"status": "APPROVED",
			"parameterFormat": "POSITIONAL",
			"templateMediaType": "NONE",
			"header": {"type": "NONE"},
			"body": {
				"text": "Dear {{1}},\n\n{{2}} invoice(s) amounting to {{3}} with {{4}} fall due on {{5}}.",
				"examples": ["A", "2", "B", "C", "D"],
			},
			"footer": None,
			"buttons": [],
		}
		parsed = wt.parse_components(wt.template_components(detail))
		self.assertEqual(parsed["header_format"], "None")
		self.assertEqual(wt.placeholder_count(parsed["body_text"]), 5)
		document = wt.parse_components(
			wt.template_components(
				{**detail, "header": {"type": "DOCUMENT"}, "templateMediaType": "DOCUMENT"}
			)
		)
		self.assertEqual(document["header_format"], "Document")

	def test_components_in_other_shapes(self):
		body = [{"type": "BODY", "text": "Hi {{1}}"}]
		shapes = [
			{"components": json.dumps(body)},
			{"templateComponents": body},
			{"body": {"text": "Hi {{1}}"}, "header": {"format": "TEXT", "text": "Due"}},
			{"bodyText": "Hi {{1}}"},
			{"components": [], "body": "Hi {{1}}"},
		]
		for info in shapes:
			with self.subTest(info=info):
				self.assertEqual(wt.parse_components(wt.template_components(info))["body_text"], "Hi {{1}}")
		self.assertIsNone(wt.template_components({"components": [], "name": "x"}))

	def test_sync_reports_missing_body(self):
		class Provider:
			def list_templates(self, page=1, limit=100):
				return ApiResult(
					ok=True,
					data={
						"templates": [{"name": "_dn_no_body", "status": "PENDING"}],
						"pagination": {"page": 1, "limit": 100, "total": 1},
					},
				)

			def get_template(self, key):
				return ApiResult(ok=True, data={"template": {"name": key, "components": []}})

		with patch("due_nudge.providers.get_provider", return_value=Provider()):
			result = wt.sync_templates()
		self.assertEqual(result["added"], 1)
		self.assertIn("_dn_no_body: no body text", result["errors"][0])
		self.assertIn("components, name, status", result["errors"][0])

	def test_record_counts_placeholders(self):
		name = make_whatsapp_template(
			"_dn_counts",
			body="A {{1}} B {{2}}",
			header="Text",
			header_text="For {{1}}",
			button_urls="https://x/{{1}}",
		)
		doc = frappe.get_doc("Collection WhatsApp Template", name)
		self.assertEqual(
			(doc.body_parameter_count, doc.header_parameter_count, doc.button_parameter_count), (2, 1, 1)
		)


class TestTemplateSync(DueNudgeTestCase):
	def test_sync_reads_list_and_components(self):
		class Provider:
			def list_templates(self, page=1, limit=100):
				return ApiResult(
					ok=True,
					data={
						"templates": [
							{
								"name": "_dn_synced",
								"language": "en",
								"category": "UTILITY",
								"status": "APPROVED",
								"uid": "tpl_1",
							}
						],
						"pagination": {"page": 1, "limit": 100, "total": 1},
					},
				)

			def get_template(self, name):
				return ApiResult(
					ok=True,
					data={
						"template": {
							"name": name,
							"status": "APPROVED",
							"components": [
								{"type": "HEADER", "format": "DOCUMENT"},
								{"type": "BODY", "text": "Dear {{1}}, {{2}} is due."},
							],
						}
					},
				)

		with patch("due_nudge.providers.get_provider", return_value=Provider()):
			first = wt.sync_templates()
			second = wt.sync_templates()
		self.assertEqual((first["added"], second["updated"]), (1, 1))
		doc = frappe.get_doc("Collection WhatsApp Template", "_dn_synced")
		self.assertEqual(
			(doc.header_format, doc.body_parameter_count, doc.synced_from_provider), ("Document", 2, 1)
		)

	def test_sync_handles_other_name_fields_and_nameless_rows(self):
		asked = []

		class Provider:
			def list_templates(self, page=1, limit=100):
				return ApiResult(
					ok=True,
					data={
						"templates": [
							# Name under another key: found, details asked by that name.
							{"templateName": "_dn_alt_name", "status": "PENDING", "uid": "tpl_2"},
							# No name at all: details asked by its id, name taken from them.
							{"uid": "tpl_3", "status": "APPROVED"},
							# Nothing to identify it by: skipped, sync carries on.
							{"status": "DRAFT", "category": "UTILITY"},
						],
						"pagination": {"page": 1, "limit": 100, "total": 3},
					},
				)

			def get_template(self, key):
				asked.append(key)
				name = {"tpl_3": "_dn_from_detail"}.get(key, key)
				return ApiResult(
					ok=True,
					data={"template": {"name": name, "components": [{"type": "BODY", "text": "Hi {{1}}"}]}},
				)

		with patch("due_nudge.providers.get_provider", return_value=Provider()):
			result = wt.sync_templates()
		self.assertEqual(asked, ["_dn_alt_name", "tpl_3"])
		self.assertEqual((result["added"], result["skipped"]), (2, 1))
		self.assertIn("category, status", result["errors"][0])
		self.assertEqual(
			frappe.db.get_value("Collection WhatsApp Template", "_dn_alt_name", "status"), "PENDING"
		)
		self.assertTrue(frappe.db.exists("Collection WhatsApp Template", "_dn_from_detail"))

	def test_status_webhook_updates_record(self):
		from due_nudge.providers.base import WebhookEvent

		make_whatsapp_template()
		wt.apply_status_event(
			WebhookEvent(
				kind="template",
				event="template.status_update",
				template_name=WA_TEMPLATE,
				template_status="paused",
			)
		)
		self.assertEqual(frappe.db.get_value("Collection WhatsApp Template", WA_TEMPLATE, "status"), "PAUSED")


class TestRuleMapping(DueNudgeTestCase):
	def test_complete_mapping_saves(self):
		rule = make_whatsapp_rule("WA 10", 10)
		self.assertEqual(len(frappe.get_doc("Collection Rule", rule).whatsapp_variables), 4)

	def test_missing_and_extra_placeholders(self):
		make_whatsapp_template()
		with self.assertRaisesRegex(frappe.ValidationError, "missing"):
			make_whatsapp_rule("WA a", 10, mapping=["Customer Name", "Invoice Count"])
		with self.assertRaisesRegex(frappe.ValidationError, "no placeholder"):
			make_whatsapp_rule("WA b", 11, mapping=wt_mapping(5))

	def test_duplicate_placeholder(self):
		make_whatsapp_template()
		with self.assertRaisesRegex(frappe.ValidationError, "only once"):
			make_rule(
				"WA c",
				12,
				channel="WhatsApp",
				email_template=None,
				whatsapp_template=WA_TEMPLATE,
				whatsapp_variables=[{"position": 1, "source": "Company"}, {"position": 1, "source": "Stage"}],
			)

	def test_template_must_be_approved(self):
		make_whatsapp_template(status="PENDING")
		with self.assertRaisesRegex(frappe.ValidationError, "only APPROVED"):
			make_whatsapp_rule("WA d", 10)

	def test_document_header_needs_statement(self):
		name = make_whatsapp_template("_dn_doc", body="Hi {{1}}", header="Document")
		with self.assertRaisesRegex(frappe.ValidationError, "Attach Statement"):
			make_whatsapp_rule("WA e", 10, template=name, mapping=["Customer Name"])
		make_whatsapp_rule("WA f", 11, template=name, mapping=["Customer Name"], attach_statement=1)

	def test_button_variables_unsupported_and_payment_link_needs_links_on(self):
		name = make_whatsapp_template("_dn_btn", body="Hi {{1}}", button_urls="https://pay/{{1}}")
		with self.assertRaisesRegex(frappe.ValidationError, "button URL are not supported"):
			make_whatsapp_rule("WA g", 10, template=name, mapping=["Customer Name"])
		make_whatsapp_template("_dn_link", body="Pay here {{1}}")
		with self.assertRaisesRegex(frappe.ValidationError, "payment links turned on"):
			make_whatsapp_rule("WA h", 10, template="_dn_link", mapping=["Payment Link"])

	def test_whatsapp_only_needs_no_email_template(self):
		rule = make_whatsapp_rule("WA i", 10, channel="WhatsApp")
		self.assertFalse(frappe.db.get_value("Collection Rule", rule, "email_template"))

	def test_fallback_needs_email_template(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Email Template is required"):
			make_whatsapp_rule("WA j", 10, email_template=None)

	def test_email_rule_drops_whatsapp_settings(self):
		make_whatsapp_template()
		rule = make_rule(
			"Mail", 10, whatsapp_template=WA_TEMPLATE, whatsapp_variables=[{"position": 1, "source": "Stage"}]
		)
		doc = frappe.get_doc("Collection Rule", rule)
		self.assertEqual((doc.whatsapp_template, len(doc.whatsapp_variables)), (None, 0))

	def test_same_offset_on_two_channels_is_ambiguous(self):
		make_rule("Mail 10", 10)
		with self.assertRaisesRegex(frappe.ValidationError, "already covers"):
			make_whatsapp_rule("WA 10", 10)


def wt_mapping(n):
	return ["Customer Name"] * n


class TestFilling(DueNudgeTestCase):
	def test_clean_parameter(self):
		self.assertEqual(wt.clean_parameter("Line one\nline\ttwo     end "), "Line one line two end")
		self.assertEqual(wt.clean_parameter(""), "-")
		self.assertEqual(len(wt.clean_parameter("x" * 500)), wt.MAX_PARAMETER_LENGTH)

	def test_values_come_from_aging(self):
		make_whatsapp_template()
		rule = frappe.get_doc("Collection Rule", make_whatsapp_rule("WA k", 10))
		values = wt.placeholder_values(rule, aging_with(2, 1500), "WA k", "Asha")
		self.assertEqual(values[0], "Acme Traders")
		self.assertEqual(values[1], "2")
		self.assertIn("3,000.00", values[2])
		self.assertEqual(values[3], "Test Co")
		self.assertEqual(
			wt.preview(WA_TEMPLATE, values),
			f"Dear Acme Traders, 2 invoice(s) totalling {values[2]} are overdue. Please pay at the earliest. - Test Co",
		)

	def test_thirty_invoices_stay_short(self):
		a = aging_with(30)
		self.assertEqual(
			wt.source_value("Invoice Numbers", a, "S", None), "SINV-0001, SINV-0002, SINV-0003 and 27 more"
		)
		self.assertEqual(wt.source_value("Invoice Count", a, "S", None), "30")
		self.assertEqual(wt.source_value("Days Overdue", a, "S", None), "39")
		body = wt.preview(
			make_whatsapp_template("_dn_long", body="{{1}} owes {{2}} on {{3}} invoices: {{4}}"),
			[
				wt.clean_parameter(wt.source_value(s, a, "S", None))
				for s in ("Customer Name", "Total Outstanding", "Invoice Count", "Invoice Numbers")
			],
		)
		self.assertLess(len(body), 1024)  # Meta's limit for a template body
		self.assertNotIn("SINV-0030", body)
