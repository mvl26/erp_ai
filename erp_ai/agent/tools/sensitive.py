"""CHG-028: what the record tools (site_api.py) may do with each kind of record.

Lifted only by the unrestricted switch; a record of no kind below is ordinary data, written when ordered:
- sensitive records are read without their hidden fields and written only in the run of the "Cho bot làm" click;
- ledgers are read, never written;
- pay is neither read nor written, whichever DocType holds it (`pay_doctypes`);
- site settings, and switching a user account on or off, wait for the same click;
- a script is code: the bot writes it switched off and a person reviews it and switches it on, so one that runs is
  never edited; the bot may only switch it off, after the click.
"""

import frappe
from frappe.utils import cint

EMPLOYEE_DOCTYPE = "Employee"
# Employee lists what is shown, not what is hidden: a private field added later (a customization) starts hidden.
EMPLOYEE_READ_FIELDS = frozenset(
	{
		"employee",
		"first_name",
		"middle_name",
		"last_name",
		"employee_name",
		"custom_employee_code",
		"custom_ma_nhan_vien",
		"employee_number",
		"status",
		"user_id",
		"company",
		"department",
		"designation",
		"branch",
		"employment_type",
		"reports_to",
		"date_of_joining",
		"resignation_letter_date",
		"relieving_date",
		"holiday_list",
		"default_shift",
		"attendance_device_id",
		"leave_approver",
		"expense_approver",
		"shift_request_approver",
	}
)
EMPLOYEE_WRITE_FIELDS = ("status", "relieving_date")
# Written only after the click.
SENSITIVE_DOCTYPES = frozenset({EMPLOYEE_DOCTYPE, "Purchase Invoice", "Payment Entry", "Bank Account"})
LEDGER_DOCTYPES = frozenset({"GL Entry", "Payment Ledger Entry", "Stock Ledger Entry"})
# Account numbers and pay amounts on DocTypes that stay open: never shown, filtered on or written.
HIDDEN_FIELDS = {
	"Bank Account": frozenset({"bank_account_no", "iban", "mask"}),
	"Payment Entry": frozenset({"bank_account_no"}),
	"Employee Promotion": frozenset({"current_ctc", "revised_ctc"}),
	"Employee Grade": frozenset({"default_base_pay"}),
	"Job Offer": frozenset({"base", "variable", "ctc", "gross"}),
}
# Settings besides the single DocTypes, which all are.
SETTING_DOCTYPES = frozenset(
	{
		"Custom Field",
		"Property Setter",
		"Workflow",
		"Workflow State",
		"Workflow Action Master",
		"Print Format",
		"Letter Head",
		"Report",
		"Notification",
		"Assignment Rule",
		"Auto Email Report",
		"Email Account",
		"Email Domain",
		"Document Naming Rule",
		"Role Profile",
		"Module Profile",
		"Workspace",
		"Web Form",
	}
)
USER_DOCTYPE = "User"
USER_SWITCH = "enabled"
# DocTypes that run code or call out: the field that switches a record on and its value when off.
SCRIPT_OFF_VALUES = {
	"Server Script": {"disabled": 1},
	"Client Script": {"enabled": 0},
	"Webhook": {"enabled": 0},
}
# A Report runs code when it is one of these types or holds text in one of these fields (CHG-030).
REPORT_DOCTYPE = "Report"
REPORT_OFF = {"disabled": 1}
REPORT_CODE_TYPES = ("Query Report", "Script Report")
REPORT_CODE_FIELDS = ("query", "report_script", "javascript")
PAYROLL_MODULE = "Payroll"
# DocTypes of the Payroll module that hold rules, no person's pay.
PAYROLL_SETUP_DOCTYPES = frozenset(
	{
		"Payroll Settings",
		"Payroll Period",
		"Salary Component",
		"Income Tax Slab",
		"Gratuity Rule",
		"Employee Tax Exemption Category",
		"Employee Tax Exemption Sub Category",
	}
)
# Pay kept outside the Payroll module.
OTHER_PAY_DOCTYPES = frozenset({"Salary Slip", "Full and Final Statement", "Leave Encashment"})

