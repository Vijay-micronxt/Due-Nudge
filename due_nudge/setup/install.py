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
	DRAFT,
	EXPIRED,
	FAILED,
	PENDING_APPROVAL,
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
	FAILED: ("Danger", (MGR,)),
	CANCELLED: ("Inverse", (MGR,)),
	EXPIRED: ("Inverse", (MGR,)),
}

# Human transitions only. Sending / Sent / Failed / Expired are set by the system.
WORKFLOW_TRANSITIONS = [
	(DRAFT, "Submit for Approval", PENDING_APPROVAL, (EXE, MGR)),
	(DRAFT, "Cancel", CANCELLED, (EXE, MGR)),
	(PENDING_APPROVAL, "Approve", APPROVED, (EXE, MGR)),
	(PENDING_APPROVAL, "Send Back", DRAFT, (EXE, MGR)),
	(PENDING_APPROVAL, "Reject", CANCELLED, (EXE, MGR)),
	(APPROVED, "Cancel", CANCELLED, (EXE, MGR)),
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
<p>If you have already paid, please ignore this message or reply with the payment details so we can update our records.</p>
<p>Thank you,<br>{{ company }}</p>
"""


def after_install() -> None:
	setup()


def after_migrate() -> None:
	setup()


def setup() -> None:
	ensure_roles()
	ensure_workflow()
	ensure_settings_defaults()
	ensure_default_email_template()


# Collection Settings values set when the site has none stored yet. A Single's
# field default is not applied to a settings record that already exists, so a
# setting added in an update would otherwise read as off. Stored values,
# including ones a user turned off, are never changed.
SETTINGS_DEFAULTS = {
	"executives_can_approve": 1,  # D-6
}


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


def sync_workflow_rows(wf) -> bool:
	"""Add missing states and transitions; drop retired ones. Other site changes are kept."""
	changed = False
	have_states = {(r.state, r.allow_edit) for r in wf.states}
	for state, (_style, roles) in WORKFLOW_STATES.items():
		for role in roles:
			if (state, role) not in have_states:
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
			if (state, action, next_state, role) not in have:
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
	return changed


def ensure_default_email_template() -> None:
	if frappe.db.exists("Email Template", DEFAULT_EMAIL_TEMPLATE):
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
