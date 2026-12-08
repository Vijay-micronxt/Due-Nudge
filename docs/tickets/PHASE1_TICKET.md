# TICKET: Due Nudge Phase 1 — Foundation (manual mode, email, dry-run)

Repo: https://github.com/Vijay-micronxt/Due-Nudge (work on `main` for now; nothing is live)
Read first: `CLAUDE.md`, `docs/SPEC.md`, `docs/PHASE1_PROMPT.md`
Target: Frappe/ERPNext v15, dev bench and test site only. Never run against production or client sites.
Owner tasks: (1) Review spec and this ticket, (2) Implement, (3) Test and sign off.

## 1. Summary

Build the foundation of Due Nudge: configuration, collection rules, customer profile, the daily aging scan, draft creation, a manual approval workflow, and email sending through the Frappe email queue. Sending is in dry-run by default. No WhatsApp, no AI, no payment links, no Promise to Pay, no Disputes, no Semi-auto/Autopilot.

Business value: a collections executive gets a daily, prioritised queue of ready-to-approve reminders per customer, instead of working from the Accounts Receivable report and emailing by hand. Safe by design: nothing sends unless dry-run is off, the kill switch is off, and a human approved the draft.

## 2. Actors

- **Collections Manager:** configures settings and rules, approves drafts, runs scans.
- **Collections Executive:** reviews, edits, approves or rejects drafts.
- **System (scheduler):** runs the daily scan, sends approved drafts.
- **Customer:** receives the email reminder (in dry-run, nothing is sent).

## 3. Scope

In scope: Collection Settings, Collection Rule, Customer Collection Profile, Collection Draft (+ child table, + workflow), Collection Run, roles/permissions, aging scan, rule matching, approval resolution (Manual default, structure for later modes), email sending with guardrails, scheduler entry, "Run scan now" button, approval-queue list view/report, unit tests.

Out of scope (later phases): WhatsApp, AI wording/classification, payment links, Promise to Pay, Disputes, Semi-auto/Autopilot, dashboards, regional languages, Tally.

## 4. Assumptions to confirm before building (ask the ticket owner)

- A1: One draft per customer per company and currency per scan. Its stage is the most advanced stage matched by any of the customer's open instalments, and it lists all of that customer's instalments that currently match a rule (each row keeps its own invoice, due date, days-overdue and outstanding). An instalment is a Payment Schedule row of the Sales Invoice; an invoice with no schedule counts as one instalment due on its due date.
- A2: Customer Collection Profile is a separate DocType unless the implementer shows a strong reason for custom fields on Customer (decide and record).
- A3: In dry-run, a draft that reaches the send step is marked Sent with a dry-run flag and a stored payload preview. No Email Queue record is created.
- A4: Only the invoice's primary customer contact is used for email: first the profile's collections contact, then the customer's primary contact.
- A5: Frappe/ERPNext v15 installed on the bench; confirm version and report if it differs.

## 5. Use cases

**UC-01 Configure Collection Settings**
Actor: Collections Manager. Pre: role assigned.
Flow: opens Collection Settings, sets default mode (Manual), dry-run (on), kill switch (off), quiet hours, holiday list, daily cap per customer, high-value threshold, default email account; saves.
Result: settings stored and used by scan and sending. Defaults on a fresh install: enabled off, dry-run on, mode Manual.

**UC-02 Define Collection Rules**
Actor: Collections Manager.
Flow: creates rules such as "Friendly reminder" (-3 days), "Due today" (0), "Overdue 7" (+7), "Overdue 15" (+15), "Final notice" (+30), each with channel Email, email template, optional customer group, priority, approval mode override and amount threshold; enables or disables rules.
Result: rules drive which stage a customer is in.

**UC-03 Maintain customer collection profile**
Actor: Collections Manager / Executive.
Flow: opens a customer's profile, sets preferred channel (Email in Phase 1), collections contact, tone, do-not-contact, approval mode override, notes.
Result: scan respects the profile.

**UC-04 Daily aging scan creates drafts**
Actor: System (daily), or Manager via "Run scan now".
Flow: scan reads submitted, unpaid Sales Invoices; computes days overdue and outstanding; groups per customer; skips customers that are do-not-contact, have no usable email, or are disabled; matches rules; creates one Collection Draft per customer (assumption A1) with the invoice rows; writes a Collection Run record with counts and skip reasons.
Result: new drafts in Draft or Pending Approval, according to approval resolution.

