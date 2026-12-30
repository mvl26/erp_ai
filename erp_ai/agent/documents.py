"""CHG-029: the documents the bot makes for a ticket. The only writer of ERP AI Document.

The file is private and attached to the ERP AI Document, not to the ticket: who reads a ticket reads its attachments,
and the requester reads the ticket, while the bot's panel is for HD Agents. `erp_ai.ticket_documents.download` hands
the file out behind the panel's own gate.
"""

import frappe
from frappe.utils import cint

from erp_ai.agent import document_files
from erp_ai.agent.redact import MASK, is_secret_key, redact_secrets
from erp_ai.constants import DOCUMENT_DOCTYPE

FORMAT_DOCX, FORMAT_MD, FORMAT_XLSX = FORMATS = ("docx", "md", "xlsx")
MAX_PER_RUN = 3
TITLE_MAX_CHARS = 140
DOWNLOAD_URL = "/api/method/erp_ai.ticket_documents.download?name="
MESSAGE_TEXT = "Đã tạo tài liệu: {file_name}. Kiểm tra lại nội dung trước khi dùng hoặc gửi đi."
FOOTER_TEXT = "Bot soạn từ phiếu #{ticket}. Cần người kiểm tra trước khi dùng."


def enabled(settings) -> bool:
	"""The only reader of the switch; a missing field (before migrate) means off."""
	return bool(cint(getattr(settings, "document_enabled", 0) or 0))


def made_in_run(run_id: str) -> int:
	return frappe.db.count(DOCUMENT_DOCTYPE, {"run_id": run_id})


def masked_sheets(sheets: list[dict]) -> list[dict]:
	"""The sheets with secrets masked: in each text, and every cell of a column whose name is a secret's."""

	def cell(value, secret: bool):
		if secret and value not in (None, ""):
			return MASK
		return redact_secrets(value) if isinstance(value, str) else value

	masked = []
	for sheet in sheets:
		secret = [is_secret_key(column) for column in sheet["columns"]]
		masked.append(
			{
				"name": redact_secrets(sheet["name"]),
				"columns": [redact_secrets(column) for column in sheet["columns"]],
				"rows": [
					[cell(value, hide) for value, hide in zip(row, secret, strict=False)]
					for row in sheet["rows"]
				],
			}
		)
	return masked


def _build(ticket: str, title: str, file_format: str, content: str, sheets: list[dict]) -> bytes:
	if file_format == FORMAT_XLSX:
		return document_files.build_xlsx(masked_sheets(sheets))
	content = redact_secrets(content)
	if file_format == FORMAT_MD:
		return document_files.build_md(title, content)
	return document_files.build_docx(title, content, FOOTER_TEXT.format(ticket=ticket))


def create(ticket: str, run_id: str, title: str, file_format: str, content: str, sheets: list[dict]) -> dict:
	"""Build the file, then write the bot's message, the ERP AI Document under it and its private File; `{name,
	file_name}`. Never commits. The caller has checked the ticket and the arguments."""
	# Imported on call: messages is still loading when the runner first loads this module (messages -> lifecycle).
	from erp_ai.agent.messages import add_message

	title = redact_secrets(document_files.clean(title)).strip()[:TITLE_MAX_CHARS]
	data = _build(ticket, title, file_format, content, sheets)
	file_name = document_files.file_name(title, file_format)
	message = add_message(ticket, MESSAGE_TEXT.format(file_name=file_name), run_id=run_id)
	doc = frappe.get_doc(
		{
			"doctype": DOCUMENT_DOCTYPE,
			"ticket": ticket,
			"title": title,
			"file_format": file_format,
			"file_name": file_name,
			"message": message,
			"run_id": run_id,
		}
	).insert()
	# The agent account needs no right on File for this one: it is private and reachable through its document only.
	frappe.get_doc(
		{
			"doctype": "File",
			"file_name": file_name,
			"content": data,
			"is_private": 1,
			"attached_to_doctype": DOCUMENT_DOCTYPE,
			"attached_to_name": doc.name,
		}
	).insert(ignore_permissions=True)
	return {"name": doc.name, "file_name": file_name}


def by_message(ticket: str) -> dict[str, dict]:
	"""{message name: {file_name, url}} of the ticket's documents, for the panel (its gate has passed)."""
	rows = frappe.get_all(
		DOCUMENT_DOCTYPE, filters={"ticket": ticket}, fields=["name", "message", "file_name"]
	)
	return {row.message: {"file_name": row.file_name, "url": f"{DOWNLOAD_URL}{row.name}"} for row in rows}


def ticket_of(name) -> str | None:
	return frappe.db.get_value(DOCUMENT_DOCTYPE, name, "ticket") if isinstance(name, str) and name else None


def read_file(name: str) -> tuple[str, bytes]:
	"""(file name, bytes) of a document; the caller has checked who may. DoesNotExistError when its file is gone."""
	file = frappe.get_doc("File", {"attached_to_doctype": DOCUMENT_DOCTYPE, "attached_to_name": name})
	content = file.get_content()
	return (
		frappe.db.get_value(DOCUMENT_DOCTYPE, name, "file_name"),
		content.encode("utf-8") if isinstance(content, str) else content,
	)


def forget_ticket(ticket: str) -> None:
	"""The documents of a deleted ticket go with it, each with its file on disk."""
	for name in frappe.get_all(DOCUMENT_DOCTYPE, filters={"ticket": ticket}, pluck="name"):
		frappe.delete_doc(
			DOCUMENT_DOCTYPE, name, ignore_permissions=True, force=True, delete_permanently=True
		)
