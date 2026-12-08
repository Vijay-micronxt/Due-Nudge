# Due Nudge admin UI — Lovable prompts

How to use: create a new Lovable project. Paste Part 1 into Project Knowledge (Settings → Knowledge). Send Part 2 as the first message (use plan mode first if you like). Then send Parts 3 to 6 one at a time after checking the previous result. The UI is built against a mock API; real API integration is done later with Claude Code.

---

## Part 1 — Project Knowledge (paste once)

```
PRODUCT
Due Nudge is an admin app for accounts-receivable collections. It sits on top of an ERPNext custom app. It scans overdue invoices, prepares reminder messages per customer (email now, WhatsApp later), and lets staff review and approve them before they go out. Each client company gets its own deployment (one site per client).

USERS
- Collections Executive: reviews and approves reminder drafts daily, often on a phone between other work. Not technical.
- Collections Manager: also configures rules, templates and settings, watches results, and can stop all sending.
- Owners and finance heads open it now and then to see what is overdue, promised or stuck.
They work at small and mid-sized Indian businesses. Keep language plain and friendly. No jargon like "DocType" or "workflow state".

DESIGN GOALS
- Intuitive first: a new user should approve their first draft within 2 minutes without training.
- The main job is working through a queue: "what needs my attention now" is always one click away.
- Calm, clean, modern. Generous white space, clear hierarchy, one accent colour, semantic status colours (green sent, amber waiting, red failed, grey cancelled).
- Safe by design: sending money reminders to real customers is risky. Make state obvious (dry-run, mode, kill switch), confirm risky actions, and offer undo where possible.
- Fully responsive. On phones use a bottom tab bar and card lists instead of wide tables. Approving a draft must be easy with one thumb.
- Accessible: keyboard navigable, proper contrast, labels on icons, no colour-only meaning.
- Indian formats: rupee symbol and lakh grouping (₹1,25,000), dates like 08 Dec 2026, time in IST, 24-hour or 12-hour follows the browser.
- Every screen has designed empty, loading and error states with a helpful next step.
- Light theme by default, dark theme supported. Font: Inter. Rounded corners, soft shadows, no heavy borders.

TECH
- React + TypeScript + Vite, Tailwind CSS, shadcn/ui, React Router, TanStack Query, react-hook-form with zod, Recharts for charts, lucide-react icons.
- DO NOT use Supabase, Lovable Cloud, any database or any auth provider. There is no backend in this project.
- All data goes through one typed API client in `src/api/`. Define an `ApiClient` interface (see list below) and a `mockClient` that implements it with realistic in-memory data and artificial delay (300 to 600 ms), including occasional errors for testing. Pages must call only the interface through hooks in `src/hooks/`. A `VITE_API_BASE_URL` env var and a `createClient()` factory choose the implementation, so a real client can be added later without touching pages.
- Keep all TypeScript types in `src/types/`. Use snake_case field names exactly as written in the types below.
- Login is UI-only for now: a login page that signs in with any credentials against the mock and stores the mock session. Include roles `manager` and `executive`, and hide manager-only screens for executives.
- A feature-flag file `src/config/features.ts` controls which sections are visible. Phase 1 flags are on; later-phase flags (whatsapp, payment_links, ai_replies, promises, disputes, inbox, reports, auto_modes) are off and show a polite "coming soon" placeholder only if navigated to directly.
- No real customer data. Use invented Indian company names and INR amounts.
- Never hard-code ERPNext URLs. Keep secrets out of the front end.

NAVIGATION
- Desktop: collapsible left sidebar. Top bar with global search (also Cmd/Ctrl+K command palette to jump to a customer or draft), a Dry-run badge when dry-run is on, the effective mode badge, a Kill switch control, and the user menu.
- Mobile: bottom tab bar (Home, Queue, Customers, More).
- Sections: Home, Approval queue, Customers (worklist), Rules, Templates, Runs, Activity log, Settings. Later sections (hidden by flags): Inbox, Promises, Disputes, Payments, Reports.

GLOBAL SAFETY UI
- When dry-run is on, show a persistent banner: "Dry-run is on. Nothing is being sent to customers."
- The Kill switch sits in the top bar. Turning it on asks for confirmation, then shows a red banner "All sending is paused" with a button to resume.
- Approval mode (Manual, Semi-auto, Autopilot) is always visible as a badge. Changing it asks for confirmation; Autopilot requires typing the word AUTOPILOT.
- Destructive or customer-facing actions show a confirm dialog that says exactly what will happen ("Approve 12 drafts for 12 customers. Emails will be queued after quiet hours.").
- After approving or rejecting, show an undo toast for 10 seconds when the action allows it.

TYPES (mock data must follow these; they may be adjusted later)
type DraftStatus = 'Draft' | 'Pending Approval' | 'Approved' | 'Sending' | 'Sent' | 'Failed' | 'Cancelled' | 'Rejected' | 'Expired';
type Channel = 'Email' | 'WhatsApp';
type ApprovalMode = 'Manual' | 'Semi-auto' | 'Autopilot';
interface DraftInvoiceLine { sales_invoice: string; due_date: string; days_overdue: number; outstanding_amount: number; currency: string; }
interface CollectionDraft { name: string; customer: string; customer_name: string; company: string; currency: string; channel: Channel; language: string; stage: string; rule: string; subject: string; body: string; invoices: DraftInvoiceLine[]; total_outstanding: number; status: DraftStatus; approval_mode: ApprovalMode; escalation_reasons: string[]; recipients: string[]; cc: string[]; is_dry_run: boolean; edited_by_hand: boolean; waiting_note?: string; error?: string; approved_by?: string; approved_on?: string; sent_on?: string; rejection_reason?: string; creation: string; }
interface CustomerWorklistRow { customer: string; customer_name: string; customer_group: string; total_outstanding: number; oldest_days_overdue: number; open_invoice_count: number; aging: { b0_30: number; b31_60: number; b61_90: number; b90_plus: number }; last_action?: string; last_action_on?: string; next_stage?: string; next_action_on?: string; do_not_contact: boolean; effective_mode: ApprovalMode; }
interface CollectionRule { name: string; stage_name: string; customer_group?: string; days_offset: number; channel: Channel; email_template: string; approval_mode?: ApprovalMode; amount_threshold?: number; priority: number; enabled: boolean; }
interface EmailTemplate { name: string; subject: string; body: string; variables_used: string[]; }
interface CollectionSettings { enabled: boolean; kill_switch: boolean; dry_run: boolean; default_mode: ApprovalMode; quiet_hours_start: string; quiet_hours_end: string; holiday_list: string; daily_cap_per_customer: number; high_value_threshold: number; auto_send_max_amount: number; executive_can_approve: boolean; block_self_approval: boolean; default_email_account: string; }
interface CollectionRun { name: string; started_on: string; finished_on?: string; status: 'Queued' | 'Running' | 'Completed' | 'Failed'; triggered_by: 'Schedule' | string; invoices_read: number; customers_seen: number; drafts_created: number; skipped: { reason: string; count: number }[]; errors: string[]; kill_switch_on: boolean; }
interface ActivityEntry { name: string; when: string; who: string; action: string; target_type: string; target: string; details?: string; }
interface DashboardStats { total_overdue: number; overdue_customers: number; aging: { label: string; amount: number }[]; pending_approval: number; sent_today: number; failed_today: number; collected_7d: number; trend: { date: string; overdue: number }[]; attention: { type: string; title: string; target: string }[]; }

API CLIENT INTERFACE (src/api/ApiClient.ts)
login(email, password), logout(), me()
getDashboardStats()
listDrafts(filters: status[], customer_group, stage, min_amount, max_amount, search, page, page_size), getDraft(name)
approveDrafts(names[]), rejectDrafts(names[], reason), cancelDraft(name, reason), retryDraft(name), updateDraft(name, { subject, body, recipients, cc })
getWorklist(filters), getCustomer360(customer)
getProfile(customer), saveProfile(profile)
listRules(), saveRule(rule), deleteRule(name), previewRuleMatches(rule)
listTemplates(), saveTemplate(t), validateTemplate(t), previewTemplate(name, sample_customer)
getSettings(), saveSettings(settings), setKillSwitch(on: boolean)
runScanNow(), listRuns(), getRun(name)
listActivity(filters)

MOCK DATA
About 25 customers (fictional Indian trading, retail and manufacturing companies), about 60 drafts across all statuses, 3 recent runs. Include edge cases: a customer with 30 open invoices, a draft that failed with a mail error, a dry-run draft, a draft forced to Manual because the amount is high, a customer marked do-not-contact, a customer with two companies or currencies.
```

