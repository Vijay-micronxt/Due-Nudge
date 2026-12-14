# WhatsApp templates

How WhatsApp message templates are written in Whats91, brought into Due Nudge, and used by
Collection Rules. For the WhatsApp channel set-up (token, webhook, opt-in) see the README,
section "WhatsApp (Phase 2)".

## Why templates

WhatsApp only lets a business start a conversation with a message template that Meta has
reviewed and approved. A payment reminder is a business-started message, so every WhatsApp
reminder uses one. A template is fixed text with numbered blanks (`{{1}}`, `{{2}}`, …). Meta
approved the exact text, so Due Nudge never changes the wording: it only fills the blanks, and
the values always come from ERPNext data.

Email is different: email wording lives in Email Templates and can be edited freely.

## The flow

```
Whats91 dashboard          Due Nudge (ERPNext)                          Customer
-----------------          -------------------                          --------
1. Create template  ──►  Meta review
                          2. Sync Templates ──► Collection WhatsApp Template (local copy, status)
                          3. Collection Rule: template + placeholder values
                          4. Scan: draft with the blanks filled from ERPNext
                          5. Approve ──► pre-send balance check ──► Whats91 send API ──►  message
                          6. Webhooks: delivered / read / replies / template status
```

1. **Create** the template in the Whats91 dashboard. Whats91 submits it to Meta; it becomes
   APPROVED, REJECTED or stays PENDING.
2. **Sync Templates** (Collection Settings > WhatsApp ▾ > Sync Templates, Collections Manager)
   calls the Whats91 API to list the account's templates and read each one. Each template is
   added to, or updated in, **Collection WhatsApp Template** (`/app/collection-whatsapp-template`)
   with its name, language, Meta status, body text, header type and the number of `{{n}}`
   blanks. Syncing sends nothing. Due Nudge never creates or edits a template in Whats91.
3. **Status changes** (PENDING → APPROVED, or a later PAUSED or REJECTED) reach Due Nudge either
   through the webhook (Collection Settings > WhatsApp ▾ > Register Webhook, once per site; the
   site must be on public HTTPS) or by pressing Sync Templates again.
4. **Collection Rule**: channel "WhatsApp, else Email" (or "WhatsApp"), the WhatsApp Template,
   and **Placeholder Values**, one row per blank. The rule does not save unless the template is
   APPROVED, every blank has a value, and a template with a Document header has **Attach
   Statement PDF** ticked.
5. **Scan**: for a customer who can get WhatsApp (channel on, not do-not-contact, opted in when
   "Require WhatsApp Opt-in" is on, a valid mobile number), the draft gets the template and its
   values. The approval queue shows the finished message. Others fall back to email.
6. **Send**: after approval the outstanding balance is read again, then the template name,
   language, values and (if ticked) the statement PDF go to Whats91. With Dry Run on, this is
   only logged.

## Placeholder value sources

| Source | Example | Notes |
| --- | --- | --- |
| Customer Name | Sri Lakshmi Traders | |
| Contact Name | Ravi Kumar | Falls back to the customer name |
| Company | Srinath Collective | The invoices' company |
| Invoice Count | 3 | Invoices on the reminder |
| Total Outstanding | ₹ 72,300.00 | Includes the currency symbol: do not type ₹ in the template |
| Oldest Due Date | 15-12-2026 | Site date format |
| Due Date | 15-12-2026 | Due date of the invoice that set the stage |
| Days Overdue | 12 | Of the most overdue invoice |
| Invoice Numbers | SINV-001, SINV-002 and 3 more | Long lists are cut; prefer the PDF |
| Stage | Overdue 7 | The rule's stage name |
| Today | 14-12-2026 | |
| Payment Link | https://… | Needs payment links (Phase 3) |

## Rules Meta enforces (most common rejections)

- Category **Utility** for payment reminders on existing purchases. Marketing is stricter and
  costs more.
- The body must not start or end with a `{{n}}`, and two `{{n}}` must not be next to each other.
- Enough real words around the values; no offers, discounts or urgency wording in a Utility
  template.
- A sample value for every `{{n}}` when submitting, and a sample PDF for a Document header.
- Due Nudge does not support placeholders in the header or in button URLs, or image and video
  headers. Plain quick-reply buttons and a static footer are fine.
- A value can be at most 200 characters, with no new lines.

## Recommended templates

Names are lowercase with underscores and cannot be changed after submitting. Language English
(`en` or `en_IN`).

### `dn_payment_due_today`: due soon or due today (gentle)

