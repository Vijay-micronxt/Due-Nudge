"""Ask the configured AI provider for JSON, with retries and an AI Call Log entry per request.

Callers pass text that is already safe to send (see ``redact`` and the masking in
``drafting``); this module sends it as given and records what was sent and received.
"""

from __future__ import annotations

import json
import time

import frappe
from frappe.utils import now_datetime

from due_nudge.ai import config as ai_config
from due_nudge.ai import providers
from due_nudge.ai.providers import AIAnswer, AIError

CALL_LOG = "AI Call Log"
LOG_SUCCESS = "Success"
LOG_FAILED = "Failed"

# Seconds to wait before each retry (the providers' own Retry-After is not exposed uniformly).
BACKOFF = (1.0, 3.0, 6.0, 10.0, 15.0)


def _sleep(seconds: float) -> None:
	if not frappe.flags.in_test:
		time.sleep(seconds)


def ask(
	purpose: str,
	*,
	system: str,
	user: str,
	schema: dict,
	max_tokens: int = 16000,
	customer: str | None = None,
	draft: str | None = None,
	message_log: str | None = None,
	config: ai_config.AIConfig | None = None,
) -> AIAnswer:
	"""Return the provider's JSON answer. Raises AIConfigError or AIError.

	The answer carries ``log_name``: the AI Call Log entry, so the caller can record
	what it did with the answer (``set_outcome``).
	"""
	config = config or ai_config.get_config()
	provider = providers.get_provider(config)
	model = config.model_for(purpose)
	attempts = 0
	started = time.monotonic()
	error: AIError | None = None
	answer: AIAnswer | None = None
	max_attempts = 1 if provider.retries_itself else 1 + config.max_retries
	while attempts < max_attempts:
		attempts += 1
		try:
			answer = provider.complete_json(
				system=system, user=user, schema=schema, model=model, max_tokens=max_tokens
			)
			error = None
			break
		except AIError as e:
			error = e
			if not e.retryable or attempts >= max_attempts:
				break
			_sleep(BACKOFF[min(attempts - 1, len(BACKOFF) - 1)])
		except Exception as e:  # a bug or an unexpected library error: never retried
			error = AIError("unexpected", f"{type(e).__name__}: {e}")
			frappe.log_error(title=f"Due Nudge: unexpected AI error ({purpose})")
			break

	log_name = _log(
		purpose=purpose,
		config=config,
		model=(answer.model if answer else model),
		system=system,
		user=user,
		answer=answer,
		error=error,
		attempts=attempts,
		latency_ms=int((time.monotonic() - started) * 1000),
		customer=customer,
		draft=draft,
		message_log=message_log,
	)
	if error or answer is None:
		raise error or AIError("unexpected", "No answer")
	answer.log_name = log_name  # type: ignore[attr-defined]
	return answer


def _log(
	*,
	purpose,
	config,
	model,
	system,
	user,
	answer,
	error,
	attempts,
	latency_ms,
	customer,
	draft,
	message_log,
) -> str:
	doc = frappe.get_doc(
		{
			"doctype": CALL_LOG,
			"purpose": purpose,
			"status": LOG_FAILED if error else LOG_SUCCESS,
			"provider": config.provider,
			"model": model,
			"customer": customer,
			"draft": draft,
			"message_log": message_log,
			"attempts": attempts,
			"latency_ms": latency_ms,
			"input_tokens": answer.input_tokens if answer else 0,
			"output_tokens": answer.output_tokens if answer else 0,
			"error_kind": error.kind if error else None,
			"error": str(error)[:1000] if error else None,
			"system_prompt": system,
			"prompt": user,
			"response": (json.dumps(answer.data, indent=1, ensure_ascii=False) if answer else None),
			"provider_info": json.dumps(answer.raw, default=str) if answer else None,
			"called_on": now_datetime(),
		}
	)
	doc.flags.ignore_permissions = True
	doc.insert()
	return doc.name


def set_outcome(log_name: str | None, outcome: str, **values) -> None:
	"""Record what Due Nudge did with an answer (checker result, records created)."""
	if not log_name:
		return
	frappe.db.set_value(CALL_LOG, log_name, {"outcome": outcome[:1000], **values}, update_modified=False)


def link_draft(log_name: str | None, draft: str) -> None:
	if log_name:
		frappe.db.set_value(CALL_LOG, log_name, "draft", draft, update_modified=False)
