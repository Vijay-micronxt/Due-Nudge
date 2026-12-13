"""Masking of facts and the check every AI text must pass before a person sees it.

Before a message goes to the model, every fact in it is replaced by a marker such as
``[[TOTAL]]`` or ``[[INVOICE_TABLE]]``: amounts, invoice numbers, dates, links, names,
tables, and any other number in the template. The model only sees and rewrites the
words around the markers; code puts the facts back afterwards (``unmask``).

The check (``check``) fails when the model's text:

1. drops, changes or invents a marker, or uses one more often than the source did;
2. contains any digit outside a marker (so no new amount, date, count or discount);
3. contains a link, email address or web address outside a marker;
4. is empty, too short or too long, or the subject is too long;
5. is not in the expected language (English in Phase 4);
6. uses an HTML tag that is not allowed, or a tag with a link or script attribute.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from html.parser import HTMLParser

MARKER_RE = re.compile(r"\[\[([A-Z][A-Z0-9_]*)\]\]")
# Anything that looks like a marker but is not exactly one (lower case, single brackets...).
LOOSE_MARKER_RE = re.compile(r"\[\s*\[|\]\s*\]|\{\{|\}\}")

# Whole HTML elements that are replaced by one marker each, never shown to the model.
ELEMENT_PATTERNS = (
	("TABLE", re.compile(r"<table\b.*?</table\s*>", re.I | re.S)),
	("LINK", re.compile(r"<a\b.*?</a\s*>", re.I | re.S)),
	("STYLE", re.compile(r"<style\b.*?</style\s*>", re.I | re.S)),
	("IMAGE", re.compile(r"<img\b[^>]*>", re.I | re.S)),
)
URL_RE = re.compile(r"(?:https?://|www\.)\S+|\b[\w.-]+\.(?:invalid|com|in|org|net|io)/\S*", re.I)
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
NUMBER_RE = re.compile(r"\d(?:[\d,./:-]*\d)?")

BASIC_TAGS = frozenset({"p", "br", "b", "strong", "i", "em", "u", "ul", "ol", "li", "span", "div"})
BAD_ATTRS = re.compile(r"^(?:on\w+|href|src|srcset|action|formaction|xlink:href|data)$", re.I)

MAX_SUBJECT = 150
MAX_BODY_CHARS = 6000


@dataclass
class Masked:
	text: str
	values: dict[str, str] = field(default_factory=dict)


class Masker:
	"""Replace facts by markers. One Masker per message, so subject and body share names."""

	def __init__(self):
		self.values: dict[str, str] = {}
		self._by_value: dict[str, str] = {}
		self._counts: Counter = Counter()

	def name_for(self, value: str, kind: str) -> str:
		if value in self._by_value:
			return self._by_value[value]
		self._counts[kind] += 1
		name = kind if self._counts[kind] == 1 and kind not in self.values else f"{kind}_{self._counts[kind]}"
		while name in self.values:
			self._counts[kind] += 1
			name = f"{kind}_{self._counts[kind]}"
		self.values[name] = value
		self._by_value[value] = name
		return name

	def mask(self, text: str, named: dict[str, str] | None = None, *, html: bool) -> str:
		"""``named``: marker name -> fact value, longest values are replaced first."""
		out = text or ""
		if html:
			for kind, pattern in ELEMENT_PATTERNS:
				out = pattern.sub(lambda m, k=kind: f"[[{self.name_for(m.group(0), k)}]]", out)
		for name, value in sorted((named or {}).items(), key=lambda kv: -len(kv[1] or "")):
			value = (value or "").strip()
			if len(value) < 2 or value not in out:
				continue
			marker = self._by_value.get(value)
			if not marker:
				marker = name if name not in self.values else self.name_for(value, name)
				self.values[marker] = value
				self._by_value[value] = marker
			out = _replace_outside_markers(out, value, f"[[{marker}]]")
		# Links, email addresses and any remaining number written in the template itself.
		for kind, pattern in (("LINK", URL_RE), ("EMAIL", EMAIL_RE), ("NUMBER", NUMBER_RE)):
			out = _sub_outside_markers(out, pattern, lambda v, k=kind: f"[[{self.name_for(v, k)}]]")
		return out

	def unmask(self, text: str) -> str:
		return MARKER_RE.sub(lambda m: self.values.get(m.group(1), m.group(0)), text or "")


def _split_markers(text: str) -> list[tuple[bool, str]]:
	"""(is_marker, piece) pieces of ``text``."""
	pieces, pos = [], 0
	for m in MARKER_RE.finditer(text):
		if m.start() > pos:
			pieces.append((False, text[pos : m.start()]))
		pieces.append((True, m.group(0)))
		pos = m.end()
	if pos < len(text):
		pieces.append((False, text[pos:]))
	return pieces


def _replace_outside_markers(text: str, value: str, marker: str) -> str:
	return "".join(p if is_m else p.replace(value, marker) for is_m, p in _split_markers(text))


def _sub_outside_markers(text: str, pattern: re.Pattern, make) -> str:
	return "".join(
		p if is_m else pattern.sub(lambda m: make(m.group(0)), p) for is_m, p in _split_markers(text)
	)


def markers_in(text: str) -> Counter:
	return Counter(MARKER_RE.findall(text or ""))


def without_markers(text: str) -> str:
	return MARKER_RE.sub(" ", text or "")


# ------------------------------------------------------------------ HTML and language


class _TagCollector(HTMLParser):
	def __init__(self):
		super().__init__(convert_charrefs=True)
		self.tags: list[tuple[str, list[tuple[str, str | None]]]] = []
		self.text: list[str] = []

	def handle_starttag(self, tag, attrs):
		self.tags.append((tag.lower(), attrs))

	def handle_startendtag(self, tag, attrs):
		self.tags.append((tag.lower(), attrs))

	def handle_data(self, data):
		self.text.append(data)


def parse_html(text: str) -> tuple[list[tuple[str, list]], str]:
	parser = _TagCollector()
	parser.feed(text or "")
	parser.close()
	return parser.tags, " ".join(parser.text)


def visible_text(text: str, *, html: bool) -> str:
	return " ".join((parse_html(text)[1] if html else (text or "")).split())


def latin_share(text: str) -> float:
	letters = [c for c in text if c.isalpha()]
	if not letters:
		return 1.0
	latin = sum(1 for c in letters if c.isascii() or "À" <= c <= "ɏ")
	return latin / len(letters)


# ------------------------------------------------------------------ the check


@dataclass
class CheckResult:
	problems: list[str] = field(default_factory=list)

	@property
	def ok(self) -> bool:
		return not self.problems

	def text(self) -> str:
		return "; ".join(self.problems)


def check_text(
	output: str,
	source_markers: Counter,
	*,
	html: bool,
	what: str,
	required: set[str] | None = None,
	allowed: set[str] | None = None,
	exact: bool = True,
	source_text: str | None = None,
	max_chars: int = MAX_BODY_CHARS,
	allowed_tags: frozenset[str] = BASIC_TAGS,
	language: str = "en",
) -> list[str]:
	"""Problems in one AI text (subject or body).

	``exact``: the output must use the same markers as the source (reminder wording).
	Otherwise ``allowed`` lists the markers it may use and ``required`` those it must.
	"""
	problems: list[str] = []
	output = output or ""
	used = markers_in(output)
	if exact:
		missing = sorted(set(source_markers) - set(used))
		extra = sorted(set(used) - set(source_markers))
		repeated = sorted(k for k, n in used.items() if n > source_markers.get(k, 0) and k in source_markers)
		if missing:
			problems.append(f"{what}: markers missing or changed: {', '.join(missing)}")
		if repeated:
			problems.append(f"{what}: markers used more often than in the template: {', '.join(repeated)}")
	else:
		extra = sorted(set(used) - set(allowed or ()))
		missing = sorted(set(required or ()) - set(used))
		if missing:
			problems.append(f"{what}: required markers missing: {', '.join(missing)}")
		repeated = sorted(k for k, n in used.items() if n > 1 and k.startswith(("TABLE", "LINK")))
		if repeated:
			problems.append(f"{what}: markers used more than once: {', '.join(repeated)}")
	if extra:
		problems.append(f"{what}: unknown markers added: {', '.join(extra)}")

	rest = without_markers(output)
	if LOOSE_MARKER_RE.search(rest):
		problems.append(f"{what}: a marker was altered (brackets left in the text)")
	if any(c.isdigit() for c in rest):
		digits = sorted({m.group(0) for m in re.finditer(r"\d[\d,./:-]*", rest)} or {"(digits)"})
		problems.append(f"{what}: numbers written by the AI: {', '.join(digits[:5])}")
	if URL_RE.search(rest) or "://" in rest:
		problems.append(f"{what}: a link written by the AI")
	if EMAIL_RE.search(rest) or "@" in rest:
		problems.append(f"{what}: an email address written by the AI")

	tags, plain = parse_html(rest) if html else ([], rest)
	if html:
		bad_tags = sorted({t for t, _a in tags if t not in allowed_tags})
		if bad_tags:
			problems.append(f"{what}: HTML tags not allowed: {', '.join(bad_tags)}")
		bad_attrs = sorted({a for _t, attrs in tags for a, _v in attrs if BAD_ATTRS.match(a or "")})
		if bad_attrs:
			problems.append(f"{what}: HTML attributes not allowed: {', '.join(bad_attrs)}")
	elif "<" in rest and re.search(r"<\s*/?\s*[a-z]", rest, re.I):
		problems.append(f"{what}: HTML is not allowed here")

	visible = " ".join(plain.split())
	if not visible and not used:
		problems.append(f"{what}: empty")
	if len(output) > max_chars:
		problems.append(f"{what}: too long ({len(output)} characters, at most {max_chars})")
	if source_text is not None:
		src_len = len(visible_text(source_text, html=html))
		out_len = len(visible_text(output, html=html))
		if src_len >= 80 and not (0.4 * src_len <= out_len <= 2.5 * src_len):
			problems.append(f"{what}: length {out_len} is far from the template's {src_len} characters")
	if language == "en" and latin_share(visible) < 0.9:
		problems.append(f"{what}: not in English")
	return problems
