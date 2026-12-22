"""FEAT-008 batch 2, AC-7: what the lesson-draft job reads of a done ticket, and the lesson text of the model's reply.

The job itself is `runner.draft_lesson` (the one model call) and the row is `lessons.record_resolved_ticket`. The
user's choice (2026-12-22): the draft is made from everything said on the ticket as soon as it is done, so it may rest
on the bot's own "Hướng xử lý" that nobody checked; such a lesson starts with `UNVERIFIED_MARK` for its approver.
"""

from dataclasses import dataclass

import frappe
from frappe.utils import get_datetime

from erp_ai.agent import authority, lessons, lifecycle, messages, policy, resolution_grades
from erp_ai.agent.classification import _load_json_object
from erp_ai.agent.knowledge import plain_text
from erp_ai.agent.prompts import build_lesson_draft_request
from erp_ai.constants import (
	AGENT_USER,
	LEVELS,
	LOG_DOCTYPE,
	SKIP_AGENT_DISABLED,
	SKIP_LEVEL_L0,
	SKIP_NOT_SENDABLE,
	TRIGGER_LESSON_DRAFT,
)

SKIP_OFF = "lesson_draft_off"
SKIP_OVER_BUDGET = "over_budget"
SKIP_NOT_CLOSED = "not_closed"
SKIP_DRAFTED = "lesson_drafted"
SKIP_NO_CONTENT = "no_resolution_content"
# The stop reasons of a call that gave no reply: the next close of the ticket tries again.
FAILED_STOPS = ("gateway_error", "time_budget")

WHO_REQUESTER = "người tạo phiếu"
WHO_HANDLER = "người xử lý"
WHO_BOT = "bot"
HINT_UNVERIFIED = "chưa ai xác nhận"
UNVERIFIED_MARK = "Cách xử lý do bot nêu, trên phiếu không có người xác nhận."
CAUSE_UNKNOWN = "chưa rõ"
SYMPTOM_MAX, CAUSE_MAX, RESOLUTION_MAX = 200, 300, 580  # with the labels and the mark: at most lessons.TEXT_MAX


@dataclass(frozen=True)
class Source:
	"""What was said about the resolution. `by_people`: a person other than the bot said some of it."""

	request: dict
	has_content: bool
	by_people: bool


@dataclass(frozen=True)
class Draft:
	"""A readable reply. `found` False: the model saw nothing to learn, and the two texts are empty."""

	found: bool
	symptom: str = ""
	text: str = ""


def drafted_before(ticket: str) -> bool:
	"""The ticket has had its one draft: a lesson, or a call the model answered (AC-7 "đóng lần hai", NFR-2)."""
	return lessons.has_resolved_lesson(ticket) or bool(
		frappe.db.exists(
			LOG_DOCTYPE,
			{
				"ticket": ticket,
				"trigger": TRIGGER_LESSON_DRAFT,
				"entry_type": "reason",
				"stop_reason": ("not in", FAILED_STOPS),
			},
		)
	)


def skip_reason(ticket: str, settings) -> str | None:
	"""Why the job must not call the model for `ticket`, or None; every condition is read again at run time."""
	if not settings.enabled:
		return SKIP_AGENT_DISABLED
	if not policy.lesson_draft_enabled():
		return SKIP_OFF
	if refusal := policy.send_refusal(ticket):
		return f"{SKIP_NOT_SENDABLE}:{refusal}"
	over_budget = policy.is_over_budget(settings)
	if policy.effective_level(settings, over_budget=over_budget) == LEVELS[0]:
		return SKIP_LEVEL_L0
	if over_budget:  # a draft nobody asked for is the first spending to stop
		return SKIP_OVER_BUDGET
	category = frappe.db.get_value(policy.TICKET_DOCTYPE, ticket, "status_category")
	if category != lifecycle.RESOLVED_CATEGORY:
		return SKIP_NOT_CLOSED
	if drafted_before(ticket):
		return SKIP_DRAFTED
	return None


