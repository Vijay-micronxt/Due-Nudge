# Design: hosted Due Nudge with self-onboarding and ERP connectors

Status: **proposal, for review.** Not approved for build. It goes beyond the current
scope in `CLAUDE.md` (ERPNext only, phases 1 to 6) and needs the product owner's
decision on the open questions at the end before any work starts.

## 1. Goal

Let a company start using Due Nudge by itself: sign up, connect its ERP, set reminder
rules, review the first reminders in dry run. No app install on its ERP and no help from
us. ERPNext comes first; later the same product should work with other ERPs (for example
Zoho Books or Odoo) by adding one connector per ERP, without changing the rules,
approval, sending, AI or audit code.

### Non-goals (for this design)

- Accounting in Due Nudge. It never posts ledger entries for a connected ERP.
- Replacing the current install-in-ERPNext setup for customers who prefer it. It stays
  supported (see 4.4).
- Tally. Still out of scope.

## 2. How it works today

- Due Nudge is a Frappe app installed **inside** the customer's ERPNext site. All the
  logic runs there and reads ERPNext's own tables directly.
- The web app (separate repository) is built for **one** ERPNext site:
  `VITE_ERPNEXT_URL` and `VITE_OAUTH_CLIENT_ID` are fixed at build time.

Consequences:

- A new customer must install the app on their bench. Many small companies cannot (Frappe
  Cloud shared plans, no bench access), so self-onboarding is not possible.
- Nothing carries over to a different ERP: the code reads ERPNext DocTypes everywhere.

### 2.1 Where the code touches ERPNext today

| Need | Where | ERPNext data used |
|---|---|---|
| Open invoices and instalments, days overdue, credits | `aging.fetch_open_lines`, `instalments.open_lines`, `instalments.credit_pool` | Sales Invoice, Payment Schedule, Payment Ledger Entry |
| Live balance right before sending | `sending.pre_send_check`, `instalments.live_outstanding_by_line`, `payments.invoice_amount_now` | Sales Invoice, Payment Ledger Entry |
| Stop chasing when money arrives | `hooks.py` `doc_events`, `settlement.on_settlement`, `settlement.reconcile_customer` | Payment Entry, Journal Entry, Sales Invoice (credit notes) |
| Contacts: email and WhatsApp number | `drafts.resolve_recipients`, `drafts.has_usable_email`, `phones.resolve_whatsapp_number`, `phones.customers_for_number` | Customer, Contact, Dynamic Link |
| Customer group, name, rename | `aging`, `rules.group_lineage`, `customer_events` | Customer, Customer Group |
| Payment links | `payments.py`, `gateways/` | Payment Request, Payment Gateway Account; `gateways.record_payment` creates a Payment Entry |
| Statement PDF | `statement.py` | Sales Invoice lines |
| Email replies | `replies.on_communication` | Communication (Frappe, not ERPNext) |
| Desk links in the web app | `src/lib/desk.ts` (frontend) | ERPNext URLs |

Everything else (rules, drafts, approval workflow, sending, WhatsApp, AI, promises,
disputes, audit, settings) is Due Nudge's own DocTypes and does not depend on the ERP.

## 3. Options considered

### A. Keep the app inside each ERPNext; let users type their ERPNext URL

The web app asks for the ERPNext URL at sign-in and reads the OAuth client from a public
endpoint of the app. Small change. But the customer still has to install the app on
their ERPNext, which is the main obstacle, and it does nothing for other ERPs.
**Rejected as the main path;** it stays possible for customers who already run the app.

### B. Hosted ERPNext; copy other ERPs' data into real ERPNext records

The connector creates Customers, Sales Invoices and Payment Entries on our hosted
ERPNext, and today's code runs unchanged. But a real Sales Invoice needs items, taxes,
accounts and a fiscal year, and posts to the ledger: a second set of books per customer.
Any mapping gap (a tax, a rounding difference, an account) breaks the sync or shows a
wrong balance. **Rejected.**

### C. Hosted Due Nudge with its own receivables copy (no accounting) — recommended

Due Nudge runs on our servers on Frappe, without needing ERPNext's accounting. It keeps
a simple, ERP-neutral copy of what collections needs (customers, contacts, open
invoices, payments). One **connector** per ERP fills it. The engine reads only this copy.

## 4. Recommended design

```
 Customer's ERP                     Due Nudge (hosted, one Frappe site per customer)
 ┌───────────────┐   connector    ┌────────────────────────────────────────────────┐
 │ ERPNext       │◀──────────────▶│ Receivables copy (neutral DocTypes)             │
 │ Zoho Books    │  sync, live    │   ▲                                             │
 │ Odoo ...      │  balance,      │   │ reads only this                             │
 └───────────────┘  links         │ Scan · rules · drafts · approval · sending ·    │
                                  │ WhatsApp · AI · promises · disputes · audit     │
                                  └───────────────────────▲────────────────────────┘
                                                          │ JSON API (due_nudge.api)
                                                     Web app (Amplify)
```

### 4.1 One Frappe site per customer (tenant)

