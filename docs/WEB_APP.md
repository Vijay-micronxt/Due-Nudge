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
| `get_settings` | GET | app users | switches and limits the app shows; never secrets |
| `set_kill_switch(on)` | POST | managers | stop (1) or resume (0) all sending |
| `list_drafts(status, stage, customer_group, min_amount, max_amount, search, page, page_size)` | GET | app users | page of drafts with invoice lines; `status` is a JSON list |
| `count_drafts` | GET | app users | count per status |
| `get_draft(name)` | GET | app users | one draft, with `body`, `body_preview` and `payment_links` |
| `approve_drafts(names)` | POST | approvers | workflow Approve, one by one; returns `done` and `skipped` with reasons |
| `reject_drafts(names, reason)` | POST | app users | workflow Reject with the required reason; final |
| `undo_decision(names)` | POST | app users | workflow Undo Approval: back to Pending Approval while not yet sending |
| `cancel_draft(name, reason)` | POST | app users | Cancel (or Reject when pending) with a reason |
| `retry_draft(name)` | POST | managers (workflow) | Failed back to Approved |
| `update_draft(name, subject, body, recipients, cc)` | POST | app users | edit before approval; marks the draft as edited by hand |
| `reset_draft_to_template(name)` | POST | app users | wording back to the rule's email template for the draft's own lines |
| `list_rules` | GET | app users | reminder steps |
| `dashboard_stats` | GET | app users | overdue totals and aging in company currency, queue counts, recent collections |

"App users" means Collections Manager, Collections Executive, System Manager or
Administrator. Anyone else gets a permission error.

`allowed_amounts` on each draft lists every amount ERPNext gave it (total, credits,
per-line amounts). The web app refuses a hand edit that states an amount outside that list
and not already in the message, keeping the "no invented numbers" rule.

The workflow gained one transition, **Approved → Undo Approval → Pending Approval**, for
Collections Executive and Manager. It is added on migrate. The send job only sends drafts
that are still Approved, so an undone draft is never sent.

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
3. HTTPS on both the site and the app.
4. Give users the Collections Manager or Collections Executive role.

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

Only users with one of the roles above can reset here; others use ERPNext's own
**Forgot password** page.

Deploying this needs a `bench migrate` (new Collection Settings field).