Header: none. Rules: Pre-due (−3), Due today (0).

> Dear {{1}},
>
> This is a friendly reminder that {{2}} invoice(s) amounting to {{3}} with {{4}} fall due on {{5}}.
>
> If you have already arranged the payment, please ignore this message. For any questions, simply reply here and our accounts team will assist you.
>
> Thank you for your continued business.

| `{{n}}` | Sample for Meta | Placeholder value |
| --- | --- | --- |
| 1 | Sri Lakshmi Traders | Customer Name |
| 2 | 2 | Invoice Count |
| 3 | ₹ 45,600.00 | Total Outstanding |
| 4 | Srinath Collective | Company |
| 5 | 15-12-2026 | Oldest Due Date |

### `dn_payment_overdue`: first follow-ups (polite)

Header: none. Rules: Overdue 7, Overdue 15.

> Dear {{1}},
>
> Our records show that {{2}} invoice(s) totalling {{3}} with {{4}} are now overdue, the oldest by {{5}} days.
>
> We kindly request you to arrange the payment at the earliest. If the payment has already been made, please share the details by replying to this message so we can update our records.
>
> Thank you.

| `{{n}}` | Sample | Placeholder value |
| --- | --- | --- |
| 1 | Sri Lakshmi Traders | Customer Name |
| 2 | 3 | Invoice Count |
| 3 | ₹ 72,300.00 | Total Outstanding |
| 4 | Srinath Collective | Company |
| 5 | 12 | Days Overdue |

### `dn_payment_final_notice`: final notice (firm, courteous)

Header: **Document** (upload any sample PDF when submitting). Rule: Final notice (30), with
**Attach Statement PDF** ticked.

> Dear {{1}},
>
> Despite our earlier reminders, {{2}} invoice(s) amounting to {{3}} with {{4}} remain unpaid, the oldest being {{5}} days past due. The statement of account is attached for your reference.
>
> We request you to clear the outstanding amount within 7 days, or reply to this message to discuss a payment schedule with our accounts team.
>
> We value our association and look forward to your prompt response.

Same placeholder values as `dn_payment_overdue`.

### `dn_payment_thank_you`: after payment (optional)

Header: none. Set as **Thank-you WhatsApp Template** in Collection Settings (used when "Send
Thank-you After Payment" is on). Due Nudge fills `{{1}}` with the customer name and `{{2}}` with
the amount received; no rule mapping is needed.

> Dear {{1}},
>
> We have received your payment of {{2}}. Thank you for settling your account with us.
>
> For any queries regarding your account, please reply to this message.

Optional footer for all: `Srinath Collective · Accounts` (at most 60 characters).

## Checklist for a new site

1. Collection Settings > WhatsApp: WhatsApp Channel Enabled, provider Whats91, API token
   (password field, never in git), Sender Number. Save.
2. WhatsApp ▾ > **Test Connection**.
3. Create the templates above in Whats91 and submit them.
4. WhatsApp ▾ > **Sync Templates**: they appear as PENDING.
5. WhatsApp ▾ > **Register Webhook**, so approvals and delivery updates arrive by themselves.
6. When APPROVED: set each rule's channel, template and placeholder values.
7. Opt-ins: "Require WhatsApp Opt-in" is on by default. Mark consenting customers Opted in
   (customer profile, or Customer list > Actions > Mark WhatsApp Opt-in).
8. Keep **Dry Run** on, scan, and read a WhatsApp draft in the approval queue.
9. For a first real message, set `due_nudge_whatsapp_test_number` in the site config (every
   real WhatsApp send goes to that number), untick Dry Run, approve one draft, check the phone,
   then tick Dry Run again and clear the test number.

## Changing a template

Edit it in Whats91 (it goes back to Meta for review), then Sync Templates. If the number of
blanks changes, update the Placeholder Values on every rule that uses it; drafts whose values no
longer match the template are refused at send time with a message saying to sync and check the
rule.

## Troubleshooting sync

- **"(body not returned by the provider; sync again)"** on a template: Whats91's reply for that
  template had no body text. Due Nudge reads the body from `components` (a list or a JSON string),
  `templateComponents`, `body` / `header` / `buttons`, or `bodyText`. The Sync Templates message
  lists `<template>: no body text in the provider's reply (fields: ...)` with the field names
  Whats91 sent (never their values). Pending templates may come back without a body until Meta
  approves them; sync again after approval. If an approved template still shows this, share the
  field list so that shape can be supported.
- **"A template without a name or id was skipped"**: the list returned a row with nothing to
  look it up by; the message lists its field names.
