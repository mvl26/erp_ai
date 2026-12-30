"""CHG-029: download of a document the bot made, behind the gate of the ticket's panel.

A module of its own because a browser downloads by GET, and every method of `ticket_panel` is POST.
"""

import frappe

from erp_ai.agent import documents
from erp_ai.ticket_panel import _require_panel_access


@frappe.whitelist(methods=["GET"])
def download(name: str) -> None:
	"""Send the file of ERP AI Document `name`. A missing document is refused as one the caller may not read.
	Errors: PermissionError (the panel gate); DoesNotExistError (its file is gone)."""
	_require_panel_access(documents.ticket_of(name), method="get")
	file_name, content = documents.read_file(name)
	frappe.local.response.filename = file_name
	frappe.local.response.filecontent = content
	frappe.local.response.type = "download"
