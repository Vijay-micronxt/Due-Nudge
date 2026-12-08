# Phase 1 check against PHASE1_TICKET.md

Checked on 2026-12-08 against `main` (Frappe 15.130.0, ERPNext 15.128.0, dev bench).
Method: code review against each acceptance criterion and test case, plus these runs:

- Full suite: 87 tests, all pass (`bench --site duenudge.test run-tests --app due_nudge`).
- Fresh site (`dnfresh.test`): `install-app due_nudge` and `migrate` with no errors; roles, workflow,
  email template, report and three scheduled jobs present; settings defaults correct.
- `git status` of the bench's frappe and erpnext apps: clean.
- Secrets grep of the repo: none.

Legend: **Met** / **Partial** / **Gap** (missing, no decision needed) / **Decide** (ticket differs from what was built; needs the owner's call).

## Assumptions

| # | Status | Notes |
|---|---|---|
| A1 | Decide | One draft per customer; stage = most advanced. Built per customer **per company and currency**. Rows are every open instalment that is overdue or inside the earliest pre-due window, which equals "matches a rule" except when a customer group's own cadence starts later than its earliest invoice. Since the Payment Schedule change, rows are instalments, not whole invoices. |
| A2 | Met | Separate DocType, recorded in the Phase 1 plan. |
| A3 | Met | Dry run marks Sent with `is_dry_run` and stores the payload; no Email Queue row (tested). |
| A4 | Decide | Built: profile collections contact → customer primary contact → **Customer email field** fallback, plus **CC to profile "other contacts"** (CC on by default per row). The ticket says only the primary contact is used. |
| A5 | Met | v15 confirmed: Frappe 15.130.0, ERPNext 15.128.0. |

## Acceptance criteria

| AC | Status | Notes |
|---|---|---|
| AC-01 | Met | Verified on a fresh site and by test. |
| AC-02 | Partial | Template required, integer offset, channel Select: met. **Unique stage name per customer group is not enforced** (only group + offset + channel + priority uniqueness). |
| AC-03 | Partial | One profile per customer: met. Collections contact must belong to the customer, but **is not checked for an email address**. |
| AC-04 | Met | Submitted, outstanding > 0 (excludes cancelled and returns); disabled customers skipped. |
| AC-05 | Met | Days overdue from the due date using the site date. Now from the **instalment** due date (owner's request). The test site's timezone is ERPNext's test default (America/New_York); set Asia/Kolkata in System Settings on the pilot site. |
| AC-06 | Met | One open draft per customer (per company and currency); same-day re-run creates no duplicates (tested). |
| AC-07 | Met | Deduped by rule + trigger invoice + instalment due date; moves on only when a later rule's offset is reached (tested). |
| AC-08 | Gap | Do-not-contact and disabled: skipped with reason in the run log. **No usable email: a draft is still created** (with a warning) instead of being skipped. Disabled customers are counted under "skipped do-not-contact"; no separate counters for disabled or no-email. |
| AC-09 | Gap | **With the kill switch on, the scan is skipped entirely.** The ticket wants the scan to run and the run to note the kill switch; sending stays blocked (that part is met). |
| AC-10 | Met | All listed fields stored. |
| AC-11 | Met | Email Templates; numbers injected from data. |
| AC-12 | Met | Precedence unit-tested. |
| AC-13 | Met | New drafts Pending Approval; sender requires Approved. |
| AC-14 | Decide | Illegal transitions are blocked by the workflow. Extra transitions beyond the ticket's list: Pending → Draft ("Send Back"), Draft → Cancelled, Failed → Approved ("Retry", Manager; TC-061 needs it), Failed → Cancelled, and a system Approved → Pending Approval when balances change (see AC-18). |
| AC-15 | Met | Edits allowed before approval and blocked after; version history (tested). |
| AC-16 | Gap | Approver and time: met; Executive can approve: met. **No reject reason** (Cancel has no reason prompt). **No "block approving your own edits" option.** |
| AC-17 | Met | All guards; blocked drafts stay Approved with a "Waiting: …" note; do-not-contact cancels. |
| AC-18 | Decide | Paid lines are dropped and partials refreshed, and the draft is cancelled when nothing remains: met. **Built: after a balance change the draft returns to Pending Approval. The ticket (TC-054, TC-055) expects it to send with the refreshed amounts.** |
| AC-19 | Met | Tested. |
| AC-20 | Met | Queued via Email Queue with the configured account; queue reference and time stored; failure → Failed with error (tested). |
| AC-21 | Partial | The draft row is locked (`SELECT … FOR UPDATE`) and the status re-checked, so a second job finds it Sent and skips. **Not covered by a test.** A crash between Sending and Sent leaves the draft in Sending with no recovery. |
| AC-22 | Met | Daily scan, hourly send and expiry; manual scan enqueued. |
| AC-23 | Partial | Manager-only: met (server-side). **The button does not return a Collection Run link** (the run is created inside the background job). The button is visible to Executives (blocked on click). |
| AC-24 | Partial | Shows customer, stage, total, max days overdue, mode, reasons; filters: status, company, customer, stage. **No customer-group or amount filters** (TC-049). |
| AC-25 | Met | Verified on a fresh site. |
| AC-26 | Met | Grep clean; tests generate their own data. |
| AC-27 | Partial | All listed areas are tested except send idempotency (see AC-21). |
| AC-28 | Met | Bench frappe and erpnext checkouts clean. |

## Test cases

P1 cases not fully met: **TC-016** (no-email customer still drafted), **TC-025** (kill switch skips the scan), **TC-042** (no reject reason), **TC-054 / TC-055** (re-approval instead of sending), **TC-060** (idempotency untested), **TC-071** (no run link; button visible to Executive), **TC-005** duplicate stage-name rule (P2).

Other cases needing work: TC-027 performance (not measured), TC-028 multi-company (decision documented, not tested), TC-032 (**a misspelled template variable is sent as literal `{{ … }}` text**; confirmed), TC-049 (filters), TC-062 (**recipients are fixed at draft time; removing the contact's email after approval still sends to the old address**), TC-083 (uninstall leaves roles, workflow and the email template; not documented).

Manual / UI cases (TC-003, TC-004, TC-041 to TC-045, TC-051 real mailbox, TC-056 and TC-057 over real time, TC-074) are supported by the code and partly by tests, but have not been run by hand in a browser.

## Definition of done: open items

- Test data generator for section 7 (C1 to C8, Indian company in INR, Asia/Kolkata, Retail and Dealers groups, rules R1 to R5 plus "Retail Overdue 10").
- Manual test steps written in `docs/`.
- Decisions for A1 to A5 written into `docs/SPEC.md`.
- Demo to the ticket owner.

## Proposed fixes (no decision needed)

1. Rule: unique stage name per customer group (AC-02).
2. Profile: collections contact must have an email (AC-03).
3. Scan: skip customers with no usable email, with the reason; separate counters for disabled and no-email (AC-08).
4. Kill switch: scan runs and notes it in the run; sending stays blocked (AC-09).
5. "Reject" action that requires a reason, stored on the draft (AC-16).
6. Setting "Block approving your own edits", off by default (AC-16).
7. Idempotency test; recover drafts stuck in Sending (AC-21).
8. "Run scan now" creates the run first and returns its link; button hidden for Executives (AC-23).
9. Approval Queue filters for customer group and minimum / maximum amount (AC-24).
10. Reject Email Templates that use unknown variables, at template check and before drafting (TC-032).
11. Re-check the customer still has a usable email at send time (TC-062).
12. Document uninstall behaviour (TC-083).
13. Test data generator, manual test steps and the performance run (TC-027).

## Decisions needed

- **D1 (AC-18, TC-054/055):** after a balance change, send with refreshed amounts (ticket) or re-approve (built)? Recommendation: send automatically when the message was not edited by hand, and re-approve only when it was, because an edited message cannot be safely re-rendered.
- **D2 (A4):** keep the CC to other contacts and the Customer email-field fallback, or use only the collections contact / primary contact? Recommendation: follow the ticket (primary only) and make CC an opt-in per profile.
- **D3 (AC-14):** keep the extra transitions "Send Back" (Pending → Draft) and "Retry" (Failed → Approved, Manager)? Recommendation: keep both; Retry is needed for TC-061.
- **D4 (A1, AC-05):** update the ticket wording to "instalments" and to one draft per customer per company and currency.

## Update after fixes (2026-12-08)

The owner chose the recommendations on D1 to D4, and all 13 proposed fixes are done.
Full suite: **115 tests, all pass**. Decisions are recorded in `docs/SPEC.md` section 15.

| Item | Resolution |
|---|---|
| A1 / D4 | Ticket wording updated (A1, AC-05, AC-06 in `PHASE1_TICKET.md` and `ALL_TICKETS.md`): instalments; one draft per customer per company and currency. |
| A4 / D2 | To: collections contact, else primary contact. No Customer email-field fallback. CC only for profile contacts with "CC on email" ticked (off by default). |
| D1 | At send time: unedited drafts are re-rendered with the new balances and sent; hand-edited drafts go back to Pending Approval. Drafts track "Edited by hand". |
| D3 | Send Back and Retry kept. |
| AC-02 / TC-005 | Stage name unique per customer group (or among global rules). |
| AC-03 | The collections contact must have an email. |
| AC-08 / TC-016 | No usable email: skipped with the reason, no draft. Separate counters for disabled and no-email customers. |
| AC-09 / TC-025 | Kill switch on: the scan runs, the run records it and notes it; sending stays blocked. |
| AC-14 / AC-16 / TC-042 | Pending Approval → Reject (reason required); Approved → Cancel (reason required). Reason, cancelled by and on are stored. Existing sites get the workflow change on migrate. |
| AC-16 | New setting "Block approving your own edits" (off by default). |
| AC-21 / TC-060 | Idempotent send tested. Hourly job settles drafts stuck in Sending (Sent if an Email Queue row exists, else Failed). |
| AC-23 / TC-071 | Run Scan Now creates a Queued Collection Run and links it; Manager only, button hidden for Executives. |
| AC-24 / TC-049 | Approval Queue filters: customer group (with sub-groups), minimum and maximum amount; Customer Group column. |
| TC-032 | Templates with unknown variables are rejected on the rule and before a draft is rendered (the customer is logged as an error). |
| TC-062 | Recipients are re-read at send time; no usable email → Failed with the reason. |
| TC-083 | Uninstall behaviour documented in the README. |
| DoD | Test data generator (`due_nudge/tests/ticket_data.py`), manual steps (`PHASE1_TEST_STEPS.md`), decisions in the spec. |

### Scan of the ticket data

`ticket_data.create` then a scan, as of 2026-12-08:

| Customer | Result |
|---|---|
| C1 Alpha Traders | "Overdue 7", 50,000 |
| C2 Beta Stores | "Final", 2 rows, 30,000 |
| C3 Gamma Retail | skipped: do not contact |
| C4 Delta Corp | skipped: no usable email |
| C5 Epsilon Mart | "Retail Overdue 10", 30,000 |
| C6 Zeta Agency | skipped: disabled |
| C7 Eta Supplies | no draft (due in 5 days, before the -3 offset) |
| C8 Theta Co | "Final", 30 rows, 138,750 |

### Still open

- **TC-027 performance (P2): deferred** at the owner's request. The test site has 596 of the 5,000 bulk
  invoices; `ticket_data.create_bulk` resumes from there when the run is picked up again.

- TC-018 resolved: the owner moved C7's invoice to D+5 in section 7, so TC-010 and TC-018 hold with the
  section 5 matching rule.

- Indian GST defaults: the dev bench has no India Compliance app, so the demo company is India / INR
  without GST setup. Collections do not depend on it.
- Site timezone: set Asia/Kolkata on the pilot site (the test site uses ERPNext's test default).
- Manual browser cases and the demo to the ticket owner (steps in `PHASE1_TEST_STEPS.md`).

## Rework after the external review (2026-12-08)

Source: `docs/PHASE1_FIXES_PROMPT.md`. Each item was first reproduced with a failing test
(`due_nudge/tests/test_review_repro.py`, marked expected-failure), then fixed; the marker was removed
once the fix passed. Decisions D-1 to D-6 and the design choices are in `docs/SPEC.md` section 16.
Full suite after the rework: **191 tests, OK** on the dev site `duenudge.test` (with the ticket data) and on a
new site `dnci.test`; ruff check and format clean.
**Phase 1 is not signed off**: that is for the ticket owner after retest.

| To-Do | Fix | Tests |
|---|---|---|
| 1, 2, 3, 11, 12, D-1, D-2 | New Collection Reminder DocType: one record per instalment, stage and channel with a unique key. The scan stages each instalment and skips those already reminded (Pending, Failed, Rejected, real Sent). Dry-run sends never block (D-1); rejected drafts are not recreated for the same stage (D-2). Pre-send refresh re-picks the stage from the instalments still due. Patch backfills records for existing drafts. | repro 01, 02, 03, 11, 12; `test_collection_reminder.py` |
| D-3 | General rules apply to every customer; a group rule replaces one only with the same stage name or offset. | repro D-3; `test_rules.py` |
| 4, D-5 | Credits on account from the Payment Ledger reduce the amount chased (credit note to its invoice first, then oldest first); ledger amount, credit and net on each line; "Less" row in the email; re-read at send time. | repro 04 ×2; `test_credits.py` |
| 5 | Profile found by its customer link and renamed with the Customer; merge keeps do-not-contact; patch for profiles left behind. | repro 05; `test_customer_rename.py` |
| 6 | Draft stays Sending until the Email Queue row is Sent; Error/Expired or unsubscribed → Failed; hourly `reconcile_email_status` replaces `recover_stuck_sending`; Sending counts toward the cap. | repro 06; `test_sending.py` (TC-061 simulated) |
| 7 | Recipients re-read at send time unless edited by hand; addresses used stored in *Sent To*. | repro 07; `test_sending.py` |
| 8 | Sent drafts cannot be saved or deleted by anyone; Manager delete permission removed. | repro 08 ×2; `test_collection_draft.py` |
| 9 | Edit and approve in one save blocked when "Block approving your own edits" is on; To/CC count as edits. | repro 09; `test_collection_draft.py` |
| D-6 | Setting "Collections Executives Can Approve" (on by default); P6-TC-04 and AC-6.16 reworded to use it. | repro D-6; `test_collection_draft.py`, `test_install.py` |
| 10 | Send locks the customer row (before the draft) and counts with a locking read; scan supersede re-checks under a row lock; unique key stops duplicate drafts. | `test_concurrency.py`: 4 scenarios × 5 runs in real threads |
| 16 | Scan commits per customer, so the naming-series lock is short. | `test_concurrency.py` (fails with a lock wait timeout without the fix) |
| 37 | Daily scan in `daily_long`; hourly send stops after 200 drafts or 4 minutes. | repro 37; `test_sending.py` |
| 39 | A deferred send only notes its reason on a draft that is still Approved (row lock). | repro 39 |
| 44 | Quiet hours 20:00–09:00 on install; patch repairs zero-length windows (seen on `dnfresh.test`). | `test_install.py`; fresh site `dnci.test` |
| 13 | Rule field renamed `applies_to_group` (ERPNext no longer fills a default group); top group = general; patch. | repro 13; `test_collection_rule.py` |
| 14 | Collections roles read Customer, Customer Group, Holiday List, Sales Invoice, Contact (install + one-time patch); Executive creates profiles. | repro 14 |
| 15 | Workflow sync adds only rows never installed on the site. | repro 15; `test_install.py` |
| 17 | StrictUndefined rendering and a trial render at template check; errors go to the run log. | repro 17; `test_drafts.py` |
| 38 | List action "Reject / Cancel with reason" and `reject_drafts()`. The repro test was changed to call `reject_drafts`: Frappe's built-in bulk workflow action cannot ask for a reason, so it still refuses a rejection without one (with a message pointing to the new action). | repro 38; `test_collection_draft.py` |
| 40 | Amount limits per currency (table); no row → manual approval; patch moves old values to the default company's currency. | repro 40; `test_approval.py` |
| 41 | GitHub Actions: ruff and the full suite on MariaDB and Redis. | see below |
| 36 | Not changed (report only), see below. | — |

### Scan of the ticket data after the rework

`ticket_data.create`, then a scan from a clean slate (inside a rolled-back transaction), as of 2026-12-08:

| Customer | Result |
|---|---|
| C1 Alpha Traders | "Overdue 7", 50,000 |
| C2 Beta Stores | "Final", 2 rows, 30,000 |
| C3 Gamma Retail | skipped: do not contact |
| C4 Delta Corp | skipped: no usable email |
| C5 Epsilon Mart | **"Overdue 15"**, 30,000 (was "Retail Overdue 10"; D-3) |
| C6 Zeta Agency | skipped: disabled |
| C7 Eta Supplies | no draft (due in 5 days) |
| C8 Theta Co | "Final", 30 rows, 138,750 |
| RV1 Iota Wholesale | "Final", 3 rows, 41,000 |
| RV2 Kappa Retail Hub | "Overdue 7": 25,000 less credit note 10,000 = 15,000 |
| RV3 Lambda Distributors | "Overdue 7": advance 10,000 clears the 8,000 invoice and 2,000 of the 12,000 one; 1 row, 10,000 |
| RV4 Mu Enterprises (Renamed) | skipped: do not contact (kept through the rename) |

### Not fixed, or needs a decision

- **To-Do 36 (report only):** the GitHub repository is **public** and has **no license file**. `hooks.py` says
  `app_license = "custom"` and the Python file headers point to a `license.txt` that does not exist. Decisions
  needed: keep the repository public or make it private; which license (proprietary "all rights reserved", or an
  open-source one such as MIT or GPL-3.0); then add `license.txt`, and set `license` in `pyproject.toml`.
- **CI (To-Do 41):** the workflow has not run on GitHub from here. Its steps were run by hand on a new site,
  `dnci.test`: `new-site` with ERPNext and Due Nudge, `due_nudge.tests.setup.before_tests`, then the full suite:
  **191 tests, OK**. The same new site also showed quiet hours 20:00 to 09:00 right after install (To-Do 44).
- **Minimum Outstanding** is still a single amount with no currency (the review named only the high-value
  threshold and auto-send maximum). On a multi-currency site it compares amounts in different currencies.
  Proposal: move it into the per-currency rows too.
- **Existing rules after To-Do 13:** on sites where ERPNext filled a rule's group with the user's default group,
  the patch cannot tell that apart from a group chosen on purpose; only the top group is cleared. Check rules with
  a group on existing sites.
- **Credits in another currency (D-5):** credits are applied only where the receivable account currency is the
  invoice currency; a USD invoice booked to an INR receivable account is chased at its ledger amount.
- Earlier open items (TC-027 performance deferred, site timezone, manual browser cases) are unchanged.
