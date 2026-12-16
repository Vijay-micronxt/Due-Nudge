# Backlog

Agreed work that is not scheduled yet. Each item lists what was decided, so it can be picked
up without re-asking. Before starting an item, confirm it with the product owner and follow
`CLAUDE.md` (feature branch, tests, PR, dry run only on test sites).

## 1. Multilingual reminders and staff screens

**Why:** to sell to clients outside India and to regional-language customers in India.
Extends Phase 6 task 6 (`docs/PHASE6_PROMPT.md`), which covered four Indian languages only.

**Status:** planned, not started (agreed 14 Dec 2026).

### Decisions already made

| Question | Decision |
| --- | --- |
| Languages in the first release | English plus **Hindi, Kannada, Tamil, Telugu** · **Arabic** (right to left) · **French, Spanish, German, Portuguese** |
| Who writes non-English texts | Due Nudge ships **starter templates**, marked "Review before use". The client reviews them; WhatsApp templates are submitted to Meta by the client. A native speaker must check them before customers see them. |
| Staff screens | **Translated too**: web app menus, buttons, messages and Help in the same languages, chosen per staff user. |

### What exists today

- Customer Collection Profile has **Preferred Language**; drafts record a language, but every
  message is English.
- AI wording is English only: a non-English customer gets the template text with a note
  (`due_nudge/ai/drafting.py`); the validator checks for Latin script.
- Collection WhatsApp Template is keyed by name only, so one name cannot exist in two
  languages, although Meta allows it.
- Quiet hours and the daily cap use the site's time zone.

### Plan, in build order

**Stage 1: groundwork (backend)**
- Language resolution: Due Nudge profile, else ERPNext Customer Print Language, else company default.
- Customer time zone on the profile; quiet hours and the daily cap use the customer's local time.
- Locale formatting of amounts and dates (for example €1.234,56 · 14.12.2026 · ₹1,23,456;
  Arabic digits optional). Values still come only from ERPNext.
- WhatsApp templates keyed by **name + language**; sync, rule checks and sending pick the
  customer's language. Needs a patch to migrate existing template records.
- Check first that the bench's Frappe version supports the locale formatting used; if not,
  raise it rather than work around it.

**Stage 2: per-language templates on rules (backend)**
- A language → email template / WhatsApp template table on each Collection Rule.
- No template for the customer's language: use English and flag the draft
  "Fell back to English" in the approval queue.
- Translated fixed text: invoice table headings, "Less: credit notes", totals, pay page and
  statement PDF; right-to-left layout for Arabic.

**Stage 3: starter templates (backend + doc)**
- Email templates for every stage, and WhatsApp template texts ready for Meta, in all nine
  languages, marked "Review before use". Formal, courteous collection wording.
- Extend `docs/WHATSAPP_TEMPLATES.md` with the per-language templates and samples.

**Stage 4: AI in any language (backend)**
- AI wording in the customer's language with the same validator (amounts, invoice numbers,
  dates and links must survive) plus a language check; on failure use the template text and flag it.
- Reply reading for these languages (promise, dispute, already paid, opt-out).
- Opt-out / opt-in keywords per language.

**Stage 5: approver view (frontend + backend)**
- On a non-English reminder, show an English rendering beside it: the English template, or an
  AI translation marked "for reference".
- Edit language and time zone on the customer page.

**Stage 6: staff screens (frontend, largest piece)**
- i18n for the web app (menus, buttons, toasts, Help), per staff user, with right-to-left
  layout for Arabic.
- Frappe translation files for Due Nudge DocType labels in desk.
- Drafted translations need a native-speaker review.

### Tests to include

Language resolution and fallback, locale formatting per language, placeholder survival after
translation, right-to-left rendering (email, pay page, PDF, web app), time-zone quiet hours,
per-language WhatsApp template choice, and the English fallback flag.

## 2. Security and compliance readiness

**Why:** premium and enterprise clients run a vendor security review before signing. The public
Security page must also only claim what is true.

**Status:** planned, not started (agreed 16 Dec 2026). Items are grouped by when they are
needed.

### What is true today (may be claimed publicly)

- **Accuracy:** ERP data is the source of truth. Credits are subtracted, the balance is checked
  again right before sending, reminders stop on payment, and there is one reminder per stage.
- **Control:** manual approval is the default, with three modes and escalation. Executive and
  manager roles, plus the "block self-approval of edits" setting.
- **Safety switches:** dry run on new installs, stop all sending, and edits locked after approval.
- **Web app sign-in:** through ERPNext OAuth 2.0 with PKCE. Tokens last 1 hour, are kept only in
  the open browser tab, and are revoked on sign-out.
- **Server protections:** rate-limited login and password reset, and a CORS allowlist.
- **Secrets:** kept in password fields and site config. Webhooks need a verification token.
  Sending pauses when the WhatsApp wallet runs low.
