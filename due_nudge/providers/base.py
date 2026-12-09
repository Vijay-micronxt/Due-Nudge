"""The WhatsApp provider interface.

Every provider returns plain result objects and never raises for an API failure:
the sender decides what a failure means for the draft. Results say whether a retry
is safe, because a send that may already have reached the customer must never be
repeated blindly (it would be a duplicate message).
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Send results
ACCEPTED = "Accepted"  # the provider accepted it; delivery comes later through webhooks
QUEUED = "Queued"  # accepted into the provider's own queue (sender reconnecting)
REJECTED = "Rejected"  # refused for this message (bad number, template not found, ...)
RETRY = "Retry"  # refused before anything was sent (rate limit, cannot connect): safe to try later
UNKNOWN = "Unknown"  # no clear answer (timeout, server error): it may have been sent
ACCOUNT_BLOCKED = "Account Blocked"  # refused for the whole account (wallet empty, token invalid)


@dataclass
class Document:
	"""A file sent with a message (a template's document header, or a document message)."""

	filename: str
	content: bytes
	mime_type: str = "application/pdf"


@dataclass
class SendResult:
	status: str
	message_id: str | None = None
	queue_id: str | None = None  # the provider's id for a queued message (report UID)
	request_id: str | None = None
	error_code: str | None = None
	error_message: str | None = None
	http_status: int | None = None
	request: dict = field(default_factory=dict)  # what was sent, secrets removed
	response: dict | list | str | None = None

	@property
	def ok(self) -> bool:
		return self.status in (ACCEPTED, QUEUED)

	def as_dict(self) -> dict:
		return {
			"status": self.status,
			"message_id": self.message_id,
			"queue_id": self.queue_id,
			"request_id": self.request_id,
			"error_code": self.error_code,
			"error_message": self.error_message,
			"http_status": self.http_status,
			"response": self.response,
		}


@dataclass
class ApiResult:
	"""Result of a read or management call (templates, webhooks, reports)."""

	ok: bool
	data: dict | list | None = None
	error_code: str | None = None
	error_message: str | None = None
	http_status: int | None = None
	request_id: str | None = None
	raw: dict | list | str | None = None


@dataclass
class TemplateInfo:
	name: str
	language: str | None = None
	category: str | None = None
	status: str | None = None
	provider_id: str | None = None
	components: list = field(default_factory=list)


@dataclass
class WebhookEvent:
	"""One provider event, normalised.

	kind: "status" (a message we sent changed status), "inbound" (a customer wrote to us),
	"template" (a template's review status changed) or "other".
	"""

	kind: str
	event: str
	message_id: str | None = None
	status: str | None = None  # sent / delivered / read / failed
	phone: str | None = None  # the customer's number
	text: str | None = None
	message_type: str | None = None  # text, image, document, ...
	timestamp: str | None = None
	error_code: str | None = None
	error_message: str | None = None
	template_name: str | None = None
	template_status: str | None = None
	template_category: str | None = None
	template_language: str | None = None
	raw: dict = field(default_factory=dict)


class WhatsAppProvider:
	"""Interface every WhatsApp provider implements."""

	name = ""
	# True when the provider never talks to anything (logs only).
	is_dry_run = False

	def send_template(
		self,
		to: str,
		template: str,
		parameters: list[str],
		*,
		language: str | None = None,
		document: Document | None = None,
	) -> SendResult:
		raise NotImplementedError

	def send_text(self, to: str, text: str) -> SendResult:
		raise NotImplementedError

	def send_document(self, to: str, document: Document, caption: str | None = None) -> SendResult:
		raise NotImplementedError

	def list_templates(self) -> ApiResult:
		raise NotImplementedError

	def get_template(self, name: str) -> ApiResult:
		raise NotImplementedError

	def verify_webhook(self, headers: dict, raw_body: bytes) -> tuple[bool, str]:
		"""(valid, reason) for an incoming webhook request."""
		raise NotImplementedError

	def parse_webhook(self, payload: dict) -> list[WebhookEvent]:
		raise NotImplementedError

	def message_status(self, message_id: str) -> ApiResult:
		raise NotImplementedError

	def find_messages(self, receiver: str, template: str | None, date_from: str) -> ApiResult:
		"""Messages sent to ``receiver`` since ``date_from`` (YYYY-MM-DD), newest first."""
		raise NotImplementedError
