"""`create_document` (CHG-029): a .docx, .md or .xlsx file for the people handling the ticket.

Group `document_write`. The file goes to the bot's panel only (`agent/documents.py`), never to the ticket or by email.
"""

from erp_ai.agent import document_files, documents
from erp_ai.agent.tools import read
from erp_ai.agent.tools.read import _schema
from erp_ai.agent.tools.registry import ToolContext, ToolSpec, _invalid

CONTENT_MAX_CHARS = 40000
TITLE_MIN_CHARS = 3
SHEETS_MAX, COLUMNS_MAX, ROWS_MAX = 5, 40, 1000
CELL_MAX_CHARS = 5000
REASON_LIMIT = f"mỗi lượt chạy chỉ tạo tối đa {documents.MAX_PER_RUN} tài liệu"
REASON_NO_CONTENT = "docx và md cần content"
REASON_NO_SHEETS = "xlsx cần sheets, mỗi sheet có name, columns và rows"


def _refuse(reason: str) -> dict:
	return {"ok": False, "reason": reason}


def _cell_ok(value) -> bool:
	if isinstance(value, str):
		return len(value) <= CELL_MAX_CHARS
	return value is None or isinstance(value, bool | int | float)


def _sheet_ok(sheet: dict) -> bool:
	"""The registry checks the outer list only: the shape of a sheet is checked here."""
	name, columns, rows = sheet.get("name"), sheet.get("columns"), sheet.get("rows")
	return (
		isinstance(name, str)
		and isinstance(columns, list)
		and 0 < len(columns) <= COLUMNS_MAX
		and all(isinstance(column, str) and len(column) <= CELL_MAX_CHARS for column in columns)
		and isinstance(rows, list)
		and len(rows) <= ROWS_MAX
		and all(
			isinstance(row, list) and len(row) <= len(columns) and all(_cell_ok(value) for value in row)
			for row in rows
		)
	)


def create_document(args: dict, ctx: ToolContext) -> dict:
	"""`{"ok": True, "document": name, "file_name": ...}`; every refusal comes before anything is written."""
	refusal = read._check_ticket(ctx.ticket_name)
	if refusal:
		return refusal
	title, file_format = args["title"], args["format"]
	content, sheets = args.get("content") or "", args.get("sheets") or []
	if len(document_files.clean(title).strip()) < TITLE_MIN_CHARS:
		return _invalid("title")
	if file_format == documents.FORMAT_XLSX:
		if not sheets or not all(_sheet_ok(sheet) for sheet in sheets):
			return _refuse(REASON_NO_SHEETS)
	elif not document_files.clean(content).strip():
		return _refuse(REASON_NO_CONTENT)
	if documents.made_in_run(ctx.run_id) >= documents.MAX_PER_RUN:
		return _refuse(REASON_LIMIT)
	made = documents.create(ctx.ticket_name, ctx.run_id, title, file_format, content, sheets)
	return {"ok": True, "document": made["name"], "file_name": made["file_name"]}


TOOLS = [
	ToolSpec(
		"create_document",
		"document_write",
		_schema(
			"create_document",
			"Tạo một file để người xử lý phiếu tải trong khung Trao đổi với bot. format=docx hoặc md: viết content "
			"bằng markdown (tiêu đề #, danh sách, bảng |, **đậm**, khối mã). format=xlsx: viết sheets, số để dạng số. "
			"Người tạo phiếu không thấy file.",
			{
				"title": {
					"type": "string",
					"minLength": TITLE_MIN_CHARS,
					"maxLength": documents.TITLE_MAX_CHARS,
					"description": "Tên tài liệu, cũng là tên file: tiếng Việt có dấu, không kèm đuôi file.",
				},
				"format": {"type": "string", "enum": list(documents.FORMATS)},
				"content": {"type": "string", "maxLength": CONTENT_MAX_CHARS},
				"sheets": {
					"type": "array",
					"maxItems": SHEETS_MAX,
					"items": {
						"type": "object",
						"properties": {
							"name": {"type": "string"},
							"columns": {
								"type": "array",
								"items": {"type": "string"},
								"maxItems": COLUMNS_MAX,
							},
							"rows": {
								"type": "array",
								"maxItems": ROWS_MAX,
								"items": {
									"type": "array",
									"items": {"type": ["string", "number", "boolean", "null"]},
								},
							},
						},
						"required": ["name", "columns", "rows"],
					},
				},
			},
			["title", "format"],
		),
		create_document,
	)
]
