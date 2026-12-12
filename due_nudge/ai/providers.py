"""One way to ask Claude, Gemini or DeepSeek for a JSON answer.

Each provider takes a system prompt, a user message and a JSON schema and returns the
parsed JSON plus token counts. Errors raise ``AIError``; ``retryable`` says whether
trying again could help (rate limit, server error, timeout, network).

- Claude: Anthropic's official Python library, structured output (``output_config``)
  and the server-side fallback model for refused requests.
- Gemini: REST ``generateContent`` with ``responseJsonSchema``.
- DeepSeek: REST chat completions with JSON mode (the prompt must say "JSON").
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from due_nudge.ai.config import CLAUDE, DEEPSEEK, GEMINI, AIConfig

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta"
DEEPSEEK_URL = "https://api.deepseek.com"
CLAUDE_FALLBACK_BETA = "server-side-fallback-2026-07-01"

# Error kinds
E_REFUSED = "refused"
E_RATE_LIMIT = "rate_limit"
E_SERVER = "server"
E_TIMEOUT = "timeout"
E_NETWORK = "network"
E_AUTH = "auth"
E_BAD_REQUEST = "bad_request"
E_BAD_OUTPUT = "bad_output"
E_TRUNCATED = "truncated"


class AIError(Exception):
	def __init__(self, kind: str, message: str, *, retryable: bool = False, status: int | None = None):
		super().__init__(message)
		self.kind = kind
		self.retryable = retryable
		self.status = status


@dataclass
class AIAnswer:
	data: dict
	text: str
	model: str
	input_tokens: int = 0
	output_tokens: int = 0
	raw: dict = field(default_factory=dict)


def _parse_json(text: str) -> dict:
	text = (text or "").strip()
	if text.startswith("```"):
		text = text.strip("`")
		text = text[text.find("{") :] if "{" in text else text
	try:
		data = json.loads(text)
	except (TypeError, ValueError):
		raise AIError(E_BAD_OUTPUT, "The model did not return valid JSON.")
	if not isinstance(data, dict):
		raise AIError(E_BAD_OUTPUT, "The model returned JSON that is not an object.")
	return data


def _status_error(status: int, message: str) -> AIError:
	if status == 429:
		return AIError(E_RATE_LIMIT, message, retryable=True, status=status)
	if status >= 500:
		return AIError(E_SERVER, message, retryable=True, status=status)
	if status in (401, 403):
		return AIError(E_AUTH, message, status=status)
	return AIError(E_BAD_REQUEST, message, status=status)


class Provider:
	name = ""
	# True when the provider's own library already retries; the client then does not.
	retries_itself = False

	def __init__(self, config: AIConfig):
		self.config = config

	def complete_json(
		self, *, system: str, user: str, schema: dict, model: str, max_tokens: int
	) -> AIAnswer:  # pragma: no cover - interface
		raise NotImplementedError


# ------------------------------------------------------------------ Claude


class ClaudeProvider(Provider):
	name = CLAUDE
	retries_itself = True

	def _client(self):
		import anthropic

		kwargs = {
			"api_key": self.config.api_key,
			"timeout": self.config.timeout_seconds,
			"max_retries": self.config.max_retries,
		}
		if self.config.base_url:
			kwargs["base_url"] = self.config.base_url
		return anthropic.Anthropic(**kwargs)

	def complete_json(self, *, system, user, schema, model, max_tokens) -> AIAnswer:
		import anthropic

		output_config: dict = {"format": {"type": "json_schema", "schema": schema}}
		if self.config.effort:
			output_config["effort"] = self.config.effort
		try:
			response = self._client().beta.messages.create(
				model=model,
				max_tokens=max_tokens,
				system=system,
				messages=[{"role": "user", "content": user}],
				output_config=output_config,
				# A refused request is answered by a fallback model chosen by Anthropic.
				betas=[CLAUDE_FALLBACK_BETA],
				fallbacks="default",
			)
		except anthropic.APITimeoutError as e:
			raise AIError(E_TIMEOUT, f"Claude timed out: {e}", retryable=False)
		except anthropic.APIConnectionError as e:
			raise AIError(E_NETWORK, f"Could not reach Claude: {e}", retryable=False)
		except anthropic.RateLimitError as e:
			raise AIError(E_RATE_LIMIT, f"Claude rate limit: {e.message}", status=429)
		except anthropic.APIStatusError as e:
			err = _status_error(e.status_code, f"Claude error {e.status_code}: {e.message}")
			err.retryable = False  # the library has already retried
			raise err

		if response.stop_reason == "refusal":
			category = getattr(response.stop_details, "category", None) if response.stop_details else None
			raise AIError(E_REFUSED, f"Claude declined the request ({category or 'no category'}).")
		if response.stop_reason == "max_tokens":
			raise AIError(E_TRUNCATED, "Claude's answer was cut off (max_tokens).")
		text = next((b.text for b in response.content if b.type == "text"), "")
		usage = response.usage
		return AIAnswer(
			data=_parse_json(text),
			text=text,
			model=response.model or model,
			input_tokens=int(getattr(usage, "input_tokens", 0) or 0),
			output_tokens=int(getattr(usage, "output_tokens", 0) or 0),
			raw={"id": response.id, "stop_reason": response.stop_reason, "request_id": response._request_id},
		)


# ------------------------------------------------------------------ HTTP providers


class _HttpProvider(Provider):
	def _post(self, url: str, headers: dict, body: dict) -> dict:
		import requests

		try:
			resp = requests.post(url, headers=headers, json=body, timeout=self.config.timeout_seconds)
		except requests.Timeout as e:
			raise AIError(E_TIMEOUT, f"{self.name} timed out: {e}", retryable=True)
		except requests.RequestException as e:
			raise AIError(E_NETWORK, f"Could not reach {self.name}: {e}", retryable=True)
		if resp.status_code >= 400:
			raise _status_error(resp.status_code, f"{self.name} error {resp.status_code}: {resp.text[:500]}")
		try:
			return resp.json()
		except ValueError:
			raise AIError(E_SERVER, f"{self.name} returned a response that is not JSON.", retryable=True)


class GeminiProvider(_HttpProvider):
	name = GEMINI

	def complete_json(self, *, system, user, schema, model, max_tokens) -> AIAnswer:
		base = self.config.base_url or GEMINI_URL
		body = {
			"systemInstruction": {"parts": [{"text": system}]},
			"contents": [{"role": "user", "parts": [{"text": user}]}],
			"generationConfig": {
				"responseMimeType": "application/json",
				"responseJsonSchema": schema,
				"maxOutputTokens": max_tokens,
			},
		}
		data = self._post(
			f"{base}/models/{model}:generateContent",
			{"x-goog-api-key": self.config.api_key, "Content-Type": "application/json"},
			body,
		)
		feedback = data.get("promptFeedback") or {}
		if feedback.get("blockReason"):
			raise AIError(E_REFUSED, f"Gemini blocked the request ({feedback['blockReason']}).")
		candidates = data.get("candidates") or []
		if not candidates:
			raise AIError(E_BAD_OUTPUT, "Gemini returned no answer.")
		first = candidates[0]
		reason = first.get("finishReason") or ""
		if reason == "MAX_TOKENS":
			raise AIError(E_TRUNCATED, "Gemini's answer was cut off (MAX_TOKENS).")
		if reason and reason not in ("STOP", "FINISH_REASON_UNSPECIFIED"):
			raise AIError(E_REFUSED, f"Gemini stopped: {reason}.")
		text = "".join(
			p.get("text", "") for p in (first.get("content") or {}).get("parts", []) if not p.get("thought")
		)
		usage = data.get("usageMetadata") or {}
		return AIAnswer(
			data=_parse_json(text),
			text=text,
			model=data.get("modelVersion") or model,
			input_tokens=int(usage.get("promptTokenCount") or 0),
			output_tokens=int(usage.get("candidatesTokenCount") or 0)
			+ int(usage.get("thoughtsTokenCount") or 0),
			raw={"finishReason": reason, "responseId": data.get("responseId")},
		)


class DeepSeekProvider(_HttpProvider):
	name = DEEPSEEK

	def complete_json(self, *, system, user, schema, model, max_tokens) -> AIAnswer:
		base = self.config.base_url or DEEPSEEK_URL
		# JSON mode needs the word "json" in the prompt and an example of the shape.
		system = (
			f"{system}\n\nAnswer with one JSON object only, matching this JSON schema:\n"
			f"{json.dumps(schema, ensure_ascii=False)}"
		)
		data = self._post(
			f"{base}/chat/completions",
			{"Authorization": f"Bearer {self.config.api_key}", "Content-Type": "application/json"},
			{
				"model": model,
				"messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
				"response_format": {"type": "json_object"},
				"max_tokens": max_tokens,
				"stream": False,
			},
		)
		choices = data.get("choices") or []
		if not choices:
			raise AIError(E_BAD_OUTPUT, "DeepSeek returned no answer.")
		reason = choices[0].get("finish_reason") or ""
		if reason == "length":
			raise AIError(E_TRUNCATED, "DeepSeek's answer was cut off (length).")
		if reason == "content_filter":
			raise AIError(E_REFUSED, "DeepSeek's content filter stopped the answer.")
		text = (choices[0].get("message") or {}).get("content") or ""
		if not text.strip():
			raise AIError(E_BAD_OUTPUT, "DeepSeek returned an empty answer.", retryable=True)
		usage = data.get("usage") or {}
		return AIAnswer(
			data=_parse_json(text),
			text=text,
			model=data.get("model") or model,
			input_tokens=int(usage.get("prompt_tokens") or 0),
			output_tokens=int(usage.get("completion_tokens") or 0),
			raw={"id": data.get("id"), "finish_reason": reason},
		)


PROVIDER_CLASSES: dict[str, type[Provider]] = {
	CLAUDE: ClaudeProvider,
	GEMINI: GeminiProvider,
	DEEPSEEK: DeepSeekProvider,
}


def get_provider(config: AIConfig) -> Provider:
	return PROVIDER_CLASSES[config.provider](config)
