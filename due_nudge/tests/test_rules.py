import frappe

from due_nudge import rules
from due_nudge.tests.utils import DueNudgeTestCase, ensure_customer_group, make_exec_user, make_rule


def R(name, offset, group=None, priority=0, threshold=0):
	return frappe._dict(
		name=name,
		stage_name=name,
		days_offset=offset,
		applies_to_group=group,
		priority=priority,
		amount_threshold=threshold,
		channel="Email",
	)


GLOBAL = [R("pre", -3), R("due", 0), R("d7", 7), R("d15", 15), R("d30", 30)]


class TestRuleMatching(DueNudgeTestCase):
	def test_latest_reached_stage_wins(self):
		self.assertEqual(rules.match_rule(GLOBAL, [], 10, 100)["name"], "d7")
		self.assertEqual(rules.match_rule(GLOBAL, [], 15, 100)["name"], "d15")
		self.assertEqual(rules.match_rule(GLOBAL, [], 400, 100)["name"], "d30")

	def test_pre_due_and_due_today(self):
		self.assertEqual(rules.match_rule(GLOBAL, [], -3, 100)["name"], "pre")
		self.assertEqual(rules.match_rule(GLOBAL, [], -1, 100)["name"], "pre")
		self.assertEqual(rules.match_rule(GLOBAL, [], 0, 100)["name"], "due")

	def test_no_stage_reached_yet(self):
		self.assertIsNone(rules.match_rule(GLOBAL, [], -10, 100))

	def test_missed_day_does_not_skip_stage(self):
		# Scan did not run on day 7; on day 9 the +7 stage is still picked.
		self.assertEqual(rules.match_rule(GLOBAL, [], 9, 100)["name"], "d7")

	def test_group_rules_override_general_by_offset_or_stage(self):
		# D-3: general rules still apply to a group with its own rules; a group rule
		# replaces a general one only for the same stage name or the same offset.
		rule_list = [
			*GLOBAL,
			R("vip7", 7, group="VIP"),
			R("vip20", 20, group="VIP"),
			R("d15", 16, group="VIP"),
		]
		lineage = ["VIP", "All"]
		self.assertEqual(rules.match_rule(rule_list, lineage, 25, 100)["name"], "vip20")
		self.assertEqual(rules.match_rule(rule_list, lineage, 8, 100)["name"], "vip7")  # replaces d7
		self.assertEqual(rules.match_rule(rule_list, lineage, 3, 100)["name"], "due")  # general still applies
		self.assertEqual(
			rules.match_rule(rule_list, lineage, 15, 100)["name"], "vip7"
		)  # d15 replaced by name
		self.assertEqual(rules.match_rule(rule_list, lineage, 16, 100)["stage_name"], "d15")
		self.assertEqual(rules.match_rule(rule_list, lineage, 16, 100)["applies_to_group"], "VIP")
		# A different group gets the general rules only.
		self.assertEqual(rules.match_rule(rule_list, ["Retail", "All"], 8, 100)["name"], "d7")

	def test_rules_on_root_group_are_general(self):
		rule_list = [R("root7", 7, group="All Customer Groups")]
		self.assertEqual(
			rules.match_rule(rule_list, ["Retail", "All Customer Groups"], 8, 100)["name"], "root7"
		)

	def test_parent_group_rules_apply_to_child_group(self):
		rule_list = [*GLOBAL, R("parent7", 7, group="Parent")]
		self.assertEqual(rules.match_rule(rule_list, ["Child", "Parent", "All"], 8, 100)["name"], "parent7")

	def test_priority_breaks_ties(self):
		rule_list = [R("low", 7, priority=1), R("high", 7, priority=5)]
		self.assertEqual(rules.match_rule(rule_list, [], 7, 100)["name"], "high")

	def test_amount_threshold(self):
		rule_list = [R("d7", 7), R("d7big", 7, priority=1, threshold=50000)]
		self.assertEqual(rules.match_rule(rule_list, [], 7, 1000)["name"], "d7")
		self.assertEqual(rules.match_rule(rule_list, [], 7, 60000)["name"], "d7big")

	def test_max_lookahead(self):
		self.assertEqual(rules.max_lookahead_days(GLOBAL), 3)
		self.assertEqual(rules.max_lookahead_days([R("d7", 7)]), 0)
		self.assertEqual(rules.max_lookahead_days([]), 0)

	def test_group_lineage_from_tree(self):
		parent = ensure_customer_group("_DN Parent", is_group=1)
		child = ensure_customer_group("_DN Child", parent=parent)
		lineage = rules.group_lineage(child)
		self.assertEqual(lineage[:2], [child, parent])
		self.assertIn("All Customer Groups", lineage)
		self.assertEqual(rules.group_lineage(None), [])


class TestStarterRules(DueNudgeTestCase):
	def test_creates_the_usual_steps_once(self):
		result = rules.create_starter_rules()
		self.assertEqual(len(result["created"]), 5)
		made = frappe.get_all(
			"Collection Rule",
			fields=["stage_name", "days_offset", "channel", "email_template", "enabled", "applies_to_group"],
			order_by="days_offset",
		)
		self.assertEqual([(r.stage_name, r.days_offset) for r in made], list(rules.STARTER_RULES))
		for r in made:
			self.assertEqual(
				(r.channel, r.email_template, r.enabled), ("Email", "Due Nudge - Payment Reminder", 1)
			)
			self.assertFalse(r.applies_to_group)
		self.assertEqual(len(rules.get_enabled_rules()), 5)

		again = rules.create_starter_rules()  # pressed twice: nothing new
		self.assertEqual(again["created"], [])
		self.assertEqual(len(again["skipped"]), 5)
		self.assertEqual(frappe.db.count("Collection Rule"), 5)

	def test_existing_steps_are_left_alone(self):
		make_rule("My 7 day step", 7)  # same offset as Overdue 7
		make_rule("Pre-due", -5)  # same name as Pre-due
		group = ensure_customer_group("_DN Starter Group")
		make_rule("Due today", 0, group=group)  # a group rule does not block the general step
		result = rules.create_starter_rules()
		self.assertEqual(sorted(result["skipped"]), ["Overdue 7", "Pre-due"])
		self.assertEqual(len(result["created"]), 3)
		self.assertTrue(
			frappe.db.exists(
				"Collection Rule", {"stage_name": "Due today", "applies_to_group": ["is", "not set"]}
			)
		)

	def test_collections_manager_only(self):
		frappe.set_user(make_exec_user("dn-starter-exec@example.com"))
		with self.assertRaises(frappe.PermissionError):
			rules.create_starter_rules()
		frappe.set_user(make_exec_user("dn-starter-mgr@example.com", role="Collections Manager"))
		try:
			self.assertEqual(len(rules.create_starter_rules()["created"]), 5)
		finally:
			frappe.set_user("Administrator")
