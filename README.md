# Due Nudge

AI-assisted accounts-receivable collections for ERPNext. Aging scan, rule-based reminder stages, WhatsApp and email follow-ups, promise-to-pay tracking, and configurable approval (Manual / Semi-auto / Autopilot).

Status: Phase 1 (foundation: aging scan, rules, drafts, manual approval, email, dry run). See `docs/SPEC.md` for the plan and `CLAUDE.md` for development rules. Planned but unscheduled work: `docs/BACKLOG.md`.

Target: Frappe/ERPNext v15. ERPNext only (Tally later).

## Principle

AI proposes, a human validates (when configured), the ERP executes.

## Installation (once the app exists)

```bash
bench get-app https://github.com/Vijay-micronxt/Due-Nudge.git
bench --site <site> install-app due_nudge
```

## Safe defaults

- `enabled` is off and `dry_run` is on in Collection Settings after install.
- Every draft needs manual approval (Semi-auto and Autopilot arrive in Phase 5).
- The kill switch stops all sending, including Due Nudge emails already in the email queue.
- WhatsApp is off and its provider is "Dry Run" after install; an opt-in is required before a
  customer gets WhatsApp.
- Payment links and the thank-you message are off after install.

## WhatsApp (Phase 2)

1. Collection Settings > WhatsApp: tick WhatsApp Channel Enabled, choose provider Whats91, paste the
   API token (a password field; never put it in git or site files you commit), set the Sender Number.
2. **Test Connection**, then **Sync Templates** (copies Meta-approved templates and their placeholders).
3. **Register Webhook** subscribes `https://<site>/api/method/due_nudge.webhooks.whats91` to status,
   incoming-message and template events, and stores the verification token and signing secret.
4. On each Collection Rule, choose a channel, the template, and what fills each placeholder.
5. Record opt-ins on the Customer Collection Profile, or in bulk from the Customer list
   (Actions > Mark WhatsApp Opt-in).

For a test on a live Whats91 account, set `due_nudge_whatsapp_test_number` in the site config:
every real WhatsApp message then goes to that number. The statement PDF needs `wkhtmltopdf`,
which a standard bench already has.

Writing templates in Whats91, syncing them and mapping their placeholders on rules, with
recommended reminder texts: `docs/WHATSAPP_TEMPLATES.md`.

## Payment links (Phase 3)

1. Install the `payments` app and set up the gateway (for example Razorpay Settings with **test** keys on a test
   site). Keys go in the gateway settings, never in git.
2. Create a Payment Gateway Account for the gateway and currency.
3. Collection Settings > Payment Links: tick Payment Links Enabled, choose the gateway account, set the expiry.
   In dry run no Payment Request is made unless **Make Links in Dry Run** is ticked (sandbox only).
4. Email: links appear in the invoice table and in `{{ payment_link }}`. WhatsApp: map **Payment Link** to a
   template placeholder on the rule.

Direct gateways (Razorpay Payment Links, Paytm, Mswipe Pay-by-Link): add a **Collection Payment Gateway** for each
company instead of steps 1-2 (no payments app needed). Choose the gateway, keep **Sandbox** on with test credentials
on a test site, choose the Receiving Account, and give the gateway the addresses listed on the form (for Razorpay add
a webhook for `payment_link.paid` with a webhook secret). Credentials are password fields; never put them in git.
Payments are confirmed with the gateway server to server, posted as ERPNext Payment Entries, and checked hourly; see
SPEC section 19.

Payments (Payment Entry, Journal Entry, credit note) stop reminders at once; see SPEC section 18.
A thank-you after payment can be turned on in Collection Settings (off by default).

## AI (Phase 4)

AI wording for email reminders and AI reading of customer replies are both **off** by
default. The provider (Claude, Gemini or DeepSeek), model and key go in site config,
never in git:

```bash
bench --site <site> set-config -p due_nudge_ai '{"provider": "claude", "model": "claude-opus-5-5", "api_key": "<key>"}'
```

