# Phase 3 manual test steps (payment links and auto-stop on payment)

How to run the Phase 3 test cases (`docs/tickets/ALL_TICKETS.md`, Ticket 3) by hand. The automated tests
(`test_payment_links`, `test_settlement`) cover the logic with a fake gateway and never call a payment
provider. This file covers the browser steps and the one sandbox run.

Use the dev bench and a test site only (`duenudge.test` here), never a client or production site.

## 0. Prepare

```bash
cd ~/frappe-bench
bench get-app payments --branch version-15      # once, if the payments app is not on the bench
bench --site duenudge.test install-app payments
bench --site duenudge.test execute due_nudge.tests.ticket_data.create
bench --site duenudge.test execute due_nudge.tests.ticket_data.create_payments
bench start
```

Set up a **test** gateway before the link cases (section A needs one; sections B and C do not):

1. Razorpay Settings: enter the Razorpay **test mode** key and secret (never live keys, never in git).
2. Payment Gateway Account: gateway Razorpay, currency INR, a bank or cash account of "Due Nudge Demo Pvt Ltd".
3. Run `create_payments` again: it turns payment links on with that account. Dry Run stays on.
4. For link cases while in dry run, tick **Make Links in Dry Run** in Collection Settings > Payment Links.

| Key | Customer | Invoices | Used for |
|---|---|---|---|
| PL1 | Tau Two Invoices | 12,000 (D-10), 8,000 (D-12) | P3-TC-01, 02, 06 |
| PL2 | Upsilon Part Payer | 50,000 (D-10) | P3-TC-07, 15 |
| PL3 | Phi Journal Settled | 6,000 (D-9) | P3-TC-16 |
| PL4 | Chi Credit Note | 7,000 (D-11) | P3-TC-17 |
| PL5 | Psi Five Invoices | 1,500 to 5,500 (D-8 to D-25) | P3-TC-18 |

## A. Links

- **Settings (AC-3.01)** Collection Settings > Payment Links: ticking Payment Links Enabled without a gateway account
  is refused. Expiry defaults to 7.
- **P3-TC-01** Run Scan Now. Open PL1's draft: each invoice row has "Pay now" and the text says
  *(link added when sent)*. Approve it and run the send queue. On the Sent draft, **Payment Links** says
  "2 payment link(s) ready"; Sent Payload's message has two different Razorpay URLs and a pay page address.
  Collection Payment Link shows two Active links, each with its own Payment Request (status Initiated) for 12,000
  and 8,000.
- **P3-TC-02** Make another draft for PL1 (for example Cancel the sent one's follow-up and scan again the next day,
  or send a second stage). The same two links are reused: no new Payment Request while the amount is the same.
- **P3-TC-03** In Razorpay Settings, change the key to a wrong value, scan and send a reminder for PL4. The email
  goes out without "Pay now"; **Payment Links** on the draft says "No link for: … (reason)"; an Error Log exists.
  Restore the key.
- **P3-TC-09** In Collection Payment Link, set an Active link's Expires On to yesterday and run
  `bench --site duenudge.test execute due_nudge.payments.expire_links`. It becomes Expired; the next reminder or the
  pay page makes a new link.
- **P3-TC-12** No link can be typed: the draft body holds `https://pay-link.invalid/...` markers only. An edited
  body keeps them; the real URL appears only in the sent payload.
- **P3-TC-18** PL5: the email lists five invoices, each with its own link; the "Pay online" link opens the pay page
  with five rows and the total due.
- **WhatsApp** On a rule, map a placeholder to **Payment Link** (needs a template with one more placeholder). One
  invoice: the value is that invoice's checkout link. Several invoices: the pay page.

## B. Payments stop the chasing

Use a pending or approved draft each time. The check runs as a background job right after the submit, so give
the worker a few seconds and reload the draft.

- **P3-TC-05** PL3 or PL4: create a Payment Entry for the full invoice and submit. The draft becomes **Expired**,
  reason "Paid: nothing left to collect after Payment Entry …"; the Customer timeline says "nothing left to collect;
  reminders stop". Run Scan Now: no new draft.
- **P3-TC-06** PL1: pay the 12,000 invoice in full. The draft keeps only the 8,000 invoice, total 8,000, text
  re-rendered (a comment explains it). If the text had been edited by hand, the draft goes back to Pending Approval.
- **P3-TC-07 / 15** PL2 after its reminder was sent with a link for 50,000: Payment Entry for 20,000 by bank.
  The 50,000 link is Cancelled ("Amount due fell from 50000 to 30000"), its Payment Request is cancelled and the old
  checkout page refuses the token. The next reminder (next stage, or the same stage if the rule has **Remind Again
  After Part Payment**) shows 30,000 and a new link for 30,000. The pay page shows 30,000 with a button that makes
  the new link.
