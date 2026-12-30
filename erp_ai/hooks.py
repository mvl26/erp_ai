app_name = "erp_ai"
app_title = "ERP AI agent"
app_publisher = "miyano"
app_description = "Hỗ trợ công việc trên erp (helpdesk ở giai đoạn 1)"
app_email = "info@miyano.com.vn"
app_license = "mit"

# Apps
# ------------------

required_apps = ["helpdesk"]

# Each item in the list will be shown as an app in the apps page
# add_to_apps_screen = [
# 	{
# 		"name": "erp_ai",
# 		"logo": "/assets/erp_ai/logo.png",
# 		"title": "ERP AI agent",
# 		"route": "/erp_ai",
# 		"has_permission": "erp_ai.api.permission.has_app_permission"
# 	}
# ]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/erp_ai/css/erp_ai.css"
# app_include_js = "/assets/erp_ai/js/erp_ai.js"

# include js, css files in header of web template
# web_include_css = "/assets/erp_ai/css/erp_ai.css"
# web_include_js = "/assets/erp_ai/js/erp_ai.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "erp_ai/public/scss/website"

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
# app_include_icons = "erp_ai/public/icons.svg"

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
# 	"methods": "erp_ai.utils.jinja_methods",
# 	"filters": "erp_ai.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "erp_ai.install.before_install"
after_install = "erp_ai.install.after_install"
after_migrate = "erp_ai.install.after_migrate"

# Uninstallation
# ------------

before_uninstall = "erp_ai.install.before_uninstall"
# after_uninstall = "erp_ai.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "erp_ai.utils.before_app_install"
# after_app_install = "erp_ai.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "erp_ai.utils.before_app_uninstall"
# after_app_uninstall = "erp_ai.utils.after_app_uninstall"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "erp_ai.notifications.get_notification_config"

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

doc_events = {
	"HD Ticket": {
		"before_insert": "erp_ai.handlers.ticket_before_insert",
		"after_insert": "erp_ai.handlers.ticket_after_insert",
		"validate": "erp_ai.handlers.ticket_validate",
		"on_update": "erp_ai.handlers.ticket_on_update",
		"after_delete": "erp_ai.handlers.ticket_after_delete",
	},
	"Comment": {
		# CHG-021: no ticket comment of the agent account
		"before_insert": "erp_ai.handlers.comment_before_insert",
		"after_insert": "erp_ai.handlers.comment_after_insert",
	},
	"ERP AI Message": {
		"after_insert": "erp_ai.handlers.message_after_insert",
	},
	"HD Article": {
		"validate": "erp_ai.agent.article_guard.check_article_write",
		"on_trash": "erp_ai.agent.article_guard.check_article_delete",
	},
	# FEAT-007 U6b: the requester's reply queues its run (on_update: a merge has moved it by then, B-3); a Task's
	# status change queues the ticket's lifecycle job
	"Communication": {
		"on_update": "erp_ai.handlers.communication_on_update",
	},
	"Task": {
		"on_update": "erp_ai.handlers.task_on_update",
	},
	# FEAT-008 AC-6: a person reassigning what the bot assigned becomes a lesson
	"ToDo": {
		"after_insert": "erp_ai.handlers.todo_after_insert",
	},
}

# Deleting a ticket must not be blocked by its audit-log rows (the log is kept), its bot messages, lessons, grade or
# documents
ignore_links_on_delete = [
	"ERP AI Log",
	"ERP AI Message",
	"ERP AI Lesson",
	"ERP AI Resolution Grade",
	"ERP AI Document",
]

# Scheduled Tasks
# ---------------

scheduler_events = {
	"hourly": ["erp_ai.tasks.reprobe_exhausted_keys"],
	"daily": ["erp_ai.tasks.recompute_monthly_spend", "erp_ai.tasks.check_privilege_escalation"],
	"cron": {
		"*/15 * * * *": ["erp_ai.agent.missed_scan.scan_missed_tickets"],
		"0 8 * * *": ["erp_ai.schedules.enqueue_daily_report"],
		"0 8 * * 1": ["erp_ai.schedules.enqueue_weekly_kpi"],
		"0 8 1 * *": ["erp_ai.schedules.enqueue_monthly_review"],
		"30 8 1 * *": ["erp_ai.schedules.enqueue_month_summary"],
		# FEAT-007 U6b (ADR-033 QĐ 6, U6b-fixes Sửa 14): the light silent-F scan runs as the cron job itself
		"0 * * * *": ["erp_ai.agent.lifecycle.scan_silent_f_tickets"],
	},
}

# Testing
# -------

# before_tests = "erp_ai.install.before_tests"

# Overriding Methods
# ------------------------------
#
# override_whitelisted_methods = {
# 	"frappe.desk.doctype.event.event.get_events": "erp_ai.event.get_events"
# }
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "erp_ai.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["erp_ai.utils.before_request"]
# ADR-052: adds the Miyano bot loader tag to the Helpdesk page of an agent.
after_request = ["erp_ai.page_loader.inject_bot_loader"]

# Job Events
# ----------
# before_job = ["erp_ai.utils.before_job"]
# after_job = ["erp_ai.utils.after_job"]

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
# 	"erp_ai.auth.validate"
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

# Bot reply notices (constants.BOT_REPLY_NOTIFICATION_TYPE) only feed the Miyano bot badge: never an email.
notification_skip_email_types = ["Bot Reply"]