CLICK_REASON = (
	"{kind}, chỉ ghi sau khi người ra lệnh bấm Cho bot làm: ghi bước này vào approval_steps của post_comment"
)
KIND_SENSITIVE = "dữ liệu nhạy cảm"
KIND_SETTING = "cấu hình site"
KIND_ACCOUNT = "khóa hoặc mở tài khoản"
KIND_SCRIPT_OFF = "tắt script đang chạy"
RUNNING_SCRIPT_REASON = (
	"script đang chạy, bot không sửa: tạo một bản mới (luôn ở trạng thái tắt) với nội dung đã sửa để người xem, "
	"bật bản mới và tắt bản cũ"
)
LEDGER_REASON = "sổ cái do hệ thống tự ghi, bot chỉ đọc"
EMPLOYEE_CREATE_REASON = "bot không tạo hồ sơ Employee, người làm tay"
EMPLOYEE_FIELDS_REASON = (
	f"với Employee bot chỉ sửa được: {', '.join(EMPLOYEE_WRITE_FIELDS)}; trường khác người làm tay"
)


def pay_doctypes() -> set:
	"""Every DocType that holds a person's pay, the Payroll module read live so a new one is closed too."""
	payroll = frappe.get_all("DocType", {"module": PAYROLL_MODULE}, pluck="name")
	return (set(payroll) - PAYROLL_SETUP_DOCTYPES) | OTHER_PAY_DOCTYPES


def is_hidden(meta, fieldname: str) -> bool:
	"""A field of the record that the bot neither reads, filters on nor writes; `name` and the like never are."""
	if fieldname in HIDDEN_FIELDS.get(meta.name, ()):
		return True
	return (
		meta.name == EMPLOYEE_DOCTYPE and meta.has_field(fieldname) and fieldname not in EMPLOYEE_READ_FIELDS
	)


def _report_has_code(values: dict) -> bool:
	return values.get("report_type") in REPORT_CODE_TYPES or any(
		values.get(field) for field in REPORT_CODE_FIELDS
	)


def off_values(doctype: str, name, values: dict) -> dict:
	"""The values that keep the record switched off when it is code, stored or as written; else none."""
	if doctype != REPORT_DOCTYPE:
		return SCRIPT_OFF_VALUES.get(doctype, {})
	code_fields = ["report_type", *REPORT_CODE_FIELDS]
	stored = (name and frappe.db.get_value(REPORT_DOCTYPE, name, code_fields, as_dict=True)) or {}
	return REPORT_OFF if _report_has_code(values) or _report_has_code(stored) else {}


def _is_running(doctype: str, name, off_when: dict) -> bool:
	((switch, off),) = off_when.items()
	stored = frappe.db.get_value(doctype, name, switch)
	return stored is not None and cint(stored) != off


def _kind_waiting_for_click(doctype: str, values: dict, creating: bool) -> str | None:
	if doctype in SENSITIVE_DOCTYPES:
		return KIND_SENSITIVE
	if doctype in SETTING_DOCTYPES or frappe.get_meta(doctype).issingle:
		return KIND_SETTING
	if doctype == USER_DOCTYPE and not creating and USER_SWITCH in values:
		return KIND_ACCOUNT
	return None


def write_refusal(doctype: str, name, values: dict, *, approved: bool) -> str | None:
	"""Why the record may not be written, or None; `name` None creates one. What the click cannot open is said
	first, so the bot does not offer it as a step."""
	creating = name is None
	if doctype in LEDGER_DOCTYPES:
		return LEDGER_REASON
	if doctype == EMPLOYEE_DOCTYPE:
		if creating:
			return EMPLOYEE_CREATE_REASON
		if not set(values) <= set(EMPLOYEE_WRITE_FIELDS):
			return EMPLOYEE_FIELDS_REASON
	kind = _kind_waiting_for_click(doctype, values, creating)
	off_when = off_values(doctype, name, values)
	if off_when and not creating and _is_running(doctype, name, off_when):
		if values != off_when:
			return RUNNING_SCRIPT_REASON
		kind = KIND_SCRIPT_OFF
	return CLICK_REASON.format(kind=kind) if kind and not approved else None
