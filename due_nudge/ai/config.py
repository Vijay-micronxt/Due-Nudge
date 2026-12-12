"""AI settings from site_config.json (never from the database or git).

Example::

	"due_nudge_ai": {
		"provider": "claude",            # claude | gemini | deepseek
		"model": "claude-opus-5-5",
		"classify_model": "",            # optional: another model for reading replies
		"api_key": "...",
		"base_url": "",                  # optional: a proxy or regional endpoint
		"timeout_seconds": 30,
		"max_retries": 2,
		"effort": ""                     # optional, Claude only: low | medium | high
	}

Anything missing or wrong means AI is off: reminders use the plain template text
and replies are left for a person.
"""

from __future__ import annotations

from dataclasses import dataclass

import frappe

CONF_KEY = "due_nudge_ai"

CLAUDE = "claude"
GEMINI = "gemini"
DEEPSEEK = "deepseek"
PROVIDERS = (CLAUDE, GEMINI, DEEPSEEK)
PROVIDER_LABELS = {CLAUDE: "Claude (Anthropic)", GEMINI: "Gemini (Google)", DEEPSEEK: "DeepSeek"}

PURPOSE_DRAFT = "Reminder Wording"
PURPOSE_CLASSIFY = "Reply Reading"
PURPOSE_REPLY = "Reply Draft"

EFFORTS = ("low", "medium", "high", "xhigh", "max")


class AIConfigError(Exception):
	pass


@dataclass(frozen=True)
class AIConfig:
	provider: str
	model: str
	api_key: str
	classify_model: str = ""
	base_url: str = ""
	timeout_seconds: float = 30.0
	max_retries: int = 2
	effort: str = ""

	def model_for(self, purpose: str) -> str:
		if purpose == PURPOSE_CLASSIFY and self.classify_model:
			return self.classify_model
		return self.model

	@property
	def label(self) -> str:
		return f"{PROVIDER_LABELS.get(self.provider, self.provider)}, model {self.model}" + (
			f" (replies: {self.classify_model})" if self.classify_model else ""
		)


def parse(raw) -> AIConfig:
	"""Check a ``due_nudge_ai`` value. Raises AIConfigError with a readable reason."""
	if not raw:
		raise AIConfigError("No AI provider is set up in site_config.json (key due_nudge_ai).")
	if not isinstance(raw, dict):
		raise AIConfigError("due_nudge_ai in site_config.json must be an object.")
	provider = str(raw.get("provider") or "").strip().lower()
	if provider not in PROVIDERS:
		raise AIConfigError(f"due_nudge_ai.provider must be one of: {', '.join(PROVIDERS)}.")
	model = str(raw.get("model") or "").strip()
	if not model:
		raise AIConfigError("due_nudge_ai.model is missing.")
	api_key = str(raw.get("api_key") or "").strip()
	if not api_key:
		raise AIConfigError("due_nudge_ai.api_key is missing.")
	effort = str(raw.get("effort") or "").strip().lower()
	if effort and effort not in EFFORTS:
		raise AIConfigError(f"due_nudge_ai.effort must be one of: {', '.join(EFFORTS)}.")
	try:
		timeout = float(raw.get("timeout_seconds") or 30)
		retries = int(raw.get("max_retries") if raw.get("max_retries") is not None else 2)
	except (TypeError, ValueError):
		raise AIConfigError("due_nudge_ai.timeout_seconds and max_retries must be numbers.")
	return AIConfig(
		provider=provider,
		model=model,
		api_key=api_key,
		classify_model=str(raw.get("classify_model") or "").strip(),
		base_url=str(raw.get("base_url") or "").strip().rstrip("/"),
		timeout_seconds=min(max(timeout, 5.0), 300.0),
		max_retries=min(max(retries, 0), 5),
		effort=effort if provider == CLAUDE else "",
	)


def get_config() -> AIConfig:
	return parse(frappe.conf.get(CONF_KEY))


def try_config() -> AIConfig | None:
	try:
		return get_config()
	except AIConfigError:
		return None


def status_text() -> str:
	"""For Collection Settings: which provider and model this site uses (never the key)."""
	try:
		return "Set up: " + get_config().label
	except AIConfigError as e:
		return f"Not set up. {e}"
