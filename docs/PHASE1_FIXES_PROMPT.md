# Phase 1 rework — fixes from the external review (prompt for Claude Code)

Paste this into Claude Code: "Read CLAUDE.md, docs/SPEC.md and docs/PHASE1_FIXES_PROMPT.md and follow it."

---

We are reworking Phase 1 only. An external review (8 Dec 2026, repo commit 949be33) found that Phase 1 passes the single-invoice ticket tests but breaks with several invoices, overlapping jobs, credit notes and failed emails. Do not start Phase 2.

Override for now: nothing is live, so work directly on `main`, commit and push in small logical steps. Every other rule in `CLAUDE.md` still applies.

## How to work

1. The review tested Frappe 15.84.0 / ERPNext 15.90.1. Our dev bench is on newer versions. For each item below, first reproduce the problem on our bench with a failing test (or a script if a test is not possible). If something does not reproduce, say so and skip the fix, with a note.
2. Show me a short plan before coding. It must include the reminder-record design (section A). Wait for my OK.
3. Then fix item by item. Every fix gets a regression test that fails before and passes after. Keep tests multi-invoice and multi-job where the bug needs it.
4. At the end: run the full suite, update `docs/tickets/PHASE1_CHECK.md` and `docs/SPEC.md` (decisions), and give me a summary with the items you did not fix and why.

## Decisions (use these)

- D-1 Dry-run does not count as sent. After dry-run ends, customers still get the real reminder for each stage.
- D-2 A rejected draft is not recreated by the next scan for the same stage. The customer is picked up again at the next stage.
- D-3 General rules still apply to customer groups that have their own rules. A group rule overrides a general rule only for the same stage or the same days offset.
- D-4 TC-010/TC-018 use C7 due in 5 days (already in the repo data). Fix the ticket text if it still says 2.
- D-5 Credit notes and advance payments reduce the amount we chase.
- D-6 A Collections Executive can approve by default. Add a setting to turn that off. Make sure Phase 1 and later phases do not disagree on this.

## A. Reminder record (fixes To-Do 1, 2, 3, 11, 12 together)

Today duplicates are decided by rule + the customer's oldest ("trigger") invoice. That is the root of five bugs. Replace it with a record per instalment and stage:

- One record per (company, customer, sales invoice, instalment due date, stage, channel), with status (Pending, Sent, Failed, Cancelled, Rejected) and a flag `is_dry_run`.
- A line is skipped only if a record for the same instalment and stage exists that is Sent (real), Pending, or Failed-but-retryable, or Rejected (D-2). Dry-run records never block (D-1).
- Reminder state is tracked per invoice instalment, not per customer's oldest invoice.
- Add a database unique key (or equivalent lock) so two overlapping scans cannot create the same record.
- Propose the exact structure in your plan (new DocType vs child rows on Collection Draft) before building.

Tests: customer with an old invoice at Final plus a new 500,000 invoice reaching 60 days gets a reminder (To-Do 1); invoices A and B in one "Overdue 7" draft, A paid, next day B is not reminded again at "Overdue 7" (To-Do 2); failed email followed by a scan does not create a second draft (To-Do 3); Final sent in dry-run, dry-run off, real Final is still created (To-Do 11).

## B. Fix first

- To-Do 4 Settled money: compute the amount to chase the way ERPNext's Accounts Receivable report does (Payment Ledger), so credit notes and unlinked advance payments are subtracted. Test: invoice of 1,000 fully returned by a credit note is not chased; an unlinked advance reduces the amount. This also helps Phase 6 totals match the AR report.
- To-Do 5 Rename: the do-not-contact setting must survive a Customer rename. The profile must follow the Customer's name. Test: rename a do-not-contact customer, scan, no draft.
- To-Do 6 Email result: do not show Sent just because the email was queued. Keep the draft in Sending until the Email Queue row is Sent. If the row ends in Error or Expired, or the recipient is unsubscribed, set the draft Failed with the reason. An hourly job reconciles. Test with a simulated mail failure (TC-061).
- To-Do 7 Current recipient: re-read the recipient at send time and store the address actually used on the draft. Test: contact email changed after approval, message goes to the new address.
- To-Do 8 Sent drafts are records: after Sent, no field can be changed by any role through the server, and no one can delete a Sent draft (remove delete permission for Managers). Test with API-level saves and deletes.
- To-Do 9 Server-side approval checks: with "Block approving your own edits" on, a user who changed the recipient or body cannot approve in the same save. Enforce on the server, and track recipient changes as edits too.
- To-Do 10 Overlapping jobs: two sends running together must respect the daily cap of 1 (use a row lock or atomic counter); two scans together must not create duplicate drafts (see section A key); a long scan must never mark a Sent draft as Expired. Tests must run the jobs concurrently (threads or processes), repeat several times.
- To-Do 44 Quiet hours default: set 20:00 to 09:00 on install (Frappe ignores fixed Time defaults; set them in `install.py`). Test a fresh install: a send at 22:00 and at 02:00 is blocked.

## C. Before real customers

- To-Do 12 After a refresh (oldest invoice paid before sending), re-pick the stage from the remaining lines. Test: 40-day invoice paid, 3-day invoice remains, message is not "Final".
- To-Do 13 A rule with a blank customer group applies to all customers; do not let ERPNext fill the default group.
- To-Do 14 Permissions: the Collections roles must be able to read Customer, Customer Group, Holiday List, Sales Invoice and Contact; Executive must be able to create and edit a Customer Collection Profile. Test as a user with only the role.
- To-Do 15 Do not reset approval roles on update: `sync_workflow_rows` must not give approval back to Executives after a client removed it. Only add new transitions.
- To-Do 16 Save the scan in small steps (commit per customer). Avoid holding the naming-series lock for the whole scan; consider hash naming for drafts. Test that another document using the same numbering can save while a scan runs.
- To-Do 17 Template errors: a wrong field inside the invoice list loop must be an error at template check and before drafting (use strict undefined handling), never literal `{{ ... }}` text in an email. Record the error on the run, not on a sent message.
- To-Do 37 Run the daily scan in the long-job queue (`daily_long`) so ERPNext does not stop it after 5 minutes. Keep the hourly send job short.
- To-Do 38 Allow bulk reject from the list view with one reason for all selected drafts (fix `before_workflow_action`).
- To-Do 39 A send job that runs again while the kill switch is on must not change the note on a Sent draft.
- To-Do 40 Amount limits (high-value threshold and auto-send maximum) per currency; add a currency to the settings rows or convert, and document the choice.
- To-Do 41 Add GitHub Actions to run the test suite on every push (use Frappe's standard CI pattern: MariaDB and Redis, `bench run-tests --app due_nudge`).
- To-Do 36 Repo is public with no license. Do not change visibility; just tell me and list what would need a decision.

## D. Test data and testing

- Extend `due_nudge/tests/ticket_data.py` with multi-invoice customers, a customer with a credit note, a customer with an unlinked advance, and a rename scenario.
- TC-051 (real mailbox) and the browser-only cases stay manual; keep them in `docs/tickets/PHASE1_TEST_STEPS.md`.
- Do not mark Phase 1 as signed off. Leave that to the ticket owner after retest.

## Out of scope for this task

Everything from Phases 2 to 6. Notes for later phases from the review (WhatsApp, payment links, AI, kill-switch resume) will be added to those tickets separately.