- Each customer gets its own site on our bench, created automatically at sign-up
  (`bench new-site`, install `due_nudge`, apply defaults). Strong data separation, and we
  reuse what Frappe already gives: users and roles, OAuth, the approval workflow,
  versions and comments for audit, scheduler, email queue.
- A small **control plane** (separate, minimal) keeps the list of tenants, their site
  names and plan, and creates or suspends sites. The web app asks it which site a user
  belongs to at sign-in.
- Later, if the number of tenants grows large, sites can be spread over several benches
  without code changes.

### 4.2 Receivables copy: new neutral DocTypes

Owned by Due Nudge, no ledger postings. Every record keeps the ERP's own id and a link
to open it in the ERP.

| DocType | Key fields |
|---|---|
| **AR Connection** | ERP type, base URL, credentials (Password fields), status, last sync, sync cursor |
| **AR Customer** | ERP id, name, group (path), default currency, disabled |
| **AR Contact** | customer, name, email, mobile, is primary, is collections contact |
| **AR Invoice** | ERP id, number, customer, company, currency, posting date, due date, grand total, outstanding, status, ERP URL |
| **AR Instalment** | invoice, due date, amount, outstanding (for payment terms) |
| **AR Credit** | customer, currency, unallocated amount (advances, credit notes) |
| **AR Payment Event** | ERP id, kind (payment, credit note, reversal), customer, invoices, amount, date |

Customer groups can keep using Frappe's Customer Group tree, filled by the connector, so
rules by group keep working.

### 4.3 Connector interface

One Python class per ERP, in `due_nudge/connectors/<erp>.py`, implementing:

```python
class Connector(Protocol):
    name: str                                   # "erpnext", "zoho_books", "odoo"

    def test(self) -> ConnectionCheck: ...      # reachable, credentials valid, permissions
    def companies(self) -> list[Company]: ...   # with base currency

    # Sync: full the first time, then changes since `cursor`.
    def customers(self, since: Cursor | None) -> Page[Customer]: ...
    def contacts(self, since: Cursor | None) -> Page[Contact]: ...
    def open_invoices(self, since: Cursor | None) -> Page[Invoice]: ...   # with instalments
    def credits(self, customers: list[str]) -> list[Credit]: ...
    def payment_events(self, since: Cursor | None) -> Page[PaymentEvent]: ...

    # Right before sending: the ERP's balance now, never the copy.
    def live_outstanding(self, invoice_ids: list[str]) -> dict[str, Decimal]: ...

    def invoice_url(self, invoice_id: str) -> str: ...

    # Optional, declared by `capabilities`:
    def create_payment_link(self, invoice_id: str, amount: Decimal) -> PaymentLink: ...
    def add_note(self, invoice_id: str, text: str) -> None: ...
    def parse_webhook(self, request) -> list[ChangeHint]: ...
```

Rules for every connector:

- **Read-only by default.** Writing a note or a payment link is optional and switched on
  per tenant.
- **Pre-send check is live.** If `live_outstanding` fails or times out, the reminder is
  **not sent** and is retried later. The "never chase a paid invoice" rule does not
  depend on the copy being fresh.
- **Amounts come from the ERP only.** The connector converts to `Decimal` in the invoice
  currency; nothing is computed by a model or guessed.
- Rate limits and retries handled inside the connector; sync is resumable from its cursor.
- Each connector has a test suite against recorded responses (no live calls in CI).

### 4.4 The ERPNext connectors

- **ERPNext remote (hosted tenants):** REST API with an API key and secret of a dedicated
  ERPNext user with a read-only "Due Nudge Reader" role (Sales Invoice, Payment
  Schedule, Payment Ledger Entry, Customer, Contact, Customer Group). Changes found by
  polling `modified`, plus an ERPNext **Webhook** on Payment Entry, Journal Entry and
  Sales Invoice submit or cancel, pointed at the tenant's site, for faster auto-stop.
