import frappe
from frappe import N_, _
from frappe.model.document import Document

from erp_ai.agent.agent_write_guard import refuse_agent_write

STORE_ONLY_MESSAGE = N_("Chỉ chấm được bằng nút trong ngăn trao đổi với bot")


class ERPAIResolutionGrade(Document):
	# Only `agent/resolution_grades.py` writes this row: it checks who may grade, then sets the flag.
	def before_insert(self):
		refuse_agent_write(self)

	def validate(self):
		refuse_agent_write(self)
		if not self.flags.erp_ai_grade_store:
			frappe.throw(_(STORE_ONLY_MESSAGE))

	def on_trash(self):
		refuse_agent_write(self)

	def before_rename(self, old, new, merge=False):
		refuse_agent_write(self)
