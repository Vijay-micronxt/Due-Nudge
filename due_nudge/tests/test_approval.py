import frappe

from due_nudge import approval
from due_nudge.constants import AUTOPILOT, MANUAL, SEMI_AUTO
from due_nudge.tests.utils import DueNudgeTestCase


def settings(default_mode=MANUAL, groups=None, high_value=0, currency="INR"):
	return frappe._dict(
		default_mode=default_mode,
		currency_limits=[frappe._dict(currency=currency, high_value_threshold=high_value)]
		if currency
		else [],
		group_defaults=[frappe._dict(customer_group=g, approval_mode=m) for g, m in (groups or {}).items()],
	)


class TestApprovalResolution(DueNudgeTestCase):
	def test_precedence_customer_rule_group_global(self):
		self.assertEqual(approval.resolve_mode(AUTOPILOT, SEMI_AUTO, MANUAL, MANUAL), (AUTOPILOT, "Customer"))
		self.assertEqual(approval.resolve_mode(None, SEMI_AUTO, AUTOPILOT, MANUAL), (SEMI_AUTO, "Rule"))
		self.assertEqual(approval.resolve_mode("", None, AUTOPILOT, MANUAL), (AUTOPILOT, "Customer Group"))
		self.assertEqual(approval.resolve_mode(None, None, None, SEMI_AUTO), (SEMI_AUTO, "Global"))

	def test_default_is_manual(self):
		self.assertEqual(approval.resolve_mode(None, None, None, None), (MANUAL, "Default"))
		self.assertEqual(approval.resolve_mode("bogus", None, None, None), (MANUAL, "Default"))

	def test_group_default_uses_nearest_group(self):
		s = settings(groups={"Parent": SEMI_AUTO, "Child": AUTOPILOT})
		self.assertEqual(approval.group_default_mode(s, ["Child", "Parent"]), AUTOPILOT)
		self.assertEqual(approval.group_default_mode(s, ["Other", "Parent"]), SEMI_AUTO)
		self.assertIsNone(approval.group_default_mode(s, ["Other"]))

	def test_manual_requires_approval(self):
		d = approval.decide(settings=settings(), currency="INR")
		self.assertEqual((d.mode, d.source, d.requires_approval), (MANUAL, "Global", True))

	def test_auto_modes_still_need_approval_in_phase1(self):
		d = approval.decide(settings=settings(default_mode=AUTOPILOT), currency="INR")
		self.assertEqual(d.mode, AUTOPILOT)
		self.assertTrue(d.requires_approval)
		self.assertTrue(any("Phase 5" in r for r in d.reasons))

	def test_customer_override_beats_rule_and_group(self):
		d = approval.decide(
			settings=settings(default_mode=AUTOPILOT, groups={"G": AUTOPILOT}),
			profile=frappe._dict(approval_mode=MANUAL),
			rule=frappe._dict(approval_mode=SEMI_AUTO),
			lineage=["G"],
		)
		self.assertEqual((d.mode, d.source), (MANUAL, "Customer"))

	def test_hard_escalation_high_value(self):
		d = approval.decide(
			settings=settings(default_mode=AUTOPILOT, high_value=50000),
			total_outstanding=60000,
			currency="INR",
		)
		self.assertTrue(d.requires_approval)
		self.assertTrue(any("high-value" in r for r in d.reasons))
		d = approval.decide(settings=settings(high_value=50000), total_outstanding=40000, currency="INR")
		self.assertFalse(any("high-value" in r for r in d.reasons))

	def test_hard_escalation_handle_personally(self):
		d = approval.decide(
			settings=settings(default_mode=AUTOPILOT),
			profile=frappe._dict(approval_mode=AUTOPILOT, handle_personally=1),
		)
		self.assertTrue(d.requires_approval)
		self.assertIn("Customer is flagged 'handle personally'", d.reasons)


