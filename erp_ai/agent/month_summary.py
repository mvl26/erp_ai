"""FEAT-008 batch 2, AC-18 and AC-19 (ADR-047): what the bot got right and wrong in a month, and what to change.

On the 1st at 08:30 the job writes one `ERP AI Month Summary` (`SUM-<YYYY-MM>`) of the month before and 0..n
`ERP AI Improvement` rows waiting for a lesson approver. Everything is counted by code: no model call.

The user's choice (2026-12-22): an accepted "repeated mistake" becomes a lesson in use, not a change of the
classification prompt (no code reads the prompt override fields). This module is the only writer of both DocTypes.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from hashlib import sha256

import frappe
from frappe import N_, _
from frappe.utils import (
	add_months,
	escape_html,
	get_datetime,
	get_first_day,
	get_last_day,
	get_url,
	now_datetime,
)
from frappe.utils.file_lock import LockTimeoutError
from frappe.utils.synchronization import filelock

from erp_ai.agent import classify_outcomes, lessons, lifecycle, policy, resolution_grades
from erp_ai.agent.ops_data import monthly_cycle
from erp_ai.agent.redact import redact_secrets
from erp_ai.agent.text_lines import filled_lines
from erp_ai.constants import (
	AGENT_USER,
	CLASSIFICATION_FIELDS,
	GRADE_PARTIAL,
	GRADE_RIGHT,
	GRADE_WRONG,
	IMPROVEMENT_ADD,
	IMPROVEMENT_APPROVED,
	IMPROVEMENT_DISABLE,
	IMPROVEMENT_DOCTYPE,
	IMPROVEMENT_PENDING,
	IMPROVEMENT_REJECTED,
	IMPROVEMENT_STALE,
	LOGGER_NAME,
	SETTING_DOCTYPE,
	SUMMARY_DOCTYPE,
)

LOCK_NAME = "erp_ai_month_summary"
LOCK_TIMEOUT_S = 5
TITLE_FAILED = "erp_ai: tóm tắt tháng lỗi"
SUBJECT_FORMAT = "[erp_ai] Tóm tắt tháng {month}"
EVIDENCE_MAX = 20  # tickets listed on a proposal; `ticket_count` is always the full number
SUBJECT_MAX = 100
APPROVE, REJECT = "approve", "reject"
NOT_PENDING = N_("Đề xuất này đã được quyết: {0}")
BAD_ACTION = N_("Thao tác với đề xuất cải thiện không hợp lệ")
NO_RIGHT = N_("Chỉ người duyệt bài học quyết được đề xuất cải thiện")
RULE_NEEDED = N_("Cần nhập nội dung bài học")


@dataclass
class Proposal:
	kind: str
	key: str  # what it is about, the same in every month
	reason: str
	tickets: list[str]
	situation: str = ""
	lesson_text: str = ""
	lesson: str | None = None


@dataclass
class Month:
	"""The numbers of one month; `predictions` are the first classify rows of its tickets the bot may take."""

	values: dict
	predictions: list = field(default_factory=list)


def _bounds(start: date) -> tuple[datetime, datetime]:
	return (
		datetime.combine(start, datetime.min.time()),
		datetime.combine(add_months(start, 1), datetime.min.time()),
	)


def _accuracy(predictions: list) -> tuple[int, int, float | None]:
	outcomes = [classify_outcomes.label_outcome(row) for row in predictions]
	labeled = sum(is_labeled for is_labeled, _correct in outcomes)
	correct = sum(is_correct for _labeled, is_correct in outcomes)
	return labeled, correct, round(correct / labeled * 100, 2) if labeled else None


def _predictions(start: date) -> list:
	begin, end = _bounds(start)
	rows = classify_outcomes.first_predictions(classify_outcomes.fetch_classify_rows(end), begin)
	return [row for row in rows if policy.can_send_ticket(row.ticket)]


def read_month(start: date) -> Month:
	"""The month that starts on `start`, and the accuracy of the month before it. A ticket the bot must not take is in
	no number (NFR-1). An accuracy without a labeled ticket is None, never 0."""
	begin, end = _bounds(start)
	tickets = [
		row
		for row in frappe.get_all(
			policy.TICKET_DOCTYPE,
			filters=[["creation", ">=", begin], ["creation", "<", end]],
			fields=["name", "status_category"],
		)
		if policy.can_send_ticket(row.name)
	]
	names = {row.name for row in tickets}
	predictions = _predictions(start)
	labeled, correct, accuracy = _accuracy(predictions)
	_labeled, _correct, before = _accuracy(_predictions(add_months(start, -1)))
	grades = [
		grade for ticket, grade in resolution_grades.done_tickets(begin, end).items() if ticket in names
	]
	made = lessons.month_counts(begin, end)
	return Month(
		values={
			"ticket_count": len(tickets),
			"done_count": sum(row.status_category == lifecycle.RESOLVED_CATEGORY for row in tickets),
			"classified_count": len(predictions),
			"labeled_count": labeled,
			"correct_count": correct,
			"accuracy": _pct_text(accuracy),
			"accuracy_before": _pct_text(before),
			"hint_right": grades.count(GRADE_RIGHT),
			"hint_partial": grades.count(GRADE_PARTIAL),
			"hint_wrong": grades.count(GRADE_WRONG),
			"hint_ungraded": grades.count(None),
			"lessons_created": made["created"],
			"lessons_pending": made["pending"],
			"lesson_ticket_count": sum(bool(classify_outcomes.lesson_names(row)) for row in predictions),
			"cost_usd": policy.month_spend_usd(begin),
		},
		predictions=predictions,
	)


def _pct_text(value: float | None) -> str:
	"""A Percent field turns None into 0; "chưa có" must stay apart from 0%."""
	return "" if value is None else f"{value:g}%"


def _subjects(tickets: list[str]) -> dict[str, str]:
	rows = frappe.get_all(
		policy.TICKET_DOCTYPE, filters={"name": ("in", tickets or [""])}, fields=["name", "subject"]
	)
	return {row.name: " ".join(redact_secrets(row.subject).split())[:SUBJECT_MAX] for row in rows}


def _joined(texts) -> str:
	"""Whole texts, repeats left out, as many as a lesson's situation holds."""
	joined = ""
	for text in dict.fromkeys(texts):
		longer = f"{joined}; {text}" if joined else text
		if len(longer) > lessons.SITUATION_MAX:
			break
		joined = longer
	return joined


