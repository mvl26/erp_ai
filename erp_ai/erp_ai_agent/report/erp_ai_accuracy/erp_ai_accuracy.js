frappe.query_reports["ERP AI Accuracy"] = {
	filters: [
		{
			fieldname: "from_date",
			label: __("From Date"),
			fieldtype: "Date",
			reqd: 1,
			default: frappe.datetime.add_days(frappe.datetime.get_today(), -30),
		},
		{
			fieldname: "to_date",
			label: __("To Date"),
			fieldtype: "Date",
			reqd: 1,
			default: frappe.datetime.get_today(),
		},
		{
			fieldname: "view",
			label: __("Xem theo"),
			fieldtype: "Select",
			options: [
				{ value: "category", label: __("Đầu mục") },
				{ value: "confidence", label: __("Độ tin cậy") },
			],
			default: "category",
			reqd: 1,
		},
	],
};
