# Phase 1 — first prompt for Claude Code

Paste the text below into Claude Code from the root of this repository.

---

Read `CLAUDE.md` and `docs/SPEC.md`. We are building Phase 1 of Due Nudge only.

**Goal:** a working foundation in manual mode with email only, in dry-run by default.

**Tasks**

1. Check the bench: report the Frappe/ERPNext version and the test site name. If no `due_nudge` app exists yet, create it with `bench new-app due_nudge` (or set it up in this repo) and install it on the test site. Do not touch any production site.
2. Create these DocTypes with the fields in section 7 of the spec:
   - Collection Settings (Single), including `enabled`, `kill_switch`, `dry_run` (default on), `default_mode` (default Manual), thresholds, quiet hours, holiday list, daily cap per customer
   - Collection Rule
   - Customer Collection Profile (decide DocType vs custom fields on Customer and explain your choice before building)
   - Collection Draft with its child table for invoices, plus a Workflow: Draft → Pending Approval → Approved → Sending → Sent / Failed / Cancelled / Expired
   - Collection Run (scan log)
3. Create roles Collections Manager and Collections Executive with sensible permissions.
4. Build the aging scan (`due_nudge/aging.py`): read overdue and upcoming Sales Invoices, group per customer, compute days overdue and outstanding, honour `kill_switch`, do-not-contact and holiday rules.
5. Build rule matching: pick the right Collection Rule per customer/stage by customer group and days offset.
6. Create Collection Drafts from the scan (aggregated per customer), using Frappe Email Templates for the wording. No AI in this phase.
7. Approval resolution (`due_nudge/approval.py`): implement the precedence Customer → Rule → Customer Group → Global, with Manual as the default. Hard escalation checks can be stubbed with TODOs, but the structure must be in place.
8. Email sending (`due_nudge/sending.py`) via the Frappe email queue: queue-based, quiet hours, daily cap, pre-send balance check, `dry_run` logging only when enabled.
9. A scheduler entry in `hooks.py` that runs the scan daily, and a manual "Run scan now" button on Collection Settings.
10. A basic list view / report for the approval queue.
11. Unit tests for aging, rule matching, approval resolution, pre-send check and the dry-run behaviour.

**Do not build yet:** WhatsApp, AI wording, payment links, Promise to Pay, Disputes, Semi-auto/Autopilot.

**Before coding:** show me a short plan (DocType list, module layout, the Customer Collection Profile decision) and wait for my OK.

**When done:** run the tests, summarise what was built, list anything in the spec that did not match the installed ERPNext version, and open a pull request from a feature branch.
