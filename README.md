# Due Nudge

AI-assisted accounts-receivable collections for ERPNext. Aging scan, rule-based reminder stages, WhatsApp and email follow-ups, promise-to-pay tracking, and configurable approval (Manual / Semi-auto / Autopilot).

Status: Phase 1 (foundation: aging scan, rules, drafts, manual approval, email, dry run). See `docs/SPEC.md` for the plan and `CLAUDE.md` for development rules.

Target: Frappe/ERPNext v15. ERPNext only (Tally later).

## Principle

AI proposes, a human validates (when configured), the ERP executes.

## Installation (once the app exists)

```bash
bench get-app https://github.com/Vijay-micronxt/Due-Nudge.git
bench --site <site> install-app due_nudge
```

## Safe defaults

- `enabled` is off and `dry_run` is on in Collection Settings after install.
- Every draft needs manual approval (Semi-auto and Autopilot arrive in Phase 5).
- The kill switch stops all sending, including Due Nudge emails already in the email queue.

## Running tests

```bash
bench --site <test-site> set-config allow_tests true
bench --site <test-site> run-tests --app due_nudge
```

Tests create their own dummy customers and invoices and run ERPNext's test setup
(`before_tests`) on a fresh site. Use a test site only, never a production site.