class TestCurrencyLimits(DueNudgeTestCase):
	def test_limit_applies_only_in_its_own_currency(self):
		s = settings(default_mode=AUTOPILOT, high_value=50000, currency="INR")
		d = approval.decide(settings=s, total_outstanding=60000, currency="INR")
		self.assertTrue(any("high-value" in r for r in d.reasons))
		# 60,000 USD is not compared with an INR threshold: no row for USD, so manual approval.
		d = approval.decide(settings=s, total_outstanding=60000, currency="USD")
		self.assertFalse(any("high-value" in r for r in d.reasons))
		self.assertIn("No amount limits for USD in Collection Settings", d.reasons)
		self.assertTrue(d.requires_approval)

	def test_missing_row_adds_no_reason_in_manual_mode(self):
		d = approval.decide(settings=settings(currency=None), currency="USD")
		self.assertEqual(d.reasons, [])
		self.assertTrue(d.requires_approval)

	def test_duplicate_currency_rows_rejected(self):
		doc = frappe.get_single("Collection Settings")
		doc.set("currency_limits", [])
		doc.append("currency_limits", {"currency": "INR", "high_value_threshold": 1})
		doc.append("currency_limits", {"currency": "INR", "high_value_threshold": 2})
		self.assertRaises(frappe.ValidationError, doc.validate)

	def test_patch_moves_old_limits_to_default_currency_row(self):
		from due_nudge.patches.v1_0 import move_amount_limits_to_currency_rows as patch
		from due_nudge.tests.utils import get_company

		frappe.db.delete("Singles", {"doctype": "Collection Settings", "field": ["in", patch.OLD_FIELDS]})
		frappe.db.sql(
			"insert into `tabSingles` (doctype, field, value) values "
			"('Collection Settings', 'high_value_threshold', '75000'), "
			"('Collection Settings', 'auto_send_max_amount', '5000')"
		)
		patch.execute()
		currency = frappe.get_cached_value("Company", get_company(), "default_currency")
		frappe.clear_document_cache("Collection Settings", "Collection Settings")
		(row,) = frappe.get_single("Collection Settings").currency_limits
		self.assertEqual(
			(row.currency, row.high_value_threshold, row.auto_send_max_amount), (currency, 75000, 5000)
		)
		self.assertFalse(
			frappe.db.exists("Singles", {"doctype": "Collection Settings", "field": "high_value_threshold"})
		)

	def _old_minimum(self, value):
		frappe.db.delete("Singles", {"doctype": "Collection Settings", "field": "minimum_outstanding"})
		frappe.db.sql(
			"insert into `tabSingles` (doctype, field, value) values "
			"('Collection Settings', 'minimum_outstanding', %s)",
			(value,),
		)

	def test_patch_moves_old_minimum_to_new_default_currency_row(self):
		from due_nudge.patches.v1_0 import move_minimum_outstanding_to_currency_rows as patch
		from due_nudge.tests.utils import get_company

		self._old_minimum("500")
		patch.execute()
		currency = frappe.get_cached_value("Company", get_company(), "default_currency")
		frappe.clear_document_cache("Collection Settings", "Collection Settings")
		(row,) = frappe.get_single("Collection Settings").currency_limits
		self.assertEqual(
			(row.currency, row.minimum_outstanding, row.high_value_threshold), (currency, 500, 0)
		)
		self.assertFalse(
			frappe.db.exists("Singles", {"doctype": "Collection Settings", "field": "minimum_outstanding"})
		)

	def test_patch_fills_existing_row_and_keeps_its_limits(self):
		from due_nudge.patches.v1_0 import move_minimum_outstanding_to_currency_rows as patch
		from due_nudge.tests.utils import set_currency_limit

		set_currency_limit(high_value_threshold=75000)
		self._old_minimum("500")
		patch.execute()
		frappe.clear_document_cache("Collection Settings", "Collection Settings")
		(row,) = frappe.get_single("Collection Settings").currency_limits
		self.assertEqual((row.minimum_outstanding, row.high_value_threshold), (500, 75000))

	def test_negative_minimum_in_currency_row_is_rejected(self):
		doc = frappe.get_single("Collection Settings")
		doc.set("currency_limits", [])
		doc.append("currency_limits", {"currency": "INR", "minimum_outstanding": -1})
		self.assertRaises(frappe.ValidationError, doc.validate)
