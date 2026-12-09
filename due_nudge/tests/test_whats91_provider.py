"""Whats91 provider: requests it builds, how it reads answers, webhook checks and parsing."""

import hashlib
import hmac
import json

import requests
from frappe.tests.utils import FrappeTestCase

from due_nudge.providers import base
from due_nudge.providers.dry_run import DRY_RUN_MESSAGE_ID, DryRunProvider
from due_nudge.providers.whats91 import Whats91Provider

TOKEN = "w91_live_test_token"


class FakeResponse:
	def __init__(self, status=200, body=None, headers=None, text=None):
		self.status_code = status
		self._body = body
		self.headers = headers or {}
		self.text = text if text is not None else json.dumps(body)

	def json(self):
		if self._body is None:
			raise ValueError("no json")
		return self._body


class FakeSession:
	"""Records calls; answers with the next queued response or raises the queued exception."""

	def __init__(self, *answers):
		self.answers = list(answers)
		self.calls = []

	def _answer(self, **call):
		self.calls.append(call)
		answer = self.answers.pop(0)
		if isinstance(answer, Exception):
			raise answer
		return answer

	def post(self, url, **kw):
		return self._answer(method="POST", url=url, **kw)

	def request(self, method, url, **kw):
		return self._answer(method=method, url=url, **kw)


def ok_send(message_id="wamid.ABC", **data):
	return FakeResponse(
		200,
		{
			"success": True,
			"data": {"messageId": message_id, "status": "sent", **data},
			"metadata": {"apiVersion": "v2", "requestId": "req-1"},
		},
	)


def error(status, code, message="failed"):
	return FakeResponse(
		status, {"success": False, "message": message, "error_code": code, "metadata": {"requestId": "req-e"}}
	)


def provider(*answers, **kw):
	session = FakeSession(*answers)
	return Whats91Provider(TOKEN, sender_id="919999999999", session=session, **kw), session


class TestWhats91Send(FrappeTestCase):
	def test_template_send_builds_v2_request(self):
		p, s = provider(ok_send())
		r = p.send_template("918888888888", "payment_reminder", ["Acme", 1500])
		call = s.calls[0]
		self.assertEqual(call["url"], "https://graph.whats91.com/api/v2/send")
		self.assertEqual(call["headers"]["Authorization"], f"Bearer {TOKEN}")
		self.assertEqual(
			call["json"],
			{
				"senderId": "919999999999",
				"to": "918888888888",
				"templateName": "payment_reminder",
				"parameters": ["Acme", "1500"],
			},
		)
		self.assertEqual((r.status, r.message_id, r.request_id), (base.ACCEPTED, "wamid.ABC", "req-1"))
		self.assertTrue(r.ok)

	def test_token_never_in_logged_request(self):
		p, _s = provider(ok_send())
		r = p.send_template("918888888888", "t", [])
		self.assertNotIn(TOKEN, json.dumps(r.request))
		self.assertNotIn(TOKEN, json.dumps(r.as_dict(), default=str))

	def test_document_header_is_multipart_upload(self):
		p, s = provider(ok_send())
		doc = base.Document("Statement.pdf", b"%PDF-1.4 test")
		r = p.send_template("918888888888", "statement", ["A", "B"], document=doc)
		call = s.calls[0]
		self.assertNotIn("json", call)
		self.assertEqual(call["data"]["parameters[]"], ["A", "B"])
		self.assertEqual(call["files"]["mediaFile"][0], "Statement.pdf")
		self.assertNotIn("Content-Type", call["headers"])  # requests sets the multipart boundary
		self.assertEqual(r.request["document"], {"filename": "Statement.pdf", "bytes": 13})

	def test_queued_while_sender_reconnects(self):
		p, _s = provider(
			FakeResponse(
				200, {"success": True, "data": {"queued": True, "reportUid": "msg_1", "queueUid": "q_1"}}
			)
		)
		r = p.send_template("918888888888", "t", [])
		self.assertEqual((r.status, r.queue_id, r.message_id), (base.QUEUED, "msg_1", None))

	def test_success_word_in_failed_body_is_not_success(self):
		p, _s = provider(FakeResponse(200, {"success": False, "message": "Template not found"}))
		r = p.send_template("918888888888", "t", [])
		self.assertEqual(r.status, base.REJECTED)
		self.assertEqual(r.error_message, "Template not found")

	def test_error_classes(self):
		cases = [
			(error(400, "VALIDATION_FAILED", "Invalid recipient"), base.REJECTED),
			(error(429, "RATE_LIMITED"), base.RETRY),
			(error(502, "REQUEST_FAILED"), base.UNKNOWN),
			(error(401, "INVALID_AUTH_TOKEN"), base.ACCOUNT_BLOCKED),
			(error(403, "FEATURE_NOT_AVAILABLE"), base.ACCOUNT_BLOCKED),
			(error(400, "REQUEST_FAILED", "Insufficient billing balance: 0.03 INR"), base.ACCOUNT_BLOCKED),
			(FakeResponse(500, None, text="<html>Bad gateway</html>"), base.UNKNOWN),
		]
		for response, expected in cases:
			p, _s = provider(response)
			r = p.send_template("918888888888", "t", [])
			self.assertEqual(r.status, expected, response.text)
			self.assertFalse(r.ok)

	def test_network_failures(self):
		reset = requests.ConnectionError("Connection aborted: ConnectionResetError(104)")
		refused = requests.ConnectionError(
			"HTTPSConnectionPool: Max retries exceeded (Caused by NewConnectionError('Failed to establish'))"
		)
		cases = [
			(requests.ConnectTimeout("connect timed out"), base.RETRY),
			(refused, base.RETRY),
			(requests.ReadTimeout("read timed out"), base.UNKNOWN),
			(reset, base.UNKNOWN),
		]
		for exc, expected in cases:
			p, _s = provider(exc)
			self.assertEqual(p.send_template("918888888888", "t", []).status, expected, repr(exc))

	def test_free_text_uses_chat(self):
		p, s = provider(ok_send())
		p.send_text("918888888888", "Thanks, noted.")
		self.assertTrue(s.calls[0]["url"].endswith("/chat"))
		self.assertEqual(s.calls[0]["json"]["text"], "Thanks, noted.")


