import datetime as dt

import frappe
from frappe.utils import add_days, getdate

from due_nudge import guards
from due_nudge.settings import get_settings
from due_nudge.tests.utils import NOON, DueNudgeTestCase, make_customer, set_settings


def at(h, m=0):
	return dt.datetime(2026, 1, 5, h, m)


class TestGuards(DueNudgeTestCase):
	def test_quiet_hours_overnight_window(self):
		self.assertTrue(guards.is_quiet_hours(at(21), "20:00:00", "09:00:00"))
		self.assertTrue(guards.is_quiet_hours(at(2), "20:00:00", "09:00:00"))
		self.assertTrue(guards.is_quiet_hours(at(20), "20:00:00", "09:00:00"))
		self.assertFalse(guards.is_quiet_hours(at(9), "20:00:00", "09:00:00"))
		self.assertFalse(guards.is_quiet_hours(at(12), "20:00:00", "09:00:00"))

	def test_quiet_hours_same_day_window(self):
		self.assertTrue(guards.is_quiet_hours(at(13, 30), "13:00:00", "14:00:00"))
		self.assertFalse(guards.is_quiet_hours(at(14), "13:00:00", "14:00:00"))

	def test_quiet_hours_disabled(self):
		self.assertFalse(guards.is_quiet_hours(at(2), None, None))
		self.assertFalse(guards.is_quiet_hours(at(2), "09:00:00", "09:00:00"))
		self.assertTrue(guards.is_quiet_hours(at(2), dt.timedelta(hours=20), dt.timedelta(hours=9)))

	def test_holiday(self):
		hl = frappe.get_doc(
			{
				"doctype": "Holiday List",
				"holiday_list_name": "_DN Holidays",
				"from_date": add_days(getdate(), -30),
				"to_date": add_days(getdate(), 30),
				"holidays": [{"holiday_date": getdate(), "description": "Test holiday"}],
			}
		).insert()
		self.assertTrue(guards.is_holiday(hl.name, getdate()))
		self.assertFalse(guards.is_holiday(hl.name, add_days(getdate(), 1)))
		self.assertFalse(guards.is_holiday(None, getdate()))

		set_settings(holiday_list=hl.name)
		self.assertEqual(guards.sending_allowed(get_settings(), NOON).reason, "Today is a holiday")

	def test_sending_allowed_gates(self):
		self.assertTrue(guards.sending_allowed(get_settings(), NOON).ok)
		set_settings(quiet_hours_start="11:00:00", quiet_hours_end="13:00:00")
		self.assertEqual(guards.sending_allowed(get_settings(), NOON).reason, "Quiet hours")
		set_settings(quiet_hours_start=None, quiet_hours_end=None, email_enabled=0)
		self.assertEqual(guards.sending_allowed(get_settings(), NOON).reason, "Email channel is disabled")
		set_settings(email_enabled=1, enabled=0)
		self.assertFalse(guards.sending_allowed(get_settings(), NOON).ok)
		set_settings(enabled=1, kill_switch=1)
		self.assertEqual(guards.sending_allowed(get_settings(), NOON).reason, "Kill switch is on")

	def test_do_not_contact(self):
		self.assertFalse(guards.is_do_not_contact(None))
		self.assertTrue(guards.is_do_not_contact(frappe._dict(do_not_contact=1)))
		self.assertTrue(guards.is_do_not_contact(frappe._dict(do_not_contact_email=1), "Email"))
		self.assertFalse(guards.is_do_not_contact(frappe._dict(do_not_contact_whatsapp=1), "Email"))

		customer = make_customer()
		self.assertTrue(guards.customer_contact_block(customer).ok)
		frappe.get_doc(
			{"doctype": "Customer Collection Profile", "customer": customer, "do_not_contact_email": 1}
		).insert()
		self.assertFalse(guards.customer_contact_block(customer).ok)

	def test_disabled_customer_blocked(self):
		customer = make_customer()
		frappe.db.set_value("Customer", customer, "disabled", 1)
		self.assertEqual(guards.customer_contact_block(customer).reason, "Customer is disabled")

	def test_daily_cap(self):
		customer = make_customer()
		self.assertFalse(guards.is_daily_cap_reached(customer, 1, NOON))
		self.assertFalse(guards.is_daily_cap_reached(customer, 0, NOON))
