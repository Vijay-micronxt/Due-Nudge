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
| C7 Eta Supplies | "Pre-due", 12,000 |
| C8 Theta Co | "Final", 30 rows, 138,750 |

### Still open

- **TC-018 conflicts with the ticket's own matching rule.** C7 is due in 2 days; section 5 says the rule
  with the latest offset not later than the invoice's offset matches, which is R1 "Pre-due" (-3). The app
  follows section 5, so C7 gets a draft and TC-010's "C7 skipped" does not hold. Recommendation: change
  C7's invoice to D+5 in section 7 (then TC-010 and TC-018 hold and TC-019 still tests the -3 boundary).
  Needs the ticket owner's call.
- Indian GST defaults: the dev bench has no India Compliance app, so the demo company is India / INR
  without GST setup. Collections do not depend on it.
- Site timezone: set Asia/Kolkata on the pilot site (the test site uses ERPNext's test default).
- Manual browser cases and the demo to the ticket owner (steps in `PHASE1_TEST_STEPS.md`).
