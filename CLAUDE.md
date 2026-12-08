# Due Nudge — instructions for Claude Code

Due Nudge is an independent custom Frappe app (`due_nudge`) that automates accounts-receivable collections for ERPNext: aging scan, rule-based reminder stages, AI-drafted messages, WhatsApp and email sending, promise-to-pay tracking, and configurable approval (Manual / Semi-auto / Autopilot).

Read `docs/SPEC.md` first. It is the source of truth for scope, DocTypes and flows.

## Current scope

Work **one phase at a time**, and only the phase the user names. The phase prompts are in `docs/PHASE1_PROMPT.md` to `docs/PHASE6_PROMPT.md`:

1. Foundation (settings, rules, aging scan, drafts, manual mode, email, dry-run)
2. WhatsApp via Whats91
3. Payment links and auto-stop on payment
4. AI wording, validator, reply classification, Promise to Pay, Disputes
5. Semi-auto and Autopilot with guardrails
6. Dashboards, regional languages, effectiveness reporting

Do not build features from a later phase early. Each phase is built, tested and reviewed by the user before the next starts.

## Environment

- Target: Frappe/ERPNext v15 (keep code v16-friendly). Confirm the bench version before generating DocTypes.
- Work on a development bench and a test site with dummy data. Never run against production sites (storenxt.in or any client site).
- This is an ERPNext-only app. Tally is out of scope.

## Conventions

- Standalone app. Never modify ERPNext/Frappe core. Customise only through this app: DocTypes, custom fields via fixtures or patches, hooks.
- Python: follow Frappe conventions, type hints where practical, small functions, controllers in the DocType folders, shared logic in `due_nudge/` modules (`aging.py`, `approval.py`, `sending.py`, etc.).
- All DocType changes must be exported to JSON in the app (developer mode) and committed.
- Schema changes after the first release need patches in `patches.txt`.
- Scheduled work goes through `hooks.py` `scheduler_events`; long jobs use `frappe.enqueue`.
- Tests: every DocType controller and every business rule (aging, rule matching, approval resolution, pre-send check, quiet hours, caps) gets unit tests. Run with `bench --site <test-site> run-tests --app due_nudge`.
- Commit in small, logical steps with clear messages.

## Safety rules (non-negotiable)

- **Dry-run by default.** `dry_run` is on in Collection Settings; in dry-run, messages are logged, never sent.
- **Kill switch** in Collection Settings must stop all sending immediately.
- **Manual approval is the default mode.** Autopilot only when explicitly configured.
- **Pre-send balance check:** re-read the Sales Invoice outstanding right before sending; never chase a paid invoice.
- **No invented numbers.** Amounts, invoice numbers, dates and links come from ERPNext data via code, never from model output.
- **Audit everything:** drafts, edits, approver, sent payload, provider response.
- **Never commit secrets.** API keys and tokens belong in site config or Collection Settings (password fields), not in git or test fixtures.
- Respect do-not-contact flags, quiet hours and per-customer daily caps.

## Working style

- Ask before making decisions the spec leaves open (see "Open questions" in the spec).
- If the spec and the installed ERPNext version disagree (for example Dunning fields), say so and propose a fix instead of guessing.
- Work on a feature branch and open a pull request; do not push directly to `main` after the initial commit.
- At the end of each task, summarise what was built, what was tested, and what is left.