**UC-05 Rule matching**
Actor: System.
Flow: for each invoice, find the rule whose days_offset is the latest one not later than the invoice's days-overdue offset; a customer group's rules are added to the general rules and replace a general rule only when they have the same stage name or offset (D-3); higher priority wins ties; disabled rules ignored; an invoice already handled at that stage is not matched again.
Result: each invoice maps to at most one stage; no duplicate reminders for the same stage.

**UC-06 Approval resolution (Manual)**
Actor: System.
Flow: resolve mode by precedence Customer → Rule → Customer Group → Global; in Phase 1 every outcome is Pending Approval (Manual). Structure for Semi-auto/Autopilot and hard escalations exists but only Manual is active.
Result: draft is Pending Approval with the resolved mode recorded.

**UC-07 Review, edit, approve or reject a draft**
Actor: Collections Executive.
Flow: opens the Approval Queue, previews the email (subject, body, invoice table), edits subject/body if needed, approves or rejects (with reason).
Result: Approved drafts wait for sending; Rejected/Cancelled drafts never send. Edits and approver are recorded.

**UC-08 Send email via queue**
Actor: System.
Flow: a send job picks Approved drafts, checks kill switch, quiet hours, holiday, daily cap, do-not-contact and the pre-send balance check, then queues the email (or, in dry-run, stores the payload preview and marks the draft Sent with a dry-run flag).
Result: draft ends as Sent, Failed, Cancelled or stays Approved (deferred).

**UC-09 Pre-send balance check**
Actor: System.
Flow: right before sending, re-read each invoice's outstanding; drop invoices now fully paid; refresh outstanding for partially paid; if no invoices remain, cancel the draft with a reason.
Result: no paid invoice is ever chased.

**UC-10 Kill switch**
Actor: Collections Manager.
Flow: turns on the kill switch.
Result: nothing is sent (including already Approved drafts); scan can still create drafts but sending is blocked; turning it off resumes sending.

**UC-11 Run scan on demand**
Actor: Collections Manager.
Flow: clicks "Run scan now" on Collection Settings; a background job runs; a message shows the Collection Run link.
Result: same as UC-04.

**UC-12 Permissions**
Actor: any user.
Result: only Collections Manager edits settings and rules; Collections Executive can work drafts but not settings; other users have no access.

## 6. Acceptance criteria

Configuration
- AC-01 A fresh install has Collections Manager and Collections Executive roles, and Collection Settings defaults: enabled off, dry-run on, kill switch off, mode Manual.
- AC-02 Collection Rule enforces unique stage names per customer group, an integer days_offset (negative allowed), a required template for the channel, and a valid channel.
- AC-03 Customer Collection Profile enforces one profile per customer and a valid email contact when a collections contact is set.

Scan and drafts
- AC-04 The scan only considers submitted Sales Invoices with outstanding > 0, excluding cancelled invoices, returns/credit notes and invoices of disabled customers.
- AC-05 Days overdue is calculated from each instalment's due date (Payment Schedule; the invoice due date when there is no schedule), using the site timezone (Asia/Kolkata for this deployment).
- AC-06 The scan creates at most one open draft per customer per company and currency per run, and re-running the scan the same day creates no duplicates.
- AC-07 An instalment is never reminded twice at the same stage (even when its draft held other invoices, or an older invoice of the same customer is at a later stage); it moves to the next stage only when its days-overdue reaches that rule's offset. Dry-run reminders do not count; a rejected draft is not recreated for the same stage.
- AC-08 Customers with do-not-contact, no usable email address, or inactive status are skipped, and each skip is recorded with a reason in the Collection Run.
- AC-09 If kill switch is on, the scan still runs but the Collection Run notes it, and no draft is sent later.
- AC-10 A draft stores customer, stage, rule, channel, language, subject, body, invoice rows (invoice, due date, days overdue, outstanding at draft time), total outstanding and the resolved approval mode.
- AC-11 Email wording comes from Frappe Email Templates; amounts, invoice numbers and dates are inserted by code from ERPNext data.