- **P3-TC-08** Cancel the Payment Entry from P3-TC-05. Run Scan Now: a new draft appears at the stage the invoice had
  reached.
- **P3-TC-16** PL3: Journal Entry crediting the customer's receivable with Reference Type Sales Invoice: draft Expired.
- **P3-TC-17** PL4: create a credit note (Return) for the full invoice: draft Expired.
- **P3-TC-04 / 14** Approve a draft, stop the worker (`bench stop` or before the hourly job), pay the invoice, then
  run the send: the draft is Cancelled ("All invoices are paid") and no Payment Request is made.

## C. Thank-you (P3-TC-11)

- Off by default: a payment from a reminded customer creates no Collection Thank You.
- Collection Settings > Payment Links: tick **Send Thank-you After Payment**, keep the template
  "Due Nudge - Thank You". Pay an invoice of a customer whose reminder was sent before today. A Collection Thank You
  is Queued; the hourly job (or `bench --site duenudge.test execute due_nudge.settlement.process_thank_yous`) moves it
  to Dry Run with a Message Log row. During quiet hours or with the kill switch on it stays Queued; a do-not-contact
  customer is Skipped. If the reminder went out today and the daily cap is 1, it waits until tomorrow.

## D. Sandbox payment (P3-TC-10)

1. Razorpay test keys as in section 0; untick Dry Run only on the test site, with the outgoing email account pointing
   at a test mailbox.
2. Send PL4's reminder, open "Pay now" from the mailbox and pay with a Razorpay test card.
3. Expect: the Payment Request is Paid and ERPNext makes the Payment Entry; the Collection Payment Link becomes Paid;
   open drafts of PL4 expire; no further reminder.
4. Tick Dry Run again when done. Record screenshots for the ticket.

## E. Direct gateways: Razorpay, Paytm, Mswipe (sandbox only)

Test site only, with **sandbox / test** credentials. Enter credentials in the form, never in chat, tickets or git.

0. Collection Payment Gateway > New: Company, Gateway, **Sandbox** ticked, Receiving Account (a Bank or Cash ledger
   of that company, INR for Paytm and Mswipe), Mode of Payment, credentials, **Enabled**. Save; the form lists the
   addresses to give the gateway. The site must be reachable from the internet for returns and webhooks (the hourly
   check works without that: `bench --site <site> execute due_nudge.gateways.reconcile`).
   Collection Settings: Payment Links Enabled; for a dry-run site tick **Make Links in Dry Run**.

- **GW-TC-01 Razorpay link.** Send a one-invoice reminder. The Collection Payment Link has Gateway Razorpay and a
  `plink_...` reference; the message links to `rzp.io/...`; the Razorpay dashboard shows the link with the amount,
  expiry, and SMS/email off. Integration Request (service Razorpay) shows the call without the key secret.
- **GW-TC-02 Razorpay payment.** Pay with a test card. The browser returns to the pay page with "Thank you".
  The link is Paid with the Payment Entry and `pay_...` id; the Payment Request is Paid; the invoice is paid; open
  drafts expire. With the webhook set, a second delivery does not make a second Payment Entry.
- **GW-TC-03 Razorpay cancel.** Make a part payment at the bank on an invoice with an active link. The link is
  Cancelled and the Razorpay dashboard shows it cancelled; opening the old link refuses payment.
- **GW-TC-04 Paytm.** Send a reminder: the message links to the pay page (`/dn-pay?t=...&i=...`), nothing is
  created at Paytm yet. Click Pay now: Paytm's staging checkout opens for the invoice amount. Pay with Paytm's test
  instrument: back on the pay page with "Thank you"; link Paid, Payment Entry with the Paytm TXNID.
- **GW-TC-05 Mswipe.** Customer with a mobile number. Send a reminder: the message has Mswipe's link. Pay in UAT:
  back on the pay page; link Paid, Payment Entry with the IPG id. A customer without a mobile number gets the
  reminder without a link ("Mswipe needs the customer's mobile number" on the draft).
- **GW-TC-06 Late payment.** Close a link (pay the invoice at the bank), then pay the old Mswipe link anyway (or a
  Paytm checkout opened earlier). The hourly check posts the money as a Payment Entry with the excess unallocated,
  comments on the Customer and writes an Error Log "check payment on PL-...".
- **GW-TC-07 Forged notices.** A Razorpay webhook with a wrong signature gets 401 and records nothing; a Paytm return
  with a bad checksum or an Mswipe return for an unpaid TransID records nothing.
