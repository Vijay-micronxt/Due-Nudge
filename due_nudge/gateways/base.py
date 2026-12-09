"""Shared plumbing for the payment gateways: one HTTP seam, an audit trail, plain results.

Every call to a gateway is logged in Frappe's Integration Request (service = the gateway
name, reference = the Collection Payment Link), with passwords, tokens and signatures
replaced by ``***``. A gateway's word is never trusted on its own: a payment is recorded
only after Due Nudge asked the gateway itself, server to server (``Provider.status``).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import ClassVar

import frappe
import requests
from frappe import _

TIMEOUT = (10, 30)  # connect, read (seconds)

# Payment states, as Provider.status reports them
PAID = "paid"  # money taken: record it
PENDING = "pending"  # the customer is paying now, or the gateway has not settled the attempt
FAILED = "failed"  # the last attempt failed; the customer may try again
NONE = "none"  # nothing paid

SECRET_KEYS = {
	"password",
	"sessiontoken",
	"token",
	"txntoken",
	"signature",
	"checksumhash",
	"authorization",
	"key_secret",
	"merchant_key",
}


class GatewayError(Exception):
	"""The gateway refused or could not be reached. The message is safe to show staff."""


@dataclass
class PaymentStatus:
	state: str = NONE
	txn_id: str | None = None  # the gateway's payment id: the Payment Entry's reference number
	amount: float = 0.0
	detail: str | None = None

	@property
	def paid(self) -> bool:
		return self.state == PAID


@dataclass
class Payer:
	name: str
	email: str | None = None
	mobile: str | None = None  # digits with country code, e.g. 919876543210

	@property
	def mobile10(self) -> str | None:
		"""Indian 10-digit mobile, as Paytm and Mswipe expect it."""
		if not self.mobile:
			return None
		digits = "".join(c for c in self.mobile if c.isdigit())
		return digits[-10:] if len(digits) >= 10 else None


def _send(method: str, url: str, **kwargs) -> requests.Response:
	"""The only place that talks to a gateway over the network (tests replace it)."""
	return requests.request(method, url, timeout=TIMEOUT, **kwargs)


def redact(value):
	"""A copy with secrets replaced, safe to store in the audit trail."""
	if isinstance(value, dict):
		return {k: ("***" if str(k).lower() in SECRET_KEYS and v else redact(v)) for k, v in value.items()}
	if isinstance(value, list):
		return [redact(v) for v in value]
	return value


class Provider:
	"""One company's gateway account. Subclasses implement create, status and (optionally)
	checkout and cancel."""

	name = ""
	# True: the link sent to the customer is the Due Nudge pay page, and the gateway's
	# checkout is started when the customer clicks Pay (its checkout token lives minutes).
	checkout_on_click = False
	currencies: ClassVar[set[str] | None] = None  # None: any currency the gateway account takes

	def __init__(self, doc):
		self.doc = doc
		self.company = doc.company
		self.sandbox = bool(doc.get("sandbox"))

	# ---------------------------------------------------------------- interface

	def create(self, link, payer: Payer) -> tuple[str | None, str | None]:
		"""Make the payment link at the gateway: (url, gateway reference)."""
		raise NotImplementedError

	def checkout(self, link, payer: Payer) -> str:
		"""The address to send the customer to when they click Pay on the pay page."""
		return link.url

	def status(self, link) -> PaymentStatus:
		"""Ask the gateway, server to server, whether this link was paid."""
		raise NotImplementedError

	def cancel(self, link) -> None:
		"""Stop the link being paid at the gateway (where the gateway supports it)."""

	# ---------------------------------------------------------------- helpers

	def secret(self, fieldname: str) -> str:
		value = (self.doc.get_password(fieldname, raise_exception=False) or "").strip()
		if not value:
			raise GatewayError(
				_("{0} is not set in the {1} gateway of {2}").format(
					_(self.doc.meta.get_label(fieldname)), self.name, self.company
				)
			)
		return value

	def error_text(self, body) -> str:
		return json.dumps(body)[:300] if body else ""

	def request(
		self,
		method: str,
		url: str,
		*,
		action: str,
		link: str | None = None,
		request_id: str | None = None,
		log_url: str | None = None,
		**kwargs,
	) -> dict:
		"""Call the gateway, log the call, return the JSON body. Raises GatewayError."""
		sent = kwargs.get("json")
		if sent is None and isinstance(kwargs.get("data"), str):
			try:
				sent = json.loads(kwargs["data"])
			except ValueError:
				sent = None
		ireq = frappe.get_doc(
			{
				"doctype": "Integration Request",
				"integration_request_service": self.name,
				"is_remote_request": 1,
				"request_description": action,
				"request_id": request_id,
				"url": log_url or url.split("?")[0],
				"data": json.dumps({"method": method, "body": redact(sent)}, default=str),
				"reference_doctype": "Collection Payment Link" if link else None,
				"reference_docname": link,
				"status": "Queued",
			}
		)
		ireq.insert(ignore_permissions=True)
		try:
			response = _send(method, url, **kwargs)
		except requests.RequestException as exc:
			ireq.db_set({"status": "Failed", "error": f"{exc.__class__.__name__}: {exc}"[:1000]})
			raise GatewayError(
				_("{0} could not be reached ({1})").format(self.name, exc.__class__.__name__)
			) from exc
		try:
			body = response.json()
		except ValueError:
			body = {"text": (response.text or "")[:2000]}
		output = json.dumps(redact(body), default=str)
		if response.status_code >= 400:
			ireq.db_set({"status": "Failed", "output": output, "error": f"HTTP {response.status_code}"})
			raise GatewayError(
				_("{0} refused the request (HTTP {1}): {2}").format(
					self.name, response.status_code, self.error_text(body)
				)
			)
		ireq.db_set({"status": "Completed", "output": output})
		return body if isinstance(body, dict) else {"data": body}