Approval
- AC-12 Approval mode precedence is Customer → Rule → Customer Group → Global, covered by unit tests, even though only Manual is active in Phase 1.
- AC-13 Every new draft is Pending Approval; no draft can reach Sending without Approved.
- AC-14 The workflow allows only: Draft → Pending Approval → Approved → Sending → Sent / Failed; and Pending Approval/Approved → Cancelled; stale drafts → Expired. Illegal transitions are blocked.
- AC-15 Editing subject/body is allowed only before approval; edits are tracked in version history.
- AC-16 Approver, approval time and (for rejections) the reason are recorded. Collections Executive can approve by default, and a site setting can turn this off; a user cannot approve their own manual edits only if that option is enabled (default off). Both are enforced on the server, not only in the form.

Sending
- AC-17 Sending respects: kill switch, dry-run, quiet hours, holiday list, per-customer daily cap, do-not-contact. A blocked draft stays Approved with a note (deferral), except where the rule says cancel.
- AC-18 The pre-send balance check removes fully paid invoices, refreshes outstanding for partials, and cancels the draft if nothing remains.
- AC-19 In dry-run no Email Queue entry is created; the draft is marked Sent (dry run) with a payload preview.
- AC-20 With dry-run off, the email is queued through the Frappe Email Queue using the configured email account; the draft records provider/queue reference and sent time; failures set Failed with an error message.
- AC-21 Sending is idempotent: a draft is never sent twice, even if the send job runs twice or overlaps.

Operations
- AC-22 A scheduled job runs the scan daily (`hooks.py`); long work uses `frappe.enqueue`.
- AC-23 "Run scan now" works for Collections Manager only and returns a link to the Collection Run.
- AC-24 An Approval Queue list/report shows Pending Approval drafts with customer, stage, total outstanding, oldest invoice age, mode, and quick filters.
- AC-25 All DocTypes are exported as JSON in the app; the app installs with `bench install-app due_nudge` and migrates cleanly on a fresh site.
- AC-26 No secrets or real customer data are committed; test data is generated.

Quality
- AC-27 Unit tests cover aging, rule matching, approval resolution, workflow, pre-send check, quiet hours, caps, kill switch, dry-run and idempotency; all tests pass with `bench --site <test-site> run-tests --app due_nudge`.
- AC-28 No ERPNext/Frappe core files are modified.

## 7. Test data (set up on the test site)

Company with Indian GST defaults, today = D.

| Customer | Group | Notes | Invoices (due date, outstanding) |
|---|---|---|---|
| C1 Alpha Traders | Dealers | normal | INV-1: D-10, 50,000 |
| C2 Beta Stores | Dealers | two invoices, different ages | INV-2: D-3, 20,000; INV-3: D-40, 10,000 |
| C3 Gamma Retail | Retail | do-not-contact on | INV-4: D-15, 15,000 |
| C4 Delta Corp | Dealers | no email on any contact | INV-5: D-8, 8,000 |
| C5 Epsilon Mart | Retail | partial payment later | INV-6: D-20, 30,000 |
| C6 Zeta Agency | Dealers | disabled | INV-7: D-12, 5,000 |
| C7 Eta Supplies | Dealers | not yet due | INV-8: D+5, 12,000 |
| C8 Theta Co | Dealers | high volume case | 30 invoices spread across D-1 to D-90 |

Rules (generic group, Email channel): R1 "Pre-due" -3, R2 "Due" 0, R3 "Overdue 7" +7, R4 "Overdue 15" +15, R5 "Final" +30. One group-specific rule for Retail: "Retail Overdue 10" +10 (priority higher than R3 for Retail).
Settings: Manual, dry-run on, kill switch off, quiet hours 21:00-08:00, daily cap 1 per customer, holiday list with one holiday tomorrow.

## 8. Test cases

Priority: P1 must pass for sign-off; P2 should pass; P3 nice to have.

**A. Setup and permissions**

| ID | P | Scenario | Steps | Expected |
|---|---|---|---|---|
| TC-001 | P1 | Fresh install defaults | install app on a fresh site, open Collection Settings | enabled off, dry-run on, kill switch off, mode Manual |
| TC-002 | P1 | Roles exist | open Role list | Collections Manager, Collections Executive exist |
| TC-003 | P1 | Executive cannot edit settings | login as Executive, open settings | read-only or no access; save blocked |
| TC-004 | P1 | Unrelated user blocked | login as Sales User | no access to draft/queue/settings |
| TC-005 | P2 | Rule validation | create rule with missing template; duplicate stage name for same group | save blocked with clear error |
| TC-006 | P2 | One profile per customer | create second profile for C1 | blocked |
| TC-007 | P3 | Clean install/migrate | drop test site, reinstall app, migrate | no errors |

