const ERP_AI_ADD_LESSON = "Thêm bài học";

const decide_improvement = (frm, args) =>
	frappe.call({
		method: "erp_ai.erp_ai_agent.doctype.erp_ai_improvement.erp_ai_improvement.decide",
		type: "POST",
		args: { name: frm.doc.name, ...args },
		freeze: true,
		callback: () => frm.reload_doc(),
	});

frappe.ui.form.on("ERP AI Improvement", {
	refresh(frm) {
		if (frm.is_new() || frm.doc.improvement_status !== "Chờ duyệt") {
			return;
		}
		frm.add_custom_button(__("Duyệt"), () => {
			if (frm.doc.improvement_kind !== ERP_AI_ADD_LESSON) {
				frappe.confirm(__("Tắt bài học này? Bot sẽ không dùng bài từ lần chạy sau."), () =>
					decide_improvement(frm, { action: "approve" })
				);
				return;
			}
			frappe.prompt(
				[
					{
						fieldname: "situation",
						fieldtype: "Small Text",
						label: __("Tình huống"),
						description: __("Bot dùng bài khi phiếu mới có từ trùng với ô này."),
						default: frm.doc.situation,
						reqd: 1,
					},
					{
						fieldname: "lesson_text",
						fieldtype: "Small Text",
						label: __("Nội dung bài học"),
						default: frm.doc.lesson_text,
						reqd: 1,
					},
				],
				(values) => decide_improvement(frm, { action: "approve", ...values }),
				__("Duyệt và thêm bài học"),
				__("Duyệt")
			);
		});
		frm.add_custom_button(__("Từ chối"), () =>
			frappe.confirm(__("Từ chối đề xuất này? Không có gì thay đổi."), () =>
				decide_improvement(frm, { action: "reject" })
			)
		);
	},
});
