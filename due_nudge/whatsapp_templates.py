"""WhatsApp templates: reading their structure, syncing from the provider, and filling them.

A reminder on WhatsApp is a Meta-approved template plus values for its ``{{n}}``
placeholders. The values always come from ERPNext data through ``placeholder_values``;
nothing typed by a person or written by a model goes into a placeholder.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

import frappe
from frappe import _
from frappe.utils import fmt_money, formatdate, getdate, now_datetime

from due_nudge.constants import CHANNEL_EMAIL, COLLECTIONS_MANAGER

if TYPE_CHECKING:
	from due_nudge.aging import CustomerAging

DOCTYPE = "Collection WhatsApp Template"
APPROVED = "APPROVED"
PLACEHOLDER = re.compile(r"\{\{\s*(\d+)\s*\}\}")

# Value sources a rule can map to a placeholder. "Payment Link" is a marker that the
# sender swaps for the reminder's pay page (or the one invoice's link) at send time.
SOURCES = (
	"Customer Name",
	"Contact Name",
	"Company",
	"Invoice Count",
	"Total Outstanding",
	"Oldest Due Date",
	"Due Date",
	"Days Overdue",
	"Invoice Numbers",
	"Stage",
	"Today",
	"Payment Link",
)

# Meta rejects a parameter with a new line, a tab or more than four spaces in a row.
MAX_PARAMETER_LENGTH = 200
INVOICE_NUMBERS_SHOWN = 3


# ------------------------------------------------------------------ structure


def placeholder_numbers(text: str | None) -> list[int]:
	return sorted({int(n) for n in PLACEHOLDER.findall(text or "")})


def placeholder_count(text: str | None) -> int:
	"""Number of placeholders; they must run 1..n without gaps (Meta's rule)."""
	numbers = placeholder_numbers(text)
	if numbers and numbers != list(range(1, len(numbers) + 1)):
		frappe.throw(
			_("Placeholders must be numbered {{1}}, {{2}}, ... without gaps; found {0}.").format(
				", ".join(f"{{{{{n}}}}}" for n in numbers)
			)
		)
	return len(numbers)


def parse_components(components) -> dict:
	"""Header format, header text, body text and button URLs from a template's components.

	Accepts Meta's list form ([{"type": "BODY", "text": ...}, ...]) and an object
	form ({"header": {...}, "body": {...}, "buttons": [...]}), since the provider
	does not document which it returns.
	"""
	out = {"header_format": "None", "header_text": None, "body_text": "", "button_urls": []}
	if isinstance(components, dict):
		items = []
		header = components.get("header")
		if isinstance(header, dict):
			items.append({**header, "type": "HEADER", "format": header.get("format") or header.get("type")})
		body = components.get("body")
		if isinstance(body, dict):
			items.append({"type": "BODY", "text": body.get("text")})
		elif isinstance(body, str):
			items.append({"type": "BODY", "text": body})
		if components.get("buttons"):
			items.append({"type": "BUTTONS", "buttons": components.get("buttons")})
		components = items
	for comp in components or []:
		if not isinstance(comp, dict):
			continue
		kind = str(comp.get("type") or "").upper()
		if kind == "HEADER":
			fmt = str(comp.get("format") or "TEXT").upper()
			out["header_format"] = {
				"TEXT": "Text",
				"IMAGE": "Image",
				"VIDEO": "Video",
				"DOCUMENT": "Document",
			}.get(fmt, "None")
			if out["header_format"] == "Text":
				out["header_text"] = comp.get("text")
		elif kind == "BODY":
			out["body_text"] = comp.get("text") or ""
		elif kind == "BUTTONS":
			for button in comp.get("buttons") or []:
				if isinstance(button, dict) and button.get("url"):
					out["button_urls"].append(button["url"])
	return out


def set_counts(doc) -> None:
	"""Fill a template record's placeholder counts from its texts."""
	doc.body_parameter_count = placeholder_count(doc.body_text)
	doc.header_parameter_count = (
		len(placeholder_numbers(doc.header_text)) if doc.header_format == "Text" else 0
	)
	doc.button_parameter_count = len(placeholder_numbers(doc.button_urls))


# ------------------------------------------------------------------ sync


def _require_manager() -> None:
	if frappe.session.user != "Administrator" and not {COLLECTIONS_MANAGER, "System Manager"} & set(
		frappe.get_roles()
	):
		raise frappe.PermissionError(_("Only a Collections Manager can sync WhatsApp templates."))


# Stored when the provider's reply had no body. Not translated: rules check for it.
MISSING_BODY = "(body not returned by the provider; sync again)"


def body_missing(template) -> bool:
	text = (template.get("body_text") or "").strip()
	return not text or text == MISSING_BODY


NAME_KEYS = ("name", "templateName", "template_name", "normalizedTemplateName")
ID_KEYS = ("uid", "id", "templateId", "metaTemplateId")


def _first_text(info: dict, keys: tuple[str, ...]) -> str | None:
	for key in keys:
		value = info.get(key)
		if isinstance(value, (str, int)) and str(value).strip():
			return str(value).strip()
	return None


def template_name(info: dict) -> str | None:
	"""The template's name, whichever field the provider used for it."""
	nested = info.get("template") if isinstance(info.get("template"), dict) else {}
	return _first_text(info, NAME_KEYS) or _first_text(nested, NAME_KEYS)


def template_lookup_key(info: dict) -> str | None:
	"""What to ask the provider for one template's details: the name, else an id."""
	return template_name(info) or _first_text(info, ID_KEYS)


COMPONENT_KEYS = ("components", "templateComponents", "componentsJson", "metaComponents")


def template_components(info: dict):
	"""The template's content, whichever shape the provider sent it in.

	Tries the components list (also when sent as a JSON string), then the
	create-request shape (body / header / buttons on the template itself), then
	a bare body text field. Returns None when no content came back.
	"""
	for key in COMPONENT_KEYS:
		value = info.get(key)
		if isinstance(value, str) and value.strip():
			try:
				value = json.loads(value)
			except ValueError:
				continue
		if value:
			return value
	flat = {key: info[key] for key in ("header", "body", "buttons") if info.get(key)}
	if not flat.get("body"):
		text = _first_text(info, ("bodyText", "body_text", "templateBody"))
		if text:
			flat["body"] = text
	return flat or None


def upsert_template(info: dict) -> str:
	"""Create or update the local record of one provider template. Returns "added" / "updated"."""
	name = template_name(info)
	if not name:
		return "skipped"
	components = template_components(info)
	parsed = parse_components(components)
	values = {
		"template_name": name,
		"language": info.get("language"),
		"category": (info.get("category") or "").upper() or None,
		"status": (info.get("status") or "").upper() or None,
		"provider_template_id": info.get("metaTemplateId") or info.get("uid"),
		"synced_from_provider": 1,
		"last_synced_on": now_datetime(),
	}
	if parsed["body_text"]:
		values.update(
			header_format=parsed["header_format"],
			header_text=parsed["header_text"],
			body_text=parsed["body_text"],
			button_urls="\n".join(parsed["button_urls"]) or None,
			components_json=json.dumps(components, indent=1),
		)
	exists = frappe.db.exists(DOCTYPE, name)
	doc = frappe.get_doc(DOCTYPE, name) if exists else frappe.new_doc(DOCTYPE)
	doc.update(values)
	if not doc.body_text:
		doc.body_text = MISSING_BODY
	doc.flags.ignore_permissions = True
	doc.save() if exists else doc.insert()
	return "updated" if exists else "added"


@frappe.whitelist()
def sync_templates() -> dict:
	"""Read every standard template from the provider, with its components."""
	from due_nudge.providers import get_provider
	from due_nudge.settings import get_settings

	_require_manager()
	provider = get_provider(get_settings())
	counts = {"added": 0, "updated": 0, "skipped": 0, "errors": []}
	page = 1
	while True:
		listing = provider.list_templates(page=page, limit=100)
		if not listing.ok:
			frappe.throw(
				_("Could not list templates: {0} {1}").format(
					listing.error_code or "", listing.error_message or ""
				)
			)
		data = listing.data or {}
		templates = data.get("templates") or []
		for summary in templates:
			if not isinstance(summary, dict):
				counts["skipped"] += 1
				continue
			info = dict(summary)
			key = template_lookup_key(summary)
			if not key:
				# Nothing to identify it by: report which fields came back, never their values.
				counts["skipped"] += 1
				counts["errors"].append(
					_("A template without a name or id was skipped (fields: {0})").format(
						", ".join(sorted(summary)) or "none"
					)
				)
				continue
			detail = provider.get_template(key)
			if detail.ok:
				payload = detail.data or {}
				nested = payload.get("template")
				info.update(nested if isinstance(nested, dict) else payload)
			else:
				counts["errors"].append(f"{key}: {detail.error_code}")
			try:
				counts[upsert_template(info)] += 1
			except frappe.ValidationError as e:
				frappe.clear_last_message()
				counts["errors"].append(f"{key}: {frappe.utils.strip_html(str(e))}")
				continue
			if detail.ok and not parse_components(template_components(info))["body_text"]:
				# Say what came back (field names only) so the shape can be supported.
				counts["errors"].append(
					_("{0}: no body text in the provider's reply (fields: {1})").format(
						key, ", ".join(sorted(info)) or "none"
					)
				)
		pagination = data.get("pagination") or {}
		total = int(pagination.get("total") or 0)
		if not templates or page * int(pagination.get("limit") or 100) >= total:
			break
		page += 1
	return counts


def apply_status_event(event) -> None:
	"""A template.status_update webhook: record Meta's new review status."""
	if not event.template_name or not frappe.db.exists(DOCTYPE, event.template_name):
		return
	frappe.db.set_value(
		DOCTYPE,
		event.template_name,
		{"status": (event.template_status or "").upper() or None, "last_synced_on": now_datetime()},
	)


# ------------------------------------------------------------------ rule mapping


def validate_rule_mapping(rule) -> None:
	"""Check a Collection Rule's WhatsApp template and placeholder map."""
	if rule.channel == CHANNEL_EMAIL:
		return
	if not rule.whatsapp_template:
		frappe.throw(_("WhatsApp Template is required for the {0} channel.").format(rule.channel))
	t = frappe.get_doc(DOCTYPE, rule.whatsapp_template)
	if t.status != APPROVED:
		frappe.throw(
			_("WhatsApp template {0} is {1}; only APPROVED templates can be sent.").format(
				frappe.bold(t.name), t.status or _("not reviewed")
			)
		)
	if body_missing(t):
		frappe.throw(
			_(
				"The text of WhatsApp template {0} is missing, so its placeholders are unknown. "
				"Run Sync Templates again; if the text is still missing, the provider did not return it."
			).format(frappe.bold(t.name))
		)
	if t.header_parameter_count:
		frappe.throw(_("Templates with placeholders in the header are not supported yet."))
	if t.button_parameter_count:
		frappe.throw(
			_(
				"Templates with placeholders in a button URL are not supported yet; map Payment Link in the body."
			)
		)
	if t.header_format in ("Image", "Video"):
		frappe.throw(_("Templates with an image or video header are not supported."))
	if t.header_format == "Document" and not rule.attach_statement:
		frappe.throw(_("Template {0} has a document header: tick Attach Statement PDF.").format(t.name))
	if rule.attach_statement and t.header_format != "Document":
		frappe.throw(_("Attach Statement PDF needs a template with a Document header."))

	positions = [int(row.position or 0) for row in rule.whatsapp_variables]
	if len(positions) != len(set(positions)):
		frappe.throw(_("Each placeholder can be mapped only once."))
	expected = set(range(1, int(t.body_parameter_count or 0) + 1))
	missing, extra = sorted(expected - set(positions)), sorted(set(positions) - expected)
	if missing:
		frappe.throw(
			_("Map every placeholder of {0}: missing {1}.").format(
				t.name, ", ".join(f"{{{{{n}}}}}" for n in missing)
			)
		)
	if extra:
		frappe.throw(
			_("Template {0} has no placeholder {1}.").format(t.name, ", ".join(f"{{{{{n}}}}}" for n in extra))
		)
	if any(row.source == "Payment Link" for row in rule.whatsapp_variables):
		from due_nudge import payments
		from due_nudge.settings import get_settings

		if not payments.links_enabled(get_settings()):
			frappe.throw(
				_(
					"Payment Link needs payment links turned on in Collection Settings, with a gateway account."
				)
			)


# ------------------------------------------------------------------ filling


def clean_parameter(value) -> str:
	"""A value Meta accepts: one line, no runs of spaces, not empty, not too long."""
	text = re.sub(r"\s+", " ", str(value if value is not None else "")).strip()
	if len(text) > MAX_PARAMETER_LENGTH:
		text = text[: MAX_PARAMETER_LENGTH - 1].rstrip() + "…"
	return text or "-"


def _invoice_numbers(aging: CustomerAging) -> str:
	numbers = list(dict.fromkeys(line["sales_invoice"] for line in aging.invoices))
	shown = ", ".join(numbers[:INVOICE_NUMBERS_SHOWN])
	more = len(numbers) - INVOICE_NUMBERS_SHOWN
	return f"{shown} and {more} more" if more > 0 else shown


def source_value(source: str, aging: CustomerAging, stage: str, contact_name: str | None) -> str:
	if source == "Customer Name":
		return aging.customer_name or aging.customer
	if source == "Contact Name":
		return contact_name or aging.customer_name or aging.customer
	if source == "Company":
		return aging.company
	if source == "Invoice Count":
		return str(len({line["sales_invoice"] for line in aging.invoices}))
	if source == "Total Outstanding":
		return fmt_money(aging.total_outstanding, currency=aging.currency)
	if source == "Oldest Due Date":
		return formatdate(min(getdate(line["due_date"]) for line in aging.invoices))
	if source == "Due Date":
		return formatdate(aging.trigger_due_date)
	if source == "Days Overdue":
		return str(max(aging.key_days, 0))
	if source == "Invoice Numbers":
		return _invoice_numbers(aging)
	if source == "Stage":
		return stage
	if source == "Today":
		return formatdate(aging.as_of)
	if source == "Payment Link":
		from due_nudge import payments

		return payments.MARK_PAGE
	frappe.throw(_("{0} is not available yet.").format(source))


def placeholder_values(rule, aging: CustomerAging, stage: str, contact_name: str | None) -> list[str]:
	"""Template parameters in placeholder order, built from ERPNext data."""
	rows = sorted(rule.get("whatsapp_variables") or [], key=lambda r: int(r.get("position") or 0))
	return [clean_parameter(source_value(r.get("source"), aging, stage, contact_name)) for r in rows]


def preview(template_name: str, parameters: list[str]) -> str:
	"""The template body with its values filled in, as the customer will read it."""
	body = frappe.db.get_value(DOCTYPE, template_name, "body_text") or ""

	def fill(match):
		index = int(match.group(1)) - 1
		return parameters[index] if 0 <= index < len(parameters) else match.group(0)

	return PLACEHOLDER.sub(fill, body)
