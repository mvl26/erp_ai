import json
from pathlib import Path

import frappe
from frappe.tests.utils import FrappeTestCase

from erp_ai.constants import SETTING_DOCTYPE
from erp_ai.erp_ai_agent.doctype.erp_ai_setting.erp_ai_setting import kpi_targets_error
from erp_ai.patches import chg030_kpi_targets_without_task as patch
from erp_ai.test_utils import keep_agent_settings

PATCHES_TXT = Path(__file__).resolve().parent.parent / "patches.txt"
KEPT = {
	"first_response_minutes": {"gd2": 12, "gd4": 5},
	"complete_fields_pct": {"gd2": 100, "gd4": 100},
	"closed_without_human_pct": {"gd2": 10, "gd4": 30},
	"b_resolution_hours": {"gd2": 4, "gd4": 1},
	"stale_over_5_days": {"gd2": 10, "gd4": 4},
}


class TestKpiTargetsWithoutTask(FrappeTestCase):
	"""CHG-030: KPI 5 is gone, so the targets a site stored with it would make the next save of the form fail."""

	def setUp(self):
		self.addCleanup(frappe.db.rollback)
		keep_agent_settings(self)

	def _run(self, stored):
		frappe.db.set_single_value(SETTING_DOCTYPE, "kpi_targets", stored)
		patch.execute()
		return frappe.db.get_single_value(SETTING_DOCTYPE, "kpi_targets", cache=False)

	def test_listed_after_model_sync(self):
		text = PATCHES_TXT.read_text(encoding="utf-8").split("[post_model_sync]")[1]
		self.assertIn("erp_ai.patches.chg030_kpi_targets_without_task", text.splitlines())

	def test_only_the_task_target_is_dropped(self):
		after = self._run(json.dumps({**KEPT, "c_task_in_3_days_pct": {"gd2": 80, "gd4": 100}}))
		self.assertEqual(json.loads(after), KEPT)
		self.assertIsNone(kpi_targets_error(after))
		self.assertEqual(self._run(after), after)

	def test_unreadable_targets_stay(self):
		for stored in ("", "không phải json", "[1]"):
			with self.subTest(stored=stored):
				self.assertEqual(self._run(stored) or "", stored)
