# Phase 2 manual test steps (WhatsApp via Whats91)

How to run the Phase 2 test cases (`docs/tickets/ALL_TICKETS.md`, Ticket 2) by hand. The automated
tests (`test_whats91_provider`, `test_whatsapp_admin`, `test_whatsapp_templates`, `test_whatsapp_channel`,
`test_whatsapp_sending`, `test_whatsapp_inbound`) cover the logic with a fake provider and never call
Whats91. This file covers the browser steps and the one sandbox run.

Use the dev bench and a test site only (`duenudge.test` here), never a client or production site.

## 0. Prepare

```bash
cd ~/frappe-bench
bench --site duenudge.test execute due_nudge.tests.ticket_data.create
bench --site duenudge.test execute due_nudge.tests.ticket_data.create_whatsapp
bench start
```

`create_whatsapp` turns WhatsApp on with the **Dry Run** provider (nothing can be sent), adds a local copy
of an approved template `dn_payment_reminder` (4 values, document header), switches the ticket rules to
"WhatsApp, else Email" with that template and Attach Statement PDF, and adds these customers. The mobile
numbers are dummies.

| Key | Customer | Set-up | Expected after a scan |
|---|---|---|---|
| WA1 | Nu WhatsApp Traders | mobile, opted in | WhatsApp draft, number 919000000001, values: name, 1, ₹ 18,000.00, company |
| WA2 | Xi No Number Stores | opted in, no mobile | email draft (run log: no valid WhatsApp number) |
| WA3 | Omicron Opted Out | mobile, opted out | email draft (run log: opted out) |
| WA4 | Rho Consent Unknown | mobile, no consent | email draft (run log: no WhatsApp opt-in) |
| WA5 | Pi Bulk WhatsApp | mobile, opted in, 30 invoices | WhatsApp draft, values: name, 30, total; the PDF lists all 30 |
| WA6 | Sigma Shared Number | same number as WA1, no consent | email draft; an incoming message from the number matches WA1 and WA6 |

Phase 1 customers (C1 to C8, RV1 to RV4) have no WhatsApp consent, so they keep getting email (P2-TC-22).

## A. Settings and templates

- **P2-TC-01** On a fresh site, Collection Settings shows WhatsApp Provider = Dry Run and WhatsApp off.
- **P2-TC-02** Open rule "Overdue 7", remove the row for placeholder 4, save. Blocked; the message names `{{4}}`.
- **Sync** (needs a Whats91 token, see section E): Collection Settings > WhatsApp > **Sync Templates**.
  Templates appear in Collection WhatsApp Template with Meta's status and placeholder counts.

## B. Drafts and sending (Dry Run)

- **P2-TC-25 / 26** Collection Settings > **Run Scan Now**. Check the table above in the Collection Run log
  (each line shows the channel and, for email, why WhatsApp was not used).
- **P2-TC-03** Approve WA1's draft. After the send job: status Sent, Dry Run ticked, Sent Payload has the number,
  template and values; a private PDF `Statement-…pdf` is attached; Collection Message Log has one "Dry Run" row.
- **P2-TC-30** Open WA5's draft: the message shows the count (30) and total, not a list. Open the attached PDF
  after sending: 30 rows and the total.
- **P2-TC-05** Tick Kill Switch, approve WA5's draft. It stays Approved, Status Reason "Waiting: Kill switch is on".
- **P2-TC-06** Quiet hours, holiday and daily cap behave as for email (status reason "Waiting: …").
- **P2-TC-27** With the cap at 1, send an email draft and a WhatsApp draft for the same customer on one day:
  the second waits with "Daily cap per customer reached". (Set a profile's consent to opted in on a Phase 1 customer
  and change one of its drafts' channel via a new scan to reproduce, or rely on `test_cap_shared_with_email`.)
- **P2-TC-07** Approve a WhatsApp draft, pay the invoice in full, run the send: Cancelled, "All invoices are paid".
- **Number edits** On a Pending Approval WhatsApp draft, change WhatsApp Number to `098450 12345`: it saves as
  `919845012345`, "Number From" becomes Edited. After approval the number is locked.
- **Opt-out before send** Approve WA1's next draft, then set WA1's consent to Opted out and run the send: the draft is
  Cancelled ("…released…"); the next scan creates an email draft for the same stage.

## C. Incoming messages and webhooks

The endpoint is `https://<site>/api/method/due_nudge.webhooks.whats91`. It refuses requests (401) unless the
verification header and/or signature match, and answers 404 while the provider is Dry Run.

- **P2-TC-10** `curl -X POST <endpoint> -d '{}' -H 'Content-Type: application/json'` with the provider set to
  Whats91: 401, nothing in Collection Message Log, one Error Log "Whats91 webhook refused".
- **P2-TC-11 / 12 / 13 / 14 / 17 / 28** In the sandbox run (section E), or with the automated tests
  `test_whatsapp_inbound`: status sent → delivered → read updates the draft and the log; read before delivered
  stays Read; repeated events change nothing; "STOP", " stop ", "Stop" opt the customer out, cancel open WhatsApp
  drafts and log it; "START" opts back in; an unknown number is logged with "No customer has this number".
- **P2-TC-15 / 16** Open an incoming message in Collection Message Log (within 24 hours): **Reply on WhatsApp** is
  offered and the reply is logged with In Reply To. Older than 24 hours: no button; the server refuses too.

## D. Errors

- **P2-TC-18** Provider rejects (4xx): draft Failed with the provider's code and message; **Retry** sends again.
- **P2-TC-19** Timeout: the draft stays Sending ("No clear answer…"); the hourly check looks the message up by id or
  by number and template and never re-sends. Still unknown after 6 hours: Failed with "Check its reports … before you Retry".
- **Wallet** If Whats91 refuses for the account (balance, billing): WhatsApp Paused is ticked with the reason, Collections
  Managers get a notification, drafts stay Approved. Email continues. Untick to resume.

## E. Sandbox run (P2-TC-24)

1. In `sites/duenudge.test/site_config.json` set `"due_nudge_whatsapp_test_number": "91XXXXXXXXXX"` (your own phone).
   Every real WhatsApp send then goes to that number; the payload records the customer's number.
2. Collection Settings: WhatsApp Provider = Whats91, paste the API token (password field), Sender Number,
   **Test Connection**, **Sync Templates**, **Register Webhook** (needs a public HTTPS URL for the site).
3. Point the ticket rules at a real approved template (same 4 values, document header) and save.
4. Untick Dry Run, scan, approve WA1, send. Expect the message on your phone with the PDF; the draft goes Sent →
   Delivered → Read as webhooks arrive. Incoming messages are matched by the sender's number, so to test STOP put
   your phone number on WA1's contact first; then reply "STOP": WA1 is opted out and logged; "START" opts back in.
5. Tick Dry Run again and remove the test number when done. Record screenshots or the Message Log for the ticket.
