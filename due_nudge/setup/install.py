"""Idempotent setup: roles, the Collection Draft workflow, settings defaults and a starter email template.

Runs after install and after every migrate. Existing records are left alone so
site-level customisations are not overwritten.
"""

import frappe

from due_nudge.constants import (
	APPROVED,
	CANCELLED,
	COLLECTIONS_EXECUTIVE,
	COLLECTIONS_MANAGER,
	DEFAULT_EMAIL_TEMPLATE,
	DEFAULT_THANK_YOU_TEMPLATE,
	DELIVERED,
	DRAFT,
	EXPIRED,
	FAILED,
	PENDING_APPROVAL,
	READ,
	SENDING,
	SENT,
	WORKFLOW_NAME,
)

MGR, EXE = COLLECTIONS_MANAGER, COLLECTIONS_EXECUTIVE

# state -> (style, roles allowed to edit in that state)
WORKFLOW_STATES = {
	DRAFT: ("", (EXE, MGR)),
	PENDING_APPROVAL: ("Warning", (EXE, MGR)),
	APPROVED: ("Primary", (MGR,)),
	SENDING: ("Info", (MGR,)),
	SENT: ("Success", (MGR,)),
	DELIVERED: ("Success", (MGR,)),
	READ: ("Success", (MGR,)),
	FAILED: ("Danger", (MGR,)),
	CANCELLED: ("Inverse", (MGR,)),
	EXPIRED: ("Inverse", (MGR,)),
}

# Human transitions only. Sending / Sent / Delivered / Read / Failed / Expired are set by the system.
WORKFLOW_TRANSITIONS = [
	(DRAFT, "Submit for Approval", PENDING_APPROVAL, (EXE, MGR)),
	(DRAFT, "Cancel", CANCELLED, (EXE, MGR)),
	(PENDING_APPROVAL, "Approve", APPROVED, (EXE, MGR)),
	(PENDING_APPROVAL, "Send Back", DRAFT, (EXE, MGR)),
	(PENDING_APPROVAL, "Reject", CANCELLED, (EXE, MGR)),
	(APPROVED, "Cancel", CANCELLED, (EXE, MGR)),
	# Back to the queue before sending starts (the web app's Undo); the send job skips it.
	(APPROVED, "Undo Approval", PENDING_APPROVAL, (EXE, MGR)),
	(FAILED, "Retry", APPROVED, (MGR,)),
	(FAILED, "Cancel", CANCELLED, (MGR,)),
]

# Transitions shipped by earlier versions and since replaced; removed on migrate.
RETIRED_TRANSITIONS = [(PENDING_APPROVAL, "Cancel")]

DEFAULT_TEMPLATE_SUBJECT = (
	"Payment reminder: {{ total_outstanding_formatted }} outstanding with {{ company }}"
)
DEFAULT_TEMPLATE_BODY = """<p>Dear {{ contact_name or customer_name }},</p>
<p>This is a reminder about the following invoice(s) from {{ company }}:</p>
{{ invoice_table }}
<p><b>Total outstanding: {{ total_outstanding_formatted }}</b></p>
{% if payment_link %}<p><a href="{{ payment_link }}">Pay online</a></p>
{% endif %}<p>If you have already paid, please ignore this message or reply with the payment details so we can update our records.</p>
<p>Thank you,<br>{{ company }}</p>
"""


THANK_YOU_SUBJECT = "Thank you for your payment - {{ company }}"
THANK_YOU_BODY = """<p>Dear {{ contact_name or customer_name }},</p>
<p>We have received your payment of {{ amount_received_formatted }}. Thank you.</p>
<p>{{ company }}</p>
"""


def after_install() -> None:
	set_default_quiet_hours(force=True)
	setup()
	grant_erpnext_read_permissions()


def after_migrate() -> None:
	setup()


def setup() -> None:
	ensure_roles()
	ensure_workflow()
	ensure_settings_defaults()
	ensure_default_email_template()
	ensure_thank_you_template()