def repeated_mistakes(predictions: list) -> list[Proposal]:
	"""One proposal per (field, bot's value, person's value) corrected on enough tickets, most tickets first."""
	groups = defaultdict(list)
	for row in predictions:
		corrected = classify_outcomes.parse_labels(row.human_corrected_to)
		for name in CLASSIFICATION_FIELDS:
			bot, person = row.get(f"predicted_{name}"), corrected.get(name)
			if bot and person and bot != person:
				groups[(name, bot, person)].append(row.ticket)
	found = []
	for (name, bot, person), tickets in sorted(groups.items(), key=lambda item: (-len(item[1]), item[0])):
		if not policy.is_repeated_mistake(len(tickets)):
			continue
		label = lessons.CORRECTION_LABELS[name]
		subjects = _subjects(tickets)
		found.append(
			Proposal(
				kind=IMPROVEMENT_ADD,
				key=f"repeat:{name}:{bot}:{person}",
				reason=f"Bot chọn {label} {bot}, người sửa thành {label} {person} ở {len(tickets)} phiếu.",
				tickets=tickets,
				situation=_joined(subjects[ticket] for ticket in tickets if subjects.get(ticket)),
				lesson_text=(
					f"Phiếu tương tự: bot từng chọn {label} {bot} và người sửa thành {label} {person} ở "
					f"{len(tickets)} phiếu. Chọn {label} {person}."
				),
			)
		)
	return found


