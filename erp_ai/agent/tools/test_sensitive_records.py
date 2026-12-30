"""CHG-028: what the record tools do with staff, purchase, payment, ledger and pay records."""

from dataclasses import replace
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from erp_ai.agent import prompts
from erp_ai.agent.tools import read
from erp_ai.agent.tools.registry import ToolContext, execute_tool
from erp_ai.constants import ROLE_AGENT, ROLE_INSTRUCTOR
from erp_ai.test_utils import keep_agent_settings

AGENT = "sensitive.agent@example.com"
BOSS = "sensitive.boss@example.com"
STAFF_USER = "sensitive.staff@example.com"
CITIZEN_ID = "SENSITIVE-ID-079"
ACCOUNT_NO = "SENSITIVE-ACC-0451"
CLOSED = "không được phép dùng qua công cụ"
NOT_A_MISSING_RIGHT = "không phải thiếu quyền"
CLICK = "Cho bot làm"
# Read tools of every pay record a person's pay can be read from, besides the Payroll module itself.
PAY_DOCTYPES = (
	"Salary Slip",
	"Salary Structure Assignment",
	"Additional Salary",
	"Payroll Entry",
	"Full and Final Statement",
	"Leave Encashment",
)
LEDGERS = ("GL Entry", "Payment Ledger Entry", "Stock Ledger Entry")


def _make_user(email, *roles):
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": "SENSITIVE", "send_welcome_email": 0}
		).insert()
	if roles:
		frappe.get_doc("User", email).add_roles(*roles)


