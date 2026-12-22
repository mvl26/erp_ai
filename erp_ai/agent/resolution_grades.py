"""FEAT-008 batch 2: a person's grade of the bot's "Hướng xử lý" (`ai_resolution_hint`) once the ticket is done.

The only writer of ERP AI Resolution Grade, one row per ticket. Grading is asked, never required: no status change
waits for it. A row keeps the hint it graded; once the bot writes another hint the ticket counts as not graded.
A `Sai` grade becomes a lesson, and stops being one when the person takes it back.
"""

from datetime import datetime

import frappe
from frappe import N_, _
from frappe.utils import format_datetime, now_datetime

from erp_ai.agent import authority, lessons, policy, site_facts
from erp_ai.agent.knowledge import plain_text
from erp_ai.agent.redact import redact_secrets
from erp_ai.constants import AGENT_USER, GRADE_DOCTYPE, GRADE_RIGHT, GRADE_WRONG, GRADES

HINT_FIELD = "ai_resolution_hint"
STATUS_CATEGORY_DONE = "Resolved"  # Helpdesk's category of both Resolved and Closed
NOTE_MAX = 500
NOT_GRADABLE = N_("Chỉ chấm được khi phiếu đã xong và có hướng xử lý của bot.")
BAD_GRADE = N_("Kết quả chấm không hợp lệ.")
NOTE_REQUIRED = N_("Hãy ghi cách xử lý đúng khi chấm Một phần hoặc Sai.")
NOTE_TOO_LONG = N_("Cách xử lý đúng dài quá {0} ký tự.")


def _clean(text) -> str:
	"""Plain text on one line, secrets masked."""
	return " ".join(redact_secrets(text or "").split())


def _gradable_hint(ticket: str, *, lock: bool = False) -> str:
	"""The hint to grade as clean text; "" when the ticket is not done or the bot left no hint."""
	row = frappe.db.get_value(
		policy.TICKET_DOCTYPE, ticket, ["status_category", HINT_FIELD], as_dict=True, for_update=lock
	)
	if not row or row.status_category != STATUS_CATEGORY_DONE:
		return ""
	return _clean(plain_text(row[HINT_FIELD]))


def can_grade(user: str, ticket: str) -> bool:
	"""Who handled the ticket (assigned to it, by anyone, also once that assignment is closed) or may order the bot."""
	if not user or user in (AGENT_USER, "Guest"):
		return False
	return authority.is_instruction(user, ticket) or any(
		row.allocated_to == user for row in site_facts.ticket_assignments(ticket)
	)


def panel_view(ticket: str, user: str) -> dict | None:
	"""What the panel shows of the grade, or None while there is nothing to grade. `grade` is the stored value and
	`grade_text` its translation; every value but `can_grade` is None while the current hint has no grade."""
	hint = _gradable_hint(ticket)
	if not hint:
		return None
	row = frappe.db.get_value(
		GRADE_DOCTYPE, {"ticket": ticket}, ["grade", "note", "hint", "graded_by", "graded_at"], as_dict=True
	)
	if not row or row.hint != hint:
		row = frappe._dict()
	return {
		"can_grade": can_grade(user, ticket),
		"grade": row.grade,
		"grade_text": _(row.grade) if row.grade else None,
		"note": row.note or None,
		"graded_by": row.graded_by,
		"graded_at": format_datetime(row.graded_at) if row.graded_at else None,
	}


def grade(ticket: str, value, note) -> dict:
	"""Store the session user's grade of the ticket's current hint; the caller has checked `can_grade`.

	Returns {"grade"}. Raises ValidationError, writing nothing: an unknown grade, a note that is no text, too long,
	or missing for `Một phần` / `Sai`, or a ticket with nothing to grade. A lesson that fails never fails the grade.
	"""
	if not isinstance(value, str) or value not in GRADES or not isinstance(note, str):
		frappe.throw(_(BAD_GRADE), frappe.ValidationError)
	note = note.strip()
	if len(note) > NOTE_MAX:
		frappe.throw(_(NOTE_TOO_LONG).format(NOTE_MAX), frappe.ValidationError)
	if value != GRADE_RIGHT and not note:
		frappe.throw(_(NOTE_REQUIRED), frappe.ValidationError)
	# The ticket's lock makes two graders of one ticket wait for each other.
	hint = _gradable_hint(ticket, lock=True)
	if not hint:
		frappe.throw(_(NOT_GRADABLE), frappe.ValidationError)
	note = _clean(note)
	existing = frappe.db.get_value(GRADE_DOCTYPE, {"ticket": ticket}, "name")
	doc = (
		frappe.get_doc(GRADE_DOCTYPE, existing)
		if existing
		else frappe.get_doc({"doctype": GRADE_DOCTYPE, "ticket": ticket})
	)
	doc.update(
		{
			"grade": value,
			"note": note,
			"hint": hint,
			"graded_by": frappe.session.user,
			"graded_at": now_datetime(),
		}
	)
	doc.flags.erp_ai_grade_store = True
	doc.save(ignore_permissions=True)
	if value == GRADE_WRONG:
		lessons.safely(lessons.record_wrong_hint, ticket, hint, note)
	else:
		lessons.safely(lessons.retire_wrong_hint, ticket)
	return {"grade": value}


def done_tickets(start: datetime, end: datetime) -> dict[str, str | None]:
	"""Every done ticket with a hint created in `[start, end)` -> the grade of its current hint, None without one."""
	tickets = frappe.get_all(
		policy.TICKET_DOCTYPE,
		filters=[
			["creation", ">=", start],
			["creation", "<", end],
			["status_category", "=", STATUS_CATEGORY_DONE],
			[HINT_FIELD, "is", "set"],
		],
		fields=["name", HINT_FIELD],
		order_by="creation, name",
	)
	hints = {row.name: hint for row in tickets if (hint := _clean(plain_text(row[HINT_FIELD])))}
	grades = {
		row.ticket: row.grade
		for row in frappe.get_all(
			GRADE_DOCTYPE,
			filters={"ticket": ("in", list(hints) or [""])},
			fields=["ticket", "grade", "hint"],
		)
		if row.hint == hints[row.ticket]
	}
	return {name: grades.get(name) for name in hints}


def forget_ticket(ticket: str) -> None:
	"""The grade of a deleted ticket goes with it: it quotes the ticket."""
	frappe.db.delete(GRADE_DOCTYPE, {"ticket": ticket})
