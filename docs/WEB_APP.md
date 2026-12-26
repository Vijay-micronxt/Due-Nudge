# Due Nudge web app: API and sign-in

The web app (repository `due-nudge-knowledge-garden`, hosted separately, for example on
AWS Amplify) talks to an ERPNext site through `due_nudge/api.py`. The API runs as the
signed-in user and goes through the same workflow, controller checks and permissions as
the desk. Nothing in the API sends a message: approving queues the draft, and the send job
applies dry run, the kill switch, quiet hours, daily caps and the pre-send balance check.

## Methods

All under `/api/method/due_nudge.api.<method>`. GET methods take query parameters; POST
methods take form or JSON parameters. Lists are passed as JSON arrays.

| Method | HTTP | Who | What |
| --- | --- | --- | --- |
| `me` | GET | app users | email, full name, `manager` or `executive` |
| `get_my_profile` | GET | app users | your email, name, mobile, roles, last sign-in, password change date, two-factor |
| `update_my_profile(first_name, last_name, mobile_no)` | POST | app users | your own name and mobile (where reset codes go by WhatsApp); stored as `+<country><number>` |
| `change_password(old_password, new_password)` | POST | app users | needs the current password; site password policy applies; 10 per hour |
| `get_settings` | GET | app users | switches and limits the app shows; never secrets |
| `set_kill_switch(on)` | POST | managers | stop (1) or resume (0) all sending |
| `list_drafts(status, stage, customer_group, min_amount, max_amount, search, page, page_size, needs_contact, channel, min_days_overdue, escalated, from_date, to_date, sort)` | GET | app users | page of drafts with invoice lines; `status` is a JSON list; `needs_contact=1` only those with no email or WhatsApp number (the answer's `needs_contact` counts them across the queue); `channel` Email or WhatsApp; `min_days_overdue` on the oldest invoice when the reminder was prepared; `escalated=1` only those with a reason to look closer; `from_date`/`to_date` the day it was prepared, both included; `sort` newest (default), oldest, amount or overdue |
| `count_drafts` | GET | app users | count per status |
| `get_draft(name)` | GET | app users | one draft, with `body`, `body_preview` and `payment_links` |
| `approve_drafts(names)` | POST | approvers | workflow Approve, one by one; returns `done` and `skipped` with reasons |
| `reject_drafts(names, reason)` | POST | app users | workflow Reject with the required reason; final |
| `undo_decision(names)` | POST | app users | workflow Undo Approval: back to Pending Approval while not yet sending |
| `cancel_draft(name, reason)` | POST | app users | Cancel (or Reject when pending) with a reason |
| `retry_draft(name)` | POST | managers (workflow) | Failed back to Approved |
| `update_draft(name, subject, body, recipients, cc, whatsapp_number)` | POST | app users | edit before approval; marks the draft as edited by hand; `whatsapp_number` for WhatsApp reminders |
| `reset_draft_to_template(name)` | POST | app users | wording back to the rule's email template for the draft's own lines |
| `list_rules` | GET | app users | reminder steps |
| `dashboard_stats(company)` | GET | app users | for one company (default company if none): overdue total and aging in its currency, queue counts, recent collections |
| `list_runs(limit)` | GET | app users | recent scans with counts and skip reasons |
| `get_run(name)` | GET | app users | one scan with its errors and per-customer log |
| `run_scan_now` | POST | managers | queue a scan now (same checks as the daily scan) |
| `list_activity(search, target_type)` | GET | app users | the newest 200 comments and changes on Due Nudge records the user may read |
| `get_worklist(search, customer_group, sort, overdue_only, owner, rating, stage)` | GET | app users | one row per customer and currency: totals, aging, last reminder, approval mode, payer rating with reasons, next action, promise and dispute status, account manager; filters `owner` (account manager), `rating` (A, B, C, D, New), `stage` (last step sent) |
| `report_companies` | GET | app users | companies to report on, default first, with currency |
| `report_dashboard(company, include_dry_run)` | GET | app users | this week and this month (collected, recovered after a reminder, promised, disputed), stuck customers, open promises and disputes, 12-month DSO, top 10 overdue, 12 weeks of money in (after a reminder / other) and reminders sent by channel, overdue by payer rating |
| `list_risk_alerts(status, alert_type, severity, company, customer, page, page_size)` | GET | app users | risk alerts, high first then newest; Open and Acknowledged unless `status` (list) is given |
| `risk_alert_counts(company, customer)` | GET | app users | `open`, `acknowledged`, `high_open` |
| `update_risk_alert(name, action, note)` | POST | app users with write | `acknowledge`, `resolve` or `reopen`, with an optional note; changes no reminder |
| `run_risk_checks_now()` | POST | managers | queue today's risk checks (no digest) |
| `notifications(limit)` | GET | app users | the header bell: your own notifications of the last 30 days about Due Nudge records (newest first, at most 50, default 20), `unread` count, and `pending_approval` / `pending_replies` (reminders and reply drafts waiting for approval); see below |
| `mark_notifications_read(names)` | POST | app users | marks your own bell items read: the given names (JSON list), or all when none are given; returns `marked` |
| `report_effectiveness(company, from_date, to_date, window, include_dry_run)` | GET | app users | reminders sent in the period, money collected within `window` (7, 14 or 30) days, reply rate, days to pay; totals and by step, channel, template and wording; see `docs/REPORTS.md` |
| `report_promises(company, days)` | GET | app users | open promises, those closed in the last `days`, summary and kept-rate per customer |
| `statement_of_account(customer, company)` | GET | app users | printable HTML statement of the customer's open invoices |
| `get_customer_360(customer)` | GET | app users | open invoices, reminders, history and contact settings for one customer |
| `get_profile(customer)` / `save_profile(customer, profile)` | GET / POST | app users | contact settings; only managers may change `approval_mode` |
| `rule_options` | GET | app users | customer groups, email templates, approved WhatsApp templates |
| `save_rule(rule)` / `delete_rule(name)` | POST | managers | add or edit a reminder step; a step that has reminders cannot be deleted (switch it off) |
| `preview_rule_matches(rule)` | POST | app users | who the step would catch today: customers, invoices, amount per currency, a sample |
| `list_templates(all)` | GET | app users | the Email Templates Due Nudge uses (or all), the variables allowed, `can_edit` |
| `validate_template(template)` | POST | app users | unknown variables and a trial render |
| `save_template(template)` | POST | Email Template writers | checked first; saved with the user's ERPNext permission |
| `preview_template(template, customer, stage)` | POST | app users | rendered with a customer's open invoices, or sample data; no payment links created |
| `settings_options` | GET | managers | holiday lists, outgoing email accounts, currencies, approval modes |
| `save_settings(settings)` | POST | managers | the switches, approval, timing and amount limits; see below |

"App users" means Collections Manager, Collections Executive, System Manager or
Administrator. Anyone else gets a permission error.

`allowed_amounts` on each draft lists every amount ERPNext gave it (total, credits,
per-line amounts). The web app refuses a hand edit that states an amount outside that list
and not already in the message, keeping the "no invented numbers" rule.

The workflow gained one transition, **Approved → Undo Approval → Pending Approval**, for
Collections Executive and Manager. It is added on migrate. The send job only sends drafts
that are still Approved, so an undone draft is never sent.

## Customers with no email or WhatsApp number

The scan no longer skips them. It makes the reminder without a recipient (email when the
rule has an email template, else WhatsApp with no number), adds a note on it, and the
scan log says "Draft created, needs a contact". The Collection Run counter
`skipped_no_email` now counts these reminders. Each reminder has `blockers`, for example
"No email address…", and cannot be approved until it has a recipient: the Collection
Draft controller refuses it, from the desk and the app alike. A person can type the
address or number on the reminder, or add it to the customer's contact in ERPNext: the
next scan fills it into the open reminder (unless someone typed recipients by hand).
Do-not-contact customers are still skipped.

## Notification bell

The bell at the top right of the web app shows the signed-in user's own ERPNext notifications
(Notification Log) about Due Nudge records, from the last 30 days:
- **Risk alerts** (type Alert) for customers whose Account Manager they are, or for every
  Collections Manager when the customer has none (see `docs/RISK_ALERTS.md`).
- **Tasks** (type Assignment): a dispute, an "I've already paid" claim or a broken promise
  assigned to them by Due Nudge. ERPNext makes no notification when someone assigns a
  task to themselves.

Other ERPNext notifications (mentions, energy points, other DocTypes) stay in ERPNext's own
bell. Read state is ERPNext's own: an item read in the web app is read in the ERPNext bell,
and the other way round. Opening an item marks it read and goes to the customer's page.
The panel also says how many reminders and reply drafts wait for approval (this has no
notification of its own), linking to the queue. The app asks for new items every minute
while the tab is open, and when it comes back to the tab. The bell only reads; it sends
nothing and changes no reminder.

## Screens and their rules

- **Templates.** ERPNext lets only System Manager write Email Templates; Collections
  Manager can read them. The app shows the editor read-only unless the user may write, and
  does not grant anything extra.
- **Customers.** Amounts are in each invoice's currency, converted to the company
  currency for the worklist; a customer owing in two currencies gets two rows. Only
  managers can change a customer's approval mode.
- **Rules.** Deleting a step that already made reminders is refused, so the audit trail
  keeps pointing at it; switch the step off instead.
- **Settings (`save_settings`).** Saves only: on/off, dry run, default approval mode,
  reminder expiry, quiet hours, holiday list, daily cap, approver switches, email on/off
  and sending account, payment links on/off, and the amount limits per currency (the
  table is replaced by the rows sent). It never changes the kill switch (that is
  `set_kill_switch`, so a stale form cannot resume sending), WhatsApp, payment gateways,
  AI or any password field; those stay in the desk. Pass `modified` from `get_settings`:
  if someone saved the settings since, the save is refused with a timestamp error instead
  of overwriting their change. The Collection Settings controller checks run as from the
  desk. The app asks for confirmation before turning dry run off.

## Sign-in: OAuth 2 with PKCE

The web app is on a different domain from ERPNext, so it does not use the ERPNext session
cookie. It uses ERPNext's built-in OAuth provider with the authorization code flow and
PKCE. The browser never holds a client secret or API keys.

1. The user clicks **Sign in with ERPNext**. The app sends them to
   `https://<site>/api/method/frappe.integrations.oauth2.authorize` with `client_id`,
   `redirect_uri`, `scope=all openid`, `state` and a PKCE `code_challenge` (S256).
2. The user signs in on the ERPNext site (if not already) and is sent back to the app's
   `/auth/callback` with a code.
3. The app exchanges the code and its PKCE verifier at
   `/api/method/frappe.integrations.oauth2.get_token` for an access token and a refresh
   token, and then calls the API with `Authorization: Bearer <token>`.
4. Sign out revokes the token at `/api/method/frappe.integrations.oauth2.revoke_token`.

Tested on the dev site (Frappe 15): authorize, token with PKCE and no secret, a wrong
verifier refused, CORS preflight, API calls, refresh and revoke.

### Site setup (once per ERPNext site)

1. **OAuth Client** (desk: OAuth Client > New):
   - App Name: `Due Nudge Web`
   - Redirect URIs: the app's callback URL, for example
     `https://duenudge.example.com/auth/callback`. Several URLs are separated by a
     **space**, not a new line.
   - Default Redirect URI: the same URL.
   - Grant Type: Authorization Code. Response Type: Code.
   - Scopes: `all openid`.
   - Skip Authorization: on (the user is not asked to confirm each time).
   - Note the **Client ID**. The client secret is not used by the web app.
2. **CORS** in the site's `site_config.json` (bench `set-config`), listing the app's origin:
   ```json
   "allow_cors": ["https://duenudge.example.com"]
   ```
3. **`host_name` is the ERPNext site's own address, never the app's.** Set it only if
   the site does not already have the right one, write `https://` once, and leave the app
   out of it:
   ```bash
   bench --site <site-folder> set-config host_name "https://erp.example.com"
   ```
   ERPNext puts this address in front of every link it builds without a browser request:
   email links, images in printouts and PDFs, and Due Nudge's pay-page and webhook links
   made by background jobs. With the app's address there, printouts lose their logo (and
   the print tab can close before the print dialog opens), PDFs fail with
   `HostNotFoundError` and email links break. The web app does not need `host_name` at all.