---

## Part 2 — First message (shell, API layer, approval queue, draft review)

```
Build stage 1 and 2 of the Due Nudge admin app, following Project Knowledge exactly. First give me a short plan and the page list, then build.

Stage 1: app shell and foundations
- Project structure, typed ApiClient interface, mockClient with the mock data described, hooks for every API method, feature flags, role-based route guards, the login page (mock only), the layout with sidebar, top bar (search/command palette, dry-run badge, mode badge, kill switch, user menu) and mobile bottom tabs, the global dry-run and kill-switch banners, toasts, confirm dialogs, empty/loading/error components, light and dark theme.

Stage 2: Approval queue and Draft review (the most important screens, make them excellent)
- Approval queue: default view shows "Pending approval". Status tabs with counts (Pending approval, Approved and waiting, Failed, Sent, Rejected or cancelled). Filters as chips: customer group, stage, amount range, age, search. Sort by oldest or highest amount. On desktop a table with checkboxes; on mobile cards. Bulk bar appears on selection: Approve selected, Reject selected (asks for one reason for all). The confirm dialog states how many drafts and customers.
- A "Review one by one" mode: full-screen focus view that walks through the pending drafts. Show customer, total, stage, invoices, and the message preview. Big Approve and Reject buttons, an Edit button, Skip, and keyboard shortcuts (A approve, R reject, E edit, J and K for next and previous, Esc to exit). Show progress ("7 of 23").
- Draft review page/drawer: header with customer, stage, total, status, mode and why it needs manual approval (escalation reasons as friendly sentences). Left: message preview that looks like the real email (subject, recipients, CC, body) with a toggle to the WhatsApp-style preview (feature-flagged). Right: invoice table (invoice, due date, days overdue, outstanding), total, and a timeline (drafted, edited, approved, sent, delivered). Inline edit of subject and body with a "Reset to template" button and a note when the draft has been edited by hand. Reject needs a reason. A Failed draft shows the error in plain words and a Retry button. A waiting draft shows why ("Waiting until quiet hours end at 9:00 AM").
- All actions go through the API client and refresh the list, with optimistic updates and undo toasts where sensible.
```

