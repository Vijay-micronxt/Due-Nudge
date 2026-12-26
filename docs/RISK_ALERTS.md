# Risk alerts

A risk alert warns people about a customer. **It never pauses, holds or changes a reminder.**
Reminders keep following the rules, approvals, disputes and promises as before.

Code: `due_nudge/risk.py`. Records: **Collection Risk Alert** (one per alert) and **Collection
Risk State** (the last payer rating seen per customer). Settings: Collection Settings, section
"Risk Alerts", and the "Big Balance Alert At" column of the amount limits per currency.

## When an alert is raised

| Alert | Severity | Checked | Raised when |
|---|---|---|---|
| Rating Drop | High if the new rating is D, else Medium | daily | The payer rating is worse than at the last check (A → B → C → D). "New" is ignored. The first check of a customer only records its rating. |
| Paying Slower | Medium | daily | Invoices due in the last 90 days were paid, on average, at least 15 days later than the older ones of the last year. Resolves itself when that is no longer true. |
| Broken Promise | High | at once, plus a daily sweep of the last 7 days | A Promise to Pay closes as Broken (nothing paid by the promised date plus the grace days). Once per promise, ever. |
| Dispute Opened | Medium | at once, plus a daily sweep of the last 7 days | A Collection Dispute is created, by hand or from a customer's reply. Once per dispute, ever. |
| Over Credit Limit | High | daily | Outstanding is above the credit limit for that company. Both come from ERPNext's own functions (`get_credit_limit`, `get_customer_outstanding`), so the limit falls back from the customer to the customer group to the company, and unbilled sales orders count, as in ERPNext's credit check. Resolves itself when back within the limit. |
| Big Balance 60 Days / 90 Days | Medium / High | daily | The customer's overdue balance in a company (company currency) is at least the "Big Balance Alert At" amount for that currency, and the oldest overdue invoice is 60+ (or 90+) days past due. With no amount set for a currency, there is no big-balance alert in it. The 90-day alert replaces the 60-day one; both resolve themselves when the balance drops below the level. |

While an alert of the same kind for the same customer (and company, where it applies) is Open
or Acknowledged, no second one is made.

## Who hears about it

- **ERPNext bell** (setting "Notify in ERPNext (Bell)"): a notification of type Alert to the
  customer's Account Manager (Customer → Account Manager), or to every enabled Collections
  Manager when none is set. This notification never sends email.
  The same notification shows in the web app's bell (top right); reading it in one place
  marks it read in the other.
- **Daily email digest** (setting "Daily Email Digest"): one email with every alert not yet in a
  digest, newest week only, to the "Digest Recipients" or else every Collections Manager.
  - Dry run on: nothing is sent; each alert shows "Dry run (not sent)".
  - Kill switch on: the digest waits until it is off.
  - Each alert records whether it went out (Daily Digest field).

## Handling an alert

Open → **Acknowledged** (someone is on it) → **Resolved**. A note can be added at each step; it
is kept with who and when. A resolved alert can be reopened. Managers and executives can do all
three; the change history is kept (track changes).

## Schedule

`daily_long`: after the aging scan, `risk.scheduled_run` runs the checks and then the digest.
Managers can also queue the checks now from the web app (no digest).
