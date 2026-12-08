# Phase 4 — AI wording, reply classification, Promise to Pay, Disputes

Prerequisite: Phase 3 merged and tested. Paste the text below into Claude Code.

---

Read `CLAUDE.md` and `docs/SPEC.md` (sections 6, 7, 8, 11). We are building Phase 4 only. AI never sends anything on its own in this phase; every AI output goes through the existing approval flow in Manual mode.

**Before coding:** ask me which LLM provider and model to use and where the API key is stored (Collection Settings password field or site config, never git). Show a short plan including the prompt design and the validator design, and wait for my OK.

**Tasks**

1. AI client wrapper (`due_nudge/ai/client.py`): provider-agnostic interface, configurable provider/model, timeouts, retries, structured JSON output, and logging of every prompt and response to an AI Call Log DocType (draft, purpose, model, tokens, latency, result). Redact data not needed for the task: send customer name, invoice refs, amounts and dates only.
2. AI wording for drafts (`due_nudge/ai/drafting.py`): the model personalises tone and phrasing within the approved template. All amounts, invoice numbers, dates and links are injected by code as protected placeholders; the model must not write or alter them.
3. Validator (`due_nudge/ai/validator.py`): after generation, check that every number, date and link in the output matches the source data, that no protected placeholder is missing or altered, and that the length and language are acceptable. On any failure, fall back to the plain template text and flag the draft (`validation_status`), forcing Manual approval.
4. Tone per customer: use the profile tone and a short history summary (days paid late, last promise) as inputs; keep this deterministic where possible.
5. Inbound reply classification (`due_nudge/ai/classify.py`): intents are promise to pay (with date), already paid (claim), dispute, request for document, wrong contact, other. Return intent, confidence and extracted fields as structured data. Low confidence forces human handling.
6. Promise to Pay DocType: customer, invoices, promised date, amount, source, status (Open / Kept / Broken / Cancelled). Created from classified replies or manually. Daily job marks promises Broken when the date passes with the invoice still open and creates a follow-up draft at the next stage. Payment Entry hook marks promises Kept.
7. Collection Dispute DocType: customer, invoice, reason, status, assigned_to, resolution. An open dispute pauses automated reminders for that invoice and forces Manual for the customer.
8. Reply drafting: the AI drafts a suggested reply to inbound messages (acknowledge a promise, send the invoice copy or statement, apologise and escalate a dispute). The reply is a Collection Draft that goes through approval.
9. Document requests: attach the Sales Invoice PDF or a statement of account to the reply draft using standard ERPNext print formats.
10. Tests with a mocked LLM: validator catches changed amounts/dates/links, fallback to template, classification parsing, promise lifecycle, dispute pause behaviour, redaction.

**Do not build yet:** Semi-auto/Autopilot, dashboards, regional languages.

**When done:** run the tests, summarise, list prompts used and known weak spots, and open a pull request from a feature branch.

## Additions from the external review (8 Dec 2026)

- Pause reminders for an invoice while its promise to pay is open and not yet due (plus a grace period).
- When a customer says "already paid", pause reminders for that invoice and create a task for accounts to verify.
- Read email replies too: capture replies to reminder emails from the Frappe communication record, link them to the draft and customer, and classify them like WhatsApp replies.
- Before any customer reply goes to the AI, remove private details (bank or card numbers, phone numbers, email addresses, ID numbers).
- Use one status name for a failed AI check: Failed (the code used "Flagged").
- Partial payment against a promise: kept for the amount paid, broken for the remainder, with a follow-up on the remainder.
