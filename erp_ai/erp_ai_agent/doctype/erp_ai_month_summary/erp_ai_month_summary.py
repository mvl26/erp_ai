import frappe
from frappe import N_, _
from frappe.model.document import Document

from erp_ai.agent.agent_write_guard import refuse_agent_write

STORE_ONLY_MESSAGE = N_("Bản tóm tắt tháng do hệ thống tạo, không sửa được")


class ERPAIMonthSummary(Document):
	# Only `agent/month_summary.py` writes this row: it sets the flag.
	def autoname(self):
		# one row per month: a second one is a DuplicateEntryError
		self.name = f"SUM-{self.month}"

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
