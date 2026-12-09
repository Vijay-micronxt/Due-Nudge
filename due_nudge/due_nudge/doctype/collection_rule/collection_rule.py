# Copyright (c) 2026, MicroNXT and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from due_nudge.constants import CHANNEL_EMAIL, CHANNEL_WHATSAPP


class CollectionRule(Document):
	def validate(self):
		from due_nudge.rules import is_root_group

		# A rule on the top of the group tree is a general rule (To-Do 13).
		if self.applies_to_group and is_root_group(self.applies_to_group):
			self.applies_to_group = None
		if self.channel != CHANNEL_WHATSAPP and not self.email_template:
			frappe.throw(_("Email Template is required for the {0} channel.").format(self.channel))
		if self.channel == CHANNEL_WHATSAPP:
			self.email_template = None
		if self.channel != CHANNEL_EMAIL:
			from due_nudge.whatsapp_templates import validate_rule_mapping

			validate_rule_mapping(self)
		else:
			self.whatsapp_template = None
			self.attach_statement = 0
			self.set("whatsapp_variables", [])
		if self.email_template:
			from due_nudge.drafts import validate_template

			validate_template(self.email_template)
		self.validate_unique_stage_name()
		if abs(self.days_offset or 0) > 3650:
			frappe.throw(_("Days Offset must be between -3650 and 3650."))
		self.validate_no_ambiguous_duplicate()

	def validate_unique_stage_name(self):
		other = frappe.db.get_value(
			"Collection Rule",
			{
				"stage_name": self.stage_name,
				"applies_to_group": self.applies_to_group or ("is", "not set"),
				"name": ("!=", self.name or ""),
			},
			"name",
		)
		if other:
			frappe.throw(
				_("Stage name {0} is already used by rule {1} for {2}.").format(
					frappe.bold(self.stage_name), other, self.applies_to_group or _("all customer groups")
				)
			)

	def validate_no_ambiguous_duplicate(self):
		if not self.enabled:
			return
		filters = {
			"enabled": 1,
			"days_offset": self.days_offset,
			"priority": self.priority or 0,
			"applies_to_group": self.applies_to_group or ("is", "not set"),
			"name": ("!=", self.name or ""),
		}
		other = frappe.db.get_value("Collection Rule", filters, "name")
		if other:
			frappe.throw(
				_(
					"Rule {0} already covers this customer group and days offset with the same priority."
				).format(other)
			)
