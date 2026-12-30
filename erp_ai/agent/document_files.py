"""CHG-029: the bytes of the files the bot makes (.docx, .md, .xlsx) from masked text; never touches the site.

The markdown read here is the small part the prompt asks for: headings, paragraphs, lists, tables, code blocks, bold
and inline code. Anything else stays as the text it is.
"""

import io
import re

import docx
import openpyxl
from docx.shared import Cm, Pt, RGBColor
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

FONT = "Arial"
CODE_FONT = "Consolas"
HEADING_COLOR = "1F3864"
FILE_NAME_MAX_CHARS = 100
DEFAULT_FILE_NAME = "tai-lieu"
SHEET_NAME_MAX_CHARS = 31  # Excel's own limit
COLUMN_WIDTH_MIN, COLUMN_WIDTH_MAX = 10, 60
MAX_HEADING_LEVEL = 4

# What XML 1.0 cannot hold: python-docx and openpyxl raise on it.
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_UNSAFE_IN_NAME = re.compile(r"[\\/:*?\"<>|#%&\r\n\t]+")
_UNSAFE_IN_SHEET = re.compile(r"[\\/*?:\[\]]+")
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*$")
_BULLET = re.compile(r"^(\s*)[-*+]\s+(.+)$")
_NUMBERED = re.compile(r"^(\s*)(\d{1,4}[.)])\s+(.+)$")
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")
_INLINE = re.compile(r"(\*\*.+?\*\*|`[^`]+`)")
_FENCE = "```"


def clean(text) -> str:
	return _CONTROL.sub("", str(text))


def file_name(title: str, extension: str) -> str:
	"""`title` as a file name: no path, URL or wildcard character, cut to fit."""
	name = " ".join(_UNSAFE_IN_NAME.sub(" ", clean(title)).split()).strip(". ")
	return f"{name[:FILE_NAME_MAX_CHARS].strip() or DEFAULT_FILE_NAME}.{extension}"


def _body_lines(title: str, content: str) -> list[str]:
	"""The lines of `content` without a first heading that only repeats the title."""
	lines = clean(content).strip().splitlines()
	if lines and (heading := _HEADING.match(lines[0])):
		if heading.group(2).strip().casefold() == title.strip().casefold():
			return "\n".join(lines[1:]).strip("\n").splitlines()
	return lines


def build_md(title: str, content: str) -> bytes:
	title = clean(title)
	return ("\n".join([f"# {title}", "", *_body_lines(title, content)]) + "\n").encode("utf-8")


def _add_inline(paragraph, text: str, bold: bool = False) -> None:
	for part in _INLINE.split(text):
		if not part:
			continue
		if part.startswith("**") and part.endswith("**") and len(part) > 4:
			paragraph.add_run(part[2:-2]).bold = True
		elif part.startswith("`") and part.endswith("`") and len(part) > 2:
			paragraph.add_run(part[1:-1]).font.name = CODE_FONT
		else:
			paragraph.add_run(part).bold = bold or None