def _line(text) -> str:
	return " ".join(plain_text(text or "").split())


def _emails(ticket: str) -> list[dict]:
	return frappe.get_all(
		"Communication",
		filters={
			"reference_doctype": policy.TICKET_DOCTYPE,
			"reference_name": ticket,
			"communication_type": "Communication",
		},
		fields=["owner", "creation", "content", "sent_or_received"],
		order_by="creation desc, name desc",
		limit=messages.MAX_COMMENTS,
	)


def read_source(ticket: str) -> Source:
	"""Everything said on the ticket, oldest first, each line with the part its writer has, never a name.

	The requester's emails are read but are no word on the resolution: Helpdesk stores the ticket's own description
	as one. A text said twice (an @ai comment and its copy in the conversation) counts once.
	"""
	row = frappe.db.get_value(
		policy.TICKET_DOCTYPE,
		ticket,
		["subject", "description", "owner", "raised_by", "resolution_details", resolution_grades.HINT_FIELD],
		as_dict=True,
	)
	requesters = {row.owner, row.raised_by}
	said, seen, by_people, by_bot = [], {_line(row.description)}, False, False
	entries = [
		*((email.creation, email.owner, email.content, email.sent_or_received) for email in _emails(ticket)),
		*(
			(item["creation"], item["author"], item["content"], None)
			for item in [*authority.fetch_ticket_comments(ticket), *messages.history(ticket)]
		),
	]
	for _creation, author, content, direction in sorted(entries, key=lambda entry: get_datetime(entry[0])):
		text = _line(content)
		if not text or text in seen:
			continue
		seen.add(text)
		if direction == "Received":
			said.append((WHO_REQUESTER, text))
			continue
		if author == AGENT_USER:
			by_bot = True
			said.append((WHO_BOT, text))
			continue
		by_people = True
		said.append((WHO_REQUESTER if author in requesters else WHO_HANDLER, text))

	details, hint = _line(row.resolution_details), _line(row[resolution_grades.HINT_FIELD])
	grade = (resolution_grades.panel_view(ticket, AGENT_USER) or {}) if hint else {}
	verdict = HINT_UNVERIFIED
	if grade.get("grade"):
		verdict = f"người chấm: {grade['grade']}"
		if grade.get("note"):
			verdict += f"; cách xử lý đúng: {_line(grade['note'])}"
	by_people = by_people or bool(details or grade.get("grade"))
	return Source(
		request=build_lesson_draft_request(
			row.subject,
			row.description,
			details=details,
			hint=hint,
			hint_verdict=verdict,
			said=said,
		),
		has_content=by_people or by_bot or bool(hint),
		by_people=by_people,
	)


def _part(data: dict, key: str, limit: int) -> str:
	value = data.get(key)
	return _line(value)[:limit].rstrip(" .") if isinstance(value, str) else ""


def parse_draft(text: str, *, by_people: bool) -> Draft | None:
	"""The lesson of the model's reply; None when it is not the asked JSON or has no symptom or no way to resolve.

	The mark is left out only when the model says a person confirmed the way and `by_people` agrees that one spoke.
	"""
	data = _load_json_object(text)
	if data is None or not isinstance(data.get("co_bai_hoc"), bool):
		return None
	if not data["co_bai_hoc"]:
		return Draft(found=False)
	symptom = _part(data, "trieu_chung", SYMPTOM_MAX)
	resolution = _part(data, "cach_xu_ly", RESOLUTION_MAX)
	if not symptom or not resolution:
		return None
	cause = _part(data, "nguyen_nhan", CAUSE_MAX) or CAUSE_UNKNOWN
	body = f"Nguyên nhân: {cause}. Cách xử lý: {resolution}."
	confirmed = by_people and data.get("nguoi_xac_nhan") is True
	return Draft(found=True, symptom=symptom, text=body if confirmed else f"{UNVERIFIED_MARK} {body}")
