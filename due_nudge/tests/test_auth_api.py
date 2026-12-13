"""Web app sign-in with email and password, and password reset codes. Dummy users only."""

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, get_datetime, now_datetime
from frappe.utils.password import check_password, update_password

from due_nudge import auth_api
from due_nudge.tests.test_whatsapp_sending import FakeProvider
from due_nudge.tests.utils import (
	DueNudgeTestCase,
	enable_whatsapp,
	ensure_outgoing_email_account,
	make_exec_user,
	make_whatsapp_template,
	set_settings,
)

USER = "dn_web_login@example.com"
OUTSIDER = "dn_web_outsider@example.com"
PASSWORD = "Pine-Cobalt-Rivers-42"
CODE = 123456


def make_client() -> str:
	name = frappe.db.get_value("OAuth Client", {"app_name": "_DN Web Test"})
	if name:
		return name
	doc = frappe.get_doc(
		{
			"doctype": "OAuth Client",
			"app_name": "_DN Web Test",
			"scopes": "all openid",
			"redirect_uris": "https://app.example.com/auth/callback",
			"default_redirect_uri": "https://app.example.com/auth/callback",
			"grant_type": "Authorization Code",
			"response_type": "Code",
			"skip_authorization": 1,
		}
	).insert(ignore_permissions=True)
	return doc.name


class AuthCase(DueNudgeTestCase):
	def setUp(self):
		super().setUp()
		# Frappe commits a failed login's Activity Log at once; keep the test rollback working.
		no_commit = patch.object(frappe.db, "commit")
		no_commit.start()
		self.addCleanup(no_commit.stop)
		frappe.local.request_ip = "127.0.0.9"  # Frappe's lockout tracks the caller's IP too
		self.addCleanup(lambda: setattr(frappe.local, "request_ip", None))
		frappe.cache.hdel("login_failed_count", "127.0.0.9")
		frappe.cache.hdel("login_failed_time", "127.0.0.9")
		for queue in frappe.get_all(
			"Email Queue Recipient", filters={"recipient": ["in", [USER, OUTSIDER]]}, pluck="parent"
		):
			frappe.delete_doc("Email Queue", queue, force=True, ignore_permissions=True)
		make_exec_user(USER, role="Collections Executive")
		make_exec_user(OUTSIDER, role="Blogger")
		for user in (USER, OUTSIDER):
			frappe.db.set_value("User", user, {"enabled": 1, "mobile_no": None})
			update_password(user, PASSWORD)
		self.client = make_client()
		ensure_outgoing_email_account()
		frappe.cache().delete_value(auth_api._code_key(USER))
		frappe.cache.hdel("login_failed_count", USER)
		frappe.cache.hdel("login_failed_time", USER)

	def tearDown(self):
		frappe.set_user("Administrator")
		super().tearDown()

	def login(self, usr=USER, pwd=PASSWORD, client=None):
		return auth_api.login(usr, pwd, client or self.client)

	def emails_to(self, address):
		return frappe.get_all(
			"Email Queue Recipient", filters={"recipient": address}, pluck="parent", order_by="creation asc"
		)


class TestLogin(AuthCase):
	def test_correct_password_gives_oauth_tokens(self):
		answer = self.login()
		self.assertEqual(answer["token_type"], "Bearer")
		self.assertEqual(answer["expires_in"], 3600)
		token = frappe.get_doc("OAuth Bearer Token", answer["access_token"])
		self.assertEqual(token.user, USER)
		self.assertEqual(token.client, self.client)
		self.assertEqual(token.status, "Active")
		self.assertEqual(token.refresh_token, answer["refresh_token"])
		self.assertLess(
			abs((get_datetime(token.expiration_time) - add_to_date(now_datetime(), hours=1)).total_seconds()),
			60,
		)
		self.assertIn("all", token.scopes.split())
		self.assertTrue(
			frappe.db.exists("Activity Log", {"user": USER, "status": "Success", "operation": "Login"})
		)
		self.assertIsNone(frappe.db.get_value("User", USER, "api_secret"))  # API keys untouched

	def test_email_is_case_insensitive_and_trimmed(self):
		self.assertTrue(self.login(usr="  DN_WEB_LOGIN@example.com ")["access_token"])

	def test_wrong_password_unknown_user_and_disabled_user(self):
		with self.assertRaises(frappe.AuthenticationError):
			self.login(pwd="wrong")
		with self.assertRaises(frappe.AuthenticationError):
			self.login(usr="nobody@example.com")
		frappe.db.set_value("User", USER, "enabled", 0)
		with self.assertRaises(frappe.AuthenticationError):
			self.login()
		self.assertFalse(frappe.db.exists("OAuth Bearer Token", {"user": USER, "status": "Active"}))

	def test_lockout_after_failed_attempts(self):
		frappe.db.set_single_value(
			"System Settings", {"allow_consecutive_login_attempts": 3, "allow_login_after_fail": 60}
		)
		for _i in range(4):
			with self.assertRaises(frappe.AuthenticationError):
				self.login(pwd="wrong")
		with self.assertRaises(frappe.SecurityException):
			self.login()  # even the right password waits for the lock to end

	def test_user_without_collections_role_is_refused(self):
		with self.assertRaises(frappe.PermissionError):
			self.login(usr=OUTSIDER)
		self.assertFalse(frappe.db.exists("OAuth Bearer Token", {"user": OUTSIDER}))

	def test_two_factor_users_go_to_erpnext_sign_in(self):
		with patch.object(auth_api, "should_run_2fa", return_value=True):
			with self.assertRaisesRegex(frappe.AuthenticationError, ""):
				self.login()
		self.assertFalse(frappe.db.exists("OAuth Bearer Token", {"user": USER, "status": "Active"}))

	def test_unknown_client_and_password_login_off(self):
		with self.assertRaises(frappe.PermissionError):
			self.login(client="not-a-client")
		frappe.db.set_single_value("System Settings", "disable_user_pass_login", 1)
		try:
			with self.assertRaises(frappe.AuthenticationError):
				self.login()
		finally:
			frappe.db.set_single_value("System Settings", "disable_user_pass_login", 0)


