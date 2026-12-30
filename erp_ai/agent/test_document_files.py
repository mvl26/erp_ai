"""CHG-029: the files `document_files` builds, read back with the libraries that open them."""

import io
import unittest

import docx
import openpyxl

from erp_ai.agent import document_files

MARKDOWN = """# Hướng dẫn in hóa đơn

Mở **Sales Invoice** rồi bấm `Print`.

## Các bước

1. Chọn hóa đơn
2. Bấm in
- Kiểm tra giấy

| Mã | Số lượng |
|---|---|
| VT-01 | 5 |
| VT-02 |

```
bench version
# không phải tiêu đề
```
"""


class TestDocx(unittest.TestCase):
	def setUp(self):
		data = document_files.build_docx("Hướng dẫn in hóa đơn", MARKDOWN, "Phiếu #12")
		self.doc = docx.Document(io.BytesIO(data))
		self.texts = [(p.style.name, p.text) for p in self.doc.paragraphs]

	def test_title_once_then_headings(self):
		self.assertEqual(self.texts[0], ("Title", "Hướng dẫn in hóa đơn"))
		self.assertEqual(sum(text == "Hướng dẫn in hóa đơn" for _style, text in self.texts), 1)
		self.assertIn(("Heading 2", "Các bước"), self.texts)

	def test_inline_marks_become_runs(self):
		para = next(p for p in self.doc.paragraphs if p.text == "Mở Sales Invoice rồi bấm Print.")
		self.assertEqual([r.text for r in para.runs if r.bold], ["Sales Invoice"])

	def test_lists_keep_their_numbers(self):
		texts = [text for _style, text in self.texts]
		self.assertIn("1.\tChọn hóa đơn", texts)
		self.assertIn("2.\tBấm in", texts)
		self.assertIn(("List Bullet", "Kiểm tra giấy"), self.texts)

	def test_table_short_row_is_padded(self):
		rows = [[cell.text for cell in row.cells] for row in self.doc.tables[0].rows]
		self.assertEqual(rows, [["Mã", "Số lượng"], ["VT-01", "5"], ["VT-02", ""]])

	def test_code_is_not_parsed(self):
		self.assertTrue(any("# không phải tiêu đề" in text for _style, text in self.texts))

	def test_footer_names_the_source(self):
		self.assertEqual(self.doc.sections[0].footer.paragraphs[0].text, "Phiếu #12")

	def test_control_characters_do_not_break_the_file(self):
		data = document_files.build_docx("T\x00itle", "a\x0bb \x1f c", "")
		self.assertEqual(docx.Document(io.BytesIO(data)).paragraphs[0].text, "Title")


class TestMarkdown(unittest.TestCase):
	def test_title_is_added_once(self):
		self.assertEqual(document_files.build_md("Tên", "Nội dung").decode(), "# Tên\n\nNội dung\n")
		self.assertEqual(document_files.build_md("Tên", "# Tên\n\nNội dung").decode(), "# Tên\n\nNội dung\n")


class TestXlsx(unittest.TestCase):
	def _book(self, sheets):
		return openpyxl.load_workbook(io.BytesIO(document_files.build_xlsx(sheets)))

	def test_cells_keep_their_types(self):
		book = self._book([{"name": "Tồn", "columns": ["Mã", "SL"], "rows": [["VT-01", 5], ["VT-02", None]]}])
		rows = [list(row) for row in book["Tồn"].iter_rows(values_only=True)]
		self.assertEqual(rows, [["Mã", "SL"], ["VT-01", 5], ["VT-02", None]])

	def test_text_is_never_a_formula(self):
		sheet = self._book([{"name": "A", "columns": ["=1+1"], "rows": [['=HYPERLINK("http://x")']]}])["A"]
		self.assertEqual([sheet["A1"].data_type, sheet["A2"].data_type], ["s", "s"])

	def test_sheet_names_are_made_valid_and_unique(self):
		sheets = [{"name": name, "columns": ["c"], "rows": []} for name in ("a/b", "A?B", "x" * 40, "")]
		names = self._book(sheets).sheetnames
		self.assertEqual(len({name.lower() for name in names}), 4)
		self.assertTrue(all(0 < len(name) <= 31 for name in names))


class TestFileName(unittest.TestCase):
	def test_unsafe_characters_go(self):
		self.assertEqual(document_files.file_name('../Báo cáo: "Q4"/#1%?', "docx"), "Báo cáo Q4 1.docx")

	def test_empty_name_gets_a_default(self):
		self.assertEqual(document_files.file_name("///", "md"), "tai-lieu.md")
