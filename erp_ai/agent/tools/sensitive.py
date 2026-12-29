"""CHG-028: staff, purchase, payment, ledger and pay records in the record tools (site_api.py).

Three rules, lifted only by the unrestricted switch:
- sensitive records are read without their hidden fields and written only in the run of the "Cho bot làm" click;
- ledgers are read, never written;
- pay is neither read nor written, whichever DocType holds it (`pay_doctypes`).
"""

import frappe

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

CLICK_REASON = "dữ liệu nhạy cảm, chỉ ghi sau khi người ra lệnh bấm Cho bot làm: ghi bước này vào approval_steps của post_comment"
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


def write_refusal(doctype: str, values: dict, *, creating: bool, approved: bool) -> str | None:
	"""Why the record may not be written, or None. What the click cannot open is said first, so the bot does not
	offer it as a step."""
	if doctype in LEDGER_DOCTYPES:
		return LEDGER_REASON
	if doctype == EMPLOYEE_DOCTYPE:
		if creating:
			return EMPLOYEE_CREATE_REASON
		if not set(values) <= set(EMPLOYEE_WRITE_FIELDS):
			return EMPLOYEE_FIELDS_REASON
	if doctype in SENSITIVE_DOCTYPES and not approved:
		return CLICK_REASON
	return None