def weak_lessons(predictions: list) -> list[Proposal]:
	"""One proposal per lesson in use that was sent for enough tickets whose classification people mostly corrected."""
	used, wrong = defaultdict(list), defaultdict(int)
	for row in predictions:
		labeled, correct = classify_outcomes.label_outcome(row)
		for name in classify_outcomes.lesson_names(row):
			used[name].append(row.ticket)
			wrong[name] += labeled and not correct
	weak = [name for name, tickets in used.items() if policy.is_weak_lesson(len(tickets), wrong[name])]
	active = lessons.active_lessons(weak)
	return [
		Proposal(
			kind=IMPROVEMENT_DISABLE,
			key=f"weak:{name}",
			reason=f"Bài {name} được dùng ở {len(used[name])} phiếu, {wrong[name]} phiếu bị người sửa phân loại.",
			tickets=used[name],
			situation=active[name].situation or "",
			lesson_text=active[name].lesson_text or "",
			lesson=name,
		)
		for name in sorted(weak)
		if name in active
	]


def _still_open(proposal: Proposal) -> bool:
	"""An earlier month already proposed the same and it waits, or its lesson is in use: nothing new to decide."""
	rows = frappe.get_all(
		IMPROVEMENT_DOCTYPE,
		filters={
			"pattern_key": proposal.key,
			"improvement_status": ("in", (IMPROVEMENT_PENDING, IMPROVEMENT_APPROVED)),
		},
		fields=["improvement_status", "lesson"],
	)
	if any(row.improvement_status == IMPROVEMENT_PENDING for row in rows):
		return True
	return proposal.kind == IMPROVEMENT_ADD and bool(
		lessons.active_lessons([row.lesson for row in rows if row.lesson])
	)


def _insert(values: dict):
	doc = frappe.get_doc(values)
	doc.flags.erp_ai_summary_store = True
	return doc.insert(ignore_permissions=True)


def run_month_summary(now: datetime | None = None) -> None:
	"""Write the summary of the month before the cycle `now` belongs to, once, with its proposals; mail the reviewers.

	The rows and the email are one transaction: a failure rolls them back, is logged, and the next run starts again.
	Nothing leaves this function as an error.
	"""
	logger = frappe.logger(LOGGER_NAME)
	try:
		with filelock(LOCK_NAME, timeout=LOCK_TIMEOUT_S):
			_run_locked(get_datetime(now) if now else now_datetime(), logger)
	except LockTimeoutError:
		logger.info("month_summary: lock busy")


def _run_locked(now: datetime, logger) -> None:
	cycle = monthly_cycle(now)
	start = add_months(get_first_day(date(int(cycle[:4]), int(cycle[5:7]), 1)), -1)
	month = f"{start:%Y-%m}"
	if frappe.db.exists(SUMMARY_DOCTYPE, f"SUM-{month}"):
		logger.info("month_summary: %s already has its row", month)
		return
	frappe.db.savepoint(LOCK_NAME)
	try:
		data = read_month(start)
		found = []
		if policy.lessons_enabled():
			found = [*repeated_mistakes(data.predictions), *weak_lessons(data.predictions)]
		found = [proposal for proposal in found if not _still_open(proposal)]
		summary = _insert(
			{
				"doctype": SUMMARY_DOCTYPE,
				"month": month,
				"period_start": start,
				"period_end": get_last_day(start),
				"improvement_count": len(found),
				**data.values,
			}
		)
		for proposal in found:
			_insert_improvement(summary.name, month, proposal)
		_mail(summary, found)
	except frappe.DuplicateEntryError:
		frappe.db.rollback(save_point=LOCK_NAME)
		logger.info("month_summary: %s already has its row", month)
		return
	except Exception:
		frappe.db.rollback(save_point=LOCK_NAME)
		frappe.log_error(TITLE_FAILED, f"month={month}\n{redact_secrets(frappe.get_traceback())}")
		return
	reason = "" if data.predictions else ", no classified ticket in the month"
	logger.info("month_summary: %s, %s improvements%s", month, len(found), reason)


def _insert_improvement(summary: str, month: str, proposal: Proposal) -> None:
	subjects = _subjects(proposal.tickets[:EVIDENCE_MAX])
	_insert(
		{
			"doctype": IMPROVEMENT_DOCTYPE,
			"summary": summary,
			"improvement_kind": proposal.kind,
			"improvement_status": IMPROVEMENT_PENDING,
			"reason": proposal.reason,
			"ticket_count": len(proposal.tickets),
			"evidence": "\n".join(
				f"{ticket}: {subjects.get(ticket, '')}" for ticket in proposal.tickets[:EVIDENCE_MAX]
			),
			"situation": proposal.situation,
			"lesson_text": proposal.lesson_text,
			"lesson": proposal.lesson,
			"pattern_key": proposal.key,
			"event_key": f"{month}:{sha256(proposal.key.encode()).hexdigest()}",
		}
	)