def _cells(line: str) -> list[str]:
	line = line.strip().removeprefix("|").removesuffix("|")
	return [cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", line)]


def _add_table(document, rows: list[list[str]]) -> None:
	width = max(len(row) for row in rows)
	table = document.add_table(rows=0, cols=width, style="Table Grid")
	for index, row in enumerate(rows):
		for cell, text in zip(table.add_row().cells, row + [""] * (width - len(row)), strict=True):
			_add_inline(cell.paragraphs[0], text, bold=index == 0)
	document.add_paragraph()


def _add_code(document, lines: list[str]) -> None:
	run = document.add_paragraph().add_run("\n".join(lines))
	run.font.name, run.font.size = CODE_FONT, Pt(9)


def _add_body(document, lines: list[str]) -> None:
	index = 0
	while index < len(lines):
		line = lines[index]
		index += 1
		if line.strip().startswith(_FENCE):
			start = index
			while index < len(lines) and not lines[index].strip().startswith(_FENCE):
				index += 1
			_add_code(document, lines[start:index])
			index += 1
		elif "|" in line and index < len(lines) and "|" in lines[index] and _TABLE_RULE.match(lines[index]):
			rows = [_cells(line)]
			index += 1
			while index < len(lines) and "|" in lines[index]:
				rows.append(_cells(lines[index]))
				index += 1
			_add_table(document, rows)
		elif heading := _HEADING.match(line):
			document.add_heading(heading.group(2), level=min(len(heading.group(1)), MAX_HEADING_LEVEL))
		elif bullet := _BULLET.match(line):
			style = "List Bullet 2" if len(bullet.group(1).expandtabs(4)) >= 2 else "List Bullet"
			_add_inline(document.add_paragraph(style=style), bullet.group(2))
		elif numbered := _NUMBERED.match(line):
			# The number is written as typed: Word's own numbering would run on from one list to the next.
			paragraph = document.add_paragraph()
			indent = Cm(1.5 if len(numbered.group(1).expandtabs(4)) >= 2 else 0.75)
			paragraph.paragraph_format.left_indent = indent
			paragraph.paragraph_format.first_line_indent = Cm(-0.75)
			paragraph.paragraph_format.tab_stops.add_tab_stop(indent)
			_add_inline(paragraph, f"{numbered.group(2)}\t{numbered.group(3)}")
		elif line.strip():
			_add_inline(document.add_paragraph(), line.strip())


def _set_fonts(document) -> None:
	for name in ("Normal", "Title", *(f"Heading {level}" for level in range(1, MAX_HEADING_LEVEL + 1))):
		style = document.styles[name]
		style.font.name = FONT
		fonts = style.element.get_or_add_rPr().get_or_add_rFonts()
		for key in list(fonts.keys()):  # the template's theme fonts win over a named font
			if key.endswith("Theme"):
				del fonts.attrib[key]
		if name != "Normal":
			style.font.color.rgb = RGBColor.from_string(HEADING_COLOR)
	document.styles["Normal"].font.size = Pt(11)
	document.styles["Title"].font.size = Pt(20)


def build_docx(title: str, content: str, footer: str) -> bytes:
	title = clean(title)
	document = docx.Document()
	_set_fonts(document)
	document.core_properties.title = title
	document.core_properties.author = ""
	document.add_heading(title, level=0)
	_add_body(document, _body_lines(title, content))
	document.sections[0].footer.paragraphs[0].text = clean(footer)
	buffer = io.BytesIO()
	document.save(buffer)
	return buffer.getvalue()


def _sheet_name(name: str, taken: set[str]) -> str:
	base = _UNSAFE_IN_SHEET.sub(" ", clean(name)).strip(" '")[:SHEET_NAME_MAX_CHARS] or "Sheet"
	result, number = base, 2
	while result.casefold() in taken:
		suffix = f" ({number})"
		result, number = base[: SHEET_NAME_MAX_CHARS - len(suffix)] + suffix, number + 1
	taken.add(result.casefold())
	return result


def _write_cell(sheet, row: int, column: int, value):
	cell = sheet.cell(row=row, column=column)
	if isinstance(value, str):
		cell.value = clean(value)
		cell.data_type = "s"  # a text that starts with "=" stays text, never a formula
	else:
		cell.value = value
	return cell


def build_xlsx(sheets: list[dict]) -> bytes:
	"""`sheets`: `{name, columns, rows}` each; a row has at most as many cells as there are columns."""
	book = openpyxl.Workbook()
	book.remove(book.active)
	taken: set[str] = set()
	for data in sheets:
		sheet = book.create_sheet(_sheet_name(data["name"], taken))
		for column, label in enumerate(data["columns"], start=1):
			cell = _write_cell(sheet, 1, column, label)
			cell.font = Font(name=FONT, bold=True, color="FFFFFF")
			cell.fill = PatternFill("solid", fgColor=HEADING_COLOR)
			longest = max(
				len(str(v)) for v in (label, *(r[column - 1] for r in data["rows"] if len(r) >= column))
			)
			sheet.column_dimensions[get_column_letter(column)].width = min(
				max(longest + 2, COLUMN_WIDTH_MIN), COLUMN_WIDTH_MAX
			)
		for number, row in enumerate(data["rows"], start=2):
			for column, value in enumerate(row, start=1):
				cell = _write_cell(sheet, number, column, value)
				cell.font = Font(name=FONT)
				cell.alignment = Alignment(vertical="top", wrap_text=isinstance(value, str))
		sheet.freeze_panes = "A2"
		if data["rows"]:
			sheet.auto_filter.ref = sheet.dimensions
	buffer = io.BytesIO()
	book.save(buffer)
	return buffer.getvalue()
