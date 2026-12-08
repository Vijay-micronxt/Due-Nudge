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

This creates the section 7 data: company "Due Nudge Demo Pvt Ltd" (INR), customers C1 to C8 and the
review scenarios RV1 to RV4 (see below),
rules R1 to R5 plus "Retail Overdue 10", a holiday tomorrow, and settings in Manual mode with
dry-run on, quiet hours 21:00 to 08:00 and a cap of 1 per customer per day. Rules that are not
in the ticket are disabled. Set the site timezone to Asia/Kolkata in System Settings for TC-026.

| Key | Customer | Expected after the first scan |
|---|---|---|
| C1 | Alpha Traders | draft "Overdue 7", 50,000 |
| C2 | Beta Stores | draft "Final", two rows (3 and 40 days), 30,000 |
| C3 | Gamma Retail | skipped: do not contact |
| C4 | Delta Corp | skipped: no usable email |
| C5 | Epsilon Mart | draft "Overdue 15", 30,000 (D-3: the Retail rule adds a step, it does not replace the general ones) |
| C6 | Zeta Agency | skipped: customer is disabled |
| C7 | Eta Supplies | no draft: due in 5 days, before the -3 Pre-due offset |
| C8 | Theta Co | draft "Final", 30 rows |
| RV1 | Iota Wholesale | draft "Final", 3 rows (45, 20 and 8 days), 41,000 |
| RV2 | Kappa Retail Hub | draft "Overdue 7": invoice 25,000, less credit note 10,000, total 15,000 |
| RV3 | Lambda Distributors | draft "Overdue 7": the advance of 10,000 clears the 25-day invoice (8,000) and 2,000 of the 10-day one; 1 row, 10,000 |
| RV4 | Mu Enterprises (Renamed) | skipped: do not contact (set before the customer was renamed) |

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
- **TC-018** C7 (due in 5 days) has no draft; the run log has no line for it, as no rule is reached yet.
- **TC-019** A submitted invoice's due date cannot be edited, so create a new invoice for Eta Supplies due in
  3 days and run the scan. Expect a "Pre-due" draft listing it (C7's D+5 invoice is not listed: it has not reached -3).
- **TC-020** Run Scan Now again. Expect no new drafts; the run log says "Already drafted: ..." (or "Already reminded: ..."
  for instalments already sent or rejected at their stage) per customer.
- **TC-021 / TC-022** Covered by unit tests (`test_aging.py`: stage not repeated, stage progression) because they need
  the date to move. To check by hand: `bench --site duenudge.test execute due_nudge.aging.run_scan --kwargs "{'as_of': '<date>'}"`.
- **TC-023 / TC-024** Cancel one of Theta Co's invoices and make a full credit note against another; pay a third in full.
  Expect none of the three in the next draft. A part credit note or an unallocated payment reduces the amounts instead
  (RV2, RV3). Note that cancelling C8's draft by hand rejects it: its instalments are not drafted again at the same stage (D-2).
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
  The next scan does not draft C5 again at "Overdue 15" (D-2).
  Bulk: in the Collection Draft list tick two drafts → Actions → **Reject / Cancel with reason**. One reason, both Cancelled.
- **TC-043** Pending Approval offers only Approve, Send Back and Reject (no way to Sent); a Sent draft offers no actions
  and is read-only, so it cannot go back to Approved.
- **TC-044** Edit C2's subject before approving. Save. The timeline shows the change and "Edited by hand" is ticked.
- **TC-045** Approved draft: subject and body are read-only; saving a change is blocked.
- **TC-046** Unit tests (`test_approval.py`).
- **TC-047** Set Default Mode to Autopilot and scan: drafts are still Pending Approval in Phase 1.
- **TC-048** Set Draft Expiry Days to 1 (0 turns expiry off). Drafts created more than a day ago become Expired at
  the hourly expiry job (or run `bench --site duenudge.test execute due_nudge.drafts.expire_stale_drafts`).
- **TC-049** Approval Queue: Customer Group = Dealers shows C1, C2, C8 and RV1 to RV3. Add Min Outstanding 40,000:
  C1, C8 and RV1. Add Max Outstanding 100,000: C1 and RV1. Stage = Final with no other filter: C2, C8 and RV1.
- Optional: Collection Settings → "Block approving your own edits". The Executive who edited C2 (subject, body,
  To or CC) cannot approve it, also not in the same save.
- Collection Settings → untick "Collections Executives Can Approve". The Executive can no longer approve; the
  Manager can (D-6, used by P6-TC-04).

## E. Sending

Sending runs hourly. To run it at once: `bench --site duenudge.test execute due_nudge.sending.process_send_queue`.
Quiet hours are 21:00 to 08:00 site time and tomorrow is a holiday, so run these during the day.

- **TC-050** Approve C1, run the send job. Expect Sent, Dry Run ticked, payload preview stored; no row in `/app/email-queue`.
- **TC-051** Configure a real test mailbox as the default outgoing Email Account, give Alpha Traders' contact that
  mailbox's address, turn dry-run off, approve and send. Expect an Email Queue row and the draft in **Sending** with the
  queue reference. Once the email queue has sent it, run
  `bench --site duenudge.test execute due_nudge.sending.reconcile_email_status` (hourly by itself): the draft is Sent,
  and the email is in the mailbox. Turn dry-run back on afterwards.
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
- **TC-061** Dry-run off, break the outgoing account's SMTP server, send. The draft stays Sending while Frappe retries.
  When the Email Queue row shows Error, run the reconcile command above: the draft is Failed with the mail error.
  As Manager, Retry.
- **TC-062** Approve C8, remove the email from Theta Co's contact, run send. Expect Failed, "no usable email".
  Change the contact's email instead: the message goes to the new address (see *Sent To* on the draft), unless
  someone edited To or CC on the draft by hand.
- **TC-063** The default outgoing Email Account, or the one chosen in Collection Settings, is used.

## F. Operations

- **TC-070** `/app/scheduled-job-type`: `due_nudge.aging.scheduled_scan` (daily long), `due_nudge.sending.process_send_queue`,
  `due_nudge.drafts.expire_stale_drafts` and `due_nudge.sending.reconcile_email_status` (hourly).
- **TC-071** As Manager, Run Scan Now returns a link to a Queued Collection Run. As Executive, the button is not shown,
  and calling the method directly is refused.
- **TC-072** A Collection Run shows the counts, the per-customer log and the duration.
- **TC-073** The bulk scan runs in a worker; the browser stays usable.
- **TC-074** A sent draft's timeline shows creation, edits, workflow actions with user and time, and the send result.

## H. Checks from the external review

Each item has unit tests; these steps show the same in the browser.

- **Sent is a record (To-Do 8):** open a Sent draft as Manager: no Delete, and saving any change is refused.
- **Credits (To-Do 4):** RV2 and RV3 drafts show the *Credit Applied* column and the email's "Less" line.
- **Rename (To-Do 5):** RV4 was renamed after do-not-contact was set; it is still skipped, and Customer →
  Collections → Collection Profile opens its profile.
- **Amount limits per currency (To-Do 40):** Collection Settings → Amount Limits by Currency: add INR with a High
  Value Threshold of 40,000. The next C1 draft shows "above the high-value threshold" in Approval Reasons.
- **Minimum outstanding per currency:** on the INR row set Minimum Outstanding above C1's total and run the scan:
  the run log shows C1 as "Below minimum outstanding (INR …)". Customers in a currency without a row are not
  skipped for their amount. Set it back to 0 afterwards.
- **Quiet hours on a new site (To-Do 44):** after `install-app due_nudge` on a fresh site, Collection Settings shows
  quiet hours 20:00 to 09:00.
- **Workflow changes stay (To-Do 15):** remove the Executive's Approve transition from the "Collection Draft Approval"
  workflow, run `bench --site duenudge.test migrate`: it is not added back.
- **Roles can read ERPNext records (To-Do 14):** log in as a user with only Collections Executive: customers,
  invoices and contacts open read-only, and a Customer Collection Profile can be created.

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