class TestSensitiveRecords(FrappeTestCase):
	def setUp(self):
		commit_guard = patch.object(frappe.db, "commit", side_effect=AssertionError("commit in test"))
		commit_guard.start()
		self.addCleanup(commit_guard.stop)
		self.addCleanup(frappe.db.rollback)
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user("Administrator")
		keep_agent_settings(self)
		_make_user(AGENT, ROLE_AGENT, "System Manager", "HR Manager", "Accounts Manager", "Script Manager")
		_make_user(BOSS, ROLE_INSTRUCTOR)
		_make_user(STAFF_USER)
		self.normal = ToolContext(
			ticket_name="TKT-SENSITIVE",
			effective_level="L3",
			instructor=BOSS,
			run_id="run-sensitive",
			category_mapping={},
			agent_user=AGENT,
			record_tools=True,
		)
		self.clicked = replace(self.normal, approval_run=True)
		self.full_power = replace(self.normal, unrestricted=True)

	def employee(self):
		doc = frappe.get_doc(
			{
				"doctype": "Employee",
				"first_name": "SENSITIVE Nhân viên",
				"gender": frappe.get_all("Gender", pluck="name", limit=1)[0],
				"date_of_birth": "1990-01-01",
				"date_of_joining": "2020-01-01",
				"status": "Active",
				"company": frappe.get_all("Company", pluck="name", limit=1)[0],
				"user_id": STAFF_USER,
				"passport_number": CITIZEN_ID,
				"bank_ac_no": ACCOUNT_NO,
				"ctc": 98765432,
			}
		).insert(ignore_permissions=True)
		frappe.set_user(AGENT)
		return doc.name

	def run_tool(self, tool, arguments, context=None):
		return execute_tool(tool, arguments, context or self.normal)

	def update(self, doctype, name, values, context=None):
		arguments = {"doctype": doctype, "name": name, "values": values}
		return self.run_tool("api_update_record", arguments, context)

	# --- Employee ---

	def test_employee_read_shows_work_fields_only(self):
		name = self.employee()
		result = self.run_tool("api_get_record", {"doctype": "Employee", "name": name})
		self.assertTrue(result["ok"], result)
		record = result["record"]
		self.assertEqual((record["status"], record["user_id"], record["name"]), ("Active", STAFF_USER, name))
		self.assertIn("relieving_date", record)
		self.assertIn("reports_to", record)
		for text in (CITIZEN_ID, ACCOUNT_NO, "98765432", "1990-01-01"):
			self.assertNotIn(text, frappe.as_json(record))
		self.assertFalse({"ctc", "passport_number", "bank_ac_no", "health_details"} & record.keys())

	def test_employee_list_refuses_hidden_field_and_hidden_filter(self):
		name = self.employee()
		listed = {"doctype": "Employee", "fields": ["name", "status"], "filters": [["name", "=", name]]}
		result = self.run_tool("api_list_records", listed)
		self.assertEqual(result["records"], [{"name": name, "status": "Active"}])
		hidden = self.run_tool("api_list_records", {"doctype": "Employee", "fields": ["ctc"]})
		self.assertFalse(hidden["ok"])
		guess = {"doctype": "Employee", "filters": [["ctc", ">", 1000]]}
		self.assertFalse(self.run_tool("api_list_records", guess)["ok"])

	def test_employee_marked_left_only_after_the_click(self):
		name = self.employee()
		values = {"status": "Left", "relieving_date": "2026-12-28"}
		refused = self.update("Employee", name, values)
		self.assertFalse(refused["ok"])
		self.assertIn(CLICK, refused["reason"])
		self.assertEqual(frappe.db.get_value("Employee", name, "status"), "Active")

		done = self.update("Employee", name, values, self.clicked)
		self.assertTrue(done["ok"], done)
		self.assertEqual(done["value_before"]["status"], "Active")
		self.assertEqual(frappe.db.get_value("Employee", name, "status"), "Left")
		self.assertEqual(frappe.db.get_value("User", STAFF_USER, "enabled"), 0)

	def test_employee_other_fields_and_creation_stay_closed_after_the_click(self):
		name = self.employee()
		for values in ({"ctc": 1}, {"status": "Left", "reports_to": name}, {"passport_number": "x"}):
			with self.subTest(values=values):
				result = self.update("Employee", name, values, self.clicked)
				self.assertFalse(result["ok"])
				self.assertIn("status, relieving_date", result["reason"])
		created = self.run_tool(
			"api_create_record", {"doctype": "Employee", "values": {"status": "Active"}}, self.clicked
		)
		self.assertFalse(created["ok"])
		self.assertIn("không tạo", created["reason"])

	# --- purchase and payment ---

	def test_purchase_and_payment_open_to_read_and_gated_to_write(self):
		frappe.set_user(AGENT)
		for doctype in ("Purchase Invoice", "Payment Entry", "Bank Account"):
			with self.subTest(doctype=doctype):
				self.assertTrue(self.run_tool("api_list_records", {"doctype": doctype})["ok"])
				arguments = {"doctype": doctype, "values": {"company": "SENSITIVE không có"}}
				refused = self.run_tool("api_create_record", arguments)
				self.assertIn(CLICK, refused["reason"])
				# Past the gate the record itself is judged: the company does not exist.
				judged = self.run_tool("api_create_record", arguments, self.clicked)
				self.assertFalse(judged["ok"])
				self.assertNotIn(CLICK, judged["reason"])

	def test_account_numbers_hidden_and_not_written(self):
		bank = frappe.get_doc({"doctype": "Bank", "bank_name": "SENSITIVE Bank"}).insert()
		account = frappe.get_doc(
			{
				"doctype": "Bank Account",
				"account_name": "SENSITIVE",
				"bank": bank.name,
				"bank_account_no": ACCOUNT_NO,
			}
		).insert()
		frappe.set_user(AGENT)
		result = self.run_tool("api_get_record", {"doctype": "Bank Account", "name": account.name})
		self.assertTrue(result["ok"], result)
		self.assertNotIn(ACCOUNT_NO, frappe.as_json(result))
		fields = {"doctype": "Bank Account", "fields": ["bank_account_no"]}
		self.assertFalse(self.run_tool("api_list_records", fields)["ok"])
		written = self.update("Bank Account", account.name, {"bank_account_no": "1"}, self.clicked)
		self.assertFalse(written["ok"])
		self.assertEqual(frappe.db.get_value("Bank Account", account.name, "bank_account_no"), ACCOUNT_NO)

	# --- ledgers and pay ---

	def test_ledgers_read_only_even_after_the_click(self):
		frappe.set_user(AGENT)
		for doctype in LEDGERS:
			with self.subTest(doctype=doctype):
				self.assertTrue(self.run_tool("api_list_records", {"doctype": doctype})["ok"])
				created = self.run_tool(
					"api_create_record", {"doctype": doctype, "values": {"company": "x"}}, self.clicked
				)
				self.assertFalse(created["ok"])
				self.assertIn("sổ cái", created["reason"])

	def test_pay_records_closed_to_read_and_write(self):
		frappe.set_user(AGENT)
		for doctype in PAY_DOCTYPES:
			with self.subTest(doctype=doctype):
				self.assertTrue(frappe.db.exists("DocType", doctype))
				listed = self.run_tool("api_list_records", {"doctype": doctype}, self.clicked)
				self.assertFalse(listed["ok"])
				self.assertIn("lương", listed["reason"])
				self.assertIn(NOT_A_MISSING_RIGHT, listed["reason"])
				self.assertIn(doctype, read.denied_doctypes())
				created = self.run_tool("api_create_record", {"doctype": doctype, "values": {}}, self.clicked)
				self.assertIn("lương", created["reason"])

	def test_pay_amounts_hidden_on_records_that_stay_open(self):
		frappe.set_user(AGENT)
		for doctype, field in (
			("Employee Promotion", "current_ctc"),
			("Employee Grade", "default_base_pay"),
			("Job Offer", "ctc"),
		):
			with self.subTest(doctype=doctype):
				self.assertTrue(self.run_tool("api_list_records", {"doctype": doctype})["ok"])
				if frappe.get_meta(doctype).has_field(field):
					arguments = {"doctype": doctype, "fields": [field]}
					self.assertFalse(self.run_tool("api_list_records", arguments)["ok"])

	def test_payroll_setup_without_anyones_pay_stays_open(self):
		frappe.set_user(AGENT)
		for doctype in ("Payroll Period", "Salary Component"):
			with self.subTest(doctype=doctype):
				result = self.run_tool("api_list_records", {"doctype": doctype})
				self.assertNotIn(CLOSED, result.get("reason", ""))
				self.assertNotIn(doctype, read.denied_doctypes())

	# --- site settings, accounts, scripts (part 2) ---

	def test_site_settings_wait_for_the_click(self):
		frappe.set_user(AGENT)
		title = "SENSITIVE nhãn"
		setter = {
			"doctype_or_field": "DocField",
			"doc_type": "Note",
			"field_name": "content",
			"property": "label",
			"value": title,
			"property_type": "Data",
		}
		self.addCleanup(frappe.clear_cache, doctype="Note")
		arguments = {"doctype": "Property Setter", "values": setter}
		refused = self.run_tool("api_create_record", arguments)
		self.assertFalse(refused["ok"])
		self.assertIn("cấu hình site", refused["reason"])
		self.assertIn(CLICK, refused["reason"])
		self.assertFalse(frappe.db.exists("Property Setter", {"value": title}))
		self.assertTrue(self.run_tool("api_create_record", arguments, self.clicked)["ok"])

	def test_every_single_doctype_is_a_setting(self):
		frappe.set_user(AGENT)
		for doctype in ("System Settings", "Accounts Settings", "HR Settings"):
			with self.subTest(doctype=doctype):
				refused = self.update(doctype, doctype, {})
				self.assertIn("cấu hình site", refused["reason"])
				self.assertTrue(self.run_tool("api_get_record", {"doctype": doctype, "name": doctype})["ok"])

	def test_ordinary_records_need_no_click(self):
		frappe.set_user(AGENT)
		note = {"doctype": "Note", "values": {"title": "SENSITIVE ghi chú", "public": 1}}
		self.assertTrue(self.run_tool("api_create_record", note)["ok"])

	def test_account_switched_only_after_the_click(self):
		frappe.set_user(AGENT)
		refused = self.update("User", STAFF_USER, {"enabled": 0})
		self.assertIn(CLICK, refused["reason"])
		self.assertEqual(frappe.db.get_value("User", STAFF_USER, "enabled"), 1)
		self.assertTrue(self.update("User", STAFF_USER, {"bio": "x"})["ok"])
		self.assertTrue(self.update("User", STAFF_USER, {"enabled": 0}, self.clicked)["ok"])
		self.assertEqual(frappe.db.get_value("User", STAFF_USER, "enabled"), 0)

	def script(self, doctype, on):
		"""A stored script, written without hooks so no other process ever loads it."""
		values = {
			"Server Script": {"script_type": "API", "api_method": "sensitive_probe", "disabled": int(not on)},
			"Client Script": {"dt": "Note", "view": "Form", "enabled": int(on)},
		}[doctype]
		doc = frappe.get_doc(
			{"doctype": doctype, "name": f"SENSITIVE {doctype} {on}", "script": "x = 1", **values}
		)
		doc.db_insert()
		return doc.name

	def script_state(self, doctype, name):
		switch = "disabled" if doctype == "Server Script" else "enabled"
		return frappe.db.get_value(doctype, name, ["script", switch])

	def test_running_script_is_neither_edited_nor_stopped_by_an_edit(self):
		for doctype in ("Server Script", "Client Script"):
			name = self.script(doctype, on=True)
			before = self.script_state(doctype, name)
			for context in (self.normal, self.clicked):
				with self.subTest(doctype=doctype, approved=context.approval_run):
					frappe.set_user(AGENT)
					result = self.update(doctype, name, {"script": "x = 2"}, context)
					self.assertFalse(result["ok"])
					self.assertIn("đang chạy", result["reason"])
					self.assertEqual(self.script_state(doctype, name), before)
			frappe.set_user("Administrator")

	def test_running_script_is_switched_off_after_the_click(self):
		for doctype, off in (("Server Script", {"disabled": 1}), ("Client Script", {"enabled": 0})):
			with self.subTest(doctype=doctype):
				frappe.set_user("Administrator")
				name = self.script(doctype, on=True)
				frappe.set_user(AGENT)
				self.assertIn(CLICK, self.update(doctype, name, off)["reason"])
				self.assertTrue(self.update(doctype, name, off, self.clicked)["ok"])
				self.assertEqual(self.script_state(doctype, name)[1], next(iter(off.values())))

	def test_script_that_is_off_is_edited_and_stays_off(self):
		for doctype, switch_on in (("Server Script", {"disabled": 0}), ("Client Script", {"enabled": 1})):
			with self.subTest(doctype=doctype):
				frappe.set_user("Administrator")
				name = self.script(doctype, on=False)
				before = self.script_state(doctype, name)
				frappe.set_user(AGENT)
				result = self.update(doctype, name, {"script": "x = 2", **switch_on}, self.clicked)
				self.assertTrue(result["ok"], result)
				self.assertEqual(self.script_state(doctype, name), ("x = 2", before[1]))

	def test_client_script_is_created_off(self):
		frappe.set_user(AGENT)
		values = {"name": "SENSITIVE mới", "dt": "Note", "view": "Form", "script": "//", "enabled": 1}
		result = self.run_tool("api_create_record", {"doctype": "Client Script", "values": values})
		self.assertTrue(result["ok"], result)
		self.assertEqual(frappe.db.get_value("Client Script", result["name"], "enabled"), 0)

	# CHG-030: a Report that holds a query or a script is code like a Server Script

	def report(self, title, **values):
		values = {"report_name": f"SENSITIVE {title}", "ref_doctype": "Note", "is_standard": "No", **values}
		return self.run_tool("api_create_record", {"doctype": "Report", "values": values}, self.clicked)

	def test_report_with_code_is_created_off(self):
		frappe.set_user(AGENT)
		for title, values in (
			("script", {"report_type": "Script Report", "report_script": "data = []"}),
			("query", {"report_type": "Query Report", "query": "select 1", "disabled": 0}),
			("builder js", {"report_type": "Report Builder", "json": "{}", "javascript": "//"}),
		):
			with self.subTest(title=title):
				result = self.report(title, **values)
				self.assertTrue(result["ok"], result)
				self.assertEqual(frappe.db.get_value("Report", result["name"], "disabled"), 1)

	def test_report_builder_is_created_on_and_edited(self):
		frappe.set_user(AGENT)
		result = self.report("builder", report_type="Report Builder", json="{}")
		self.assertTrue(result["ok"], result)
		self.assertEqual(frappe.db.get_value("Report", result["name"], "disabled"), 0)
		edited = self.update("Report", result["name"], {"add_total_row": 1}, self.clicked)
		self.assertTrue(edited["ok"], edited)
		self.assertEqual(frappe.db.get_value("Report", result["name"], "disabled"), 0)
		# turning a running one into code is refused
		turned = {"report_type": "Script Report", "report_script": "data = []"}
		self.assertIn("đang chạy", self.update("Report", result["name"], turned, self.clicked)["reason"])

	def test_running_report_with_code_is_only_switched_off(self):
		frappe.set_user(AGENT)
		name = self.report("running", report_type="Script Report", report_script="data = []")["name"]
		edited = self.update("Report", name, {"report_script": "data = [1]", "disabled": 0}, self.clicked)
		self.assertTrue(edited["ok"], edited)
		self.assertEqual(frappe.db.get_value("Report", name, "disabled"), 1)
		frappe.db.set_value("Report", name, "disabled", 0)
		self.assertIn("đang chạy", self.update("Report", name, {"report_script": ""}, self.clicked)["reason"])
		self.assertIn(CLICK, self.update("Report", name, {"disabled": 1})["reason"])
		self.assertTrue(self.update("Report", name, {"disabled": 1}, self.clicked)["ok"])
		self.assertEqual(frappe.db.get_value("Report", name, "disabled"), 1)

	def test_prompt_tells_the_setting_and_script_rules(self):
		block = prompts.SITE_ADMIN_TOOLS_BLOCK
		for text in (
			"Cấu hình site",
			"Client Script",
			"Report có câu truy vấn",
			"đang chạy",
			"khóa, mở tài khoản",
		):
			self.assertIn(text, block)

	# --- reasons, full power, prompt ---

	def test_each_refusal_says_why(self):
		frappe.set_user(AGENT)
		for doctype, why in (
			("ERP AI Setting", "của chính bot"),
			("Role", "phân quyền"),
			("Version", "lịch sử"),
			("Salary Slip", "lương"),
		):
			with self.subTest(doctype=doctype):
				reason = self.run_tool("api_list_records", {"doctype": doctype})["reason"]
				self.assertIn(CLOSED, reason)
				self.assertIn(why, reason)
				self.assertIn(NOT_A_MISSING_RIGHT, reason)

	def test_full_power_keeps_lifting_the_limits(self):
		name = self.employee()
		result = self.run_tool("api_get_record", {"doctype": "Employee", "name": name}, self.full_power)
		self.assertEqual(result["record"]["passport_number"], CITIZEN_ID)
		self.assertTrue(self.update("Employee", name, {"bio": "x"}, self.full_power)["ok"])
		self.assertTrue(self.run_tool("api_list_records", {"doctype": "Salary Slip"}, self.full_power)["ok"])

	def test_prompt_tells_the_rules(self):
		self.assertIn("không đề nghị cấp quyền", prompts.CORE_PROMPT)
		block = prompts.SITE_ADMIN_TOOLS_BLOCK
		for text in ("Employee", "status", "relieving_date", "Purchase Invoice", "approval_steps", "lương"):
			self.assertIn(text, block)
