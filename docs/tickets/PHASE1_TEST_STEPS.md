# Phase 1 manual test steps

How to run the Phase 1 ticket's test cases by hand (`docs/tickets/PHASE1_TICKET.md`, section 8).
Most P1 cases are also covered by unit tests; this file covers the browser and real-time cases
and gives a repeatable walkthrough for the demo.

Use the dev bench and a test site only (`duenudge.test` here), never a client or production site.

## 0. Prepare

```bash
cd ~/frappe-bench
bench --site duenudge.test execute due_nudge.tests.ticket_data.create
bench --site duenudge.test set-password dn.manager@example.com '<choose one>'
bench --site duenudge.test set-password dn.executive@example.com '<choose one>'
bench --site duenudge.test set-password dn.sales@example.com '<choose one>'
bench start   # scheduler and workers must run for queued scans and sends
```

This creates the section 7 data: company "Due Nudge Demo Pvt Ltd" (INR), customers C1 to C8,
rules R1 to R5 plus "Retail Overdue 10", a holiday tomorrow, and settings in Manual mode with
dry-run on, quiet hours 21:00 to 08:00 and a cap of 1 per customer per day. Rules that are not
in the ticket are disabled. Set the site timezone to Asia/Kolkata in System Settings for TC-026.

| Key | Customer | Expected after the first scan |
|---|---|---|
| C1 | Alpha Traders | draft "Overdue 7", 50,000 |
| C2 | Beta Stores | draft "Final", two rows (3 and 40 days), 30,000 |
| C3 | Gamma Retail | skipped: do not contact |
| C4 | Delta Corp | skipped: no usable email |
| C5 | Epsilon Mart | draft "Retail Overdue 10", 30,000 |
| C6 | Zeta Agency | skipped: customer is disabled |
| C7 | Eta Supplies | draft "Pre-due", 12,000 (see the TC-018 note) |
| C8 | Theta Co | draft "Final", 30 rows |

Menu paths: **Collection Settings** `/app/collection-settings`, **Collection Draft** `/app/collection-draft`,
**Collection Run** `/app/collection-run`, **Approval Queue** `/app/query-report/Collection Approval Queue`.

## A. Setup and permissions

- **TC-001** On a fresh site: `bench --site <fresh> install-app due_nudge`, open Collection Settings.
  Expect: Enabled off, Dry Run on, Kill Switch off, Default Mode Manual.
- **TC-002** Open `/app/role`. Expect Collections Manager and Collections Executive.
- **TC-003** Log in as `dn.executive@example.com`, open Collection Settings. Expect read-only, no Save, no "Run Scan Now".
- **TC-004** Log in as `dn.sales@example.com`. Open the three menu paths above. Expect "Not permitted" on each.
- **TC-005** As Manager, new Collection Rule with no Email Template: save is blocked. A second rule named "Overdue 7"
  with no group: blocked with "stage name already used". A template using `{{ unknown_field }}`: blocked.
- **TC-006** New Customer Collection Profile for Alpha Traders, twice. The second is blocked.
- **TC-007** `bench --site <fresh> reinstall` then `bench --site <fresh> install-app due_nudge` and `migrate`. Expect no errors.

## B. Scan and aging

- **TC-010** As Manager, Collection Settings → **Run Scan Now**. The message links the new Collection Run.
  Open it once it shows Completed. Expect the table above; counts for drafts created, skipped do-not-contact (1),
  skipped no email (1), skipped disabled (1).
- **TC-011** Open C1's draft. The row for INV of Alpha Traders shows 10 days overdue, 50,000.
- **TC-012 to TC-014** Stages as in the table above.
- **TC-015 to TC-017** The Collection Run log has one line per skipped customer with the reason.
- **TC-018** See the note at the end: with the ticket's own matching rule (section 5), C7 at D+2 has reached the
  -3 Pre-due offset and gets a draft.
- **TC-019** Change C7's invoice due date to today + 3 is not possible on a submitted invoice; instead create a new
  invoice for Eta Supplies due in 3 days, cancel the old draft, run the scan. Expect a "Pre-due" draft.
- **TC-020** Run Scan Now again. Expect no new drafts; the run log says "Already drafted: <draft>" per customer.
- **TC-021 / TC-022** Covered by unit tests (`test_aging.py`: stage not repeated, stage progression) because they need
  the date to move. To check by hand: `bench --site duenudge.test execute due_nudge.aging.run_scan --kwargs "{'as_of': '<date>'}"`.
- **TC-023 / TC-024** Cancel one of Theta Co's invoices and make a credit note against another; pay a third in full.
  Run the scan after cancelling C8's draft. Expect none of the three in the new draft.
- **TC-025** Turn the kill switch on, Run Scan Now. Expect the run Completed with the note "Kill switch is on: drafts are created
  but nothing is sent until it is off", and drafts created. Approve one and wait for the hourly send: it stays Approved with a waiting note.
- **TC-027** See "Performance" below.
- **TC-028** Drafts are per customer per company and currency; settings are global (SPEC section 15).

## C. Draft content

- **TC-030 / TC-031** Open C1's draft and compare with the Sales Invoice: number, due date, outstanding and total match.
- **TC-032** Change a rule's template to use `{{ foo }}`. Save is blocked. If a template is edited after the rule
  was saved, the scan logs an error for that customer and creates no draft.
