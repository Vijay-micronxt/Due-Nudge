import frappe

from due_nudge import approval
from due_nudge.constants import AUTOPILOT, MANUAL, SEMI_AUTO
from due_nudge.tests.utils import DueNudgeTestCase


def settings(default_mode=MANUAL, groups=None, high_value=0):
	return frappe._dict(
		default_mode=default_mode,
		high_value_threshold=high_value,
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
		d = approval.decide(settings=settings())
		self.assertEqual((d.mode, d.source, d.requires_approval), (MANUAL, "Global", True))

	def test_auto_modes_still_need_approval_in_phase1(self):
		d = approval.decide(settings=settings(default_mode=AUTOPILOT))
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
			settings=settings(default_mode=AUTOPILOT, high_value=50000), total_outstanding=60000
		)
		self.assertTrue(d.requires_approval)
		self.assertTrue(any("high-value" in r for r in d.reasons))
		d = approval.decide(settings=settings(high_value=50000), total_outstanding=40000)
		self.assertFalse(any("high-value" in r for r in d.reasons))

	def test_hard_escalation_handle_personally(self):
		d = approval.decide(
			settings=settings(default_mode=AUTOPILOT),
			profile=frappe._dict(approval_mode=AUTOPILOT, handle_personally=1),
		)
		self.assertTrue(d.requires_approval)
		self.assertIn("Customer is flagged 'handle personally'", d.reasons)