## Part 3 — Home dashboard and Customers worklist

```
Build stage 3.
- Home: a short greeting and a "Needs your attention" card list first (drafts waiting, failed sends, customers with a broken promise or dispute (feature-flagged), run errors), each with one action button. Then KPI cards (total overdue, customers overdue, pending approval, sent today, failed today), an aging bar chart (0 to 30, 31 to 60, 61 to 90, 90+), an overdue trend line chart, and the last 3 runs. Make it feel like a to-do list, not a BI dashboard.
- Customers (worklist): searchable, filterable list of customers with overdue amounts. Columns: customer, group, total outstanding, oldest days overdue, aging mini-bar, last action, next planned action, mode badge, do-not-contact flag. Row click opens Customer 360. On mobile show cards. Export current view to CSV (client-side).
```

## Part 4 — Customer 360

```
Build stage 4: Customer 360 page.
- Header with customer name, group, total outstanding, oldest overdue, and badges (do-not-contact, effective mode).
- Tabs: Overview, Invoices, Reminders, Profile.
- Overview: aging breakdown, next planned reminder with date, last reminder, quick actions (Create draft now is disabled with a tooltip "created by the daily scan", Pause reminders for this customer, Mark do-not-contact).
- Invoices: open invoices and instalments with due date, days overdue, outstanding.
- Reminders: timeline of drafts and what happened to each (sent, failed, rejected).
- Profile: preferred channel, collections contact, other contacts with a "CC on email" toggle, tone, approval mode override, do-not-contact per channel, notes. Save with a toast.
```

## Part 5 — Rules, Templates, Settings

```
Build stage 5 (manager only).
- Rules: a visual ladder of stages ordered by days offset (for example Pre-due -3, Due 0, Overdue 7, Overdue 15, Final 30) as a vertical timeline with the stage cards editable inline. A side drawer to add or edit a rule: stage name, customer group (blank means all), days offset, channel, template, approval override, amount threshold, priority, enabled. Show a live "This rule would apply to N customers right now" preview and warn about duplicates or overlaps in plain language.
- Templates: list and editor with subject and body, a variable picker (customer_name, total_outstanding, invoice table, due_date, company), a live preview using a sample customer, and clear inline errors for unknown variables.
- Settings: grouped cards: Sending safety (dry-run, kill switch), Approval (default mode, executive can approve, block approving your own edits), Quiet hours and holidays, Limits (daily cap per customer, high-value threshold, auto-send maximum), Email account. Each change shows what it affects. Switching a mode or turning dry-run off asks for confirmation; Autopilot needs typing the word AUTOPILOT. Include a "Run scan now" button that starts a run and navigates to its result.
```

## Part 6 — Runs, Activity log, later-phase placeholders, polish

```
Build stage 6.
- Runs: list of scans with status, time, customers seen, drafts created, skipped counts by reason; a detail page with the skip reasons table and errors. A "Run scan now" button for managers.
- Activity log: searchable, filterable timeline of who did what (approved, edited, rejected, changed settings, started a scan), with links to the target.
- Placeholders behind feature flags (hidden in the menu, friendly "coming soon" page if opened directly): Inbox (WhatsApp and email replies with AI classification and suggested reply), Promises, Disputes, Payments, Reports. Build the page shells and navigation entries only.
- Polish: a first-run guided tour of 4 steps (Queue, Review, Customers, Settings), keyboard shortcut help (press ?), consistent empty states, skeleton loaders, error boundaries, and a final pass for mobile layouts and accessibility.
```

---

## Notes for the later API integration (Claude Code)

- Replace `mockClient` with an `erpnextClient` that implements `ApiClient`; do not change pages or hooks.
- Auth: use the Frappe session on the same domain, or a small server-side proxy. Never ship API secrets in the browser.
- Aggregates (worklist, dashboard, bulk approve) need whitelisted methods in the `due_nudge` app; plain REST is enough for rules, templates and settings.
- Field names in the types mirror the DocTypes; adjust the types when the real API differs.
