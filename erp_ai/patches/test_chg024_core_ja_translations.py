from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from erp_ai import install
from erp_ai.patches import chg024_core_ja_translations as seed_patch

PATCHES_TXT = Path(__file__).resolve().parent.parent / "patches.txt"
PATCH_LINE = "erp_ai.patches.chg024_core_ja_translations"
TRANSLATION = "Translation"


def post_model_sync_lines() -> list[str]:
	lines = [line.strip() for line in PATCHES_TXT.read_text(encoding="utf-8").splitlines()]
	section = lines[lines.index("[post_model_sync]") + 1 :]
	return [line for line in section if line and not line.startswith("#")]


def japanese_rows(source: str) -> list[str]:
	return frappe.get_all(
		TRANSLATION, filters={"language": "ja", "source_text": source}, pluck="translated_text"
	)


class TestCoreJapaneseTranslations(FrappeTestCase):
	"""CHG-024 design 6: a site gets the Japanese of the core labels people see most once, as Translation
	records it then owns."""

	def setUp(self):
		frappe.db.rollback()
		commit_guard = patch.object(frappe.db, "commit", side_effect=AssertionError("test must not commit"))
		commit_guard.start()
		self.addCleanup(commit_guard.stop)
		# Translation caches its merged dictionary per language in Redis; drop what the rolled-back rows built.
		self.addCleanup(frappe.translate.clear_cache)
		self.addCleanup(frappe.db.rollback)
		frappe.db.delete(TRANSLATION, {"language": "ja", "source_text": ("in", ("Save", "Status"))})

	def test_a_japanese_reader_sees_core_labels_in_japanese(self):
		seed_patch.execute()
		self.assertEqual(frappe._("Save", lang="ja"), "保存")
		self.assertEqual(frappe._("Status", lang="ja"), "ステータス")

	def test_a_translation_the_site_has_is_kept(self):
		frappe.get_doc(
			{"doctype": TRANSLATION, "language": "ja", "source_text": "Save", "translated_text": "セーブ"}
		).insert(ignore_permissions=True)
		seed_patch.execute()
		self.assertEqual(japanese_rows("Save"), ["セーブ"])

	def test_second_execute_adds_nothing(self):
		seed_patch.execute()
		count = frappe.db.count(TRANSLATION, {"language": "ja"})
		seed_patch.execute()
		self.assertEqual(frappe.db.count(TRANSLATION, {"language": "ja"}), count)
		self.assertEqual(japanese_rows("Save"), ["保存"])

	def test_a_new_site_gets_them_from_the_seed(self):
		with (
			patch.object(install, "_ensure_default_settings"),
			patch.object(install, "_ensure_ticket_types_and_teams"),
			patch.object(install, "_seed_core_translations") as seed,
		):
			install.seed_once()
		seed.assert_called_once_with()

	def test_patch_listed_once_after_model_sync(self):
		self.assertEqual(post_model_sync_lines().count(PATCH_LINE), 1)