class TestPasswordReset(AuthCase):
	def forgot(self, usr=USER, channel=None):
		with patch.object(auth_api.secrets, "randbelow", return_value=CODE):
			return auth_api.forgot_password(usr, channel)

	def test_code_by_email_then_reset(self):
		answer = self.forgot()
		self.assertEqual(answer["channel"], "email")
		[queue] = self.emails_to(USER)
		self.assertIn(str(CODE), frappe.db.get_value("Email Queue", queue, "message"))
		token = self.login()["access_token"]
		auth_api.reset_password(USER, str(CODE), "Quartz-Meadow-Lantern-77")
		self.assertEqual(check_password(USER, "Quartz-Meadow-Lantern-77"), USER)
		self.assertEqual(frappe.db.get_value("OAuth Bearer Token", token, "status"), "Revoked")
		with self.assertRaises(frappe.ValidationError):  # a code works once
			auth_api.reset_password(USER, str(CODE), "Another-Long-Password-91")

	def test_unknown_or_outside_users_get_the_same_answer_and_no_mail(self):
		for usr in ("nobody@example.com", OUTSIDER):
			answer = self.forgot(usr)
			self.assertIn("If an account exists", answer["message"])
			self.assertNotIn("channel", answer)
			self.assertFalse(self.emails_to(usr))

	def test_wrong_codes_burn_the_code(self):
		self.forgot()
		for _i in range(auth_api.CODE_TRIES):
			with self.assertRaises(frappe.ValidationError):
				auth_api.reset_password(USER, "000000", "Quartz-Meadow-Lantern-77")
		with self.assertRaises(frappe.ValidationError):
			auth_api.reset_password(USER, str(CODE), "Quartz-Meadow-Lantern-77")
		self.assertEqual(check_password(USER, PASSWORD), USER)

	def test_one_code_a_minute(self):
		self.forgot()
		self.forgot()
		self.assertEqual(len(self.emails_to(USER)), 1)

	def test_weak_password_is_refused_by_the_site_policy(self):
		frappe.db.set_single_value(
			"System Settings", {"enable_password_policy": 1, "minimum_password_score": 3}
		)
		self.forgot()
		with self.assertRaises(frappe.ValidationError):
			auth_api.reset_password(USER, str(CODE), "password")
		self.assertEqual(check_password(USER, PASSWORD), USER)

	def test_code_by_whatsapp_when_live(self):
		template = make_whatsapp_template(
			"_dn_login_code", body="{{1}} is your verification code.", category="AUTHENTICATION"
		)
		enable_whatsapp(login_code_whatsapp_template=template)
		set_settings(whatsapp_provider="Whats91")
		set_settings(dry_run=0)
		frappe.db.set_value("User", USER, "mobile_no", "9876501234")
		fake = FakeProvider()
		with (
			patch("due_nudge.providers.get_provider", return_value=fake),
			patch("due_nudge.whatsapp_sending.test_number", return_value=None),
		):
			answer = self.forgot()
		self.assertEqual(answer["channel"], "whatsapp")
		self.assertEqual(fake.sent[0]["to"], "919876501234")
		self.assertEqual(fake.sent[0]["parameters"], [str(CODE)])
		self.assertFalse(self.emails_to(USER))
		log = frappe.get_all(
			"Activity Log", filters={"user": USER}, pluck="subject", order_by="creation desc", limit=1
		)
		self.assertIn("******1234", log[0])
		self.assertNotIn(str(CODE), log[0])

	def test_whatsapp_falls_back_to_email(self):
		template = make_whatsapp_template("_dn_login_code", body="{{1}} is your code.")
		frappe.db.set_value("User", USER, "mobile_no", "9876501234")
		cases = [
			dict(dry_run=1, kill_switch=0, whatsapp_paused=0),  # dry run: nothing goes by WhatsApp
			dict(dry_run=0, kill_switch=1, whatsapp_paused=0),
			dict(dry_run=0, kill_switch=0, whatsapp_paused=1),
		]
		for extra in cases:
			frappe.cache().delete_value(auth_api._code_key(USER))
			enable_whatsapp(login_code_whatsapp_template=template)
			set_settings(whatsapp_provider="Whats91")
			set_settings(**extra)
			fake = FakeProvider()
			with patch("due_nudge.providers.get_provider", return_value=fake):
				self.assertEqual(self.forgot()["channel"], "email", extra)
			self.assertEqual(fake.sent, [], extra)
		set_settings(kill_switch=0, whatsapp_paused=0)
		frappe.cache().delete_value(auth_api._code_key(USER))
		self.assertEqual(self.forgot(channel="email")["channel"], "email")