# Collection Settings values set when the site has none stored yet. A Single's
# field default is not applied to a settings record that already exists, so a
# setting added in an update would otherwise read as off. Stored values,
# including ones a user turned off, are never changed.
SETTINGS_DEFAULTS = {
	"executives_can_approve": 1,  # D-6
	# Phase 2: WhatsApp
	"whatsapp_provider": "Dry Run",
	"default_country_code": "91",
	"whatsapp_require_opt_in": 1,
	"allow_free_text_in_window": 1,
	"whats91_base_url": "https://graph.whats91.com/api/v2",
	"webhook_verification_header": "X-Due-Nudge-Token",
	"opt_out_keywords": "STOP\nSTOP ALL\nUNSUBSCRIBE\nNOT INTERESTED",
	"opt_in_keywords": "START\nSUBSCRIBE\nINTERESTED",
}


# Frappe fills a Time field's default with the time of install, not the value in the
# DocType, so a new site got a zero-length quiet window (no quiet hours) (To-Do 44).
QUIET_HOURS_DEFAULT = ("20:00:00", "09:00:00")


def has_zero_length_quiet_hours(start, end) -> bool:
	"""Both times set and less than a minute apart: the install-time value, not a real window."""
	from frappe.utils import get_time, time_diff_in_seconds

	if not start or not end:
		return False
	return abs(time_diff_in_seconds(str(get_time(end)), str(get_time(start)))) < 60


def set_default_quiet_hours(force: bool = False) -> bool:
	"""Set quiet hours to 20:00-09:00 on a fresh install, or where the window is zero-length."""
	start = frappe.db.get_single_value("Collection Settings", "quiet_hours_start", cache=False)
	end = frappe.db.get_single_value("Collection Settings", "quiet_hours_end", cache=False)
	if not (force or has_zero_length_quiet_hours(start, end)):
		return False
	frappe.db.set_single_value(
		"Collection Settings",
		{"quiet_hours_start": QUIET_HOURS_DEFAULT[0], "quiet_hours_end": QUIET_HOURS_DEFAULT[1]},
	)
	return True


def ensure_settings_defaults() -> None:
	stored = set(
		frappe.db.sql_list(
			"select field from `tabSingles` where doctype = 'Collection Settings' and field in %s",
			(tuple(SETTINGS_DEFAULTS),),
		)
	)
	for field, value in SETTINGS_DEFAULTS.items():
		if field not in stored:
			frappe.db.set_single_value("Collection Settings", field, value)


def ensure_roles() -> None:
	for role in (MGR, EXE):
		if not frappe.db.exists("Role", role):
			frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert(
				ignore_permissions=True
			)


def ensure_workflow() -> None:
	for state, (style, _roles) in WORKFLOW_STATES.items():
		if not frappe.db.exists("Workflow State", state):
			frappe.get_doc(
				{"doctype": "Workflow State", "workflow_state_name": state, "style": style}
			).insert(ignore_permissions=True)
	for action in {t[1] for t in WORKFLOW_TRANSITIONS}:
		if not frappe.db.exists("Workflow Action Master", action):
			frappe.get_doc({"doctype": "Workflow Action Master", "workflow_action_name": action}).insert(
				ignore_permissions=True
			)

	if frappe.db.exists("Workflow", WORKFLOW_NAME):
		wf = frappe.get_doc("Workflow", WORKFLOW_NAME)
	else:
		wf = frappe.new_doc("Workflow")
		wf.workflow_name = WORKFLOW_NAME
		wf.document_type = "Collection Draft"
		wf.workflow_state_field = "status"
		wf.is_active = 1
		wf.send_email_alert = 0

	if sync_workflow_rows(wf) or wf.is_new():
		wf.save(ignore_permissions=True)


def _state_key(state: str, role: str) -> str:
	return f"state|{state}|{role}"


def _transition_key(state: str, action: str, next_state: str, role: str) -> str:
	return f"transition|{state}|{action}|{next_state}|{role}"


