"""To-Do 44: sites installed with install-time quiet hours (a zero-length window) get 20:00-09:00."""

from due_nudge.setup.install import set_default_quiet_hours


def execute():
	set_default_quiet_hours()
