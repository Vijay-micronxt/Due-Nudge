"""Collection Rule matching.

How a rule is chosen for an instalment:

1. The customer's rule set starts with the general rules (no customer group, or the
   root group). Then, from the most distant ancestor group down to the customer's own
   group, each group's rules are laid over it: a group rule replaces a rule from a
   higher level that has the same stage name or the same days offset (decision D-3).
   Other general rules still apply to groups that have their own rules.
2. Inside that set, a rule is eligible for an instalment when its ``days_offset`` has
   been reached by the instalment (``days_offset <= days overdue``) and the customer's
   total outstanding is at least ``amount_threshold``.
3. The eligible rule with the largest ``days_offset`` wins (the latest stage reached),
   then the highest ``priority``, then the rule name for a stable result.

Matching "reached" instead of "exactly today" means a missed daily run does not skip
a stage. Each instalment is matched on its own (see due_nudge.aging).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

import frappe
from frappe.utils import flt
from frappe.utils.nestedset import get_ancestors_of

RULE_FIELDS = (
	"name",
	"stage_name",
	"applies_to_group",
	"days_offset",
	"priority",
	"channel",
	"email_template",
	"whatsapp_template",
	"attach_statement",
	"approval_mode",
	"amount_threshold",
)


def get_enabled_rules(channel: str | None = None) -> list[frappe._dict]:
	"""Enabled rules of every channel (or of one). Stages are matched whatever the channel;
	the channel is chosen per customer when the draft is made (due_nudge.channels)."""
	filters = {"enabled": 1}
	if channel:
		filters["channel"] = channel
	return frappe.get_all(
		"Collection Rule",
		filters=filters,
		fields=list(RULE_FIELDS),
		order_by="days_offset asc",
	)


def group_lineage(customer_group: str | None) -> list[str]:
	"""Customer group followed by its ancestors, nearest first."""
	if not customer_group or not frappe.db.exists("Customer Group", customer_group):
		return []
	return [customer_group, *get_ancestors_of("Customer Group", customer_group, order_by="lft desc")]


def is_root_group(customer_group: str | None) -> bool:
	"""True for an empty group or the top of the Customer Group tree (rules there are general)."""
	if not customer_group:
		return True
	parent = frappe.db.get_value("Customer Group", customer_group, "parent_customer_group", cache=True)
	exists = frappe.db.exists("Customer Group", customer_group, cache=True)
	return bool(exists) and not parent


def rule_set_for(rules: Sequence[dict], lineage: Iterable[str]) -> list[dict]:
	"""General rules, overridden level by level by the customer's group and its ancestors.

	A group rule replaces a rule from a higher level with the same stage name or the
	same days offset; every other higher-level rule still applies (D-3).
	"""
	effective = [r for r in rules if is_root_group(r.get("applies_to_group"))]
	levels = [g for g in lineage if not is_root_group(g)]
	for level in reversed(levels):  # most distant ancestor first, own group last
		level_rules = [r for r in rules if r.get("applies_to_group") == level]
		if not level_rules:
			continue
		names = {r.get("stage_name") for r in level_rules}
		offsets = {int(r.get("days_offset") or 0) for r in level_rules}
		effective = [
			r
			for r in effective
			if r.get("stage_name") not in names and int(r.get("days_offset") or 0) not in offsets
		]
		effective.extend(level_rules)
	return effective


def pick_rule(rule_set: Sequence[dict], days_overdue: int, total_outstanding: float) -> dict | None:
	"""The latest stage reached in an already-built rule set, or None."""
	eligible = [
		r
		for r in rule_set
		if int(r.get("days_offset") or 0) <= days_overdue
		and flt(total_outstanding) >= flt(r.get("amount_threshold"))
	]
	if not eligible:
		return None
	return max(
		eligible,
		key=lambda r: (int(r.get("days_offset") or 0), int(r.get("priority") or 0), r.get("name") or ""),
	)


def match_rule(
	rules: Sequence[dict],
	lineage: Iterable[str],
	key_days: int,
	total_outstanding: float,
) -> dict | None:
	"""Pick the rule for an instalment `key_days` overdue, or None if no stage is reached yet."""
	return pick_rule(rule_set_for(rules, lineage), key_days, total_outstanding)


def max_lookahead_days(rules: Sequence[dict]) -> int:
	"""How many days ahead of the due date the earliest pre-due rule fires (0 if none)."""
	return max([0, *(-int(r.get("days_offset") or 0) for r in rules)])


# ------------------------------------------------------------------ starter rules

# (stage name, days offset): the usual reminder steps, all on the default email template.
STARTER_RULES = (
	("Pre-due", -3),
	("Due today", 0),
	("Overdue 7", 7),
	("Overdue 15", 15),
	("Final notice", 30),
)


@frappe.whitelist(methods=["POST"])
def create_starter_rules() -> dict:
	"""'Create Starter Rules' on Collection Settings: the usual five email steps for every
	customer, on the default template. A step whose stage name or days offset is already
	used by a general rule is left alone, so pressing it twice changes nothing."""
	from due_nudge.constants import CHANNEL_EMAIL, COLLECTIONS_MANAGER, DEFAULT_EMAIL_TEMPLATE
	from due_nudge.setup.install import ensure_default_email_template

	if not {COLLECTIONS_MANAGER, "System Manager"} & set(frappe.get_roles()):
		raise frappe.PermissionError(frappe._("Only a Collections Manager can create rules."))
	ensure_default_email_template()
	general = frappe.get_all(
		"Collection Rule",
		filters={"applies_to_group": ["is", "not set"]},
		fields=["stage_name", "days_offset"],
	)
	used_names = {r.stage_name for r in general}
	used_offsets = {r.days_offset for r in general}
	created, skipped = [], []
	for stage, offset in STARTER_RULES:
		if stage in used_names or offset in used_offsets:
			skipped.append(stage)
			continue
		rule = frappe.get_doc(
			{
				"doctype": "Collection Rule",
				"enabled": 1,
				"stage_name": stage,
				"days_offset": offset,
				"channel": CHANNEL_EMAIL,
				"email_template": DEFAULT_EMAIL_TEMPLATE,
			}
		)
		rule.insert()
		created.append(rule.name)
	return {"created": created, "skipped": skipped}
