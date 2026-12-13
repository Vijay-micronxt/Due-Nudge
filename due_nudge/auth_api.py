"""Email and password sign-in for the Due Nudge web app, without the ERPNext login page.

The web app posts the user's email and password here. Frappe's own checks run: the
password, the lockout after failed attempts (System Settings), disabled users, IP and
login-hour restrictions, an expired password. If they pass, the user gets an ERPNext
OAuth access token (one hour) and refresh token for the "Due Nudge Web" OAuth Client:
the same tokens the "Sign in with ERPNext" redirect gives, so refresh and sign-out use
ERPNext's standard OAuth endpoints and every API call is checked by ERPNext as usual.
No desk session cookie is made, and the user's API key and secret are never touched.

Users with two-factor authentication on are sent to "Sign in with ERPNext", which asks
for the second factor; this endpoint never skips it.

Forgotten passwords: a 6-digit code by WhatsApp (an approved template, when the
WhatsApp channel is live and the user has a mobile number) or by email, valid for 10
minutes and 5 tries. Answers never say whether an account exists.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

import frappe
from frappe import _
from frappe.auth import LoginManager, validate_ip_address
from frappe.rate_limiter import rate_limit
from frappe.twofactor import should_run_2fa
from frappe.utils import add_to_date, cint, now_datetime

from due_nudge.constants import COLLECTIONS_EXECUTIVE, COLLECTIONS_MANAGER

WEB_APP_ROLES = (COLLECTIONS_MANAGER, COLLECTIONS_EXECUTIVE, "System Manager")
TOKEN_SECONDS = 3600
CODE_SECONDS = 600
CODE_TRIES = 5
CODE_RESEND_SECONDS = 60
CODE_CACHE = "due_nudge_login_code"
CHANNEL_EMAIL = "email"


class _PasswordCheck(LoginManager):
	"""Frappe's password check, lockout and login rules, without starting a desk session."""

	def __init__(self):  # LoginManager.__init__ would make or resume a session cookie
		self.user = None
		self.info = None
		self.full_name = None
		self.user_type = None
		self.resume = False


def _fail(message: str, exc=frappe.AuthenticationError):
	frappe.local.response["http_status_code"] = 401 if exc is frappe.AuthenticationError else 403
	frappe.throw(message, exc)


def can_use_web_app(user: str) -> bool:
	return user == "Administrator" or bool(set(WEB_APP_ROLES) & set(frappe.get_roles(user)))


def _client(client_id: str):
	client = frappe.db.get_value("OAuth Client", client_id or "", ["name", "scopes"], as_dict=True)
	if not client:
		_fail(_("This app is not set up on the ERPNext site (unknown OAuth client)."), frappe.PermissionError)
	return client


def issue_tokens(user: str, client) -> dict:
	"""A new access and refresh token, as ERPNext's OAuth server would store them."""
	from frappe.oauth import get_url_delimiter

	scopes = (client.scopes or "all openid").split(get_url_delimiter())
	token = frappe.get_doc(
		{
			"doctype": "OAuth Bearer Token",
			"client": client.name,
			"user": user,
			"scopes": get_url_delimiter().join(scopes),
			"access_token": frappe.generate_hash(length=30),
			"refresh_token": frappe.generate_hash(length=30),
			"expires_in": TOKEN_SECONDS,
			"expiration_time": add_to_date(now_datetime(), seconds=TOKEN_SECONDS),
			"status": "Active",
		}
	)
	token.insert(ignore_permissions=True)
	return {
		"access_token": token.access_token,
		"refresh_token": token.refresh_token,
		"expires_in": TOKEN_SECONDS,
		"token_type": "Bearer",
		"scope": " ".join(scopes),
	}