- **Customer consent:** opt-in by default, STOP/START keywords, do-not-contact, quiet hours,
  holidays and a daily cap. Approved WhatsApp templates only.
- **Payments:** gateway links with an expiry and automatic cancellation. A payment counts only
  when the gateway confirms it. Due Nudge never holds funds.
- **AI:** off by default. A number validator falls back to the template text; low-confidence
  replies escalate to a person; every call is logged with personal details removed.
- **Audit:** full audit trail, scan history, risk alerts and exports.

### A. Before the marketing site launches

- [ ] **Security page:** publish from the agreed copy (website repository, `docs/SECURITY_PAGE.md`).
  Remove or reword every claim listed in section D below until it is true.
- [ ] **Site secrets:** no secrets in `VITE_*` variables. The demo form posts to a public
  endpoint, or to a server-side function that holds any key.
- [ ] **Demo form spam protection:** a honeypot field, rate limiting at the receiver, an
  invisible captcha (Turnstile or reCAPTCHA), and validation on the server.
- [ ] **Privacy Policy and consent:** a real Privacy Policy and the form consent checkbox.
  Cookie-free analytics, or a consent banner for EU visitors.
- [ ] **Security headers:** HSTS, a Content-Security-Policy, `X-Content-Type-Options`,
  `Referrer-Policy`, and `frame-ancestors 'none'`.
- [ ] **GitHub:** Dependabot and secret scanning on, the lockfile committed, and `npm audit`
  run before releases.
- [ ] **Domain and disclosure:** registrar lock, two-factor sign-in on the DNS account,
  `/.well-known/security.txt`, and a `security@` mailbox with an owner.
- [ ] **Web app address:** move "Sign in" to a branded subdomain, such as `app.<domain>`,
  instead of the Amplify address.
- [ ] **Badges:** no "bank-grade", "GDPR-certified", SOC 2 or ISO badges.

### B. Product gaps to close (to keep the Security page honest)

- [ ] **Two-factor sign-in:** check whether ERPNext 2FA is enforced on the web app's
  email-and-password sign-in (`due_nudge.auth_api.login`). Enforce it, or reword the page.
- [ ] **Web app hardening:** security headers on the Amplify app (CSP, HSTS, `frame-ancestors`)
  and no third-party scripts. Confirm both before claiming them.
- [ ] **Data retention:** configurable retention for Collection Message Log and AI Call Log,
  plus a purge job (Phase 6 task 8).
- [ ] **Data-subject requests:** per-customer export and delete (DPDP/GDPR). Delete contact
  details and message text; keep invoices, payments and a minimal audit record. Have a lawyer
  check this (Phase 6 task 8).
- [ ] **AI providers:** check each listed provider's current terms on training with API data.
- [ ] **Customer-verification page:** a "How to verify our messages" template for clients.
  Add SPF/DKIM/DMARC guidance to the setup docs, so clients send from their own domain.

### C. Before the first enterprise deal

- [ ] **Outside penetration test:** web app, API and ERP connector. Share a summary under NDA.
- [ ] **Security pack:** architecture overview, data-flow diagram, subprocessor list (Whats91,
  AI providers, hosting), DPA template (lawyer-reviewed), and a completed standard questionnaire
  such as CAIQ Lite.
- [ ] **Enterprise single sign-on:** SAML/OIDC (Entra ID, Okta, Google Workspace) and SCIM
  provisioning, if the Enterprise plan advertises it.
- [ ] **Hosted connected service** for Dynamics 365, NetSuite, Sage and SAP B1 (see
  `docs/MULTI_ERP_DESIGN.md`):
  - least-privilege integration users;
  - encrypted storage and backups, with tested restores;
  - data residency (India, EU, Middle East);
  - customer isolation;
  - monitoring and an incident-response runbook.
- [ ] **Commitments with owners:** subprocessor-change notices, and a two-business-day
  acknowledgement of vulnerability reports.

### D. Claims to hold back until done

Each must stay off the website, or be labelled "planned", until done:
- connected-service data residency, backups and hosting regions;
- enterprise SSO and SCIM;
- retention controls and data-subject export/delete;
- web app security headers and "no third-party scripts";
- a completed penetration test;
- SOC 2 Type II and ISO/IEC 27001 (show only as "Planned" until the report or certificate is held).

### E. Certification (when enterprise deals are in sight)

- **SOC 2** if the first large prospects are US-based or US-owned; **ISO/IEC 27001** for
  Europe, the Gulf and India. The two overlap heavily; most companies end up with both.
- Plan for months, not weeks. SOC 2 Type I takes about 2–4 months to prepare; Type II then
  needs a 3–12 month observation period. ISO 27001 is similar.
- A compliance-automation tool (for example Vanta, Drata or Sprinto) helps a small team.
- Not needed while Due Nudge runs inside the client's own ERPNext. Becomes important once a
  hosted service stores client data.
