"""CHG-030: KPI 5 (a Task within 3 days) is gone; its target leaves the stored JSON.

ERP AI Setting refuses a KPI it does not know, so a site that kept the old target could no longer save the form. The
other targets stay as the admin wrote them; JSON that cannot be read is left for the form to report. Running it again
changes nothing.
"""

import json

import frappe

from erp_ai.constants import SETTING_DOCTYPE

DROPPED_KPI = "c_task_in_3_days_pct"


def execute():
	try:
		targets = json.loads(frappe.db.get_single_value(SETTING_DOCTYPE, "kpi_targets", cache=False) or "")
	except ValueError:
		return
	if not isinstance(targets, dict) or DROPPED_KPI not in targets:
		return
	del targets[DROPPED_KPI]
	stored = json.dumps(targets, ensure_ascii=False, indent=2)
	frappe.db.set_single_value(SETTING_DOCTYPE, "kpi_targets", stored, update_modified=False)
