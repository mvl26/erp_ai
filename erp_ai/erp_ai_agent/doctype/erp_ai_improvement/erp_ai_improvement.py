import frappe
from frappe import N_, _
from frappe.model.document import Document

from erp_ai.agent import month_summary
from erp_ai.agent.agent_write_guard import refuse_agent_write

STORE_ONLY_MESSAGE = N_("Đề xuất cải thiện chỉ đổi được qua nút trên form")


class ERPAIImprovement(Document):
	# Only `agent/month_summary.py` writes this row: it sets the flag.
	def before_insert(self):
		refuse_agent_write(self)

	def validate(self):
		refuse_agent_write(self)
		if not self.flags.erp_ai_summary_store:
			frappe.throw(_(STORE_ONLY_MESSAGE))

	def on_trash(self):
		refuse_agent_write(self)

	def before_rename(self, old, new, merge=False):
		refuse_agent_write(self)


@frappe.whitelist(methods=["POST"])
def decide(name=None, action=None, situation=None, lesson_text=None) -> dict:
	"""Approve or reject an improvement from its form; returns the new status."""
	return {"status": month_summary.decide(name, action, situation, lesson_text)}