def _log(subject: str, user: str, status: str = "Success", operation: str = "Login") -> None:
	from frappe.core.doctype.activity_log.activity_log import add_authentication_log

	add_authentication_log(subject, user, operation=operation, status=status)


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=20, seconds=10 * 60)
def login(usr: str, pwd: str, client_id: str) -> dict:
	"""Check the email and password; return OAuth tokens for the web app."""
	if frappe.get_system_settings("disable_user_pass_login"):
		_fail(_("Sign-in with a password is turned off on this ERPNext site. Use Sign in with ERPNext."))
	client = _client(client_id)
	check = _PasswordCheck()
	try:
		check.authenticate(user=(usr or "").strip(), pwd=pwd or "")
	except frappe.SecurityException:
		raise  # locked after too many failed attempts: Frappe's own message
	except frappe.AuthenticationError:
		_fail(_("Incorrect email or password."))
	user = check.user
	if should_run_2fa(user):
		_fail(_("Two-factor sign-in is on for your account. Use Sign in with ERPNext."))
	if check.force_user_to_reset_password():
		_fail(_("Your password has expired. Use Forgot password to set a new one."))
	validate_ip_address(user)
	check.validate_hour()
	if not can_use_web_app(user):
		_log(_("Due Nudge web app: no Collections role"), user, status="Failed")
		_fail(
			_("Your account does not have access to Due Nudge. Ask your administrator."),
			frappe.PermissionError,
		)

	tokens = issue_tokens(user, client)
	_log(_("{0} signed in to the Due Nudge web app").format(user), user)
	return tokens


# ------------------------------------------------------------------ forgotten password


def _code_key(user: str) -> str:
	return f"{CODE_CACHE}:{user}"


def _hash(user: str, code: str) -> str:
	return hashlib.sha256(f"{user}:{code}".encode()).hexdigest()


def _user_for(usr: str) -> str | None:
	usr = (usr or "").strip()
	if not usr:
		return None
	name = frappe.db.get_value("User", {"name": usr, "enabled": 1}, "name") or frappe.db.get_value(
		"User", {"email": usr, "enabled": 1}, "name"
	)
	if not name or name in ("Guest", "Administrator") or not can_use_web_app(name):
		return None
	return name


def mask_phone(number: str) -> str:
	return f"{'*' * max(0, len(number) - 4)}{number[-4:]}"


def _whatsapp_ready(settings) -> str | None:
	"""Why a code cannot go by WhatsApp now, or None when it can."""
	from due_nudge import guards, whatsapp_sending

	template = settings.get("login_code_whatsapp_template")
	if not template:
		return "no WhatsApp login code template in Collection Settings"
	t = frappe.db.get_value(
		"Collection WhatsApp Template", template, ["status", "body_parameter_count"], as_dict=True
	)
	if not t or t.status != "APPROVED":
		return "the WhatsApp login code template is not approved"
	if cint(t.body_parameter_count) != 1:
		return "the WhatsApp login code template must have exactly one placeholder, {{1}}, for the code"
	if frappe.db.get_single_value("Collection Settings", "dry_run", cache=False):
		return "dry run is on"
	if whatsapp_sending.provider_is_dry_run(settings):
		return "the WhatsApp provider is Dry Run"
	gate = guards.sending_allowed(settings, now_datetime(), "WhatsApp")
	if not gate.ok and not gate.reason.startswith(("Today is a holiday", "Quiet hours")):
		return gate.reason  # holidays and quiet hours are for customers, not staff sign-in
	return None


def _send_whatsapp(user: str, code: str, settings) -> str | None:
	"""Send the code; returns the masked number, or None if it could not go by WhatsApp."""
	from due_nudge import phones, whatsapp_sending
	from due_nudge.providers import base, get_provider

	mobile = frappe.db.get_value("User", user, "mobile_no")
	number = phones.normalise(mobile, settings.default_country_code or "91") if mobile else None
	if not number:
		return None
	why = _whatsapp_ready(settings)
	if why:
		frappe.logger("due_nudge").info(f"Login code for {user} by email: {why}")
		return None
	template = settings.login_code_whatsapp_template
	language = frappe.db.get_value("Collection WhatsApp Template", template, "language")
	target = whatsapp_sending.test_number() or number
	try:
		result = get_provider(settings).send_template(target, template, [code], language=language)
	except Exception:
		frappe.log_error(title="Due Nudge: login code by WhatsApp failed")
		return None
	if result.status not in (base.ACCEPTED, base.QUEUED):
		frappe.log_error(
			title="Due Nudge: login code by WhatsApp refused",
			message=f"{result.error_code}: {result.error_message}",
		)
		return None
	return mask_phone(number)


