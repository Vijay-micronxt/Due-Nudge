"""Remove private details from customer text before it goes to an AI provider.

Removed: email addresses and UPI ids, phone numbers, long digit runs (bank account,
card and ID numbers), PAN, GSTIN, Aadhaar and IFSC codes. Invoice numbers and amounts
stay: the model needs them to understand the message.
"""

from __future__ import annotations

import re

_RULES: list[tuple[re.Pattern, str]] = [
	(re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*", re.UNICODE), "[email]"),
	(re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][A-Z\d]Z[A-Z\d]\b", re.I), "[tax id]"),  # GSTIN
	(re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b", re.I), "[tax id]"),  # PAN
	(re.compile(r"\b[A-Z]{4}0[A-Z\d]{6}\b", re.I), "[bank code]"),  # IFSC
	# Card, account, Aadhaar and phone numbers: 9 or more digits, spaces or dashes allowed between.
	(re.compile(r"(?<![\w/-])\+?\d(?:[ \-]?\d){8,}(?![\w/-])"), "[number]"),
]


def redact(text: str | None) -> str:
	out = text or ""
	for pattern, label in _RULES:
		out = pattern.sub(label, out)
	return out
