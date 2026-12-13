app_name = "due_nudge"
app_title = "Due Nudge"
app_publisher = "MicroNXT"
app_description = "AR collections automation for ERPNext"
app_email = ""
app_license = "custom"

# Due Nudge configuration
# ------------------------

after_install = "due_nudge.setup.install.after_install"
after_migrate = "due_nudge.setup.install.after_migrate"

before_tests = "due_nudge.tests.setup.before_tests"

doctype_js = {"Customer": "public/js/customer.js"}
doctype_list_js = {"Customer": "public/js/customer_list.js"}
# Shared desk helper (bulk WhatsApp opt-in list action).
app_include_js = "/assets/due_nudge/js/whatsapp_opt_in.js"

scheduler_events = {
	# Long queue: the scan can take more than the 5 minutes ERPNext allows a short job (To-Do 37).
	"daily_long": [
		"due_nudge.aging.scheduled_scan",
		# Risk alerts and their email digest; never pauses reminders.
		"due_nudge.risk.scheduled_run",
	],
	"hourly": [
		"due_nudge.sending.process_send_queue",
		"due_nudge.sending.reconcile_email_status",
		"due_nudge.whatsapp_sending.reconcile_whatsapp_status",
		"due_nudge.drafts.expire_stale_drafts",
		"due_nudge.settlement.process_thank_yous",
		"due_nudge.gateways.reconcile",
	],
	"daily": [
		"due_nudge.payments.expire_links",
		"due_nudge.promises.check_due_promises",
	],
}

# Apps
# ------------------

required_apps = ["erpnext"]

# Each item in the list will be shown as an app in the apps page
# add_to_apps_screen = [
# 	{
# 		"name": "due_nudge",
# 		"logo": "/assets/due_nudge/logo.png",
# 		"title": "Due Nudge",
# 		"route": "/due_nudge",
# 		"has_permission": "due_nudge.api.permission.has_app_permission"
# 	}
# ]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/due_nudge/css/due_nudge.css"
# app_include_js = "/assets/due_nudge/js/due_nudge.js"

# include js, css files in header of web template
# web_include_css = "/assets/due_nudge/css/due_nudge.css"
# web_include_js = "/assets/due_nudge/js/due_nudge.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "due_nudge/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# doctype_js = {"doctype" : "public/js/doctype.js"}
# doctype_list_js = {"doctype" : "public/js/doctype_list.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "due_nudge/public/icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "due_nudge.utils.jinja_methods",
# 	"filters": "due_nudge.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "due_nudge.install.before_install"
# after_install = "due_nudge.install.after_install"

# Uninstallation
# ------------

# before_uninstall = "due_nudge.uninstall.before_uninstall"
# after_uninstall = "due_nudge.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "due_nudge.utils.before_app_install"
# after_app_install = "due_nudge.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "due_nudge.utils.before_app_uninstall"
# after_app_uninstall = "due_nudge.utils.after_app_uninstall"

# Build
# ------------------
# To hook into the build process

# after_build = "due_nudge.build.after_build"

# To hook into the build process of other apps
# The list of apps being built is passed as an argument

# after_app_build = "due_nudge.build.after_app_build"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "due_nudge.notifications.get_notification_config"

# Awesome Bar
# -----------
# Extra search results: list of dicts with label, description, route, index.
# route: ["List", "ToDo"], "/desk/docs/some/page", or "https://example.com"
# awesomebar_search = ["due_nudge.search.awesomebar_results"]

# Permissions
# -----------
# Permissions evaluated in scripted ways

# permission_query_conditions = {
# 	"Event": "frappe.desk.doctype.event.event.get_permission_query_conditions",
# }
#
# has_permission = {
# 	"Event": "frappe.desk.doctype.event.event.has_permission",
# }

# DocType Class
# ---------------
# Override standard doctype classes

# override_doctype_class = {
# 	"ToDo": "custom_app.overrides.CustomToDo"
# }

# Document Events
# ---------------
# Hook on document methods and events

_SETTLEMENT = "due_nudge.settlement.on_settlement"

doc_events = {
	"Customer": {
		"before_rename": "due_nudge.customer_events.before_rename",
		"after_rename": "due_nudge.customer_events.after_rename",
	},
	# Stop chasing when money arrives, and resume when a settlement is cancelled (Phase 3).
	"Payment Entry": {"on_submit": _SETTLEMENT, "on_cancel": _SETTLEMENT},
	"Journal Entry": {"on_submit": _SETTLEMENT, "on_cancel": _SETTLEMENT},
	"Sales Invoice": {"on_submit": _SETTLEMENT, "on_cancel": _SETTLEMENT},
	# Email replies to reminders, threaded by Frappe's mail pull (Phase 4).
	"Communication": {"after_insert": "due_nudge.replies.on_communication"},
}

# doc_events = {
# 	"*": {
# 		"on_update": "method",
# 		"on_cancel": "method",
# 		"on_trash": "method"
# 	}
# }

# Scheduled Tasks
# ---------------

# scheduler_events = {
# 	"all": [
# 		"due_nudge.tasks.all"
# 	],
# 	"daily": [
# 		"due_nudge.tasks.daily"
# 	],
# 	"hourly": [
# 		"due_nudge.tasks.hourly"
# 	],
# 	"weekly": [
# 		"due_nudge.tasks.weekly"
# 	],
# 	"monthly": [
# 		"due_nudge.tasks.monthly"
# 	],
# }

# Testing
# -------

# before_tests = "due_nudge.install.before_tests"

# Overriding Methods
# ------------------------------
#
# override_whitelisted_methods = {
# 	"frappe.desk.doctype.event.event.get_events": "due_nudge.event.get_events"
# }
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "due_nudge.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["due_nudge.utils.before_request"]
# after_request = ["due_nudge.utils.after_request"]

# Job Events
# ----------
# before_job = ["due_nudge.utils.before_job"]
# after_job = ["due_nudge.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"due_nudge.auth.validate"
# ]

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }

# Translation
# ------------
# List of apps whose translatable strings should be excluded from this app's translations.
# ignore_translatable_strings_from = []
