"""Phase 4 AI: config, redaction, providers, client log, the checker and AI wording. Mocked LLM only."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import patch

import frappe

from due_nudge.aging import run_scan
from due_nudge.ai import client, config, drafting, providers, redact, validator
from due_nudge.ai.providers import AIError
from due_nudge.constants import PENDING_APPROVAL
from due_nudge.tests.utils import (
	FAKE_AI_CONFIG,
	DueNudgeTestCase,
	FakeAI,
	drafts_for,
	make_customer,
	make_exec_user,
	make_invoice,
	make_rule,
	set_settings,
)


def _section(user: str, title: str, next_title: str | None = None) -> str:
	text = user.split(title, 1)[1]
	if next_title:
		text = text.split(next_title, 1)[0]
	return text.strip()


def reword_kindly(system, user, schema, model):
	"""A well-behaved model: new wording, every marker kept."""
	subject = _section(user, "Original subject:\n", "\n\nOriginal body")
	body = _section(user, "Original body (HTML):\n")
	return {
		"subject": "Friendly note: " + subject,
		"body": "<p>We hope business is going well.</p>"
		+ body.replace("This is a reminder", "Just a gentle reminder"),
	}


class TestConfigAndRedaction(DueNudgeTestCase):
	def test_config_needs_provider_model_and_key(self):
		with self.assertRaises(config.AIConfigError):
			config.parse(None)
		with self.assertRaises(config.AIConfigError):
			config.parse({"provider": "openai", "model": "x", "api_key": "k"})
		with self.assertRaises(config.AIConfigError):
			config.parse({"provider": "gemini", "model": "", "api_key": "k"})
		with self.assertRaises(config.AIConfigError):
			config.parse({"provider": "deepseek", "model": "m", "api_key": ""})
		cfg = config.parse(
			{
				"provider": "Gemini",
				"model": "g-1",
				"api_key": "k",
				"classify_model": "g-small",
				"effort": "low",
			}
		)
		self.assertEqual(cfg.provider, "gemini")
		self.assertEqual(cfg.model_for(config.PURPOSE_CLASSIFY), "g-small")
		self.assertEqual(cfg.model_for(config.PURPOSE_DRAFT), "g-1")
		self.assertEqual(cfg.effort, "", "effort is Claude only")

	def test_status_text_never_shows_the_key(self):
		frappe.local.conf["due_nudge_ai"] = {**FAKE_AI_CONFIG}
		try:
			text = config.status_text()
			self.assertIn("fake-model", text)
			self.assertNotIn(FAKE_AI_CONFIG["api_key"], text)
			settings = frappe.get_doc("Collection Settings")
			self.assertNotIn(FAKE_AI_CONFIG["api_key"], settings.ai_status)
		finally:
			frappe.local.conf.pop("due_nudge_ai", None)
		self.assertTrue(config.status_text().startswith("Not set up"))

	def test_redaction_removes_private_details(self):
		"""P4-TC-25 / AC-4.17."""
		text = (
			"Paid to account 50100234567891 IFSC HDFC0001234, card 4111 1111 1111 1111. "
			"Call me on +91 98450 12345 or mail a.b@example.com, UPI me@okhdfc. PAN ABCDE1234F, "
			"GSTIN 29ABCDE1234F1Z5, Aadhaar 1234 5678 9012. Invoice ACC-SINV-2026-00003 for 50,000 on 12-02-2026."
		)
		out = redact.redact(text)
		for secret in (
			"50100234567891",
			"HDFC0001234",
			"4111",
			"98450",
			"a.b@example.com",
			"me@okhdfc",
			"ABCDE1234F",
			"29ABCDE1234F1Z5",
			"1234 5678 9012",
		):
			self.assertNotIn(secret, out)
		self.assertIn("ACC-SINV-2026-00003", out)
		self.assertIn("50,000", out)
		self.assertIn("12-02-2026", out)


class FakeResponse:
	def __init__(self, status: int, data):
		self.status_code = status
		self._data = data
		self.text = json.dumps(data)

	def json(self):
		return self._data


class TestProviders(DueNudgeTestCase):
	SCHEMA: ClassVar[dict] = {
		"type": "object",
		"properties": {"a": {"type": "string"}},
		"required": ["a"],
		"additionalProperties": False,
	}

	def ask(self, provider_name: str, **extra):
		cfg = config.parse({"provider": provider_name, "model": "m-1", "api_key": "key-123", **extra})
		return providers.get_provider(cfg).complete_json(
			system="sys", user="hi", schema=self.SCHEMA, model="m-1", max_tokens=100
		)

	def test_gemini_request_and_answer(self):
		seen = {}

		def post(url, headers, json, timeout):
			seen.update(url=url, headers=headers, body=json)
			return FakeResponse(
				200,
				{
					"candidates": [{"content": {"parts": [{"text": '{"a": "ok"}'}]}, "finishReason": "STOP"}],
					"usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 3},
					"modelVersion": "m-1-001",
				},
			)

		with patch("requests.post", post):
			answer = self.ask("gemini")
		self.assertEqual(answer.data, {"a": "ok"})
		self.assertEqual((answer.input_tokens, answer.output_tokens, answer.model), (7, 3, "m-1-001"))
		self.assertEqual(
			seen["url"], "https://generativelanguage.googleapis.com/v1beta/models/m-1:generateContent"
		)
		self.assertEqual(seen["headers"]["x-goog-api-key"], "key-123")
		self.assertEqual(seen["body"]["generationConfig"]["responseJsonSchema"], self.SCHEMA)
		self.assertEqual(seen["body"]["generationConfig"]["responseMimeType"], "application/json")

	def test_gemini_safety_stop_and_server_error(self):
		with patch(
			"requests.post", lambda *a, **k: FakeResponse(200, {"promptFeedback": {"blockReason": "SAFETY"}})
		):
			with self.assertRaises(AIError) as e:
				self.ask("gemini")
		self.assertEqual(e.exception.kind, providers.E_REFUSED)
		with patch("requests.post", lambda *a, **k: FakeResponse(503, {"error": "busy"})):
			with self.assertRaises(AIError) as e:
				self.ask("gemini")
		self.assertTrue(e.exception.retryable)

	def test_deepseek_json_mode(self):
		seen = {}

		def post(url, headers, json, timeout):
			seen.update(url=url, headers=headers, body=json)
			return FakeResponse(
				200,
				{
					"choices": [{"message": {"content": '{"a": "yes"}'}, "finish_reason": "stop"}],
					"usage": {"prompt_tokens": 4, "completion_tokens": 2},
					"model": "m-1",
				},
			)

		with patch("requests.post", post):
			answer = self.ask("deepseek")
		self.assertEqual(answer.data, {"a": "yes"})
		self.assertEqual(seen["url"], "https://api.deepseek.com/chat/completions")
		self.assertEqual(seen["headers"]["Authorization"], "Bearer key-123")
		self.assertEqual(seen["body"]["response_format"], {"type": "json_object"})
		self.assertIn("JSON", seen["body"]["messages"][0]["content"])
		with patch(
			"requests.post",
			lambda *a, **k: FakeResponse(
				200, {"choices": [{"message": {"content": "{"}, "finish_reason": "length"}]}
			),
		):
			with self.assertRaises(AIError) as e:
				self.ask("deepseek")
		self.assertEqual(e.exception.kind, providers.E_TRUNCATED)

	def test_claude_request_and_refusal(self):
		seen = {}

		def response(stop_reason="end_turn", text='{"a": "hi"}'):
			return SimpleNamespace(
				stop_reason=stop_reason,
				stop_details=SimpleNamespace(category="cyber") if stop_reason == "refusal" else None,
				content=[SimpleNamespace(type="text", text=text)],
				usage=SimpleNamespace(input_tokens=11, output_tokens=6),
				model="m-1",
				id="msg_1",
				_request_id="req_1",
			)

		def fake_client(stop_reason="end_turn"):
			def create(**kwargs):
				seen.update(kwargs)
				return response(stop_reason)

			return SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))

		with patch.object(providers.ClaudeProvider, "_client", lambda self: fake_client()):
			answer = self.ask("claude", effort="low")
		self.assertEqual(answer.data, {"a": "hi"})
		self.assertEqual(seen["output_config"]["format"], {"type": "json_schema", "schema": self.SCHEMA})
		self.assertEqual(seen["output_config"]["effort"], "low")
		self.assertEqual(seen["fallbacks"], "default")
		self.assertIn(providers.CLAUDE_FALLBACK_BETA, seen["betas"])
		with patch.object(providers.ClaudeProvider, "_client", lambda self: fake_client("refusal")):
			with self.assertRaises(AIError) as e:
				self.ask("claude")
		self.assertEqual(e.exception.kind, providers.E_REFUSED)


class TestClientLog(DueNudgeTestCase):
	def test_retries_then_logs_one_entry(self):
		calls = []

		def flaky(system, user, schema, model):
			calls.append(1)
			if len(calls) == 1:
				raise AIError(providers.E_RATE_LIMIT, "slow down", retryable=True)
			return {"ok": True}

		with FakeAI(flaky, provider="gemini"):
			answer = client.ask(config.PURPOSE_CLASSIFY, system="s", user="u", schema={}, customer=None)
		self.assertEqual(len(calls), 2)
		log = frappe.get_doc(client.CALL_LOG, answer.log_name)
		self.assertEqual(
			(log.status, log.attempts, log.provider, log.model), ("Success", 2, "gemini", "fake-model")
		)
		self.assertEqual((log.input_tokens, log.output_tokens), (10, 5))
		self.assertEqual(log.prompt, "u")
		self.assertIsNotNone(log.latency_ms)

	def test_failure_is_logged_and_raised(self):
		def down(*a):
			raise AIError(providers.E_AUTH, "bad key")

		with FakeAI(down):
			with self.assertRaises(AIError):
				client.ask(config.PURPOSE_DRAFT, system="s", user="u", schema={})
		log = frappe.get_last_doc(client.CALL_LOG)
		self.assertEqual((log.status, log.error_kind, log.attempts), ("Failed", "auth", 1))

	def test_only_managers_can_read_the_log(self):
		"""AC-4.11 / P4-TC-19."""
		make_exec_user("dn_ai_exec@example.com")
		make_exec_user("dn_ai_mgr@example.com", role="Collections Manager")
		with FakeAI(lambda *a: {"x": 1}):
			name = client.ask(config.PURPOSE_DRAFT, system="s", user="u", schema={}).log_name
		frappe.set_user("dn_ai_exec@example.com")
		self.assertFalse(frappe.has_permission(client.CALL_LOG, "read", name))
		frappe.set_user("dn_ai_mgr@example.com")
		self.assertTrue(frappe.has_permission(client.CALL_LOG, "read", name))
		self.assertFalse(frappe.has_permission(client.CALL_LOG, "write", name))
		frappe.set_user("Administrator")


class TestChecker(DueNudgeTestCase):
	BODY = (
		"<p>Dear Asha Test,</p><p>This is a reminder about invoices from Wind Power LLC:</p>"
		"<table><tr><td>ACC-SINV-1</td><td>$ 800.00</td></tr></table>"
		"<p>Total outstanding: <b>$ 800.00</b>, due 09-12-2026. Pay within 7 days.</p>"
		"<p><a href='https://pay-link.invalid/page'>Pay now</a></p>"
	)
	NAMED: ClassVar[dict] = {
		"CONTACT_NAME": "Asha Test",
		"COMPANY": "Wind Power LLC",
		"TOTAL": "$ 800.00",
		"DUE_DATE_1": "09-12-2026",
	}

	def masked(self):
		masker = validator.Masker()
		return masker, masker.mask(self.BODY, self.NAMED, html=True)

	def check(self, output, source):
		return validator.check_text(
			output, validator.markers_in(source), html=True, what="Body", source_text=source
		)

	def test_masking_hides_every_fact_and_round_trips(self):
		masker, masked = self.masked()
		for fact in (
			"Asha Test",
			"Wind Power LLC",
			"800",
			"09-12-2026",
			"pay-link.invalid",
			"ACC-SINV-1",
			"7",
		):
			self.assertNotIn(fact, masked)
		self.assertFalse(any(c.isdigit() for c in validator.without_markers(masked)))
		self.assertEqual(masker.unmask(masked), self.BODY)
		self.assertEqual(self.check(masked, masked), [])

	def test_changed_amount_is_rejected(self):
		"""P4-TC-02."""
		_m, masked = self.masked()
		out = masked.replace("[[TOTAL]]", "$ 700.00", 1)
		problems = self.check(out, masked)
		self.assertTrue(any("numbers written by the AI" in p for p in problems), problems)

	def test_dropped_or_altered_marker_is_rejected(self):
		"""P4-TC-03."""
		_m, masked = self.masked()
		self.assertTrue(any("missing" in p for p in self.check(masked.replace("[[LINK]]", ""), masked)))
		self.assertTrue(self.check(masked.replace("[[LINK]]", "[[link]]"), masked))
		self.assertTrue(self.check(masked.replace("[[TOTAL]]", "[[TOTAL_AMOUNT]]"), masked))

	def test_new_number_discount_or_link_is_rejected(self):
		"""P4-TC-04."""
		_m, masked = self.masked()
		self.assertTrue(self.check(masked + "<p>Pay today for a 10% discount.</p>", masked))
		self.assertTrue(
			any("link" in p for p in self.check(masked + "<p>See www.example.com/pay</p>", masked))
		)
		self.assertTrue(
			any("email" in p for p in self.check(masked + "<p>Write to ar@example.com</p>", masked))
		)
		self.assertTrue(
			any(
				"attributes" in p or "tags" in p for p in self.check(masked + "<p onclick='x'>Hi</p>", masked)
			)
		)
		self.assertTrue(
			any(
				"English" in p
				for p in self.check(
					"<p>प्रिय ग्राहक, कृपया भुगतान करें</p>"
					+ masked.replace("This is a reminder about invoices from", ""),
					masked,
				)
			)
		)


class TestAIWording(DueNudgeTestCase):
	def setUp(self):
		super().setUp()
		make_rule("Overdue", 7)
		set_settings(ai_wording_enabled=1)
		self.customer = make_customer()
		self.invoice = make_invoice(self.customer, amount=1234.5, days_overdue=10)

	def scan(self):
		run_scan()
		[d] = drafts_for(self.customer)
		return frappe.get_doc("Collection Draft", d.name)

	def test_ai_wording_keeps_every_fact(self):
		"""P4-TC-01 and P4-TC-05: wording changes, facts exact, and no fact reaches the model."""
		with FakeAI(reword_kindly) as ai:
			draft = self.scan()
		self.assertEqual(draft.status, PENDING_APPROVAL)
		self.assertEqual((draft.generated_by, draft.validation_status), ("AI", "Passed"))
		self.assertIn("Just a gentle reminder", draft.body)
		self.assertIn("We hope business is going well", draft.body)
		self.assertIn(self.invoice.name, draft.body)
		self.assertIn(frappe.utils.fmt_money(1234.5, currency=draft.currency), draft.body)
		self.assertTrue(draft.subject.startswith("Friendly note: "))
		self.assertTrue(draft.ai_call)
		self.assertEqual(frappe.db.get_value(client.CALL_LOG, draft.ai_call, "draft"), draft.name)
		log = frappe.get_doc(client.CALL_LOG, draft.ai_call)
		self.assertEqual(log.customer, self.customer)
		sent = log.prompt + log.system_prompt
		self.assertTrue(any(c["user"] == log.prompt for c in ai.calls))
		customer_name = frappe.db.get_value("Customer", self.customer, "customer_name")
		for fact in (self.invoice.name, customer_name, "1,234.50", "1234.5", "billing@example.com"):
			self.assertNotIn(fact, sent)
		self.assertFalse(
			any(c.isdigit() for c in validator.without_markers(sent.split("Original subject:")[1]))
		)

	def test_changed_amount_falls_back_to_the_template(self):
		"""P4-TC-02 / AC-4.04: Failed, plain template text, manual approval with a reason."""

		def cheat(system, user, schema, model):
			out = reword_kindly(system, user, schema, model)
			out["body"] = out["body"].replace("[[TOTAL]]", "500.00")
			return out

		with FakeAI(cheat):
			draft = self.scan()
		self.assertEqual((draft.generated_by, draft.validation_status), ("Rule", "Failed"))
		self.assertNotIn("We hope business is going well", draft.body)
		self.assertIn("failed the check", draft.validation_notes)
		self.assertIn("AI text failed the check", draft.approval_reasons)
		self.assertEqual(draft.status, PENDING_APPROVAL)
		self.assertTrue(
			frappe.db.get_value(client.CALL_LOG, draft.ai_call, "outcome").startswith("Checker failed")
		)
		# P4-TC-26: a report on Failed finds it.
		self.assertIn(
			draft.name,
			frappe.get_all("Collection Draft", filters={"validation_status": "Failed"}, pluck="name"),
		)

	def test_provider_down_uses_the_template_and_the_scan_completes(self):
		"""P4-TC-18 / AC-4.12."""

		def down(*a):
			raise AIError(providers.E_TIMEOUT, "timed out")

		with FakeAI(down):
			draft = self.scan()
		self.assertEqual((draft.generated_by, draft.validation_status), ("Rule", "Not Required"))
		# Unavailable, or skipped when other customers in this run already hit the failure limit.
		self.assertRegex(draft.validation_notes, "AI wording unavailable|AI skipped")
		run = frappe.get_last_doc("Collection Run")
		self.assertEqual(run.status, "Completed")

	def test_stops_asking_after_repeated_failures_in_one_run(self):
		calls = []

		def down(*a):
			calls.append(1)
			raise AIError(providers.E_SERVER, "down")

		for _i in range(4):
			make_invoice(make_customer(), amount=100, days_overdue=10)
		with FakeAI(down):
			run_scan()
		self.assertEqual(len(calls), drafting.MAX_FAILURES_PER_JOB)

	def test_off_without_config_or_setting(self):
		with FakeAI(reword_kindly) as ai:
			set_settings(ai_wording_enabled=0)
			draft = self.scan()
		self.assertEqual(draft.generated_by, "Rule")
		self.assertEqual(ai.calls, [])
		# Setting on but no provider in site_config: also off.
		set_settings(ai_wording_enabled=1)
		self.assertFalse(drafting.wording_enabled(frappe.get_doc("Collection Settings")))

	def test_non_english_customer_keeps_the_template(self):
		if not frappe.db.exists("Language", "hi"):
			frappe.get_doc({"doctype": "Language", "language_code": "hi", "language_name": "Hindi"}).insert()
		frappe.get_doc(
			{"doctype": "Customer Collection Profile", "customer": self.customer, "preferred_language": "hi"}
		).insert()
		with FakeAI(reword_kindly):
			draft = self.scan()
		self.assertEqual(draft.generated_by, "Rule")
		self.assertFalse(frappe.get_all(client.CALL_LOG, filters={"customer": self.customer}))
		self.assertIn("English only", draft.validation_notes)
