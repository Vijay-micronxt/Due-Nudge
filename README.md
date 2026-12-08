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

## Tutorial

Collections staff can open **Due Nudge Tutorial** (`/app/due-nudge-tutorial`), also linked from Collection
Settings, every Collection Draft and the Approval Queue. It explains the safety switches (with their live
values), the daily approval flow, send-time checks, draft statuses, setup and common questions.

## Running tests

```bash
bench --site <test-site> set-config allow_tests true
bench --site <test-site> run-tests --app due_nudge
```

Tests create their own dummy customers and invoices. On a fresh site, run the test
setup once first (ERPNext's company and fiscal year, plus last year's fiscal year):
`bench --site <test-site> execute due_nudge.tests.setup.before_tests`.
Use a test site only, never a production site.

`test_concurrency.py` runs overlapping jobs in real threads, so it commits its own
"_DN Conc" records and deletes them afterwards; the other tests roll back.

GitHub Actions (`.github/workflows/ci.yml`) runs ruff and the full suite on every push.

## Ticket test data

`due_nudge/tests/ticket_data.py` builds the data from section 7 of
`docs/tickets/PHASE1_TICKET.md` on a development or test site. It refuses to run
unless `developer_mode` or `allow_tests` is on.

```bash
bench --site <test-site> execute due_nudge.tests.ticket_data.create
bench --site <test-site> execute due_nudge.tests.ticket_data.create_bulk
```

`create` makes the company "Due Nudge Demo Pvt Ltd" (India, INR), the Dealers and
Retail groups, customers C1 to C8 with their invoices, the review scenarios RV1 to RV4
(several invoices, a credit note, an unallocated advance, a renamed do-not-contact
customer), the ticket's rules (other rules
are disabled, not deleted), a holiday list with tomorrow as a holiday, and the
ticket's settings (Manual, dry-run on, quiet hours 21:00 to 08:00, cap 1).
`create_bulk` adds 5,000 invoices over 500 "DN Bulk" customers for the performance
test. Both can be run again without creating duplicates. Manual test steps are in
`docs/tickets/PHASE1_TEST_STEPS.md`.

## Uninstalling

`bench --site <site> uninstall-app due_nudge` removes the Due Nudge DocTypes and their
data (settings, rules, profiles, drafts, runs) and the Collection Approval Queue report.
ERPNext records are not touched; the app adds no custom fields to them.

These records are created at install as ordinary documents, and they **stay** after
uninstall. Delete them by hand if they are not wanted:

- Roles "Collections Manager" and "Collections Executive" (and their user assignments)
- Workflow "Collection Draft Approval", its workflow states and actions
- Email Template "Due Nudge - Payment Reminder"
- Read permissions added for the two roles on Customer, Customer Group, Holiday List,
  Sales Invoice and Contact (Role Permissions Manager; they are Custom DocPerm rows)
- Email Queue rows for messages already queued