4. HTTPS on both the site and the app.
5. Give users the Collections Manager or Collections Executive role.

**Which address goes where**

| Setting | Where | Value |
| --- | --- | --- |
| `allow_cors` | ERPNext site config | the **web app** address, for example `["https://duenudge.example.com"]` |
| `host_name` | ERPNext site config | the **ERPNext site** address, for example `https://erp.example.com` |
| Redirect URIs | OAuth Client (desk) | the **web app** callback, `https://duenudge.example.com/auth/callback` |
| `VITE_ERPNEXT_URL` | web app (Amplify) | the **ERPNext site** address |

`<site-folder>` is the site's folder name under `frappe-bench/sites`, which can differ from
its public domain (check `ls frappe-bench/sites` and `server_name` in
`frappe-bench/config/nginx.conf`). To check the current value:
`grep -n host_name frappe-bench/sites/<site-folder>/site_config.json`.

The web app is configured with the site URL and the Client ID (Amplify environment
variables `VITE_ERPNEXT_URL` and `VITE_OAUTH_CLIENT_ID`). Neither is a secret.

## Sign-in: email and password in the app

Users can also sign in on the app's own page, without being sent to the ERPNext site. The
app posts the email and password to `due_nudge.auth_api.login`, which runs ERPNext's own
checks and then issues the same OAuth bearer token as the flow above (one hour, with a
refresh token). No session cookie is created and no API keys are generated. The app keeps
the token in the browser tab (session storage), refreshes it with
`frappe.integrations.oauth2.get_token` and revokes it on sign out, exactly as with
**Sign in with ERPNext**. Both buttons stay on the sign-in page.

