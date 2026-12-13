# Reports

Due Nudge's reports read ERPNext data (Payment Ledger, Sales Invoice) and Due Nudge's own
records. Nothing is estimated. Amounts are in the company's currency. The web app shows them
under Overview, Effectiveness and Promises; the same data is in ERPNext desk as the Script
Reports **Collection Effectiveness**, **Promise to Pay Tracker** and **Collections Worklist**
(with Excel export).

Code: `due_nudge/reports.py`. Tests: `due_nudge/tests/test_reports.py`.

## Definitions

**Reminder.** A Collection Draft of type Reminder that was sent (Sent, Delivered or Read).
Replies to customers are not counted. Dry-run sends are left out unless "include dry run" is
on, because they never reached a customer.

**Collected after a reminder.** A payment against an invoice that was in a sent reminder,
posted 0 to N days after the reminder was sent. N is 14 by default and can be 7, 14 or 30.
A payment is a Payment Entry or Journal Entry in the Payment Ledger. Credit notes are not
money collected and are left out. Each payment counts once, for the last reminder sent before
it that contained the invoice.

**Amount chased.** The reminder's outstanding per invoice when it was sent (the pre-send
check), in company currency.

**Collected %.** Collected / amount chased. **Reminders paid %.** Share of reminders with at
least one payment counted. **Days to pay.** Days from sending to the first payment counted.
**Still counting.** Reminders sent less than N days ago; their numbers can still go up.

**Reply rate.** Share of reminders followed by any message from the customer (Collection
Message Log, direction In) within 7 days.

**Wording.** "AI" if the reminder text was written by AI wording (Phase 4), otherwise
"Template".

**Recovered (dashboard).** Payments in the week or month on invoices that had been in a sent
reminder before the payment date. **Collected** is every payment in the period.

**Money in, last 12 weeks (dashboard).** Payments per week (Monday start) for the last 12
weeks, split the same way: on an invoice that had a reminder sent on or before the payment
date, or other payments.

**Reminders sent, last 12 weeks (dashboard).** Sent reminders per week, by channel (Email,
WhatsApp). Dry-run sends only when "include dry run" is on.

**Overdue by payer rating (dashboard).** The company's overdue amount and customers, grouped
by each customer's payer rating (A to D, or New).

**Headline cards.** Total overdue, waiting for review, sent today, failed and collected in 7
days are for the chosen company, in its currency (`dashboard_stats(company)`; the default
company when none is given).

**Stuck.** A customer with an invoice more than 60 days overdue, and no payment, promise or
reply in the last 30 days.

**DSO** (days sales outstanding) at a month end: receivables then (Payment Ledger, so
advances and credit notes are netted) / credit sales of the 90 days up to then (submitted
Sales Invoices, returns netted) × 90. The current month uses today.

**Promise kept rate.** Kept / (kept + partly kept + broken). Open and cancelled promises are
not counted.

## Payer rating

From the customer's invoices due in the last year, weighted by amount:

- days late: for a paid invoice, the date of the last payment or credit minus the due date;
  for an open overdue invoice, the days overdue so far;
- promises broken or only partly kept in the last 180 days;
- any invoice still open more than 90 days after its due date.

| Rating | Meaning | Rule |
|---|---|---|
| A | Pays on time | average up to 7 days late, no broken promise |
| B | Pays a little late | up to 30 days late, or 1 broken promise |
| C | Often late | up to 60 days late, or 2 broken promises |
| D | High risk | more than 60 days late, 3 or more broken promises, or an invoice more than 90 days overdue |
| New | Not enough history | fewer than 2 invoices due in the last year |

Each rating carries its reasons in plain words, and "Paying more slowly in the last 90 days"
when the recent average is 15 or more days worse than before. The rating is information for
people only: Due Nudge never puts an account on hold or changes a credit limit.

Invoice due dates are used, not instalment due dates.

## Statement of account

`statement_of_account(customer)` renders every open invoice of the customer, credits on
account applied, with the same template as the WhatsApp statement PDF.