def _send_email(user: str, code: str) -> None:
	email = frappe.db.get_value("User", user, "email") or user
	queue = frappe.sendmail(
		recipients=[email],
		subject=_("Your Due Nudge sign-in code"),
		message=_(
			"<p>Your code to set a new Due Nudge password is <b>{0}</b>.</p>"
			"<p>It expires in 10 minutes. If you did not ask for it, ignore this email.</p>"
		).format(code),
		redact_message_after_send=True,
	)
	# Queued, then sent by a background job: a mail-server failure must not
	# reach the answer, or it would show which emails have an account.
	if queue and not frappe.flags.in_test:
		frappe.enqueue(
			"frappe.email.doctype.email_queue.email_queue.send_now",
			name=queue.name,
			enqueue_after_commit=True,
		)


def _generic_answer(usr: str) -> dict:
	return {
		"message": _("If an account exists for {0}, a code has been sent by WhatsApp or email.").format(usr)
	}


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=5, seconds=60 * 60)
def forgot_password(usr: str, channel: str | None = None) -> dict:
	"""Send a reset code. The answer is the same whether or not the account exists."""
	# Same answer whatever happens, so it never shows whether an account exists.
	answer = _generic_answer(usr)
	user = _user_for(usr)
	if not user:
		return answer
	cache = frappe.cache()
	previous = cache.get_value(_code_key(user), expires=True)
	if previous and previous.get("sent_at", 0) > now_datetime().timestamp() - CODE_RESEND_SECONDS:
		return answer  # one code a minute
	code = f"{secrets.randbelow(10**6):06d}"
	cache.set_value(
		_code_key(user),
		{"hash": _hash(user, code), "tries": 0, "sent_at": now_datetime().timestamp()},
		expires_in_sec=CODE_SECONDS,
	)
	from due_nudge.settings import get_settings

	sent_to = None
	if channel != CHANNEL_EMAIL:
		sent_to = _send_whatsapp(user, code, get_settings())
	if sent_to:
		_log(_("Due Nudge sign-in code sent by WhatsApp to {0}").format(sent_to), user, operation="Login")
	else:
		_send_email(user, code)
		_log(_("Due Nudge sign-in code sent by email"), user, operation="Login")
	return answer


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=20, seconds=60 * 60)
def reset_password(usr: str, code: str, new_password: str) -> dict:
	"""Check the code and set the new password. Signs the user out everywhere."""
	from frappe.core.doctype.user.user import handle_password_test_fail, test_password_strength
	from frappe.utils.password import update_password

	invalid = _("The code is wrong or has expired. Ask for a new one.")
	user = _user_for(usr)
	cache = frappe.cache()
	entry = cache.get_value(_code_key(user), expires=True) if user else None
	if not user or not entry:
		frappe.throw(invalid)
	if not hmac.compare_digest(entry["hash"], _hash(user, str(code or "").strip())):
		entry["tries"] = cint(entry.get("tries")) + 1
		if entry["tries"] >= CODE_TRIES:
			cache.delete_value(_code_key(user))
		else:
			remaining = CODE_SECONDS - int(now_datetime().timestamp() - entry.get("sent_at", 0))
			cache.set_value(_code_key(user), entry, expires_in_sec=max(1, remaining))
		frappe.throw(invalid)
	if not new_password:
		frappe.throw(_("Enter a new password."))
	user_data = frappe.db.get_value(
		"User", user, ["first_name", "middle_name", "last_name", "email", "birth_date"]
	)
	result = test_password_strength(new_password, user_data=user_data)
	feedback = (result or {}).get("feedback") or {}
	if result and not feedback.get("password_policy_validation_passed", False):
		handle_password_test_fail(feedback)

	update_password(user=user, pwd=new_password, logout_all_sessions=True)
	frappe.db.set_value("User", user, "last_password_reset_date", frappe.utils.today())
	cache.delete_value(_code_key(user))
	frappe.db.sql(  # sign out the web app on every device too
		"update `tabOAuth Bearer Token` set status='Revoked' where user=%s and status='Active'", user
	)
	_log(_("Password reset from the Due Nudge web app"), user, operation="Login")
	return {"message": _("Your password has been changed. Sign in with the new password.")}
