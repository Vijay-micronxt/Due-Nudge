"""Approval mode resolution.

Precedence (most specific wins):
	Customer Collection Profile -> Collection Rule -> Customer Group default -> Global default

Then hard escalations force Manual regardless of the resolved mode.

Amount limits are per currency (To-Do 40): Collection Settings has one row per
currency, and a draft is compared with the row for its own currency, never
converted. A draft in a currency with no row needs manual approval in every mode.

Phase 1: only Manual is active. If Semi-auto or Autopilot is resolved, the
decision still records it, but ``requires_approval`` stays True until Phase 5.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from frappe.utils import flt

from due_nudge.constants import AUTOPILOT, MANUAL, SEMI_AUTO

VALID_MODES = (MANUAL, SEMI_AUTO, AUTOPILOT)

# Phase gate: auto-sending modes are not implemented until Phase 5.
AUTO_MODES_ACTIVE = False


@dataclass
class ApprovalDecision:
	mode: str
	source: str
	requires_approval: bool = True
	reasons: list[str] = field(default_factory=list)

	@property
	def reasons_text(self) -> str:
		return "\n".join(self.reasons)


def resolve_mode(
	customer_mode: str | None,
	rule_mode: str | None,
	group_mode: str | None,
	global_mode: str | None,
) -> tuple[str, str]:
	"""Return (mode, source) using the precedence order. Defaults to Manual."""
	for mode, source in (
		(customer_mode, "Customer"),
		(rule_mode, "Rule"),
		(group_mode, "Customer Group"),
		(global_mode, "Global"),
	):
		if mode in VALID_MODES:
			return mode, source
	return MANUAL, "Default"


def group_default_mode(settings, lineage: Iterable[str]) -> str | None:
	"""Approval mode for the nearest customer group (own group, then ancestors) in settings."""
	by_group = {row.customer_group: row.approval_mode for row in (settings.get("group_defaults") or [])}
	for group in lineage:
		if by_group.get(group):
			return by_group[group]
	return None


def currency_limits(settings, currency: str | None):
	"""The settings row of amount limits for a currency, or None."""
	for row in settings.get("currency_limits") or []:
		if row.get("currency") == currency:
			return row
	return None


def hard_escalations(
	*,
	profile=None,
	total_outstanding: float = 0,
	high_value_threshold: float = 0,
	customer: str | None = None,
) -> list[str]:
	"""Reasons that force Manual approval regardless of mode."""
	reasons: list[str] = []

	if profile and profile.get("handle_personally"):
		reasons.append("Customer is flagged 'handle personally'")

	if flt(high_value_threshold) > 0 and flt(total_outstanding) > flt(high_value_threshold):
		reasons.append(f"Outstanding {flt(total_outstanding):,.2f} is above the high-value threshold")

	if has_open_dispute(customer):
		reasons.append("Customer has an open dispute")

	# AI text that failed its check and replies the AI was unsure about are added by
	# the callers (drafts.create_draft, replies); every draft is Manual until Phase 5.
	# TODO(optional, Phase 5): first-ever overdue for a key account.
	return reasons


def has_open_dispute(customer: str | None) -> bool:
	from due_nudge import holds

	return holds.has_open_dispute(customer)


def decide(
	*,
	settings,
	profile=None,
	rule=None,
	lineage: Iterable[str] = (),
	total_outstanding: float = 0,
	currency: str | None = None,
	customer: str | None = None,
) -> ApprovalDecision:
	mode, source = resolve_mode(
		profile.get("approval_mode") if profile else None,
		rule.get("approval_mode") if rule else None,
		group_default_mode(settings, lineage),
		settings.get("default_mode"),
	)
	decision = ApprovalDecision(mode=mode, source=source)

	limits = currency_limits(settings, currency)
	escalations = hard_escalations(
		profile=profile,
		total_outstanding=total_outstanding,
		high_value_threshold=limits.get("high_value_threshold") if limits else 0,
		customer=customer,
	)
	if not limits and mode != MANUAL:
		# Amounts in another currency cannot be compared with these limits.
		escalations.append(f"No amount limits for {currency or 'this currency'} in Collection Settings")
	if escalations:
		decision.reasons.extend(escalations)
		decision.requires_approval = True
		return decision

	if mode == MANUAL:
		decision.requires_approval = True
	elif not AUTO_MODES_ACTIVE:
		decision.requires_approval = True
		decision.reasons.append(f"{mode} is not active yet (Phase 5); manual approval required")
	else:  # pragma: no cover - Phase 5
		# TODO(Phase 5): Semi-auto stage/amount rules and Autopilot.
		decision.requires_approval = True
	return decision
