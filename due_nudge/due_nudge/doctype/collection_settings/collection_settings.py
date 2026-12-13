# Copyright (c) 2026, MicroNXT and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from due_nudge.constants import MANUAL


class CollectionSettings(Document):
	@property
	def ai_status(self) -> str:
		from due_nudge.ai.config import status_text

		return status_text()

	def validate(self):
		if bool(self.quiet_hours_start) != bool(self.quiet_hours_end):
			frappe.throw(_("Set both quiet hours start and end, or neither."))
		for fieldname in ("daily_cap_per_customer", "draft_expiry_days"):
			if (self.get(fieldname) or 0) < 0:
				frappe.throw(_("{0} cannot be negative.").format(self.meta.get_label(fieldname)))
		currencies = [row.currency for row in self.currency_limits]
		if len(currencies) != len(set(currencies)):
			frappe.throw(_("Each currency can appear only once in Amount Limits by Currency."))
		for row in self.currency_limits:
			for fieldname in ("minimum_outstanding", "high_value_threshold", "auto_send_max_amount"):
				if (row.get(fieldname) or 0) < 0:
					frappe.throw(
						_("Row {0}: {1} cannot be negative.").format(row.idx, row.meta.get_label(fieldname))
					)
		self.validate_whatsapp()
		self.validate_payments()
		self.validate_ai()
		groups = [row.customer_group for row in self.group_defaults]
		if len(groups) != len(set(groups)):
			frappe.throw(_("Each customer group can appear only once in Customer Group Defaults."))
		if self.default_mode != MANUAL and self.has_value_changed("default_mode"):
			frappe.msgprint(
				_("{0} is not active yet. Every draft still needs manual approval until Phase 5.").format(
					self.default_mode
				),
				indicator="orange",
			)

	def validate_whatsapp(self):
		code = (self.default_country_code or "").strip().lstrip("+")
		if code and not code.isdigit():
			frappe.throw(_("Default Country Code must be digits only, e.g. 91."))
		self.default_country_code = code
		self.whats91_sender_id = "".join(c for c in (self.whats91_sender_id or "") if c.isdigit())
		if not self.whatsapp_paused:
			self.whatsapp_paused_reason = None
			self.whatsapp_paused_on = None

	def validate_ai(self):
		threshold = self.ai_confidence_threshold or 0
		if not 0 <= threshold <= 100:
			frappe.throw(_("Minimum Confidence must be between 0 and 100."))
		for fieldname in ("promise_grace_days", "payment_claim_pause_days"):
			if (self.get(fieldname) or 0) < 0:
				frappe.throw(_("{0} cannot be negative.").format(self.meta.get_label(fieldname)))
		if (self.ai_wording_enabled or self.ai_reply_reading_enabled) and (
			self.has_value_changed("ai_wording_enabled") or self.has_value_changed("ai_reply_reading_enabled")
		):
			from due_nudge.ai.config import try_config

			if not try_config():
				frappe.msgprint(
					_(
						"No AI provider is set up in this site's site_config.json (key due_nudge_ai), so AI stays off: reminders use the plain template text and replies are left for a person."
					),
					indicator="orange",
				)

	def validate_payments(self):
		if (
			self.payment_links_enabled
			and not self.payment_gateway_account
			and not frappe.db.exists("Collection Payment Gateway", {"enabled": 1})
		):
			frappe.throw(
				_(
					"Choose a Payment Gateway Account, or set up a Collection Payment Gateway for a company, to turn on payment links."
				)
			)
		if (self.payment_link_expiry_days or 0) < 1:
			self.payment_link_expiry_days = 7
		if not self.thank_you_enabled:
			return
		if not self.thank_you_email_template and not self.thank_you_whatsapp_template:
			frappe.throw(_("Choose a thank-you Email Template or WhatsApp Template, or turn thank-you off."))
		if self.thank_you_whatsapp_template:
			t = frappe.db.get_value(
				"Collection WhatsApp Template",
				self.thank_you_whatsapp_template,
				[
					"status",
					"body_parameter_count",
					"header_parameter_count",
					"button_parameter_count",
					"header_format",
				],
				as_dict=True,
			)
			if t.status != "APPROVED":
				frappe.throw(_("The thank-you WhatsApp template must be APPROVED."))
			if (
				t.header_parameter_count
				or t.button_parameter_count
				or t.header_format in ("Image", "Video", "Document")
			):
				frappe.throw(_("The thank-you WhatsApp template must have placeholders in the body only."))
			if int(t.body_parameter_count or 0) != 2:
				frappe.throw(
					_(
						"The thank-you WhatsApp template needs exactly 2 placeholders: {{1}} customer name, {{2}} amount received."
					)
				)

	def on_update(self):
		if self.kill_switch and self.has_value_changed("kill_switch"):
			from due_nudge.sending import halt_queued_emails

			halted = halt_queued_emails()
			frappe.msgprint(
				_("Kill switch is on. All sending stopped; {0} queued email(s) halted.").format(halted),
				indicator="red",
				alert=True,
			)