def _mail(summary, found: list[Proposal]) -> None:
	reviewers = list(
		dict.fromkeys(filled_lines(frappe.db.get_single_value(SETTING_DOCTYPE, "monthly_reviewers")))
	)
	if not reviewers:
		return
	link = get_url(f"/app/erp-ai-month-summary/{summary.name}")
	lines = [
		f"Phiếu: {summary.ticket_count}, đã xong {summary.done_count}.",
		f"Phân loại đúng: {summary.accuracy or 'chưa có'} (tháng trước {summary.accuracy_before or 'chưa có'}), "
		f"tính trên {summary.labeled_count} phiếu có nhãn của người.",
		f"Hướng xử lý: {summary.hint_right} đúng, {summary.hint_partial} một phần, {summary.hint_wrong} sai, "
		f"{summary.hint_ungraded} chưa chấm.",
		f"Bài học chờ duyệt: {summary.lessons_pending}.",
		f"Đề xuất cải thiện chờ duyệt: {len(found)}.",
	]
	items = "".join(f"<li>{escape_html(proposal.reason)}</li>" for proposal in found)
	frappe.sendmail(
		recipients=reviewers,
		subject=SUBJECT_FORMAT.format(month=summary.month),
		message="".join(f"<p>{line}</p>" for line in lines)
		+ (f"<ol>{items}</ol>" if items else "")
		+ f'<p><a href="{link}">{link}</a></p>',
		delayed=True,
	)


def decide(name, action, situation=None, lesson_text=None) -> str:
	"""A lesson approver's decision on one improvement, as the session user; returns the new status (AC-19).

	Approving writes the lesson (the approver's own wording when given) or turns the weak one off, in this same
	transaction. A proposal that no longer holds (its lesson is not in use any more, or a ticket it quotes is now one
	the bot must not take) becomes `Hết hiệu lực` and changes nothing else.

	Raises:
		frappe.PermissionError: the user may not approve lessons.
		frappe.ValidationError: an unknown action, a proposal already decided, or an empty lesson.
	"""
	user = frappe.session.user
	if user == AGENT_USER or not policy.is_lesson_approver(user):
		frappe.throw(_(NO_RIGHT), frappe.PermissionError)
	if action not in (APPROVE, REJECT) or not isinstance(name, str):
		frappe.throw(_(BAD_ACTION), frappe.ValidationError)
	doc = frappe.get_doc(IMPROVEMENT_DOCTYPE, name, for_update=True)
	if doc.improvement_status != IMPROVEMENT_PENDING:
		frappe.throw(_(NOT_PENDING).format(_(doc.improvement_status)), frappe.ValidationError)
	status = IMPROVEMENT_REJECTED
	if action == APPROVE:
		status = _apply(doc, situation, lesson_text)
	doc.update({"improvement_status": status, "reviewed_by": user, "reviewed_at": now_datetime()})
	doc.flags.erp_ai_summary_store = True
	doc.save(ignore_permissions=True)
	return status


def _apply(doc, situation, lesson_text) -> str:
	if doc.improvement_kind == IMPROVEMENT_DISABLE:
		return IMPROVEMENT_APPROVED if lessons.retire_weak_lesson(doc.lesson) else IMPROVEMENT_STALE
	quoted = [line.split(":", 1)[0] for line in (doc.evidence or "").splitlines()]
	if any(policy.send_refusal(ticket) not in (None, policy.REFUSAL_MISSING) for ticket in quoted):
		return IMPROVEMENT_STALE
	for fieldname, value in (("situation", situation), ("lesson_text", lesson_text)):
		if isinstance(value, str):
			doc.set(fieldname, redact_secrets(value).strip())
	if not doc.situation or not doc.lesson_text:
		frappe.throw(_(RULE_NEEDED), frappe.ValidationError)
	doc.lesson = lessons.record_improvement(doc.name, doc.situation, doc.lesson_text)
	return IMPROVEMENT_APPROVED
