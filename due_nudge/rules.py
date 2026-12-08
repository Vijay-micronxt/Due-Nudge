"""Collection Rule matching.

How a rule is chosen for a customer:

1. Rule sets are looked up from the most specific customer group upwards:
   the customer's own group, then each parent group, then global rules
   (rules with no customer group). The first level that has *any* enabled
   rules for the channel is the customer's rule set. Lower levels are not
   mixed in, so a group can define its own cadence.
2. Inside that set, a rule is eligible when its ``days_offset`` has been
   reached by the customer's most overdue invoice (``days_offset <= key_days``)
   and the customer's total outstanding is at least ``amount_threshold``.
3. The eligible rule with the largest ``days_offset`` wins (the latest stage
   reached), then the highest ``priority``, then the rule name for a stable result.

Matching "reached" instead of "exactly today" means a missed daily run
does not skip a stage.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

import frappe
from frappe.utils import flt
from frappe.utils.nestedset import get_ancestors_of

from due_nudge.constants import CHANNEL_EMAIL

RULE_FIELDS = (
	"name",
	"stage_name",
	"customer_group",
	"days_offset",
	"priority",
	"channel",
	"email_template",
	"approval_mode",
	"amount_threshold",
)


def get_enabled_rules(channel: str = CHANNEL_EMAIL) -> list[frappe._dict]:
	return frappe.get_all(
		"Collection Rule",
		filters={"enabled": 1, "channel": channel},
		fields=list(RULE_FIELDS),
		order_by="days_offset asc",
	)


def group_lineage(customer_group: str | None) -> list[str]:
	"""Customer group followed by its ancestors, nearest first."""
	if not customer_group or not frappe.db.exists("Customer Group", customer_group):
		return []
	return [customer_group, *get_ancestors_of("Customer Group", customer_group, order_by="lft desc")]


def rule_set_for(rules: Sequence[dict], lineage: Iterable[str]) -> list[dict]:
	"""Rules at the most specific level (group lineage, then global) that has any."""
	for level in [*lineage, None]:
		level_rules = [r for r in rules if (r.get("customer_group") or None) == level]
		if level_rules:
			return level_rules
	return []


def match_rule(
	rules: Sequence[dict],
	lineage: Iterable[str],
	key_days: int,
	total_outstanding: float,
) -> dict | None:
	"""Pick the rule for a customer, or None if no stage has been reached yet."""
	eligible = [
		r
		for r in rule_set_for(rules, lineage)
		if int(r.get("days_offset") or 0) <= key_days
		and flt(total_outstanding) >= flt(r.get("amount_threshold"))
	]
	if not eligible:
		return None
	return max(
		eligible,
		key=lambda r: (int(r.get("days_offset") or 0), int(r.get("priority") or 0), r.get("name") or ""),
	)


def max_lookahead_days(rules: Sequence[dict]) -> int:
	"""How many days ahead of the due date the earliest pre-due rule fires (0 if none)."""
	return max([0, *(-int(r.get("days_offset") or 0) for r in rules)])
