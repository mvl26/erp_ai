import frappe
from frappe import _
from frappe.model.document import Document

from erp_ai.constants import AGENT_USER


class ERPAIDocument(Document):
	# Written once by `agent/documents.py` under the agent account; a new version is a new document.
	def validate(self):
		if not self.is_new():
			frappe.throw(_("Tài liệu của bot không sửa được."))
		if frappe.session.user != AGENT_USER:
			frappe.throw(_("Chỉ bot tạo được bản ghi này."))
