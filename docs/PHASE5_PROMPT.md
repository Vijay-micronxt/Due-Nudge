# Phase 5 — Semi-auto and Autopilot modes with full guardrails

Prerequisite: Phase 4 merged and tested, and the app has run in Manual mode on a pilot site for a couple of weeks. Paste the text below into Claude Code.

---

Read `CLAUDE.md` and `docs/SPEC.md` (sections 4, 6, 8). We are building Phase 5 only: letting messages send without manual approval, safely.

**Before coding:** show a short plan, including exactly which conditions force Manual, and wait for my OK.

**Tasks**

1. Complete `approval.py`: resolve the mode with the precedence Customer override → Collection Rule override → Customer Group default → Global default, and implement Semi-auto and Autopilot as defined in the spec.
2. Hard escalations that always force Manual regardless of mode: open dispute, outstanding above the high-value threshold, amount above `auto_send_max_amount`, AI confidence below threshold or unclear intent, validation failure, customer flagged "handle personally", AI-drafted replies to non-trivial intents (dispute, wrong contact), first message to a customer with no prior sent history (configurable). Each escalation records the reason on the draft.
3. Semi-auto: early reminder stages (set per rule via an `auto_send_allowed` flag) auto-approve; later stages and replies require approval.
4. Autopilot: everything auto-approves except the forced escalations above.
5. Safety controls: a kill switch that halts all sending immediately (including queued items), global and per-customer daily caps, quiet hours and holiday handling, a per-run send limit, and an "undo window": auto-approved drafts wait N minutes (configurable) before sending so a human can cancel them.
6. Anomaly guard: if one run would send more than a configured number of messages, or more than X% above the previous run, pause and notify the Collections Manager instead of sending.
7. Notifications: daily digest to Collections Managers (sent, pending approval, escalated, failed), and an immediate alert when the kill switch trips or a provider error rate spikes.
8. Settings UI: clear warnings and a confirmation step when switching a scope to Semi-auto or Autopilot; show the effective mode per customer in the profile.
9. Audit: every auto-approval records who/what approved it (system, rule, mode) and the checks that passed.
10. Tests: precedence resolution, every forced escalation, undo window cancel, caps, kill switch with queued items, anomaly guard, audit entries.

**When done:** run the tests, summarise the effective-mode matrix, and open a pull request from a feature branch. Do not enable Autopilot on any site by default.

## Additions from the external review (8 Dec 2026)

- After the kill switch is turned off, halted queued messages must resume (not become Failed), with no duplicate sends and with quiet hours, caps and the balance check applied again.
- The anomaly limits (maximum messages per run and percent over the previous run) are settings per client, not fixed numbers.
- If the undo window ends during quiet hours, send in the morning after quiet hours.