- **ERPNext local (today's install-in-ERPNext setup):** the current direct queries,
  moved behind the same interface. Behaviour unchanged. This is step 1 of the plan and
  proves the interface before any remote connector exists.

### 4.5 Other ERPs (later)

| ERP | API | Changes | Notes |
|---|---|---|---|
| Zoho Books | REST, OAuth 2 | webhooks + polling | invoices, payments, contact persons; organisation id per company |
| Odoo | JSON-RPC / XML-RPC | polling `write_date` | `account.move`, `account.payment`, `res.partner`; version differences |
| QuickBooks Online | REST, OAuth 2 | change data capture + webhooks | if there is demand |

Each is one new connector plus mapping tests. Nothing else changes.

### 4.6 Payments and payment links

- ERPNext local: unchanged (Payment Request, gateways).
- Hosted: either the ERP creates the link through `create_payment_link`, or Due Nudge
  creates it with its own gateway (Razorpay and others already in `gateways/`) and the
  payment is recorded back in the ERP only by the ERP's own process. We never post a
  payment into the ERP without the customer's explicit setting.

### 4.7 What changes in the existing code

| Module | Change |
|---|---|
| `aging`, `instalments` | read open lines and credits from the receivables copy |
| `sending.pre_send_check`, `payments.invoice_amount_now` | call `connector.live_outstanding` |
| `settlement` | triggered by AR Payment Event (from sync or webhook), not by ERPNext doc_events, on hosted sites |
| `drafts.resolve_recipients`, `phones` | read AR Contact |
| `statement.py` | build from AR Invoice (no item lines unless the connector provides them) |
| `customer_events` | ERP customer merges arrive as sync events |
| `api.py` | invoice links from `connector.invoice_url`; add onboarding and connection endpoints |
| Rules, drafts, approval, sending, WhatsApp, AI, promises, disputes | no change |

## 5. Onboarding flow

1. **Sign up** on the web app: company name, work email, password. Email verified.
2. The control plane creates the tenant site (about a minute; the page shows progress).
3. **Connect your ERP**: choose ERPNext (later Zoho, Odoo), enter the URL and the API key
   and secret. A short guide shows how to make the read-only user and key in ERPNext.
4. **Test connection**: reachable, credentials valid, each required permission checked
   one by one with a clear message for what is missing.
5. **Choose companies** and check base currencies.
6. **First sync** runs in the background with progress (customers, contacts, invoices).
7. **Rules wizard**: starter steps (for example 3 days before due, 7, 15 and 30 days
   overdue) with the default email template; adjust or keep.
8. **Review**: the first scan runs in **dry run**. The user sees the queue, including
   reminders blocked for missing contacts, before anything can be sent.
9. **Go live** only when a manager turns dry run off (with the existing confirmation).

Safety defaults stay as today: dry run on, manual approval, kill switch, quiet hours,
daily cap.

## 6. Frontend changes

The web app already talks to the backend through one interface (`ApiClient`); the
sample-data client proves it. Changes:

- Sign-in goes to the control plane, which returns the user's tenant site; the app then
  uses that site's API. No ERPNext URL is baked into the build.
- New screens: sign-up, onboarding wizard, ERP connection (status, last sync, re-test,
  rotate key), first-sync progress.
- "Open in ERPNext" links use `invoice_url` from the API, so they work for any ERP.
- Copy: "ERPNext" in labels becomes the connected ERP's name.

## 7. Security, privacy, operations

- **Credentials**: stored only in Password fields on the tenant site (encrypted at rest);
  never sent to the browser; rotation from the connection screen. Least privilege:
  read-only ERP user.
- **Personal data**: we store customers' contacts and receivables. Needs a privacy policy,
  a data-processing agreement, India DPDP Act obligations, data deletion on cancellation,
  and a decision on hosting region (India).
- **Isolation**: one database per tenant; no shared tables with customer data.
- **Backups and restore** per site; tested.
- **Monitoring**: sync failures, connector errors and failed pre-send checks alert us and
  show on the tenant's Scans screen.
- **Cost control**: AI usage per tenant (already logged in AI Call Log) and WhatsApp
  costs need per-tenant limits and billing.

## 8. Plan

Each step is reviewed and merged before the next.

1. **Connector interface + ERPNext local connector.** Move today's ERPNext reads behind
   the interface. No behaviour change; full test suite green. (Medium.)
2. **Receivables copy DocTypes + sync engine**, fed by the local connector in a test
   mode, and switch the engine to read the copy, with live pre-send checks. (Large.)
3. **ERPNext remote connector** (REST, webhook + polling) with recorded-response tests.
   Pilot with one friendly customer on a hand-made hosted site. (Medium.)
4. **Control plane, site provisioning, sign-up and onboarding wizard** in the web app.
   (Large.)
5. **Billing and limits** (plan, AI and WhatsApp usage). (Medium.)
6. **Second ERP connector** when there is a customer for it. (Medium per ERP.)

## 9. Risks

| Risk | Mitigation |
|---|---|
| Copy out of date: reminder for a paid invoice | live pre-send check; if unsure, do not send |
| ERP API slow or rate-limited | incremental sync with cursors, backoff, webhooks where offered |
| ERPNext version differences (v14, v15, v16; Payment Ledger) | version detection in the connector; tests per version |
| Customers unwilling to give API access | read-only user, clear guide, security page; install-in-ERPNext option stays |
| Two setups to maintain (hosted and installed) | same engine; only the connector differs |
| Running many sites | automation from day one; monitoring; spread over benches later |

## 10. Open questions (need a decision)

1. Target customers first: Frappe Cloud users, self-hosted ERPNext, or both?
2. Are we comfortable hosting customers' receivables and contact data (privacy policy,
   agreements, India hosting)?
3. Keep the install-in-ERPNext option for existing users, or move everyone to hosted?
4. Payment links on hosted tenants: created in the ERP, or by Due Nudge's own gateway?
5. Which ERP second, and is there a customer waiting for it?
6. Pricing and billing model (per customer chased, per message, flat)?
7. Does this replace or follow Phases 5 and 6 in `CLAUDE.md`?
