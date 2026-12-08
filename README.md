# Due Nudge

AI-assisted accounts-receivable collections for ERPNext. Aging scan, rule-based reminder stages, WhatsApp and email follow-ups, promise-to-pay tracking, and configurable approval (Manual / Semi-auto / Autopilot).

Status: spec stage. See `docs/SPEC.md` for the plan and `CLAUDE.md` for development rules.

Target: Frappe/ERPNext v15. ERPNext only (Tally later).

## Principle

AI proposes, a human validates (when configured), the ERP executes.

## Installation (once the app exists)

```bash
bench get-app https://github.com/Vijay-micronxt/Due-Nudge.git
bench --site <site> install-app due_nudge
```
