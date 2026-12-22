import csv
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from erp_ai.patches import chg026_ja_keep_frappe_terms as terms_patch
from erp_ai.patches import chg027_ja_seed_follows_miyano_erp as later_patch

APP_DIR = Path(__file__).resolve().parent.parent
PATCHES_TXT = APP_DIR / "patches.txt"
SEED_FILE = APP_DIR / "core_translations" / "ja.csv"
PATCH_LINE = "erp_ai.patches.chg026_ja_keep_frappe_terms"
TRANSLATION = "Translation"
# Frappe terms and Google service names a Japanese reader sees in English (user's decision, 2026-12-22). The
# glossary agreed later that day translates Workspace, Kanban Board and Web Form again: CHG-027.
KEPT_TERMS = (
	"DocType",
	"Google Calendar",
	"Google Contacts",
	"Client Script",
)


def post_model_sync_lines() -> list[str]:
	lines = [line.strip() for line in PATCHES_TXT.read_text(encoding="utf-8").splitlines()]
	section = lines[lines.index("[post_model_sync]") + 1 :]
	return [line for line in section if line and not line.startswith("#")]


def seed_rows() -> dict[str, str]:
	with open(SEED_FILE, encoding="utf-8", newline="") as handle:
		return {row["source"]: row["translation"] for row in csv.DictReader(handle)}


def japanese_rows(source: str) -> list[str]:
	return frappe.get_all(
		TRANSLATION, filters={"language": "ja", "source_text": source}, pluck="translated_text"
	)


def japanese_texts_exactly(source: str) -> list[str]:
	"""Japanese texts of the records whose source is exactly `source`; MariaDB's collation ignores case."""
	rows = frappe.get_all(
		TRANSLATION,
		filters={"language": "ja", "source_text": source},
		fields=["source_text", "translated_text"],
	)
	return [row.translated_text for row in rows if row.source_text == source]


def seen_in_japanese(source: str) -> str:
	"""What a Japanese reader sees; a variable, not a literal, so the string is not extracted for translation."""
	return frappe._(source, lang="ja")


def add_japanese(source: str, translated: str) -> None:
	frappe.get_doc(
		{"doctype": TRANSLATION, "language": "ja", "source_text": source, "translated_text": translated}
	).insert(ignore_permissions=True)


class TestJapaneseKeepsFrappeTerms(FrappeTestCase):
	"""CHG-026: Frappe terms and Google service names stay in English in the Japanese seed of CHG-024, and a site
	that got the old seeded text gets the new one."""

	def setUp(self):
		frappe.db.rollback()
		commit_guard = patch.object(frappe.db, "commit", side_effect=AssertionError("test must not commit"))
		commit_guard.start()
		self.addCleanup(commit_guard.stop)
		# Translation caches its merged dictionary per language in Redis; drop what the rolled-back rows built.
		self.addCleanup(frappe.translate.clear_cache)
		self.addCleanup(frappe.db.rollback)
		frappe.db.delete(TRANSLATION, {"language": "ja", "source_text": ("in", ("Workspace", "Web Form"))})

	def test_the_seed_keeps_each_term_in_english(self):
		for source, translated in seed_rows().items():
			for term in KEPT_TERMS:
				if term.lower() in source.lower():
					self.assertIn(term, translated, source)

	def test_the_patch_writes_what_the_seed_now_holds(self):
		rows = seed_rows()
		for source, (_old, new) in terms_patch.CHANGED.items():
			if source in later_patch.CHANGED:  # CHG-027 moved it on; its own test checks the seed
				self.assertEqual(later_patch.CHANGED[source][0], new, source)
				continue
			self.assertEqual(rows[source], new, source)

	def test_a_record_with_the_old_seeded_text_gets_the_new_one(self):
		add_japanese("Workspace", "ワークスペース")
		add_japanese("Web Form", "Webフォーム")
		terms_patch.execute()
		self.assertEqual(japanese_rows("Workspace"), ["Workspace"])
		for source in ("Workspace", "Web Form"):
			self.assertEqual(seen_in_japanese(source), source)

	def test_a_record_a_person_changed_is_kept(self):
		add_japanese("Workspace", "作業スペース")
		terms_patch.execute()
		self.assertEqual(japanese_rows("Workspace"), ["作業スペース"])

	def test_a_record_for_the_source_in_another_case_is_kept(self):
		add_japanese("workspace", "ワークスペース")
		terms_patch.execute()
		self.assertEqual(japanese_texts_exactly("workspace"), ["ワークスペース"])

	def test_patch_listed_once_after_model_sync(self):
		self.assertEqual(post_model_sync_lines().count(PATCH_LINE), 1)
