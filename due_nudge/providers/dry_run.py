"""A provider that sends nothing. Used while WhatsApp is set to Dry Run."""

from __future__ import annotations

from due_nudge.providers.base import ACCEPTED, ApiResult, Document, SendResult, WhatsAppProvider

DRY_RUN_MESSAGE_ID = "DRY-RUN"


class DryRunProvider(WhatsAppProvider):
	name = "Dry Run"
	is_dry_run = True

	def _logged(self, request: dict) -> SendResult:
		return SendResult(
			ACCEPTED,
			message_id=DRY_RUN_MESSAGE_ID,
			request=request,
			response={"dry_run": True, "sent": False},
		)

	def send_template(self, to, template, parameters, *, language=None, document: Document | None = None):
		request = {"to": to, "templateName": template, "parameters": list(parameters)}
		if document:
			request["document"] = {"filename": document.filename, "bytes": len(document.content)}
		return self._logged(request)

	def send_text(self, to, text):
		return self._logged({"to": to, "type": "text", "text": text})

	def send_document(self, to, document: Document, caption=None):
		return self._logged(
			{"to": to, "type": "document", "filename": document.filename, "caption": caption or ""}
		)

	def list_templates(self, page: int = 1, limit: int = 100):
		return ApiResult(ok=True, data={"templates": [], "pagination": {"page": 1, "total": 0}})

	def get_template(self, name):
		return ApiResult(ok=False, error_code="DRY_RUN", error_message="Dry Run has no templates")

	def verify_webhook(self, headers, raw_body):
		return False, "WhatsApp provider is Dry Run"

	def parse_webhook(self, payload):
		return []

	def message_status(self, message_id):
		return ApiResult(ok=False, error_code="DRY_RUN", error_message="Dry Run has no reports")

	def find_messages(self, receiver, template, date_from):
		return ApiResult(ok=True, data={"reports": []})