class TestWhats91Webhook(FrappeTestCase):
	BODY = b'{"event":"message.status.delivered","data":{"messageId":"wamid.1"}}'

	def sign(self, secret, body=BODY):
		return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()

	def test_fails_closed_without_secrets(self):
		p = Whats91Provider(TOKEN)
		self.assertFalse(p.verify_webhook({}, self.BODY)[0])

	def test_verification_header(self):
		p = Whats91Provider(TOKEN, webhook_header="X-Due-Nudge-Token", webhook_token="tok")
		self.assertTrue(p.verify_webhook({"x-due-nudge-token": "tok"}, self.BODY)[0])
		self.assertFalse(p.verify_webhook({"X-Due-Nudge-Token": "nope"}, self.BODY)[0])
		self.assertFalse(p.verify_webhook({}, self.BODY)[0])

	def test_signature(self):
		p = Whats91Provider(TOKEN, webhook_secret="whsec_1")
		good = self.sign("whsec_1")
		self.assertTrue(p.verify_webhook({"X-Whats91-Signature": good}, self.BODY)[0])
		self.assertTrue(p.verify_webhook({"X-Whats91-Signature": f"sha256={good}"}, self.BODY)[0])
		self.assertFalse(p.verify_webhook({"X-Whats91-Signature": good}, self.BODY + b" ")[0])
		self.assertFalse(p.verify_webhook({}, self.BODY)[0])

	def test_both_checks_must_pass(self):
		p = Whats91Provider(TOKEN, webhook_header="X-T", webhook_token="tok", webhook_secret="s")
		self.assertFalse(p.verify_webhook({"X-T": "tok"}, self.BODY)[0])
		self.assertTrue(p.verify_webhook({"X-T": "tok", "X-Whats91-Signature": self.sign("s")}, self.BODY)[0])

	def test_parse_documented_samples(self):
		p = Whats91Provider(TOKEN)
		inbound, delivered, failed, template = p.parse_webhook(
			[
				{
					"event": "message.inbound.text",
					"data": {
						"from": "919888888888",
						"messageId": "wamid.in",
						"text": "STOP",
						"timestamp": "t",
					},
				},
				{
					"event": "message.status.delivered",
					"data": {"messageId": "wamid.1", "recipient": "919888888888", "status": "delivered"},
				},
				{
					"event": "message.status.failed",
					"data": {
						"messageId": "wamid.2",
						"status": "failed",
						"error": {"code": "131026", "message": "Message undeliverable"},
					},
				},
				{
					"event": "template.status_update",
					"data": {"templateName": "payment_reminder_v1", "status": "APPROVED", "language": "en"},
				},
			]
		)
		self.assertEqual(
			(inbound.kind, inbound.phone, inbound.text, inbound.message_type),
			("inbound", "919888888888", "STOP", "text"),
		)
		self.assertEqual(
			(delivered.kind, delivered.status, delivered.message_id), ("status", "delivered", "wamid.1")
		)
		self.assertEqual(
			(failed.status, failed.error_code, failed.error_message),
			("failed", "131026", "Message undeliverable"),
		)
		self.assertEqual(
			(template.kind, template.template_name, template.template_status),
			("template", "payment_reminder_v1", "APPROVED"),
		)

	def test_status_from_event_name_when_missing(self):
		(e,) = Whats91Provider(TOKEN).parse_webhook(
			{"event": "message.status.read", "data": {"messageId": "w"}}
		)
		self.assertEqual(e.status, "read")


class TestDryRunProvider(FrappeTestCase):
	def test_logs_only(self):
		r = DryRunProvider().send_template("918888888888", "t", ["a"])
		self.assertEqual((r.status, r.message_id), (base.ACCEPTED, DRY_RUN_MESSAGE_ID))
		self.assertEqual(r.response, {"dry_run": True, "sent": False})
		self.assertFalse(DryRunProvider().verify_webhook({}, b"")[0])