**B. Scan and aging**

| ID | P | Scenario | Steps | Expected |
|---|---|---|---|---|
| TC-010 | P1 | Basic scan | run scan | drafts for C1, C2, C5 (and C3/C4/C6/C7 skipped); Collection Run shows counts |
| TC-011 | P1 | Days overdue calculation | check INV-1 | 10 days overdue, outstanding 50,000 |
| TC-012 | P1 | Rule matching by offset | C1 with INV-1 (10 days) | stage R3 "Overdue 7" |
| TC-013 | P1 | Highest matching stage per customer | C2 with INV-2 (3 days) and INV-3 (40 days) | one draft, stage Final, both invoices listed, each with own age |
| TC-014 | P1 | Group rule added to the general rules (D-3) | C5 (Retail, 20 days) | stage R4 "Overdue 15": the Retail +10 rule adds a step and does not replace R3 to R5 |
| TC-015 | P1 | Do-not-contact skipped | C3 | no draft; skip reason logged |
| TC-016 | P1 | No email skipped | C4 | no draft; skip reason "no email" |
| TC-017 | P1 | Disabled customer skipped | C6 | no draft; reason logged |
| TC-018 | P1 | Not-yet-due invoice | C7 (D+5) | no draft (before the -3 offset) |
| TC-019 | P1 | Pre-due stage | set INV-8 due in 3 days | R1 "Pre-due" draft is created |
| TC-020 | P1 | Idempotent scan | run scan twice in a row | no duplicate drafts; second run reports "already drafted" |
| TC-021 | P1 | Same stage not repeated | send a draft for C1 (dry-run), run scan next day | no new draft until INV-1 reaches +15 |
| TC-022 | P1 | Stage progression | advance date so INV-1 is 15 days overdue | new draft at "Overdue 15" |
| TC-023 | P2 | Cancelled / return invoices | cancel an invoice; create a credit note | neither is considered |
| TC-024 | P2 | Zero/negative outstanding | fully paid invoice | skipped |
| TC-025 | P2 | Kill switch during scan | kill switch on, run scan | scan completes; Collection Run notes it; nothing sends later |
| TC-026 | P2 | Timezone edge | invoice due today at 23:30 IST and 00:30 IST | days overdue consistent with site timezone |
| TC-027 | P2 | Performance | C8 with 30 invoices, plus 5,000 generated invoices | scan finishes within an acceptable time (record the result) |
| TC-028 | P3 | Multi-company | second company with invoices | settings and scan behave per the implementer's documented decision |

**C. Draft content**

| ID | P | Scenario | Steps | Expected |
|---|---|---|---|---|
| TC-030 | P1 | Draft fields | open C1 draft | customer, stage, rule, channel, subject, body, invoice row, total, resolved mode all present |
| TC-031 | P1 | Numbers from data | compare amounts/dates/invoice numbers in body with ERPNext | match exactly; no hand-typed values |
| TC-032 | P2 | Template variables | template with missing variable | clear error/fallback, draft not created silently broken |
| TC-033 | P2 | Aggregation | C2 draft | one email lists both invoices with correct total (30,000) |

**D. Approval workflow**

| ID | P | Scenario | Steps | Expected |
|---|---|---|---|---|
| TC-040 | P1 | New drafts need approval | check status of new drafts | Pending Approval |
| TC-041 | P1 | Approve | Executive approves C1 draft | status Approved; approver and time recorded |
| TC-042 | P1 | Reject/cancel | reject C5 draft with reason | status Cancelled; reason stored; never sends |
| TC-043 | P1 | Illegal transitions | try Pending → Sent; Sent → Approved | blocked |
| TC-044 | P1 | Edit before approval | edit subject/body | allowed; version history shows change |
| TC-045 | P1 | Edit after approval | edit an Approved draft | blocked (or requires re-approval, per implementation note) |
| TC-046 | P2 | Mode precedence | set Customer=Manual, Rule=Autopilot, Group=Semi-auto, Global=Autopilot; resolve | Customer wins; remove it, Rule wins; and so on down the chain (unit tests) |
| TC-047 | P2 | Phase 1 enforces Manual | set Global=Autopilot | drafts still Pending Approval (later modes not active yet) |
| TC-048 | P2 | Expiry | draft pending beyond configured age | Expired, never sent |
| TC-049 | P2 | Bulk filter | Approval Queue filters by group, stage, amount | correct results |

