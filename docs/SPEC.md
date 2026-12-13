# Due Nudge — AR Collections App for ERPNext — Spec v0.1 (draft)

App name: Due Nudge (Frappe app module: `due_nudge`)
Status: spec. Scope: ERPNext only (Tally deferred). Independent custom Frappe app.
Target: Frappe/ERPNext v15 (and v16-ready), installs as a standalone app, no core forks.

## 1. Goal

Help Indian SMBs collect overdue receivables faster by automating follow-ups on WhatsApp and email, with AI drafting personalized messages and replies. Humans stay in control: automation vs manual approval is configurable.

Principle (same line as MicroNXT's AI workflow): AI proposes, a human validates (when configured), the ERP executes.

## 2. Prior art (why build)

- ERPNext core has Dunning / Dunning Type (per invoice) and a basic Payment Reminder. No AI, no WhatsApp workflow, no promise-to-pay tracking.
- alyf-de/erpnext_dunning (community): dunning letters, German/Swiss style, per invoice.
- Mail Reminder (Frappe Cloud): email reminders from conditions and a template.
- Ultramsg WhatsApp Integration: plain overdue notifications.
- Ecosire "Credit Control, Dunning & Collections" (commercial): multi-level dunning, aging worklist, promise-to-pay, email-based, no AI/WhatsApp mentioned.
- Odoo already has AI/WhatsApp dunning add-ons (paid). ERPNext has no equivalent found.
- Not found by web search: an open-source AI collections app for ERPNext.

## 3. Core features

1. Daily aging scan of Sales Invoices, grouped per customer.
2. Rule-based stages (pre-due, due, +3, +7, +15, +30 ...) per customer group.
3. AI-drafted messages within approved templates; AI-drafted replies to customer responses.
4. Configurable approval: Manual / Semi-auto / Autopilot.
5. Channels: WhatsApp (via provider layer, Whats91 first) and email.
6. Payment link in every message (ERPNext Payment Request / gateway) with auto-allocation back.
7. Promise-to-Pay tracking with follow-up if broken.
8. Dispute capture and escalation to a human.
9. Pre-send balance check; stop chasing once paid.
10. Worklist, approval queue and effectiveness dashboards.

## 4. Approval and automation model

Modes:
- Manual: every draft needs human approval.
- Semi-auto: early reminder stages auto-send; later stages, replies to customers and amounts above a threshold need approval.
- Autopilot: everything auto-sends except forced escalations.

Resolution order (most specific wins): Customer override → Collection Rule override → Customer Group default → Global default.

Forced to Manual regardless of mode (hard escalations):
- Customer has an open dispute
- Outstanding above configured high-value threshold
- AI confidence below threshold or intent unclear
- Customer flagged "handle personally"
- First-ever overdue for a key account (optional)

Global safeguards:
- Kill switch (pause all sending)
- Daily cap per customer, quiet hours, holiday calendar
- Opt-out / do-not-contact flag per customer and per channel
- Full audit trail: draft, edits, approver, sent payload, provider response

## 5. WhatsApp specifics

- Business-initiated messages outside the 24-hour window must use Meta-approved templates. Keep a mapping: reminder stage → approved template name → variable map.
- Free-form AI replies only inside the 24-hour customer-initiated window; within it they can be auto or manual per mode.
- Provider abstraction (interface: send_template, send_text, send_document, webhook parse). Start with Whats91; leave room for others.
- Template content approval is a separate step from draft approval: draft approval = "send this to this customer"; template approval = Meta's review.
- Opt-in capture and opt-out keyword handling (STOP) must be honoured.

## 6. AI behaviour and guardrails

- AI never invents numbers. Amounts, invoice numbers, dates and links are injected by code from ERPNext data; the model only writes the surrounding wording.
- Post-generation validator: every number/date/link in the output must match the source data, otherwise the draft is flagged and forced to Manual.
- Inbound reply classification: promise to pay (with date), already paid (claim), dispute, request for document (invoice copy, statement), wrong contact, other.
- Outputs are structured (JSON) so intent, promised date and suggested reply are separate fields.
- Languages: English first; Hindi/Kannada/Tamil/Telugu later via per-customer language.
- Tone per customer (friendly / neutral / firm) from profile and history.
- Model/provider configurable in settings; prompts and responses logged for audit.

## 7. DocTypes

**Collection Settings (Single)**
- enabled, kill_switch
- default_mode (Manual / Semi-auto / Autopilot)
- currency_limits (table: currency, minimum_outstanding, high_value_threshold, auto_send_max_amount); no row for a currency = no minimum, and its drafts need manual approval
- block_self_approval_of_edits, executives_can_approve (default on)
- quiet_hours_start/end (20:00 to 09:00 on install), holiday_list, daily_cap_per_customer
- channels enabled, whatsapp_provider, default email account
- ai_provider, ai_model, confidence_threshold
- payment gateway / payment link settings
- dry_run (default on): log messages instead of sending

**Collection Rule**
- applies_to_group (optional; empty or the top group = all customers), stage_name, days_offset (negative = before due)
- channel, email_template (link) / whatsapp_template (name + variable map)
- approval_mode override, amount_threshold, priority, enabled

**Customer Collection Profile** (or custom fields on Customer)
- preferred_channel, preferred_language, tone
- collections_contact (Contact link), alt_contacts
- approval_mode override, do_not_contact (per channel), notes

**Collection Draft** (workflow doctype)
- customer, channel, language, stage, rule
- invoices (child table: sales_invoice, instalment (schedule row), due_date, days_overdue, ledger_outstanding, credit_applied, outstanding at draft time)
- total_outstanding (after credits), credits_applied, subject, body, template used
- recipients, cc, recipients_edited (hand edit stops the send-time re-read), sent_to (addresses used)
- generated_by (Rule / AI), ai_confidence, validation_status
- status: Draft → Pending Approval → Approved → Sending → Sent / Failed / Cancelled / Expired
- approved_by, approved_on, sent_on, provider_message_id, error, pre_send_outstanding
- Sent drafts are records: no change through a save, no delete for any role

**Collection Reminder** (one per instalment, stage and channel; created with the draft)
- customer, company, currency, sales_invoice, schedule_row, due_date, stage, rule, days_offset, channel, draft
- status: Pending / Sent / Failed / Rejected / Cancelled, is_dry_run, sent_on
- dedupe_key: unique while the record blocks a repeat (Pending, Failed, Rejected, real Sent); cleared otherwise

**Collection Message Log**
- customer, direction (Out/In), channel, content, linked draft
- ai_intent, ai_extracted (promise date, amount), handled_by

**Promise to Pay**
- customer, invoices, promised_date, amount
- source (Customer message / Manual), status (Open / Kept / Broken / Cancelled)

**Collection Dispute**
- customer, invoice, reason, status, assigned_to, resolution

**Collection Run** (log of each scan: counts, errors)

Roles: Collections Manager (settings, rules, approvals), Collections Executive (worklist, approve/edit drafts).

## 8. Flows

**Outbound**
1. Scheduler (daily + hourly) runs scan → per-customer aging.
2. Stages each open instalment with the rules (general rules plus the customer's group rules), drops instalments already reminded at their stage (Collection Reminder), and creates one Collection Draft per customer, company and currency at the most advanced stage among the rest. Credit notes and unallocated payments reduce the amounts first.
3. AI personalizes wording inside the template; validator checks numbers.
4. Approval mode resolved → auto-approve or Pending Approval.
5. Send queue (frappe.enqueue) respects quiet hours, caps, opt-outs.
6. Pre-send check: re-read instalment outstanding and credits; drop paid instalments; re-pick the stage; cancel the draft if nothing is left.
7. Send, log provider response. Email: the draft stays Sending until the Email Queue row is Sent (then Sent) or fails (then Failed); an hourly job reconciles.

**Inbound**
1. Provider webhook → Collection Message Log.
2. AI classifies intent and extracts promise date.
3. Creates Promise to Pay / Dispute / document request task.
4. Drafts reply → approval per mode (hard escalations always manual).

**Payment received**
- Hook on Payment Entry submit: mark promises Kept, expire pending drafts for paid invoices, stop the cadence.

**Broken promise**
- Daily job flags promises past due and not paid → new draft at the next stage.

## 9. Integration with ERPNext core

- Read: Sales Invoice (outstanding_amount, due_date), Customer, Contact, Payment Entry, Customer Group, Holiday List.
- Optional link to core Dunning: when a stage is marked "formal dunning", create/link a Dunning document (for interest/fees via Dunning Type). Verify field-level behaviour against the installed version before relying on it.
- Payment links: create ERPNext Payment Request for the invoice(s) via configured gateway.
- No core edits; custom fields added via the app's fixtures/patches only.

## 10. Reports and dashboard

- Collections Worklist (aging buckets, risk, last action, next action, promise status)
- Approval Queue
- Promise to Pay tracker
- Effectiveness: amount collected within N days of a reminder, by stage/channel/template
- Owner view: stuck / promised / disputed / recovered this week

## 11. Compliance and privacy

- WhatsApp opt-in/opt-out, do-not-contact flags.
- Keep message logs scoped to company data; define retention.
- India DPDP considerations: purpose limitation for contact data, ability to delete/export on request.
- Do not send customer data to external AI beyond what is needed (name, invoice refs, amounts); document this in settings.

## 12. Build phases

1. Foundation: settings, rules, profile, aging scan, Collection Draft + workflow, manual mode, email sending (dry-run first).
2. WhatsApp via Whats91 with template mapping, webhook log.
3. Payment links and auto-stop on payment.
4. AI wording + validator; AI reply classification; Promise to Pay; Disputes.
5. Semi-auto and Autopilot modes with all guardrails.
6. Dashboards, regional languages, effectiveness reporting.

Pilot: one internal or friendly client site first, manual mode for the first 2–3 weeks.

## 13. Out of scope (for now)

- Tally integration
- Voice-call agents
- Auto write-offs / credit notes
- Predictive payment scoring (later phase)
- Multi-company consolidation beyond per-company settings

## 14. Open questions

- Pilot client site?
- Pricing model (per site, per message, success fee)?
- Aggregate drafts per customer vs per invoice (default: per customer)?
- Which LLM provider/model and hosting for the AI calls?
- Is v15 the only target at launch?

## 15. Decisions recorded in Phase 1

Agreed with the ticket owner during Phase 1 (see `docs/tickets/PHASE1_CHECK.md`).

- **A1 Draft grouping:** one draft per customer per company and currency per scan. Its rows are the customer's open **instalments** (Payment Schedule rows; an invoice without a schedule is one instalment due on its due date). The draft's stage is the most advanced stage among the instalments it reminds about (see section 16, reminder record).
- **A2 Customer Collection Profile:** a separate DocType, not custom fields on Customer. It keeps ERPNext's Customer untouched and makes uninstall clean.
- **A3 Dry run:** a draft that reaches the send step is marked Sent with `is_dry_run` and a stored payload preview. No Email Queue record is created.
- **A4 / D2 Recipients:** To is the profile's collections contact, else the customer's primary contact, whichever has an email. The Customer's own email field is not used. Other profile contacts are CC'd only when "CC on email" is ticked on their row (off by default). Emails are read from Contact at draft time and again at send time (see section 16).
- **A5 Version:** Frappe/ERPNext v15 (15.130.0 / 15.128.0 on the dev bench). Code avoids APIs removed in v16.
- **D1 Balance change after approval:** at send time the balances are re-read. Paid instalments are dropped and part-paid ones refreshed. If nothing remains, the draft is cancelled. If the message was not edited by hand, it is re-rendered with the new figures and sent. If it was edited by hand, it goes back to Pending Approval.
- **D3 Workflow:** besides the ticket's transitions, the workflow keeps "Send Back" (Pending Approval → Draft) and "Retry" (Failed → Approved, Collections Manager). Rejecting from Pending Approval and cancelling an approved draft both require a reason.
- **Kill switch:** blocks all sending. The daily scan still runs, so drafts are ready, and the run notes that the kill switch was on.
- **Multi-company:** one global Collection Settings. Drafts never mix companies or currencies.

## 16. Decisions recorded in the Phase 1 rework

From the external review (`docs/PHASE1_FIXES_PROMPT.md`), agreed with the owner.

- **D-1 Dry run is not a send.** A dry-run Sent draft never blocks a real reminder for the same instalment and stage once dry run is off.
- **D-2 Rejected stays rejected.** A draft a person rejects (or cancels before approval) is not recreated for the same instalments and stage. A later stage creates a new draft.
- **D-3 Rule sets.** General rules (no group, or the top group) apply to every customer. A group's rules are added on top; a group rule replaces a general or parent-group rule only when it has the same stage name or the same days offset. With the ticket rules, C5 (Retail, 20 days) is now at "Overdue 15", not "Retail Overdue 10".
- **D-4 C7** is due at D+5 (ticket section 7).
- **D-5 Credits reduce the amount chased.** Credit notes that keep their own outstanding, unallocated payments and journal entries, and overpaid invoices (any negative receivable balance in the Payment Ledger) reduce what is chased. A credit note first reduces the invoice it was made against; other credits go to the oldest instalment first. Instalments fully covered are not chased. The email shows each invoice's ledger amount, a "Less" row and the net total. Credits apply only where the receivable account currency is the invoice currency.
- **D-6 Executive approval.** Collections Executives can approve by default; the setting "Collections Executives Can Approve" turns that off (only managers then approve). Phase 6's P6-TC-04 uses this setting.
- **Reminder record.** Duplicates are decided per instalment and stage by the Collection Reminder DocType, with a unique key, not by rule plus the customer's oldest invoice. Two overlapping scans cannot create the same reminder.
- **Email result.** A queued email is not Sent: the draft stays Sending until the Email Queue row is Sent; Error or Expired (or an unsubscribed recipient) makes it Failed with the reason.
- **Recipients at send time.** To and CC are re-read from the customer's contacts right before sending, unless a person edited them on the draft. The addresses used are stored on the draft.
- **Amount limits per currency.** High-value threshold and auto-send maximum are set per currency and compared in the draft's own currency, never converted. A draft in a currency without a row needs manual approval in every mode. Minimum outstanding is set per currency too: a customer's total is compared with the row for its own currency, and a currency with no row has no minimum. Old single values (thresholds and minimum) were moved to a row for the default company's currency.
- **Quiet hours** are 20:00 to 09:00 on a new site; sites that got a zero-length window from the install bug are repaired.
- **Workflow updates** add only rows the app has never installed on the site; a transition the site removed stays removed.
- **Permissions.** Install (and a one-time patch) give both Collections roles read access to Customer, Customer Group, Holiday List, Sales Invoice and Contact; Executives can create collection profiles. Later removals on a site are kept.
- **Jobs.** The daily scan runs in the long queue and commits per customer. The hourly send job handles at most 200 drafts or 4 minutes per run. A send locks the customer, so two sends cannot both pass the daily cap.

## 17. Decisions recorded in Phase 2

Agreed with the owner before and during Phase 2 (WhatsApp via Whats91).

- **Channel per rule.** A rule's channel is Email, WhatsApp, or "WhatsApp, else Email". The channel is chosen per customer when the draft is made: WhatsApp needs the channel on and not paused, no WhatsApp do-not-contact, no opt-out, an opt-in while "Require WhatsApp Opt-in" is on (default on), a valid number, and no profile preference for email. Otherwise email, where the rule allows it. New rules default to "WhatsApp, else Email" in the form once WhatsApp is enabled; the DocType default stays Email so existing rules do not change.
- **One reminder per instalment per stage across channels.** The reminder dedupe key no longer contains the channel (a patch rewrote old keys). If WhatsApp becomes impossible between drafting and sending (opt-out, number removed), that draft is cancelled and its reminder released, so the next scan makes an email draft for the same stage.
- **One daily cap** per customer across channels. Delivered and Read count as sent. Manual replies inside the 24-hour window are logged but not counted.
- **Numbers.** Collections contact, then primary contact (Mobile No, else a phone row marked primary mobile), then the Customer's mobile. Stored as digits with country code (91XXXXXXXXXX). Indian mobiles must be 10 digits starting 6 to 9. Re-read at send time unless a person edited the number on the draft; locked after approval.
- **Consent.** Stored on the profile: Unknown, Opted in (source required), Opted out; who and when are stamped. A bulk "Mark WhatsApp Opt-in" list action exists; it never overrides an opt-out. STOP-type keywords (whole message, any case) opt out and set WhatsApp do-not-contact; START-type keywords opt back in, but never lift a do-not-contact set by a person.
- **Message content.** Templates only for reminders; values come from ERPNext via code (customer name, invoice count, totals, dates, company). Long invoice lists go in the statement PDF, never in the message.
- **Statement PDF.** Built with Frappe's PDF tools from the draft's refreshed lines, saved as a private File on the draft and uploaded to Whats91 as the template's document header (multipart). No public URL is created.
- **Statuses.** Drafts gain Delivered and Read. Reports only move forward (Sent < Delivered < Read); Failed is accepted until Read; a late Delivered/Read after Failed restores it. Delivered and Read drafts are records, like Sent.
- **Provider outcomes.** Accepted → Sent. Queued or timeout → Sending; the hourly check looks the message up (by id, else by number and template) and never re-sends; unknown after 6 hours → Failed with a note to check Whats91 before retrying. Rate limit or 5xx before sending → stays Approved. Account problems (balance, billing) → WhatsApp paused for everyone with the reason and Managers notified; email is unaffected.
- **Dry run.** With Dry Run on, or the provider set to Dry Run, nothing reaches Whats91; the payload, PDF and a "Dry Run" log row are stored. A site-config `due_nudge_whatsapp_test_number` sends every real WhatsApp message to a tester's phone.
- **Webhook.** `/api/method/due_nudge.webhooks.whats91`, guest POST, verified before reading (shared header token and/or HMAC-SHA256 body signature; fails closed), 401 on failure with nothing stored. Events are applied idempotently.
- **Collection Message Log** holds every outgoing (email and WhatsApp) and incoming message with provider ids, statuses, timestamps, request and response.

### Whats91 compared with the spec (open with Whats91)

- No sandbox: tests use a fake provider; the live check uses the test-number override.
- No idempotency key on send: a timeout is resolved by looking the message up, not by re-sending.
- Wallet balance: no balance endpoint and no documented "empty wallet" error code yet. Account refusals are recognised by error code or by words such as balance, wallet, billing, subscription, recharge. The low-balance alert (AC-2.19) waits for a balance endpoint.
- Webhook signature header name and format, the full event list and whether Webhooks v2 is in the plan are to be confirmed; both a header token and an HMAC signature are supported.


## 18. Decisions recorded in Phase 3

Agreed with the owner before Phase 3 (payment links and auto-stop on payment).

- **One link per invoice.** An ERPNext v15 Payment Request links to one document, so each invoice gets its own Payment Request through the gateway account in Collection Settings. Due Nudge records each one in **Collection Payment Link** (invoice, amount, Payment Request, URL, expiry, status Active / Paid / Cancelled / Expired). No payment code bypasses ERPNext.
- **Presentation.** Email: a "Pay now" link per invoice in the invoice table, plus `{{ payment_link }}` ("Pay online" in the default template). WhatsApp: the rule maps **Payment Link** to a placeholder; it becomes the invoice's own checkout link when the reminder has one invoice, otherwise the reminder's **pay page** (`/dn-pay?t=<token>`), which lists the invoices with what is due on each today and their links. The token is random (24 bytes), the page is not indexed, and it stops working 4 × the link expiry after sending.
- **Links come from code only.** Templates and drafts hold markers (`https://pay-link.invalid/...`, a reserved domain that never resolves); the sender swaps them for Payment Request URLs at send time, after the pre-send balance check. A person or a model can never type a working payment link. The sent payload records the links.
- **Amount.** What the reminder chases for the invoice now (Payment Ledger, net of credits, the same calculation as the scan). An active, unexpired link for the same amount is reused; a different amount cancels the old link (its Payment Request and its open Integration Requests, so the gateway's checkout refuses the old token) and makes a new one. A link whose payment is under way (Integration Request Authorized or Completed) is never cancelled.
- **Failure is safe.** If a link cannot be made, the message goes out without it; the draft's **Payment Links** note names the invoice and reason, and an Error Log is written.
- **Expiry.** Default 7 days (Collection Settings). A daily job cancels expired links; the next reminder or the pay page makes a new one.
- **Dry run.** No Payment Request is made in dry run unless **Make Links in Dry Run** is ticked (for a sandbox gateway); messages then show the pay page address only.
- **Auto-stop.** Payment Entry, Journal Entry and Sales Invoice (credit note, or a cancelled invoice) submit and cancel trigger a background check for each affected customer: open drafts (Draft, Pending Approval, Approved) with nothing left are **Expired** and their reminders released; partly paid drafts are trimmed and re-rendered (sent back for approval if the text was edited by hand); paid or too-high links are closed; a comment on the Customer notes when nothing is left to collect. The pre-send check still runs before every send, so a payment that races a send is caught either way. Drafts already Sending or Sent are not touched.
- **Cancelled payments.** Nothing special: the next scan sees the balance again; released reminders allow the stage the line had reached, and Sent reminders still block earlier stages.
- **Part payments.** The next reminder is the next stage. A rule with **Remind Again After Part Payment** releases a Sent reminder whose line was part paid since (the reminder records the amount it chased), so the same stage can be sent again for what is left.
- **Thank-you** (off by default): a Receive Payment Entry from a customer reminded in the last 90 days queues a **Collection Thank You**. An hourly job sends it by WhatsApp (template with `{{1}}` name, `{{2}}` amount received, opt-in rules apply) or email (default template "Due Nudge - Thank You"), within dry run, kill switch, quiet hours, holidays, do-not-contact and the daily cap (a thank-you waits for the cap but is not counted in it). Not sent within 3 days → Skipped. Cancelling the payment cancels a queued thank-you.

### Gateway-specific behaviour (ERPNext v15 Payment Request, payments app)

- ERPNext links a bank Payment Entry made against the invoice to the invoice's open Payment Request (it becomes Partially Paid), which blocks a normal cancel. Due Nudge then cancels the request without that link check, because its checkout still asks for the old amount; the Payment Entry keeps its reference and no accounting entry changes. If that Payment Entry is cancelled later, ERPNext updates the cancelled request's status field; this is cosmetic.
- ERPNext refuses a new Payment Request when open requests already cover the outstanding (for example one made by hand outside Due Nudge). The reminder then goes out without that invoice's link, with the reason on the draft.
- Razorpay: the order is created when the URL is made (a network call to Razorpay); the checkout page refuses a cancelled Integration Request's token. A customer who already has an old checkout page open in the browser can still complete that open session; the payment is then recorded against the old request.
- Payment Request has no expiry field: expiry is kept on Collection Payment Link.

## 19. Direct payment gateways (Razorpay, Paytm, Mswipe)

Agreed with the owner after Phase 3: the gateway can be Razorpay, Paytm or Mswipe, as in EduConnect, and each company collects through its own gateway account.

- **Setup.** One **Collection Payment Gateway** per company: gateway (Razorpay / Paytm / Mswipe), Sandbox, Receiving Account (Bank or Cash ledger the gateway pays into), Mode of Payment, and the gateway's credentials. Secrets (Razorpay key secret and webhook secret, Paytm merchant key, Mswipe password) are Password fields: stored encrypted by Frappe, never in git or fixtures. The form lists the callback and webhook addresses to give the gateway. Paytm and Mswipe take INR only. A company without one keeps using the ERPNext Payment Gateway Account in Collection Settings (section 18, payments app); Payment Links Enabled in Collection Settings still switches all links on and off.
- **ERPNext stays the record.** Each link still has a submitted ERPNext Payment Request (with no ERPNext gateway account; its payment account is the Receiving Account) and a Collection Payment Link row that now also keeps the gateway, the gateway's reference, and on payment the Payment Entry, gateway payment id, amount and time.
- **Links come from the gateway's API, in code, at send time** (markers as in section 18):
  - Razorpay: a Payment Link per invoice (`accept_partial` false, `reference_id` = the Collection Payment Link, `expire_by` = its expiry, Razorpay's own SMS and email off). Closing the link cancels it at Razorpay, so an old amount cannot be paid any more (this closes the gap in section 18 where an open checkout page could still be paid).
  - Paytm: the checkout token lives minutes, so the reminder links to the Due Nudge pay page; the transaction (`initiateTransaction`, new order id per attempt, `<link>_<8 chars>`) starts when the customer clicks Pay.
  - Mswipe: a Pay-by-Link link per invoice (`invoice_id` = the Collection Payment Link; its TransID is kept). Mswipe has no cancel call in the API used: a closed link is still checked until a day after its expiry.
- **A payment is believed only after Due Nudge asks the gateway, server to server** (Razorpay: fetch the payment link, a captured payment; Paytm: `/v3/order/status` TXN_SUCCESS; Mswipe: `getPBLTransactionDetails` status 1). Webhooks and browser returns only say when to ask, and are checked first where the gateway signs them (Razorpay webhook: HMAC-SHA256 of the body with the webhook secret; Razorpay return: HMAC of `link|reference|status|payment` with the key secret; Paytm return: CHECKSUMHASH with the merchant key). Mswipe's return and BackPosting are not signed, so they are only triggers. An hourly job asks the gateway about every link of the last expiry period without a recorded payment, so a lost webhook or a closed browser tab loses nothing.
- **Posting.** The confirmed payment becomes a submitted Payment Entry (reference number = the gateway's payment id, so it is never posted twice). If it matches the open Payment Request, ERPNext's own Payment Request flow makes it (the request becomes Paid). Otherwise (the link was closed, or the amount differs) the entry is made against the invoice for up to its outstanding, the rest stays unallocated on the customer, and staff are told by a comment on the Customer and an Error Log. The Payment Entry then stops the chasing as in section 18.
- **Before a link is closed** (new amount, settled, expired) the gateway is asked first: a payment it already took is recorded instead; a payment in progress keeps the link open; if the gateway cannot cancel, the link is closed in Due Nudge with the reason, and the hourly check still finds a late payment.
- **Audit.** Every call to a gateway is an Integration Request (service = gateway, reference = the Collection Payment Link), with passwords, tokens, checksums and signatures replaced by `***`.
- **Failure is safe** as in section 18: the reminder goes out without the link and the reason is on the draft.
- **Not verified against live gateways yet:** run the sandbox steps in `docs/tickets/PHASE3_TEST_STEPS.md` section E per gateway before going live. Mswipe's API differs per merchant onboarding (base URL, link validity); check its BackPosting fields with Mswipe support.

## 20. Decisions recorded in Phase 4

Agreed with the owner before Phase 4 (AI wording, reply reading, Promise to Pay, Disputes). Full detail: `docs/AI.md`.

**AI setup**
- **Providers.** Claude, Gemini and DeepSeek, chosen per site in `site_config.json` under `due_nudge_ai`:
  - provider, model, an optional `classify_model`, api_key, base_url, timeout and retries;
  - for Claude, effort. Claude also uses its server-side fallback model.
- **Keys.** Never in git or Collection Settings.
- **Switches.** Collection Settings switches AI Wording and AI Reply Reading on separately. Both are off by default.

**Safety rules**
- **The AI never sends.** Every reminder or reply it touches is a draft. Reply drafts are always Manual / Pending Approval.
- **Facts are masked.** Facts become markers and code puts them back. A checker rejects the AI text when:
  - a marker is missing, changed, added or repeated;
  - it has any digit, link or email outside a marker;
  - it has HTML tags or attributes that are not allowed;
  - the length is outside 0.4× to 2.5× of the original;
  - it is not English.

  If the check fails, the plain template is used, **AI Check** becomes **Failed** (the old "Flagged" is renamed by a patch), and manual approval is required.
- **Redaction.** Customer text is redacted before it goes to the AI:
  - emails and UPI IDs, GSTIN and PAN, IFSC codes;
  - runs of 9 or more digits.

  Customer names, invoice numbers, amounts and dates are kept, because the task needs them.
- **Audit.** Every call is in AI Call Log (prompt as sent, response, tokens, latency, outcome). Managers can read it; executives cannot.

**Pauses**
- **Promise to Pay.** The listed invoices pause while the promise is Open, until the promised date plus **Promise Grace Days** (default 2).
  - A daily job closes promises that are due: **Kept**, **Partly Kept** or **Broken**. Partly Kept or Broken leads to a follow-up draft at the next stage, for what is still unpaid. At the last stage it creates a task instead.
  - A payment that covers a promise marks it Kept straight away.
- **Collection Dispute.** It pauses its invoice, or the whole customer when no invoice is set. While open, the customer is always Manual. It is assigned to the dispute assignee or the Collections Managers.
- **Collection Payment Claim.** This is "already paid". It pauses its invoice, or the whole account when no invoice is set, for **Payment Claim Pause Days** (default 7). A task goes to the payment-claim assignee or the managers. The claim becomes Confirmed Paid when the payment is recorded.
- **Starting a pause** cancels the open reminder drafts that contain the invoice.

**Customer replies**
- **What is read.** WhatsApp messages from a number that matches one customer. Email replies that Frappe's mail pull threads to a reminder draft; this needs an incoming Email Account per site.
- **What leads to an action.** Only clear replies: confidence at or above **AI Confidence Threshold** (default 70%), in English, and not suspicious.
- **Checks in code.**
  - Dates must be from today up to 90 days ahead.
  - Amounts are kept only if they appear in the text.
  - Invoice numbers must be open invoices of the customer.
- **No action.** Everything else is left for a person.
- **Reply drafts.**
  - They acknowledge a promise or a payment claim, apologise and escalate a dispute, or send the Sales Invoice PDF (default print format) or the statement.
  - They are not reminders: no balance re-check, no payment links, not counted in the daily cap.
  - WhatsApp replies go only within 24 hours of the customer's message.
- **English only** in this phase.
