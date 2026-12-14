"""Whats91 public API v2 (https://developers.whats91.com).

- Every request sends ``Authorization: Bearer <token>``.
- Template sends: POST /send (JSON, or multipart when a document header is uploaded).
- Free text inside the 24-hour window: POST /chat.
- Errors share one envelope: ``success: false``, a stable ``error_code`` and a ``message``.
- A send response only means "accepted"; delivered, read and failed arrive by webhook.
- There is no idempotency key, so a send whose outcome is unclear is never repeated
  here: it is reported as UNKNOWN and reconciled from the message reports.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re

import requests

from due_nudge.providers.base import (
	ACCEPTED,
	ACCOUNT_BLOCKED,
	QUEUED,
	REJECTED,
	RETRY,
	UNKNOWN,
	ApiResult,
	Document,
	SendResult,
	WebhookEvent,
	WhatsAppProvider,
)

DEFAULT_BASE_URL = "https://graph.whats91.com/api/v2"
CONNECT_TIMEOUT = 10
READ_TIMEOUT = 30
SIGNATURE_HEADER = "X-Whats91-Signature"

# Error codes that stop every send on the account until a person fixes the setup.
ACCOUNT_ERROR_CODES = frozenset(
	{
		"MISSING_AUTH_TOKEN",
		"INVALID_AUTH_TOKEN",
		"CUSTOMER_TOKEN_REQUIRED",
		"TOKEN_SCOPE_NOT_ALLOWED",
		"FEATURE_NOT_AVAILABLE",
		"SENDER_NOT_FOUND",
		"SENDER_NOT_ALLOWED",
		"WHATSAPP_SETUP_INCOMPLETE",
	}
)
# Whats91 has not documented the code for an empty wallet; these catch it by name or wording
# (an earlier integration saw "Insufficient billing balance: 0.03 INR").
ACCOUNT_ERROR_WORDS = re.compile(r"balance|wallet|billing|subscription|recharge", re.IGNORECASE)


class Whats91Provider(WhatsAppProvider):
	name = "Whats91"

	def __init__(
		self,
		token: str | None,
		*,
		sender_id: str | None = None,
		base_url: str | None = None,
		webhook_header: str | None = None,
		webhook_token: str | None = None,
		webhook_secret: str | None = None,
		session=None,
	):
		self.token = token or ""
		self.sender_id = (sender_id or "").strip() or None
		self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
		self.webhook_header = webhook_header or ""
		self.webhook_token = webhook_token or ""
		self.webhook_secret = webhook_secret or ""
		self.http = session or _default_session()

	# ------------------------------------------------------------------ http

	def _headers(self, json_body: bool = True) -> dict:
		headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}
		if json_body:
			headers["Content-Type"] = "application/json"
		return headers

	def _url(self, path: str) -> str:
		return f"{self.base_url}/{path.lstrip('/')}"

	@staticmethod
	def _body(response) -> dict | list | str | None:
		try:
			return response.json()
		except ValueError:
			return (response.text or "")[:2000]

	@staticmethod
	def _request_id(response, body) -> str | None:
		if isinstance(body, dict):
			rid = (body.get("metadata") or {}).get("requestId")
			if rid:
				return rid
		return response.headers.get("X-Whats91-Request-Id") if response is not None else None

	def _call(self, method: str, path: str, *, params=None, json_body=None) -> ApiResult:
		try:
			response = self.http.request(
				method,
				self._url(path),
				headers=self._headers(json_body is not None),
				params=params,
				json=json_body,
				timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
			)
		except requests.RequestException as e:
			return ApiResult(ok=False, error_code="REQUEST_FAILED", error_message=str(e)[:500])
		body = self._body(response)
		ok = response.status_code == 200 and isinstance(body, dict) and body.get("success") is True
		code, message = _error_of(body)
		return ApiResult(
			ok=ok,
			data=body.get("data") if isinstance(body, dict) else None,
			error_code=None if ok else (code or f"HTTP_{response.status_code}"),
			error_message=None if ok else message,
			http_status=response.status_code,
			request_id=self._request_id(response, body),
			raw=body,
		)

	# ------------------------------------------------------------------ sending

	def _send(self, path: str, fields: dict, document: Document | None, file_field: str) -> SendResult:
		if self.sender_id:
			fields = {"senderId": self.sender_id, **fields}
		logged = {**fields}
		try:
			if document:
				form = {k: v for k, v in fields.items() if k != "parameters"}
				if "parameters" in fields:
					form["parameters[]"] = list(fields["parameters"])
				logged["document"] = {"filename": document.filename, "bytes": len(document.content)}
				response = self.http.post(
					self._url(path),
					headers=self._headers(json_body=False),
					data=form,
					files={file_field: (document.filename, document.content, document.mime_type)},
					timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
				)
			else:
				response = self.http.post(
					self._url(path),
					headers=self._headers(),
					json=fields,
					timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
				)
		except requests.ConnectTimeout as e:
			# Never connected: nothing was sent, so a later try is safe.
			return SendResult(
				RETRY, error_code="CONNECTION_FAILED", error_message=str(e)[:500], request=logged
			)
		except requests.Timeout as e:
			# Sent, but no answer in time: it may have reached the customer.
			return SendResult(UNKNOWN, error_code="TIMEOUT", error_message=str(e)[:500], request=logged)
		except requests.ConnectionError as e:
			if _never_connected(e):
				return SendResult(
					RETRY, error_code="CONNECTION_FAILED", error_message=str(e)[:500], request=logged
				)
			return SendResult(
				UNKNOWN, error_code="CONNECTION_LOST", error_message=str(e)[:500], request=logged
			)
		except requests.RequestException as e:
			return SendResult(
				UNKNOWN, error_code="REQUEST_FAILED", error_message=str(e)[:500], request=logged
			)
		return self._send_result(response, logged)

	def _send_result(self, response, logged: dict) -> SendResult:
		body = self._body(response)
		result = SendResult(
			UNKNOWN,
			http_status=response.status_code,
			request_id=self._request_id(response, body),
			request=logged,
			response=body,
		)
		data = body.get("data") if isinstance(body, dict) else None
		data = data if isinstance(data, dict) else {}
		if response.status_code == 200 and isinstance(body, dict) and body.get("success") is True:
			result.message_id = data.get("messageId") or response.headers.get("X-Whats91-Message-Id")
			queued = data.get("queued") or body.get("queued") or response.headers.get("X-Whats91-Queued")
			if queued and not result.message_id:
				result.status = QUEUED
				result.queue_id = (
					data.get("reportUid")
					or data.get("queueUid")
					or body.get("reportUid")
					or body.get("queueUid")
				)
			else:
				result.status = ACCEPTED
			return result

		code, message = _error_of(body)
		result.error_code = code or f"HTTP_{response.status_code}"
		result.error_message = message
		status = response.status_code
		if status == 429:
			result.status = RETRY
		elif status >= 500:
			result.status = UNKNOWN  # it may have reached Meta before the error
		elif (code or "") in ACCOUNT_ERROR_CODES or ACCOUNT_ERROR_WORDS.search(f"{code} {message}"):
			result.status = ACCOUNT_BLOCKED
		else:
			result.status = REJECTED
		return result

	def send_template(
		self,
		to: str,
		template: str,
		parameters: list[str],
		*,
		language: str | None = None,
		document: Document | None = None,
	) -> SendResult:
		fields: dict = {"to": to, "templateName": template}
		if parameters:
			fields["parameters"] = [str(p) for p in parameters]
		if language:
			fields["language"] = language
		return self._send("send", fields, document, "mediaFile")

	def send_text(self, to: str, text: str) -> SendResult:
		return self._send("chat", {"to": to, "type": "text", "text": text}, None, "mediaFile")

	def send_document(self, to: str, document: Document, caption: str | None = None) -> SendResult:
		fields = {"to": to, "type": "document", "filename": document.filename}
		if caption:
			fields["caption"] = caption
		return self._send("chat", fields, document, "mediaFile")

	# ------------------------------------------------------------------ templates

	def list_templates(self, page: int = 1, limit: int = 100) -> ApiResult:
		params = {"page": page, "limit": limit}
		if self.sender_id:
			params["senderId"] = self.sender_id
		return self._call("GET", "templates", params=params)

	def get_template(self, name: str) -> ApiResult:
		"""One template by name, UID, template id or Meta template id."""
		params = {"senderId": self.sender_id} if self.sender_id else None
		return self._call("GET", f"templates/{requests.utils.quote(str(name), safe='')}", params=params)

	# ------------------------------------------------------------------ webhooks

	def webhook_event_catalog(self) -> ApiResult:
		return self._call("GET", "webhooks/events")

	def create_webhook(self, *, name: str, url: str, events: list[str], header: str, token: str) -> ApiResult:
		body = {
			"webhook": {
				"name": name,
				"endpointUrl": url,
				"events": events,
				"status": "ACTIVE",
				"timeoutMs": 10000,
				"retryEnabled": True,
				"retryMaxAttempts": 5,
				"verificationHeaderKey": header,
				"verificationToken": token,
			}
		}
		if self.sender_id:
			body["senderId"] = self.sender_id
		return self._call("POST", "webhooks", json_body=body)

	def update_webhook(self, uid: str, **webhook) -> ApiResult:
		body = {"webhook": webhook}
		if self.sender_id:
			body["senderId"] = self.sender_id
		return self._call("POST", f"webhooks/{uid}", json_body=body)

	def verify_webhook(self, headers: dict, raw_body: bytes) -> tuple[bool, str]:
		"""Check the shared verification header and the HMAC-SHA256 body signature.

		Fails closed: with neither secret configured, nothing is accepted. Each check
		that is configured must pass.
		"""
		lower = {str(k).lower(): v for k, v in (headers or {}).items()}
		if not self.webhook_token and not self.webhook_secret:
			return False, "No webhook verification token or signing secret is configured"
		if self.webhook_token:
			sent = lower.get((self.webhook_header or "").lower()) or ""
			if not sent or not hmac.compare_digest(str(sent), self.webhook_token):
				return False, f"Verification header {self.webhook_header or '(none)'} missing or wrong"
		if self.webhook_secret:
			signature = str(lower.get(SIGNATURE_HEADER.lower()) or "").strip()
			if signature.lower().startswith("sha256="):
				signature = signature[7:]
			if not signature:
				return False, f"Signature header {SIGNATURE_HEADER} missing"
			expected = hmac.new(self.webhook_secret.encode(), raw_body or b"", hashlib.sha256).hexdigest()
			if not hmac.compare_digest(signature.lower(), expected):
				return False, "Signature does not match the request body"
		return True, ""

	def parse_webhook(self, payload) -> list[WebhookEvent]:
		items = payload if isinstance(payload, list) else [payload]
		return [_parse_event(item) for item in items if isinstance(item, dict)]

	# ------------------------------------------------------------------ reports

	def message_status(self, message_id: str) -> ApiResult:
		params = {"messageId": message_id}
		if self.sender_id:
			params["senderId"] = self.sender_id
		return self._call("GET", "reports/messages/status", params=params)

	def find_messages(self, receiver: str, template: str | None, date_from: str) -> ApiResult:
		params = {"receiver": receiver, "dateFrom": date_from, "limit": 50}
		if template:
			params["templateName"] = template
		if self.sender_id:
			params["senderId"] = self.sender_id
		return self._call("GET", "reports/messages", params=params)


class _NoNetworkInTests:
	"""Tests must fake the HTTP session; a real call to Whats91 from a test is a bug."""

	def __getattr__(self, name):
		raise RuntimeError("Whats91 called over the network from a test; pass a fake session")


def _default_session():
	import frappe

	if getattr(frappe.flags, "in_test", False):
		return _NoNetworkInTests()
	return requests


NEVER_CONNECTED = ("NewConnectionError", "NameResolutionError", "Failed to establish", "Name or service")


def _never_connected(error: Exception) -> bool:
	"""A connection error raised before the request went out (DNS failure, refused, proxy)."""
	text = repr(error)
	return any(marker in text for marker in NEVER_CONNECTED) or "ProxyError" in type(error).__name__


def _error_of(body) -> tuple[str | None, str | None]:
	if isinstance(body, dict):
		error = body.get("error")
		if isinstance(error, dict):  # Meta-shaped error from the Meta-compatible endpoints
			return (str(error.get("code") or "") or None), error.get("message")
		return body.get("error_code"), body.get("message")
	if isinstance(body, str) and body:
		return None, body[:500]
	return None, None


def _text_of(data: dict) -> str | None:
	text = data.get("text")
	if isinstance(text, dict):
		text = text.get("body")
	if text is None:
		text = data.get("body") or data.get("message") or data.get("caption")
	return str(text) if text is not None else None


def _parse_event(item: dict) -> WebhookEvent:
	event = str(item.get("event") or item.get("type") or "")
	data = item.get("data") if isinstance(item.get("data"), dict) else {}
	parts = event.split(".")
	if event.startswith("message.status."):
		error = data.get("error") if isinstance(data.get("error"), dict) else {}
		return WebhookEvent(
			kind="status",
			event=event,
			message_id=data.get("messageId"),
			status=str(data.get("status") or parts[-1]).lower(),
			phone=data.get("recipient") or data.get("to"),
			timestamp=data.get("timestamp"),
			error_code=str(error.get("code")) if error.get("code") is not None else None,
			error_message=error.get("message"),
			raw=item,
		)
	if event.startswith("message.inbound"):
		return WebhookEvent(
			kind="inbound",
			event=event,
			message_id=data.get("messageId"),
			phone=data.get("from"),
			text=_text_of(data),
			message_type=(parts[2] if len(parts) > 2 else data.get("type") or "text"),
			timestamp=data.get("timestamp"),
			raw=item,
		)
	if event.startswith("template."):
		return WebhookEvent(
			kind="template",
			event=event,
			template_name=data.get("templateName") or data.get("name"),
			template_status=data.get("status"),
			template_category=data.get("category"),
			template_language=data.get("language"),
			raw=item,
		)
	return WebhookEvent(kind="other", event=event, raw=item)


def dumps(value) -> str:
	return json.dumps(value, indent=1, default=str)
