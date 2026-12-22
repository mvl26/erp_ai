import csv
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.translate import get_translations_from_apps

from erp_ai.patches import chg027_ja_seed_follows_miyano_erp as follow_patch

APP_DIR = Path(__file__).resolve().parent.parent
PATCHES_TXT = APP_DIR / "patches.txt"
SEED_FILE = APP_DIR / "core_translations" / "ja.csv"
PATCH_LINE = "erp_ai.patches.chg027_ja_seed_follows_miyano_erp"
EARLIER_PATCH_LINE = "erp_ai.patches.chg026_ja_keep_frappe_terms"
TRANSLATION = "Translation"
# The app whose Japanese the seed follows (user's decision, 2026-12-22).
STANDARD_APP = "miyano_erp"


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


class TestJapaneseSeedFollowsMiyanoErp(FrappeTestCase):
	"""CHG-027: each row of the Japanese seed of CHG-024 that miyano_erp translates holds miyano_erp's text, and a
	site that got the text the seed held before gets the new one."""

	def setUp(self):
		frappe.db.rollback()
		commit_guard = patch.object(frappe.db, "commit", side_effect=AssertionError("test must not commit"))
		commit_guard.start()
		self.addCleanup(commit_guard.stop)
		# Translation caches its merged dictionary per language in Redis; drop what the rolled-back rows built.
		self.addCleanup(frappe.translate.clear_cache)
		self.addCleanup(frappe.db.rollback)
		frappe.db.delete(
			TRANSLATION, {"language": "ja", "source_text": ("in", ("Material Request", "Workspace"))}
		)

	def test_the_seed_holds_the_japanese_of_miyano_erp(self):
		if STANDARD_APP not in frappe.get_installed_apps():
			self.skipTest(f"{STANDARD_APP} is not installed")
		standard = get_translations_from_apps("ja", [STANDARD_APP])
		differ = {
			source: (translated, standard[source])
			for source, translated in seed_rows().items()
			if source in standard and standard[source] != translated
		}
		self.assertEqual(differ, {})

	def test_the_patch_writes_what_the_seed_now_holds(self):
		rows = seed_rows()
		for source, (before, now) in follow_patch.CHANGED.items():
			self.assertNotEqual(before, now, source)
			self.assertEqual(rows[source], now, source)

	def test_a_record_with_the_text_the_seed_held_gets_the_new_one(self):
		add_japanese("Material Request", "資材要求")
		add_japanese("Workspace", "Workspace")
		follow_patch.execute()
		self.assertEqual(japanese_rows("Material Request"), ["購買依頼"])
		self.assertEqual(seen_in_japanese("Workspace"), "ワークスペース")

	def test_a_record_a_person_changed_is_kept(self):
		add_japanese("Material Request", "資材の依頼")
		follow_patch.execute()
		self.assertEqual(japanese_rows("Material Request"), ["資材の依頼"])

	def test_a_record_for_the_source_in_another_case_is_kept(self):
		add_japanese("material request", "資材要求")
		follow_patch.execute()
		self.assertEqual(japanese_texts_exactly("material request"), ["資材要求"])

	def test_a_record_whose_text_differs_only_in_case_is_kept(self):
		add_japanese("Workspace", "workspace")
		follow_patch.execute()
		self.assertEqual(japanese_texts_exactly("Workspace"), ["workspace"])

	def test_patch_listed_once_after_chg026(self):
		lines = post_model_sync_lines()
		self.assertEqual(lines.count(PATCH_LINE), 1)
		self.assertGreater(lines.index(PATCH_LINE), lines.index(EARLIER_PATCH_LINE))
