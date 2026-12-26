"""API times carry the site's time zone, so browsers anywhere show them right."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import frappe

from due_nudge import api, times
from due_nudge.tests.utils import DueNudgeTestCase


class TestTimes(DueNudgeTestCase):
	def test_naive_site_time_gets_the_site_offset(self):
		with patch_tz("Asia/Dubai"):
			self.assertEqual(times.iso("2026-12-26 10:05:00"), "2026-12-26T10:05:00+04:00")
			self.assertEqual(
				times.iso(datetime(2026, 12, 26, 10, 5, 0, 123000)), "2026-12-26T10:05:00.123000+04:00"
			)
		with patch_tz("Europe/London"):
			# Summer time is taken from the date itself.
			self.assertEqual(times.iso("2026-07-01 09:00:00"), "2026-07-01T09:00:00+01:00")
			self.assertEqual(times.iso("2026-12-01 09:00:00"), "2026-12-01T09:00:00+00:00")

	def test_empty_and_aware_values(self):
		self.assertIsNone(times.iso(None))
		self.assertIsNone(times.iso(""))
		aware = datetime(2026, 12, 26, 4, 35, tzinfo=UTC)
		self.assertEqual(times.iso(aware), "2026-12-26T04:35:00+00:00")

	def test_api_times_point_at_the_right_moment(self):
		"""What the API sends, read back, is the real moment it stands for."""
		stamp = times.iso(frappe.utils.now_datetime())
		moment = datetime.fromisoformat(stamp)
		self.assertIsNotNone(moment.tzinfo)
		self.assertLess(abs(datetime.now(UTC) - moment), timedelta(minutes=1))
		self.assertEqual(api._iso("2026-12-26 10:05:00"), times.iso("2026-12-26 10:05:00"))

	def test_me_tells_the_app_the_site_time_zone(self):
		self.assertEqual(api.me()["time_zone"], times.site_time_zone())


class patch_tz:
	"""Run with another site time zone."""

	def __init__(self, tz: str):
		self.tz = tz

	def __enter__(self):
		from unittest.mock import patch

		self._patch = patch("due_nudge.times.get_system_timezone", return_value=self.tz)
		self._patch.start()

	def __exit__(self, *exc):
		self._patch.stop()
