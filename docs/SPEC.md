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
- high_value_threshold, auto_send_max_amount
- quiet_hours_start/end, holiday_list, daily_cap_per_customer
- channels enabled, whatsapp_provider, default email account
- ai_provider, ai_model, confidence_threshold
- payment gateway / payment link settings
- dry_run (default on): log messages instead of sending

**Collection Rule**
- customer_group (optional), stage_name, days_offset (negative = before due)
- channel, email_template (link) / whatsapp_template (name + variable map)
- approval_mode override, amount_threshold, priority, enabled

**Customer Collection Profile** (or custom fields on Customer)
- preferred_channel, preferred_language, tone
- collections_contact (Contact link), alt_contacts
- approval_mode override, do_not_contact (per channel), notes

**Collection Draft** (workflow doctype)
- customer, channel, language, stage, rule
- invoices (child table: sales_invoice, due_date, days_overdue, outstanding at draft time)
- total_outstanding, subject, body, template used
- generated_by (Rule / AI), ai_confidence, validation_status
- status: Draft → Pending Approval → Approved → Sending → Sent / Failed / Cancelled / Expired
- approved_by, approved_on, sent_on, provider_message_id, error, pre_send_outstanding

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
2. Matches Collection Rule for each customer/stage → creates a Collection Draft (aggregated across invoices where sensible).
3. AI personalizes wording inside the template; validator checks numbers.
4. Approval mode resolved → auto-approve or Pending Approval.
5. Send queue (frappe.enqueue) respects quiet hours, caps, opt-outs.
6. Pre-send check: re-read Sales Invoice outstanding; drop paid invoices; cancel the draft if total is zero.
7. Send, log provider response, update status.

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

- **A1 Draft grouping:** one draft per customer per company and currency per scan. Its rows are the customer's open **instalments** (Payment Schedule rows; an invoice without a schedule is one instalment due on its due date). The draft's stage is the most advanced stage reached by its most overdue instalment.
- **A2 Customer Collection Profile:** a separate DocType, not custom fields on Customer. It keeps ERPNext's Customer untouched and makes uninstall clean.
- **A3 Dry run:** a draft that reaches the send step is marked Sent with `is_dry_run` and a stored payload preview. No Email Queue record is created.
- **A4 / D2 Recipients:** To is the profile's collections contact, else the customer's primary contact, whichever has an email. The Customer's own email field is not used. Other profile contacts are CC'd only when "CC on email" is ticked on their row (off by default). Emails are read from Contact at draft time and checked again at send time.
- **A5 Version:** Frappe/ERPNext v15 (15.130.0 / 15.128.0 on the dev bench). Code avoids APIs removed in v16.
- **D1 Balance change after approval:** at send time the balances are re-read. Paid instalments are dropped and part-paid ones refreshed. If nothing remains, the draft is cancelled. If the message was not edited by hand, it is re-rendered with the new figures and sent. If it was edited by hand, it goes back to Pending Approval.
- **D3 Workflow:** besides the ticket's transitions, the workflow keeps "Send Back" (Pending Approval → Draft) and "Retry" (Failed → Approved, Collections Manager). Rejecting from Pending Approval and cancelling an approved draft both require a reason.
- **Kill switch:** blocks all sending. The daily scan still runs, so drafts are ready, and the run notes that the kill switch was on.
- **Multi-company:** one global Collection Settings. Drafts never mix companies or currencies.
