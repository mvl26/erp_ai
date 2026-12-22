"""How right the bot's classification was, ticket by ticket (AC-19, D-9): the one measure of the ERP AI Accuracy report
and the monthly summary (ADR-047 QĐ 6).

A ticket counts once, by its first `classify` row with a category.
"""

import json
from datetime import datetime

import frappe
from frappe.utils import get_datetime

from erp_ai.constants import CATEGORIES, CLASSIFICATION_FIELDS, LOG_DOCTYPE


def parse_labels(raw) -> dict:
	try:
		parsed = json.loads(raw or "")
	except ValueError:
		return {}
	return parsed if isinstance(parsed, dict) else {}


def label_outcome(prediction, fields=CLASSIFICATION_FIELDS) -> tuple[bool, bool]:
	"""(labeled, correct) of one ticket's first successful `classify` row (AC-19, D-9).

	The label of each field in `fields` is `created_labels[field]` when set, else
	`human_corrected_to[field]` when set, else there is none. Only fields with a label and a non-empty
	`predicted_<field>` are compared (a D/E ticket whose group the bot left empty is not wrong for it).
	No field to compare → not labeled; otherwise correct when every compared field is equal.
	"""
	created = parse_labels(prediction.created_labels)
	corrected = parse_labels(prediction.human_corrected_to)
	compared = []
	for field in fields:
		predicted = prediction.get(f"predicted_{field}")
		label = created.get(field) or corrected.get(field)
		if predicted and label:
			compared.append(predicted == label)
	return bool(compared), bool(compared) and all(compared)


def fetch_classify_rows(end: datetime) -> list:
	"""Every `classify` row with a ticket created before `end`, oldest first."""
	log = frappe.qb.DocType(LOG_DOCTYPE)
	return (
		frappe.qb.from_(log)
		.select(
			log.ticket,
			log.predicted_category,
			log.predicted_confidence_pct,
			log.creation,
			log.created_labels,
			log.human_corrected_to,
			log.predicted_ticket_type,
			log.predicted_agent_group,
			log.predicted_priority,
			log.lessons_used,
		)
		.where(log.entry_type == "classify")
		# NULL != "" is not true, so this also drops rows whose ticket is NULL.
		.where(log.ticket != "")
		.where(log.creation < end)
		.orderby(log.creation)
		.orderby(log.name)
		.run(as_dict=True)
	)


def first_predictions(rows: list, start: datetime) -> list:
	"""The first row with a predicted category of each ticket, when it was created at or after `start`."""
	return [row for row in first_successes(rows) if get_datetime(row.creation) >= start]


def first_successes(rows: list) -> list:
	"""The first row with a predicted category A-F of each ticket (`rows` oldest first)."""
	first = {}
	for row in rows:
		if row.predicted_category in CATEGORIES:
			first.setdefault(row.ticket, row)
	return list(first.values())


def lesson_names(row) -> list[str]:
	"""The lessons the step of a log row was sent (`lessons_used`)."""
	try:
		names = json.loads(row.lessons_used or "[]")
	except ValueError:
		return []
	return [name for name in names if isinstance(name, str)] if isinstance(names, list) else []
