"""Times for the web app, with their time zone.

ERPNext stores date-times in the site's time zone (System Settings > Time Zone) without saying
which. Sent like that, a browser reads them on its own clock, so a user in Dubai or London
would see times hours off. Everything the API returns goes through ``iso``, which adds the
site's offset; the web app then shows times in the site's time zone, as the ERPNext desk does.
"""

from __future__ import annotations

from zoneinfo import ZoneInfo

from frappe.utils import get_datetime, get_system_timezone


def site_time_zone() -> str:
	return get_system_timezone() or "Asia/Kolkata"


def iso(value) -> str | None:
	"""ISO 8601 with the site's offset, e.g. 2026-12-26T10:05:00+05:30. None stays None."""
	if not value:
		return None
	moment = get_datetime(value)
	if moment.tzinfo is None:
		moment = moment.replace(tzinfo=ZoneInfo(site_time_zone()))
	return moment.isoformat()