Then turn on **AI Wording** and/or **AI Reply Reading** in Collection Settings. The AI
never sends anything: its text is checked, facts are put in by code, and every reply
to a customer waits for approval. See `docs/AI.md` for prompts, checks and known weak spots.

## Tutorial

Collections staff can open **Due Nudge Tutorial** (`/app/due-nudge-tutorial`), also linked from Collection
Settings, every Collection Draft and the Approval Queue. It starts with a setup guide in the order to follow
(with a live checklist of what is already set up), then explains the safety switches (with their live
values), the daily approval flow, send-time checks, draft statuses, setup and common questions.

## Running tests

```bash
bench --site <test-site> set-config allow_tests true
bench --site <test-site> run-tests --app due_nudge
```

Tests create their own dummy customers and invoices. On a fresh site, run the test
setup once first (ERPNext's company and fiscal year, plus last year's fiscal year):
`bench --site <test-site> execute due_nudge.tests.setup.before_tests`.
Use a test site only, never a production site.

`test_concurrency.py` runs overlapping jobs in real threads, so it commits its own
"_DN Conc" records and deletes them afterwards; the other tests roll back.

GitHub Actions (`.github/workflows/ci.yml`) runs ruff and the full suite on every push.

## Ticket test data

`due_nudge/tests/ticket_data.py` builds the data from section 7 of
`docs/tickets/PHASE1_TICKET.md` on a development or test site. It refuses to run
unless `developer_mode` or `allow_tests` is on.

```bash
bench --site <test-site> execute due_nudge.tests.ticket_data.create
bench --site <test-site> execute due_nudge.tests.ticket_data.create_bulk
bench --site <test-site> execute due_nudge.tests.ticket_data.create_whatsapp
bench --site <test-site> execute due_nudge.tests.ticket_data.create_payments
```

`create` makes the company "Due Nudge Demo Pvt Ltd" (India, INR), the Dealers and
Retail groups, customers C1 to C8 with their invoices, the review scenarios RV1 to RV4
(several invoices, a credit note, an unallocated advance, a renamed do-not-contact
customer), the ticket's rules (other rules
are disabled, not deleted), a holiday list with tomorrow as a holiday, and the
ticket's settings (Manual, dry-run on, quiet hours 21:00 to 08:00, cap 1).
`create_bulk` adds 5,000 invoices over 500 "DN Bulk" customers for the performance
test. `create_whatsapp` (Phase 2) adds WhatsApp customers WA1 to WA6 (opted in, no number,
opted out, consent unknown, 30 invoices, shared number), a local approved template, and
switches the ticket rules to "WhatsApp, else Email" with WhatsApp on the Dry Run provider.
`create_payments` (Phase 3) adds customers PL1 to PL5 for the payment-link and auto-stop cases
and turns payment links on if the site already has an INR Payment Gateway Account.
All can be run again without creating duplicates. Manual test steps are in
`docs/tickets/PHASE1_TEST_STEPS.md`, `docs/tickets/PHASE2_TEST_STEPS.md` and
`docs/tickets/PHASE3_TEST_STEPS.md`.

## Uninstalling

`bench --site <site> uninstall-app due_nudge` removes the Due Nudge DocTypes and their
data (settings, rules, profiles, drafts, runs, WhatsApp templates, message log) and the
Collection Approval Queue report.
ERPNext records are not touched; the app adds no custom fields to them.

These records are created at install as ordinary documents, and they **stay** after
uninstall. Delete them by hand if they are not wanted:

- Roles "Collections Manager" and "Collections Executive" (and their user assignments)
- Workflow "Collection Draft Approval", its workflow states and actions
- Email Template "Due Nudge - Payment Reminder"
- Read permissions added for the two roles on Customer, Customer Group, Holiday List,
  Sales Invoice and Contact (Role Permissions Manager; they are Custom DocPerm rows)
- Email Queue rows for messages already queued