def sync_workflow_rows(wf) -> bool:
	"""Add workflow rows this app has never installed on the site; drop retired ones.

	A row the app installed before and the site then removed (for example Approve
	for Collections Executive) is not added back (To-Do 15). Installed rows are
	recorded in Collection Settings. On the first run of this logic on an existing
	site, the rows the app defines are recorded as installed without being added,
	since earlier versions added them all on every migrate.
	"""
	import json

	stored = frappe.db.get_single_value("Collection Settings", "installed_workflow_rows")
	installed = set(json.loads(stored)) if stored else set()
	bootstrap = not stored and not wf.is_new()
	changed = False

	def needs_adding(key: str) -> bool:
		if key in installed:
			return False
		installed.add(key)
		return not bootstrap

	have_states = {(r.state, r.allow_edit) for r in wf.states}
	for state, (_style, roles) in WORKFLOW_STATES.items():
		for role in roles:
			if needs_adding(_state_key(state, role)) and (state, role) not in have_states:
				wf.append("states", {"state": state, "doc_status": "0", "allow_edit": role})
				changed = True

	retired = set(RETIRED_TRANSITIONS)
	keep = [t for t in wf.transitions if (t.state, t.action) not in retired]
	if len(keep) != len(wf.transitions):
		wf.set("transitions", keep)
		changed = True

	have = {(t.state, t.action, t.next_state, t.allowed) for t in wf.transitions}
	for state, action, next_state, roles in WORKFLOW_TRANSITIONS:
		for role in roles:
			if (
				needs_adding(_transition_key(state, action, next_state, role))
				and (state, action, next_state, role) not in have
			):
				wf.append(
					"transitions",
					{
						"state": state,
						"action": action,
						"next_state": next_state,
						"allowed": role,
						"allow_self_approval": 1,
					},
				)
				changed = True

	new_stored = json.dumps(sorted(installed))
	if new_stored != stored:
		frappe.db.set_single_value("Collection Settings", "installed_workflow_rows", new_stored)
	return changed


# ERPNext records the Collections roles must read (To-Do 14): drafts, rules and
# profiles link to them, and the scan and the forms read them.
ERPNEXT_READ_DOCTYPES = ("Customer", "Customer Group", "Holiday List", "Sales Invoice", "Contact")


def grant_erpnext_read_permissions() -> list[tuple[str, str]]:
	"""Give the Collections roles read access to ERPNext records, where they have none.

	Runs once, on install and from a patch, not on every migrate, so a permission the
	site later removes stays removed. Returns the (doctype, role) pairs granted.
	"""
	from frappe.permissions import add_permission, update_permission_property

	granted = []
	for doctype in ERPNEXT_READ_DOCTYPES:
		if not frappe.db.exists("DocType", doctype):
			continue
		for role in (MGR, EXE):
			custom = frappe.db.exists("Custom DocPerm", {"parent": doctype})
			perm_doctype = "Custom DocPerm" if custom else "DocPerm"
			row = frappe.db.get_value(
				perm_doctype,
				{"parent": doctype, "role": role, "permlevel": 0, "if_owner": 0},
				["name", "read"],
			)
			if row and row[1]:
				continue
			if row and custom:
				update_permission_property(doctype, role, 0, "read", 1)
			else:
				add_permission(doctype, role, 0, "read")
			granted.append((doctype, role))
		frappe.clear_cache(doctype=doctype)
	return granted


# The default body before Phase 3 (no payment link). Upgraded only if nobody edited it.
PHASE1_TEMPLATE_BODY = DEFAULT_TEMPLATE_BODY.replace(
	'{% if payment_link %}<p><a href="{{ payment_link }}">Pay online</a></p>\n{% endif %}', ""
)


def ensure_default_email_template() -> None:
	if frappe.db.exists("Email Template", DEFAULT_EMAIL_TEMPLATE):
		current = frappe.db.get_value("Email Template", DEFAULT_EMAIL_TEMPLATE, "response_html")
		if (current or "").strip() == PHASE1_TEMPLATE_BODY.strip():
			frappe.db.set_value(
				"Email Template", DEFAULT_EMAIL_TEMPLATE, "response_html", DEFAULT_TEMPLATE_BODY
			)
		return
	frappe.get_doc(
		{
			"doctype": "Email Template",
			"name": DEFAULT_EMAIL_TEMPLATE,
			"subject": DEFAULT_TEMPLATE_SUBJECT,
			"use_html": 1,
			"response_html": DEFAULT_TEMPLATE_BODY,
		}
	).insert(ignore_permissions=True)


def ensure_thank_you_template() -> None:
	"""Default for Collection Settings > Thank-you Email Template (thank-you is off by default)."""
	if frappe.db.exists("Email Template", DEFAULT_THANK_YOU_TEMPLATE):
		return
	frappe.get_doc(
		{
			"doctype": "Email Template",
			"name": DEFAULT_THANK_YOU_TEMPLATE,
			"subject": THANK_YOU_SUBJECT,
			"use_html": 1,
			"response_html": THANK_YOU_BODY,
		}
	).insert(ignore_permissions=True)