**E. Sending**

| ID | P | Scenario | Steps | Expected |
|---|---|---|---|---|
| TC-050 | P1 | Dry-run send | approve C1 draft, run send job | status Sent (dry run), payload preview stored, no Email Queue record |
| TC-051 | P1 | Real send (test mailbox) | dry-run off, send to a test mailbox | Email Queue entry, email arrives, draft records reference and sent time |
| TC-052 | P1 | Kill switch blocks | Approved draft, kill switch on, run send job | nothing sent; draft stays Approved with a note; turning it off resumes |
| TC-053 | P1 | Pre-send: fully paid | approve C1 draft, pay INV-1 in full, run send | draft Cancelled, reason "paid" |
| TC-054 | P1 | Pre-send: partial payment | approve C5 draft, record part payment, run send | email shows refreshed outstanding |
| TC-055 | P1 | Pre-send: multi-invoice | C2 draft, pay INV-3 only | draft sends with INV-2 only; total recalculated |
| TC-056 | P1 | Quiet hours | run send at 22:00 | deferred; sends after 08:00 |
| TC-057 | P1 | Holiday | run send on the holiday | deferred to the next working day |
| TC-058 | P1 | Daily cap | two approved drafts for one customer | only one sends that day; the other is deferred |
| TC-059 | P1 | Do-not-contact set after approval | flag C1, run send | draft cancelled/blocked with reason |
| TC-060 | P1 | Idempotency | trigger the send job twice concurrently | one send only |
| TC-061 | P2 | Send failure | break email account settings | draft Failed with error; can be retried by a Manager |
| TC-062 | P2 | Missing email at send time | remove the contact email after approval | Failed or Cancelled with clear reason |
| TC-063 | P2 | Email account selection | set default account | emails use it |

**F. Operations**

| ID | P | Scenario | Steps | Expected |
|---|---|---|---|---|
| TC-070 | P1 | Scheduler registered | check `hooks.py` and Scheduled Job Type | daily scan job exists and runs |
| TC-071 | P1 | Run scan now | click button as Manager; as Executive | works for Manager; hidden or blocked for Executive |
| TC-072 | P1 | Collection Run log | open the run record | counts (invoices read, customers, drafts created, skipped with reasons, errors) and duration |
| TC-073 | P2 | Large run in background | scan with the high-volume data | runs as a background job; UI is not blocked |
| TC-074 | P2 | Audit trail | open a sent draft | shows creation, edits, approver, send result |

**G. Regression and safety**

| ID | P | Scenario | Steps | Expected |
|---|---|---|---|---|
| TC-080 | P1 | Core untouched | run `git diff` of frappe/erpnext folders on the bench | no changes |
| TC-081 | P1 | No secrets in repo | grep repo for keys/passwords | none |
| TC-082 | P1 | All unit tests pass | `bench --site <test-site> run-tests --app due_nudge` | all green |
| TC-083 | P2 | Uninstall/reinstall | uninstall app, reinstall | clean, data removal behaves as documented |

## 9. Definition of done

- Added 8 Dec 2026: Phase 1 is signed off only after the rework (see `docs/PHASE1_FIXES_PROMPT.md`) is done and the P1 cases are retested, including multi-invoice and concurrency cases.

- All P1 test cases pass on the dev bench; P2 failures are logged as follow-up tickets.
- Unit tests committed and passing; test steps for manual cases documented in the pull request or `docs/`.
- DocTypes exported; fresh install and migrate verified.
- Assumptions A1–A5 confirmed or changed, with decisions written into `docs/SPEC.md`.
- Short demo to the ticket owner: scan → approve → dry-run send → kill switch → paid-invoice cancel.
- Anything in the spec that did not match the installed ERPNext version is listed.

## 10. Task breakdown (suggested sub-tasks)

1. Review spec and this ticket; confirm A1–A5 (reviewer)
2. App scaffold, roles, Collection Settings (dev)
3. Collection Rule and Customer Collection Profile (dev)
4. Collection Draft, child table and workflow (dev)
5. Aging scan and rule matching (dev)
6. Approval resolution module (dev)
7. Sending module with guardrails and dry-run (dev)
8. Scheduler, "Run scan now", Approval Queue report (dev)
9. Unit tests (dev)
10. Test data generator and manual test pass on TC list (tester)
11. Demo and sign-off (owner)
