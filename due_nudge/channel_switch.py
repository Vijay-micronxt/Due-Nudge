"""Move an email reminder that is still waiting for approval over to WhatsApp.

A draft's channel is picked when the scan creates it. A draft made as email before
WhatsApp was ready (template not yet approved, customer not yet opted in) would
otherwise stay email until the customer reaches the next stage, because a rejected
reminder is not recreated for the same stage.

The switch uses the same checks as the scan (channels.whatsapp_possible) and the
rule's WhatsApp template and placeholder map, so every value still comes from
ERPNext data. The draft keeps its lines, stage, approval mode and reminder records.
"""

from __future__ import annotations

import frappe
from frappe import _

from due_nudge import channels, drafts, guards
from due_nudge.constants import CHANNEL_EMAIL, CHANNEL_WHATSAPP, DRAFT, PENDING_APPROVAL

REMINDER_DOCTYPE = "Collection Reminder"


def check(doc) -> tuple[str | None, object | None, object | None]:
	"""(reason it cannot switch or None, rule document, channel choice)."""
	from due_nudge.settings import get_settings

	if doc.channel != CHANNEL_EMAIL:
		return _("This reminder is already on {0}.").format(doc.channel), None, None
	if doc.status not in (DRAFT, PENDING_APPROVAL):
		return _("Only reminders waiting for approval can be switched."), None, None
	if doc.get("draft_type") == "Reply" or not doc.rule or not doc.invoices:
		return _("Only scheduled reminders made from a rule can be switched."), None, None
	rule = frappe.get_doc("Collection Rule", doc.rule)
	if rule.channel == CHANNEL_EMAIL or not rule.whatsapp_template:
		return (
			_("Rule {0} sends email only. Set its channel to WhatsApp and pick a template first.").format(
				doc.rule
			),
			rule,
			None,
		)
	try:
		from due_nudge.whatsapp_templates import validate_rule_mapping

		validate_rule_mapping(rule)
	except frappe.ValidationError as e:
		frappe.clear_last_message()
		return frappe.utils.strip_html(str(e)), rule, None
	choice = channels.whatsapp_possible(doc.customer, guards.get_profile(doc.customer), get_settings())
	if not choice.channel:
		return _("WhatsApp is not possible for this customer: {0}").format(choice.reason), rule, None
	return None, rule, choice


def availability(doc) -> dict:
	"""For the reminder page: can this draft be switched, and if not, why not."""
	if doc.channel != CHANNEL_EMAIL or doc.status not in (DRAFT, PENDING_APPROVAL):
		return {"available": False, "reason": None}
	reason = check(doc)[0]
	return {"available": not reason, "reason": reason}


def switch_to_whatsapp(name: str):
	"""Re-render the draft from the rule's WhatsApp template and the customer's number."""
	from due_nudge.api import aging_from_draft

	doc = frappe.get_doc("Collection Draft", name, for_update=True)
	doc.check_permission("write")
	reason, rule, choice = check(doc)
	if reason:
		frappe.throw(reason)

	aging = aging_from_draft(doc)
	# The instalment that set the stage, so "Due Date" means the same as on the scan.
	aging.stage_line = next(
		(
			line
			for line in aging.invoices
			if line["sales_invoice"] == doc.trigger_invoice
			and str(line["due_date"]) == str(doc.trigger_due_date)
		),
		None,
	)
	contact_name = drafts.resolve_recipients(doc.customer)[2]
	message = drafts.render_whatsapp(rule, aging, doc.stage, contact_name)

	doc.update(
		{
			"channel": CHANNEL_WHATSAPP,
			"recipients": None,
			"cc": None,
			"email_template": None,
			"whatsapp_number": choice.whatsapp_number,
			"whatsapp_number_source": choice.number_source,
			"whatsapp_template": message["template"],
			"attach_statement": message["attach_statement"],
			"whatsapp_parameters": message["parameters_json"],
			"subject": message["subject"],
			"body": message["body"],
			"generated_by": "Rule",
			"validation_status": "Not Required",
			"validation_notes": None,
		}
	)
	# Generated from ERPNext data, not typed by this user: not a hand edit, so it does not
	# stop them approving it. The comment below is the audit record.
	doc.flags.system_update = True
	doc.flags.ignore_version = True
	doc.save()
	doc.db_set(
		{"body_edited": 0, "recipients_edited": 0, "whatsapp_number_edited": 0},
		update_modified=False,
	)
	frappe.db.set_value(REMINDER_DOCTYPE, {"draft": doc.name}, "channel", CHANNEL_WHATSAPP)
	doc.add_comment(
		"Info",
		_("Switched from Email to WhatsApp by {0}: template {1}, number {2} ({3}).").format(
			frappe.utils.get_fullname(frappe.session.user),
			message["template"],
			choice.whatsapp_number,
			choice.number_source or _("contacts"),
		),
	)
	return doc
