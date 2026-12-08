# Phase 3 — Payment links and auto-stop on payment

Prerequisite: Phase 2 merged and tested. Paste the text below into Claude Code.

---

Read `CLAUDE.md` and `docs/SPEC.md` (sections 3, 8, 9). We are building Phase 3 only: payment links in messages, and stopping the cadence when payment arrives.

**Before coding:** inspect which payment gateway app is installed on the dev bench (for example Razorpay) and how ERPNext Payment Request works in this version. Show a short plan and wait for my OK.

**Tasks**

1. Collection Settings additions: payment link on/off, gateway account, link expiry, whether to create one link per customer (all overdue invoices) or per invoice.
2. Payment link generation (`due_nudge/payments.py`): create an ERPNext Payment Request for the invoice(s) through the configured gateway and return the URL. Reuse an existing open Payment Request instead of creating duplicates. Fail safe: if link creation fails, the draft still goes out without a link and the failure is logged.
3. Insert the link into email and WhatsApp drafts through the existing template variable (`payment_link`). Links come from code, never from free text.
4. Hook on Payment Entry submit (and cancel): recompute outstanding for the affected invoices, expire or trim pending/approved drafts that include paid invoices, mark the customer's cadence as satisfied when the total reaches zero, and log it.
5. Make sure the pre-send balance check also drops invoices paid in the meantime and cancels drafts with zero remaining.
6. Handle partial payments: the next reminder shows the remaining amount; stage progression is not reset unless the Collection Rule says so.
7. Optional (behind a setting): send a short "payment received, thank you" message after a payment is applied.
8. Tests: link reuse, link failure fallback, full payment, partial payment, payment cancelled after submit, draft trimming.

**Do not build yet:** AI features, Promise to Pay, Disputes, Semi-auto/Autopilot.

**When done:** run the tests, summarise, note any gateway-specific behaviour, and open a pull request from a feature branch.

## Additions from the external review (8 Dec 2026)

- ERPNext v15 Payment Request links to only one document. Decision: one payment link per invoice first. Before building, propose how a draft with several invoices presents several links (for example a link for the oldest invoice only, or one message per invoice for pay-now links) and wait for my OK.
- When the amount changes (bank payment, credit note, part payment), cancel the old link and create a new one. A customer must not be able to pay the old, higher amount.
- Stop reminders for every kind of settlement: Payment Entry, Journal Entry and credit note. Use the same outstanding calculation (Payment Ledger) as the Phase 1 rework.
