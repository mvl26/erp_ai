"""CHG-024: erp_ai in Vietnamese (the source), English and Japanese.

What a person sees follows their language; what the bot writes or reads does not (design 2, 3). The locale files
are checked against the strings the code marks today, the way `bench generate-pot-file --app erp_ai` finds them,
so a new string without its translations fails here.
"""

import os
import re
import unittest
from pathlib import Path
from unittest.mock import patch

import frappe
from babel.messages.jslexer import tokenize, unquote_string
from babel.messages.pofile import read_po
from frappe.gettext import translate as gettext
from frappe.gettext.extractors.javascript import extract_javascript
from frappe.tests.utils import FrappeTestCase
from helpdesk.test_utils import create_agent, make_ticket

from erp_ai import install, ticket_panel
from erp_ai.agent import bot_status, messages
from erp_ai.constants import AGENT_USER, BOT_REPLY_NOTIFICATION_TYPE
from erp_ai.test_utils import keep_agent_settings, set_agent_settings

# A letter only Vietnamese uses among the languages here (English, Japanese).
VIETNAMESE = re.compile(
	"[àáảãạăằắẳẵặâầấẩẫậđèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵ]", re.IGNORECASE
)
JAPANESE = re.compile("[\u3040-\u30ff\u4e00-\u9fff]")
APP = "erp_ai"
LOCALE_DIR = Path(frappe.get_app_path(APP, "locale"))
PANEL_SCRIPT = Path(frappe.get_app_path(APP, "public", "js", "agent_status_indicator.js"))
# Values the server sends and the script compares (an ERP AI Change Proposal status), not text it shows.
PANEL_SERVER_VALUES = {"Chờ duyệt", "Đã áp dụng"}


def marked_messages() -> set[tuple[str, str | None]]:
	"""(msgid, context) of every string erp_ai marks for translation, found as `generate_pot` finds them."""
	from babel.messages.extract import extract_from_dir

	app_path = frappe.get_pymodule_path(APP, "..")
	method_map = gettext.get_method_map(APP) + gettext.get_method_map("frappe")
	ignored = gettext._get_ignored_strings(APP)
	is_gitignored = gettext.get_is_gitignored_function_for_app(APP)

	def directory_filter(dirpath) -> bool:
		if is_gitignored(str(dirpath)):
			return False
		subdir = os.path.basename(dirpath)
		return not (subdir.startswith(".") or subdir.startswith("_"))

	found = set()
	for _file, _line, message, _comments, context in extract_from_dir(
		app_path, method_map, directory_filter=directory_filter, keywords=gettext.PYTHON_KEYWORDS
	):
		if message and (message, context) not in ignored:
			found.add((message, context))
	return found


def catalog(locale: str):
	path = LOCALE_DIR / f"{locale}.po"
	if not path.exists():
		return None
	with open(path, "rb") as handle:
		return read_po(handle, locale=locale)


def translation(po, message: str, context: str | None) -> str:
	entry = po.get(message, context=context) if po else None
	return (entry.string if entry else "") or ""


def has_vietnamese(text: str) -> bool:
	"""Vietnamese outside what a translation keeps as written: a tag people type (`[GẤP]`), a heading the prompt
	must contain (`**Nhận định:**`), code."""
	return bool(VIETNAMESE.search(re.sub(r"\[[^\]]*\]|\*\*[^*]*\*\*|`[^`]*`", "", text)))


class TestLocaleFiles(unittest.TestCase):
	"""Every marked string has its English and Japanese text; a string written in English has its Vietnamese."""

	@classmethod
	def setUpClass(cls):
		cls.messages = marked_messages()
		cls.po = {locale: catalog(locale) for locale in ("en", "ja", "vi")}

	def test_the_code_marks_strings(self):
		self.assertGreater(len(self.messages), 600)

	def test_every_marked_string_has_english_without_vietnamese(self):
		missing = sorted(
			message
			for message, context in self.messages
			if not translation(self.po["en"], message, context)
			or has_vietnamese(translation(self.po["en"], message, context))
		)
		self.assertEqual(missing, [])

	def test_every_marked_string_has_japanese(self):
		missing = sorted(
			message
			for message, context in self.messages
			if not translation(self.po["ja"], message, context)
			or has_vietnamese(translation(self.po["ja"], message, context))
		)
		self.assertEqual(missing, [])

	def test_every_string_written_in_english_has_vietnamese(self):
		missing = sorted(
			message
			for message, context in self.messages
			if not VIETNAMESE.search(message)
			and re.search("[A-Za-z]", message)
			and not translation(self.po["vi"], message, context)
		)
		self.assertEqual(missing, [])

	def test_translations_keep_the_placeholders(self):
		broken = []
		for locale, po in self.po.items():
			for entry in po or ():
				if entry.id and entry.string:
					if gettext._placeholder_fields(entry.id) != gettext._placeholder_fields(entry.string):
						broken.append((locale, entry.id, entry.string))
		self.assertEqual(broken, [])