| Method (`due_nudge.auth_api.`) | Guest POST | Parameters | Limit |
|---|---|---|---|
| `login` | yes | `usr`, `pwd`, `client_id` | 20 per 10 minutes per IP |
| `forgot_password` | yes | `usr`, optional `channel=email` | 5 per hour per IP |
| `reset_password` | yes | `usr`, `code`, `new_password` | 20 per hour per IP |

What `login` checks, all from ERPNext:

- the password, with the site's lockout after repeated failures;
- the user is enabled, the password has not expired, and the user's allowed IP addresses
  and login hours;
- the user has Collections Manager, Collections Executive or System Manager;
- `client_id` is a known OAuth Client (the same Client ID the app already uses).

Refused here, with a message that says why:

- users with **two-factor sign-in** on: they use **Sign in with ERPNext**, where ERPNext
  asks for the second factor;
- every user when **System Settings > Disable Username/Password Login** is on.

Each sign-in, failure and reset is in the ERPNext Activity Log.

### Forgot password

1. The user enters their email and gets a 6-digit code, valid for 10 minutes. One code
   a minute at most.
2. The code goes by **WhatsApp** to the mobile number on the user's ERPNext User record when
   all of these hold, and by **email** otherwise:
   - Collection Settings > Web App Sign-in > **Password Reset Code: WhatsApp Template** is
     set to an approved template with exactly one placeholder, `{{1}}`, for the code. An
     AUTHENTICATION category template in Meta is the usual choice;
   - WhatsApp is live: dry run off, a real provider, kill switch off, WhatsApp not paused.
     Holidays and quiet hours do not apply to staff sign-in.

   Email codes use the site's outgoing email account and are queued, so a mail-server
   problem never shows on the page. The message is redacted in the Email Queue after it is
   sent. The code itself is kept only as a hash in the cache and never written to a log.
3. The answer is the same whether or not the account exists, so the page cannot be used to
   find out who has an account.
4. The user enters the code and a new password. The site's password policy applies. Five
   wrong codes cancel the code. A successful reset signs the user out everywhere: ERPNext
   sessions end and every web-app token for that user is revoked.

### Change password (signed in)

The **Profile and password** page in the app calls `due_nudge.api.change_password`. It
checks the current password (a wrong one is an ordinary error, not a sign-out), refuses
the same password, applies the site's password policy, then signs out every ERPNext
session and every other web-app token for the user. The token making the call stays
active, so the user stays signed in on this device. Each change is in the Activity Log.

Only users with one of the roles above can reset here; others use ERPNext's own
**Forgot password** page.

Deploying this needs a `bench migrate` (new Collection Settings field).
