# Phase 6 — Dashboards, regional languages, effectiveness reporting

Prerequisite: Phase 5 merged and tested. Paste the text below into Claude Code.

---

Read `CLAUDE.md` and `docs/SPEC.md` (sections 6, 10). We are building Phase 6 only: reporting, languages and polish.

**Before coding:** show a short plan and wait for my OK.

**Tasks**

1. Collections Worklist report: per customer, aging buckets (0-30 / 31-60 / 61-90 / 90+), total outstanding, last action, next planned action, promise status, dispute status, effective approval mode. Filters by customer group, owner, risk and stage.
2. Approval Queue page improvements: bulk approve/reject, edit-before-approve, preview exactly what will be sent per channel.
3. Promise to Pay tracker: open, kept, broken, due this week; kept-rate by customer.
4. Effectiveness report: amount collected within N days after a reminder, by stage, channel and template; response rate; time to payment; AI-drafted vs template-only performance.
5. Owner dashboard (Frappe workspace/dashboard charts): stuck, promised, disputed and recovered this week and this month; DSO trend; top overdue customers.
6. Regional languages: per-customer language (Hindi, Kannada, Tamil, Telugu in addition to English). Template sets per language; AI wording in the customer's language with the same validator; protected placeholders must survive translation. Fall back to English with a flag if validation fails.
7. Export: CSV/Excel export of the worklist and effectiveness data, and a printable statement of account.
8. Data retention and privacy: configurable retention for Collection Message Log and AI Call Log, a purge job, and a per-customer export/delete action to support DPDP requests.
9. Performance: indexes on the fields used by the scan and reports, and a check that the scan stays fast on a site with at least 50k Sales Invoices (use generated test data).
10. Tests and docs: tests for report queries and the purge job; user documentation (`docs/USER_GUIDE.md`) covering setup, modes, approvals, templates and safe rollout.

**When done:** run the tests, summarise, and open a pull request from a feature branch.

## Additions from the external review (8 Dec 2026)

- Worklist and dashboard totals must equal ERPNext's Accounts Receivable report, including advances and credit notes (same calculation as the Phase 1 rework).
- Allow one template per language on a rule (a language-to-template table).
- DPDP deletion: delete contact details and message text; keep invoices, payments and minimal audit records (amounts, dates, status, no message text). Have a lawyer check this before release.
- The Executive-without-approval test (P6-TC-04) must use the Phase 1 setting that turns Executive approval off.