class TestPanelScriptTexts(unittest.TestCase):
	"""The panel and the Miyano bot run before Helpdesk has loaded its translations, so they translate a text
	when they show it, never when the script starts."""

	@classmethod
	def setUpClass(cls):
		cls.script = PANEL_SCRIPT.read_text(encoding="utf-8")

	def test_every_vietnamese_text_is_marked(self):
		marked = {entry[2] for entry in extract_javascript(self.script)}
		literals = {
			unquote_string(token.value)
			for token in tokenize(self.script)
			if token.type == "string" and VIETNAMESE.search(token.value)
		}
		self.assertEqual(sorted(literals - marked - PANEL_SERVER_VALUES), [])

	def test_a_text_constant_is_translated_when_used(self):
		eager = [
			name
			for name, value in re.findall(r"const (\w+) =\s*([^;]*?(?<![\w.])__\()", self.script)
			if not re.fullmatch(r"\(\)\s*=>\s*__\(", value.strip())
		]
		self.assertEqual(eager, [])


class TestPanelFollowsTheReader(FrappeTestCase):
	"""What the panel's server sends: refusals, the bot's status line and the field labels, in the reader's
	language."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		# What `bench build` does for the app; one locale at a time (the pool `compile_translations` starts
		# needs a main module).
		for locale in gettext.get_locales(APP):
			gettext._compile_translation(APP, locale, force=True)
		frappe.translate.clear_cache()

	def setUp(self):
		self.addCleanup(frappe.db.rollback)
		self.addCleanup(setattr, frappe.local, "lang", "en")
		self.addCleanup(frappe.set_user, "Administrator")

	def _refusal(self, lang: str) -> str:
		frappe.local.lang = lang
		frappe.set_user("Guest")
		try:
			with self.assertRaises(frappe.PermissionError) as raised:
				ticket_panel.get_panel_data(ticket="CHG-024")
		finally:
			frappe.set_user("Administrator")
		return str(raised.exception)

	def test_refusal_in_the_reader_language(self):
		self.assertEqual(self._refusal("vi"), "Bạn không có quyền xem khu vực này của phiếu.")
		english = self._refusal("en")
		self.assertTrue(english)
		self.assertIsNone(VIETNAMESE.search(english))
		self.assertRegex(self._refusal("ja"), JAPANESE)

	def test_status_line_in_the_reader_language(self):
		# The bot is off, so the new ticket's line is "Không chạy: bot đang tắt": a sentence and a reason.
		keep_agent_settings(self)
		set_agent_settings(enabled=0)
		ticket = make_ticket(subject="CHG-024 status line").name
		texts = {}
		for lang in ("vi", "en", "ja"):
			frappe.local.lang = lang
			texts[lang] = bot_status.panel_status(ticket, [])["text"]
		self.assertRegex(texts["vi"], VIETNAMESE)
		self.assertTrue(texts["en"])
		self.assertIsNone(VIETNAMESE.search(texts["en"]))
		self.assertRegex(texts["ja"], JAPANESE)

	def test_field_labels_in_the_reader_language(self):
		ticket = make_ticket(subject="CHG-024 labels").name
		labels = {}
		for lang in ("vi", "ja"):
			frappe.local.lang = lang
			labels[lang] = [
				field["label"] for field in ticket_panel.get_panel_data(ticket=ticket)["ai_fields"]
			]
		self.assertIn("Loại", labels["vi"])
		self.assertEqual([label for label in labels["ja"] if VIETNAMESE.search(label)], [])


class TestBotSaysVietnamese(FrappeTestCase):
	"""What the bot writes is content and stays as written, whatever language its run has (design 3)."""

	def setUp(self):
		self.addCleanup(frappe.db.rollback)
		self.addCleanup(frappe.set_user, "Administrator")
		keep_agent_settings(self)
		# A person's message must not start a real bot run here.
		set_agent_settings(enabled=0)
		install._ensure_bot_reply_notification_type()
		self.talker = "chg024-talker@example.com"
		create_agent(self.talker)
		self.ticket = make_ticket(subject="CHG-024 notice").name

	def _say(self, user, text):
		frappe.set_user(user)
		try:
			return messages.add_message(self.ticket, text, trusted=True)
		finally:
			frappe.set_user("Administrator")

	def test_notice_subject_stays_vietnamese_whatever_language_the_bot_runs_in(self):
		# The subject quotes what the bot said; a translation for the bot's language must not change it.
		english = {"Bot Miyano trả lời trong phiếu #{0}: {1}": "Bot Miyano replied in ticket #{0}: {1}"}
		self._say(self.talker, "Bot ơi, kiểm tra giúp")
		with patch("frappe.translate.get_all_translations", return_value=english):
			reply = self._say(AGENT_USER, "Đã nhận, đang kiểm tra.")
		subject = frappe.db.get_value(
			"Notification Log",
			{"for_user": self.talker, "type": BOT_REPLY_NOTIFICATION_TYPE, "source_name": reply},
			"subject",
		)
		self.assertEqual(subject, f"Bot Miyano trả lời trong phiếu #{self.ticket}: Đã nhận, đang kiểm tra.")
