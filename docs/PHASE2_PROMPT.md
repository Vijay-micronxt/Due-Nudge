# Phase 2 — WhatsApp via Whats91

Prerequisite: Phase 1 merged and tested. Paste the text below into Claude Code.

---

Read `CLAUDE.md` and `docs/SPEC.md` (sections 4, 5, 7, 8). We are building Phase 2 only: WhatsApp sending and inbound logging. No AI in this phase.

**Before coding:** ask me for the Whats91 API documentation, a sandbox/test number and credentials (stored in Collection Settings as password fields, never in git). Show a short plan and wait for my OK.

**Tasks**

1. Provider abstraction in `due_nudge/providers/`: a base interface with `send_template`, `send_text`, `send_document`, `parse_webhook`, and a `whats91` implementation. A `dry_run` provider that only logs must also exist and be the default.
2. Collection Settings additions: `whatsapp_provider`, credentials, webhook secret, default country code, 24-hour-window handling toggle.
3. Template mapping on Collection Rule: stage → approved WhatsApp template name → variable map (customer name, invoice list, total outstanding, due date, payment link placeholder). Validate that every variable in the template is mapped.
4. Collection Message Log DocType (outbound and inbound): customer, direction, channel, content, linked draft, provider message id, delivery status.
5. Sending: WhatsApp channel in `sending.py` using the same queue, quiet hours, daily cap, do-not-contact and pre-send balance check as email. Business-initiated messages must use an approved template; free text only inside the 24-hour customer-initiated window.
6. Phone number handling: normalise numbers (Indian formats, +91), pick the number from the collections contact first, then the customer's primary contact; skip with a logged reason if none.
7. Webhooks: whitelisted endpoint to receive delivery status and inbound messages, verify the signature/secret, write Collection Message Log entries, update draft status (Sent / Delivered / Read / Failed).
8. Opt-out: recognise STOP-style keywords from inbound messages and set `do_not_contact` for WhatsApp on the customer profile, with a log entry.
9. Tests with a mocked provider: template validation, window rules, number normalisation, webhook signature check, opt-out handling, dry-run behaviour.

**Do not build yet:** AI wording or reply classification, payment links, Promise to Pay, Disputes, Semi-auto/Autopilot.

**When done:** run the tests, summarise, note anything in the Whats91 API that differs from the spec, and open a pull request from a feature branch.

## Additions from the external review (8 Dec 2026)

- Channel rule: WhatsApp first; email only as fallback when there is no valid WhatsApp number or the customer opted out. One shared daily cap per customer across channels. Tests for both channels together.
- Keep the WhatsApp message short: total outstanding, number of invoices, and a PDF or payment link. Not a long invoice list. Check Whats91 template limits with a 30-invoice customer.
- Consent: store where and when consent was given; STOP turns WhatsApp off and START turns it back on; both logged.
- Whats91 wallet: alert Managers when the balance is low; when empty, pause WhatsApp sending with a clear reason instead of failing silently.
- Add Delivered and Read statuses to the draft and update them from webhooks.
