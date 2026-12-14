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