- **TC-033** C2's draft lists both invoices; total 30,000.

## D. Approval workflow

- **TC-040** All new drafts are Pending Approval.
- **TC-041** As Executive, open C1's draft → Actions → Approve. Expect Approved, Approved By and Approved On set.
- **TC-042** C5's draft → Actions → Reject. A reason is required; it is stored on the draft. Status Cancelled.
- **TC-043** Pending Approval offers only Approve, Send Back and Reject (no way to Sent); a Sent draft offers no actions
  and is read-only, so it cannot go back to Approved.
- **TC-044** Edit C2's subject before approving. Save. The timeline shows the change and "Edited by hand" is ticked.
- **TC-045** Approved draft: subject and body are read-only; saving a change is blocked.
- **TC-046** Unit tests (`test_approval.py`).
- **TC-047** Set Default Mode to Autopilot and scan: drafts are still Pending Approval in Phase 1.
- **TC-048** Set Draft Expiry Days to 0 and wait for the hourly expiry job (or run
  `bench --site duenudge.test execute due_nudge.drafts.expire_stale_drafts`). Pending drafts become Expired.
- **TC-049** Approval Queue: Customer Group = Dealers shows C1, C2, C7 and C8. Add Min Amount 40,000: C1 and C8.
  Add Max Amount 100,000: C1. Stage = Final with no other filter: C2 and C8.
- Optional: Collection Settings → "Block approving your own edits". The Executive who edited C2 cannot approve it.

## E. Sending

Sending runs hourly. To run it at once: `bench --site duenudge.test execute due_nudge.sending.process_send_queue`.
Quiet hours are 21:00 to 08:00 site time and tomorrow is a holiday, so run these during the day.

- **TC-050** Approve C1, run the send job. Expect Sent, Dry Run ticked, payload preview stored; no row in `/app/email-queue`.
- **TC-051** Configure a real test mailbox as the default outgoing Email Account, give Alpha Traders' contact that
  mailbox's address, turn dry-run off, approve and send. Expect an Email Queue row, the email in the mailbox and the
  queue reference on the draft. Turn dry-run back on afterwards.
- **TC-052** Kill switch on, approve a draft, run send. Stays Approved with a waiting note. Kill switch off, run send: Sent.
- **TC-053** Approve C1, pay its invoice in full (Payment Entry), run send. Expect Cancelled, reason paid.
- **TC-054** Approve C5, record a part payment, run send. Expect Sent with the new outstanding in the body.
  If the body was edited by hand before approval, it goes back to Pending Approval instead.
- **TC-055** Approve C2, pay the 40-day invoice in full, run send. Expect Sent with the 3-day invoice only, total 20,000.
- **TC-056** Run send after 21:00 site time. Expect Approved with "Waiting: quiet hours". It sends after 08:00.
- **TC-057** Run send tomorrow (the holiday). Expect "Waiting: holiday"; sends the next working day.
- **TC-058** Approve two drafts for one customer (e.g. two companies). Only one sends that day.
- **TC-059** Approve C1, tick Do Not Contact on its profile, run send. Expect Cancelled with the reason.
- **TC-060** Unit test (`test_sending.py`, idempotent send). By hand: run the send command in two terminals at once.
- **TC-061** Dry-run off, break the outgoing account's SMTP server, send. Expect Failed with the error. As Manager, Retry.
- **TC-062** Approve C8, remove the email from Theta Co's contact, run send. Expect Failed, "no usable email".
- **TC-063** The default outgoing Email Account, or the one chosen in Collection Settings, is used.

## F. Operations

- **TC-070** `/app/scheduled-job-type`: `due_nudge.aging.scheduled_scan` (daily), `due_nudge.sending.process_send_queue`,
  `due_nudge.drafts.expire_stale_drafts` and `due_nudge.sending.recover_stuck_sending` (hourly).
- **TC-071** As Manager, Run Scan Now returns a link to a Queued Collection Run. As Executive, the button is not shown,
  and calling the method directly is refused.
- **TC-072** A Collection Run shows the counts, the per-customer log and the duration.
- **TC-073** The bulk scan runs in a worker; the browser stays usable.
- **TC-074** A sent draft's timeline shows creation, edits, workflow actions with user and time, and the send result.

## G. Regression and safety

- **TC-080** `git -C apps/frappe status` and `git -C apps/erpnext status`: clean.
- **TC-081** `git grep -niE "api[_-]?key|password|secret|token" -- ':!*.json'` in the app: no real values.
- **TC-082** `bench --site duenudge.test run-tests --app due_nudge`: all pass.
- **TC-083** `bench --site <fresh> uninstall-app due_nudge`, then install again. Behaviour as in the README's
  "Uninstalling" section.

## Performance (TC-027)

```bash
bench --site duenudge.test execute due_nudge.tests.ticket_data.create_bulk
```

adds 5,000 invoices over 500 customers. Then Run Scan Now, and read the duration on the Collection Run.
The recorded result is in `PHASE1_CHECK.md`.

## Note on TC-018

TC-018 expects no draft for C7 (due in 2 days). The ticket's matching rule in section 5 ("the latest
days_offset not later than the invoice's offset") matches R1 "Pre-due" (-3) for an invoice 2 days before
its due date, and that is what the app does, so a missed daily run never skips a stage. For TC-018 to
hold, C7's invoice should be due in 4 or more days. This needs the ticket owner's confirmation.
