"""Ticket lifecycle (FEAT-007 U6b, ADR-033): the N-2 status changes that need no model.

Agent core: never imports the model gateway, the tools or the runner (ADR-033 QĐ 3, Ràng buộc 4); it reads
the lifecycle switches and the origin field itself (`lifecycle_settings`) and never writes ERP AI Setting.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

import frappe
from frappe import N_
from frappe.utils import extract_email_id, get_datetime, now_datetime

from erp_ai.agent import authority, policy, run_log
from erp_ai.constants import (
	AGENT_USER,
	LOG_DOCTYPE,
	LOGGER_NAME,
	MESSAGE_DOCTYPE,
	ROLE_INSTRUCTOR,
	SETTING_DOCTYPE,
)

STATUS_RESOLVED = "Resolved"
STATUS_CLOSED = "Closed"
RESOLVED_CATEGORY = "Resolved"
TASK_COMPLETED = "Completed"
TASK_CANCELLED = "Cancelled"
CATEGORY_E = "E"
CATEGORY_F = "F"
TOOL_RESOLVE_ON_TASKS_DONE = "resolve_on_tasks_done"
TOOL_CLOSE_SILENT_F = "close_silent_f"
TOOL_LIFECYCLE_COMMENT = "lifecycle_comment"
TOOL_REQUESTER_NOTICE = "requester_notice"
TOOL_LIFECYCLE_CONFIG = "ticket_lifecycle"
REASON_ORIGIN_NOT_CONFIGURED = "chưa cấu hình trường Nguồn phát sinh (field_origin, origin_board_value)"
TITLE_LIFECYCLE_FAILED = "ERP AI lifecycle failed"
COMMENT_RESOLVED = "ERP AI: mọi Task liên kết đã xong ({completed} Completed), phiếu chuyển Resolved."
COMMENT_SILENT_CLOSED = "ERP AI: người tạo chưa phản hồi {days} ngày sau tin của bot, phiếu chuyển Closed."
NOTICE_SILENT_CLOSE = (
	"Phiếu #{ticket} được đóng vì chưa nhận được phản hồi sau {days} ngày. "
	"Nếu vấn đề còn, anh/chị trả lời tin này để mở lại."
)

TICKET_DOCTYPE = "HD Ticket"
# erp_ai.install.TASK_TICKET_FIELD (the Task Link to its ticket); agent core may not import install (ADR-001).
TASK_TICKET_FIELD = "ai_ticket"
LIFECYCLE_SAVEPOINT = "erp_ai_lifecycle"
SILENT_CLOSE_SAVEPOINT = "erp_ai_silent_close"
REASON_NOTICE_FAILED = "chưa gửi được thông báo tới người tạo ({error})"
CONFIG_RUN_ID_PREFIX = "lifecycle-config-"
# Refusal codes of status_change_refusal, in the order they are checked (AC-42 (b), (c); A-U6b-5).
REFUSAL_ORIGIN_NOT_CONFIGURED = "origin_not_configured"
REFUSAL_NOT_SENDABLE = "not_sendable"
REFUSAL_BOARD_DIRECTED = "board_directed"
REFUSAL_CATEGORY_E = "category_e"
REFUSAL_ALREADY_DONE = "already_resolved_or_closed"
TOOL_RESOLVE_ON_RESULT_APPROVED = "resolve_on_result_approved"
# ERP AI Setting `close_silent_f_days` (Int 3, 1..30); anything else reads the default.
CLOSE_SILENT_F_DAYS_DEFAULT = 3
CLOSE_SILENT_F_DAYS_MIN = 1
CLOSE_SILENT_F_DAYS_MAX = 30


@dataclass(frozen=True)
class LifecycleSettings:
	reply: bool
	resolve_on_tasks_done: bool
	close_silent_f: bool
	close_silent_f_days: int
	kb_draft: bool
	field_origin: str
	origin_board_value: str


def _days(value) -> int:
	try:
		days = int(value)
	except (TypeError, ValueError):
		return CLOSE_SILENT_F_DAYS_DEFAULT
	return days if CLOSE_SILENT_F_DAYS_MIN <= days <= CLOSE_SILENT_F_DAYS_MAX else CLOSE_SILENT_F_DAYS_DEFAULT


def _text(value) -> str:
	return (value or "").strip()


def lifecycle_settings(settings) -> LifecycleSettings:
	"""The only reader of the seven lifecycle fields of ERP AI Setting; a missing field reads off / blank."""
	return LifecycleSettings(
		reply=bool(getattr(settings, "reply_enabled", 0)),
		resolve_on_tasks_done=bool(getattr(settings, "resolve_on_tasks_done_enabled", 0)),
		close_silent_f=bool(getattr(settings, "close_silent_f_enabled", 0)),
		close_silent_f_days=_days(getattr(settings, "close_silent_f_days", None)),
		kb_draft=bool(getattr(settings, "kb_draft_enabled", 0)),
		field_origin=_text(getattr(settings, "field_origin", None)),
		origin_board_value=_text(getattr(settings, "origin_board_value", None)),
	)


def kb_draft_enabled() -> bool:
	"""The knowledge-draft switch in one read, for the handler."""
	return bool(frappe.db.get_single_value(SETTING_DOCTYPE, "kb_draft_enabled"))


def origin_configured(ls: LifecycleSettings) -> bool:
	"""Both origin settings set and `field_origin` a field of HD Ticket; anything else is False (fail-closed, AC-42 (c))."""
	return bool(
		ls.field_origin
		and ls.origin_board_value
		and frappe.get_meta(TICKET_DOCTYPE).has_field(ls.field_origin)
	)


def _normalize(value) -> str:
	return str(value or "").strip().casefold()


def status_change_refusal(ticket_name: str, ls: LifecycleSettings, *, need_origin: bool = True) -> str | None:
	"""The one guard of both N-2 status changes (AC-42 (b)): why the bot must not change this ticket's status, or None.

	First match wins: origin not configured, not sendable (excluded ticket, A-U6b-5), board-directed origin
	(compared after strip and casefold), latest category E. `need_origin=False` (a person's click, CHG-017) lets
	an unconfigured origin pass; the board check then cannot run.
	"""
	configured = origin_configured(ls)
	if need_origin and not configured:
		return REFUSAL_ORIGIN_NOT_CONFIGURED
	if not policy.can_send_ticket(ticket_name):
		return REFUSAL_NOT_SENDABLE
	origin = frappe.db.get_value(TICKET_DOCTYPE, ticket_name, ls.field_origin) if configured else None
	if configured and _normalize(origin) == _normalize(ls.origin_board_value):
		return REFUSAL_BOARD_DIRECTED
	if policy.latest_classification(ticket_name)[0] == CATEGORY_E:
		return REFUSAL_CATEGORY_E
	return None


def _ticket_messages(ticket_name: str, sent_or_received: str) -> dict:
	return {
		"reference_doctype": TICKET_DOCTYPE,
		"reference_name": ticket_name,
		"sent_or_received": sent_or_received,
	}


def _bot_messages(ticket_name: str) -> dict:
	"""The filter of the bot's own messages to the requester on a ticket."""
	return {**_ticket_messages(ticket_name, "Sent"), "owner": AGENT_USER}


def is_requester_sender(sender, raised_by) -> bool:
	"""Same email address (display name dropped, casefold; A-U6b-9); a blank side never matches."""
	requester = extract_email_id(raised_by or "").casefold()
	return bool(requester) and extract_email_id(sender or "").casefold() == requester


def send_to_requester(ticket_name: str, html: str) -> str:
	"""Reply to the ticket's requester only, through Helpdesk (a Communication Sent, its email queued; never a
	comment), under the session user. Returns the newest Sent Communication of the agent on the ticket.

	Errors are not caught: the caller decides.
	"""
	doc = frappe.get_doc(TICKET_DOCTYPE, ticket_name)
	doc.reply_via_agent(message=html, to=doc.raised_by)
	return frappe.db.get_value(
		"Communication", _bot_messages(ticket_name), "name", order_by="creation desc, name desc"
	)


def newer_requester_message_exists(ticket_name: str, communication_name: str) -> bool:
	"""Another Communication of the requester on the ticket (Received, type Communication) with a larger
	(creation, name) than `communication_name`."""
	given = frappe.db.get_value("Communication", communication_name, ["name", "creation"], as_dict=True)
	if not given:
		return False
	raised_by = frappe.db.get_value(TICKET_DOCTYPE, ticket_name, "raised_by")
	rows = frappe.get_all(
		"Communication",
		filters={
			**_ticket_messages(ticket_name, "Received"),
			"communication_type": "Communication",
			"name": ("!=", given.name),
			"creation": (">=", given.creation),
		},
		fields=["name", "creation", "sender"],
	)
	return any(
		is_requester_sender(row.sender, raised_by) and (row.creation, row.name) > (given.creation, given.name)
		for row in rows
	)


def silent_since(ticket_name: str) -> datetime | None:
	"""When the requester's silence began: the bot's last message, unless the requester wrote after it (then
	None until the bot's next message; AC-41, AC-44). None when the bot never wrote."""
	last_bot = frappe.db.get_value(
		"Communication", _bot_messages(ticket_name), "creation", order_by="creation desc"
	)
	if not last_bot:
		return None
	raised_by = frappe.db.get_value(TICKET_DOCTYPE, ticket_name, "raised_by")
	senders = frappe.get_all(
		"Communication",
		filters={**_ticket_messages(ticket_name, "Received"), "creation": (">", last_bot)},
		pluck="sender",
	)
	if any(is_requester_sender(sender, raised_by) for sender in senders):
		return None
	return last_bot


def tasks_done(ticket_name: str) -> tuple[bool, int]:
	"""(every linked Task done, Completed count): Cancelled ones dropped, at least one left and all of those
	Completed. A Task without the ticket link is never counted (A-11)."""
	statuses = [
		status
		for status in frappe.get_all("Task", filters={TASK_TICKET_FIELD: ticket_name}, pluck="status")
		if status != TASK_CANCELLED
	]
	completed = statuses.count(TASK_COMPLETED)
	return bool(statuses) and completed == len(statuses), completed


def _log_config_missing_daily(now) -> None:
	"""One bot_action row a day while the origin field is not configured (AC-42 (c)); the row is its own day key."""
	run_id = f"{CONFIG_RUN_ID_PREFIX}{get_datetime(now).date().isoformat()}"
	if frappe.db.exists(LOG_DOCTYPE, {"run_id": run_id}):
		return
	run_log.write_bot_action(
		trigger=run_log.TRIGGER_SCHEDULED_JOB,
		run_id=run_id,
		actions=[
			run_log.action_entry(
				TOOL_LIFECYCLE_CONFIG, None, None, False, reason=REASON_ORIGIN_NOT_CONFIGURED
			)
		],
	)


def _current_settings() -> LifecycleSettings:
	return lifecycle_settings(frappe.get_single(SETTING_DOCTYPE))


def _locked_status_category(ticket_name: str) -> str | None:
	return frappe.db.get_value(TICKET_DOCTYPE, ticket_name, "status_category", for_update=True)


def _undo_to(savepoint: str) -> None:
	"""Roll back to `savepoint` and drop the commit callbacks the undone work queued (as runner._undo_turn does:
	the later commit of the bot_action row must not run them)."""
	frappe.db.rollback(save_point=savepoint)
	frappe.db.before_commit.reset()
	frappe.db.after_commit.reset()


def _closed_before(ticket_name: str) -> bool:
	"""The ticket already has a close_silent_f entry in its action log: the scan closes a ticket once, ever."""
	return bool(
		frappe.db.exists(
			LOG_DOCTYPE,
			{
				"entry_type": run_log.ENTRY_TYPE_BOT_ACTION,
				"ticket": ticket_name,
				"actions": ("like", f'%"{TOOL_CLOSE_SILENT_F}"%'),
			},
		)
	)


def _log_refusal(ticket_name: str, job: str, refusal: str) -> None:
	frappe.logger(LOGGER_NAME).info(
		"erp_ai lifecycle skip job=%s ticket=%s reason=%s", job, ticket_name, refusal
	)


def _say(ticket_name: str, content: str) -> str:
	"""One notice of the bot in the ticket's conversation, under the agent session the job entered (CHG-021: no ticket
	comment); returns the message name."""
	# Imported on call: messages imports this module.
	from erp_ai.agent import messages

	return messages.add_message(ticket_name, content)


def _resolve_if_tasks_done(ticket_name: str, ls: LifecycleSettings) -> None:
	"""Steps (4)-(8) of run_task_lifecycle; the bot_action row, written last, is the one commit."""
	if _locked_status_category(ticket_name) == RESOLVED_CATEGORY:
		return
	refusal = status_change_refusal(ticket_name, ls)
	if refusal:
		_log_refusal(ticket_name, "resolve_on_tasks_done", refusal)
		return
	done, completed = tasks_done(ticket_name)
	if not done:
		return
	doc = frappe.get_doc(TICKET_DOCTYPE, ticket_name)
	before = doc.status
	doc.status = STATUS_RESOLVED
	doc.save()
	content = COMMENT_RESOLVED.format(completed=completed)
	message = _say(ticket_name, content)
	run_log.write_bot_action(
		trigger=run_log.TRIGGER_SCHEDULED_JOB,
		ticket=ticket_name,
		actions=[
			run_log.action_entry(
				TOOL_RESOLVE_ON_TASKS_DONE,
				TICKET_DOCTYPE,
				ticket_name,
				True,
				value_before={"status": before},
				value_after={"status": STATUS_RESOLVED},
			),
			run_log.action_entry(
				TOOL_LIFECYCLE_COMMENT, MESSAGE_DOCTYPE, message, True, value_after={"content": content}
			),
		],
	)


def result_confirmer(user: str, ticket_name: str) -> bool:
	"""CHG-017: who may confirm the bot's result on a ticket: its creator, or a person with the instructor role.
	The agent account and Guest never."""
	if not user or user in (AGENT_USER, "Guest"):
		return False
	if user == frappe.db.get_value(TICKET_DOCTYPE, ticket_name, "owner"):
		return True
	return ROLE_INSTRUCTOR in frappe.get_roles(user)


# CHG-019: why a "Cho bot làm" click is refused before anything is written (order_refusal).
ORDER_OFF = N_("Bot đang tắt hoặc không nhận phiếu này, nên chưa làm theo lệnh được.")


def order_giver(user: str, ticket_name: str) -> bool:
	"""CHG-019: who may click "Cho bot làm" on a ticket: whoever has the right to order the bot there
	(`authority.is_instruction`: an ERP AI Instructor, or the person another assigned the ticket to)."""
	return authority.is_instruction(user, ticket_name)


def order_refusal(ticket_name: str) -> str | None:
	"""CHG-019: why a "Cho bot làm" click could not start a run, or None: the bot is off or does not take the ticket,
	so the message handler would skip the run and the order would be written, never read, and its button gone. (A
	run still open on the ticket is the panel's check: only it reads the bot's status, ADR-048.)"""
	if not policy.is_enabled() or policy.send_refusal(ticket_name):
		return ORDER_OFF
	return None


def result_refusal(ticket_name: str) -> str | None:
	"""CHG-017: why the person's click may not resolve this ticket, or None: already Resolved or Closed, else the
	one guard of the bot's own status changes (`status_change_refusal`)."""
	if frappe.db.get_value(TICKET_DOCTYPE, ticket_name, "status") in (STATUS_RESOLVED, STATUS_CLOSED):
		return REFUSAL_ALREADY_DONE
	return status_change_refusal(ticket_name, _current_settings(), need_origin=False)


def resolve_by_person(ticket_name: str, person: str) -> str:
	"""CHG-017: the ticket moves to Resolved because `person` approved the bot's result; one bot_action row names
	them. Returns the status before. The caller has checked `result_confirmer` and `result_refusal`."""
	doc = frappe.get_doc(TICKET_DOCTYPE, ticket_name)
	before = doc.status
	doc.status = STATUS_RESOLVED
	doc.save()
	run_log.write_bot_action(
		trigger=run_log.TRIGGER_SCHEDULED_JOB,
		ticket=ticket_name,
		instructor=person,
		actions=[
			run_log.action_entry(
				TOOL_RESOLVE_ON_RESULT_APPROVED,
				TICKET_DOCTYPE,
				ticket_name,
				True,
				value_before={"status": before},
				value_after={"status": STATUS_RESOLVED},
			)
		],
	)
	return before


def run_task_lifecycle(ticket_name: str) -> None:
	"""AC-43, the job of enqueue_lifecycle_job: the ticket moves to Resolved when every linked Task is done.

	Under the agent account; off switch: nothing written (AC-42 (a)); origin not configured: the daily row only
	(AC-42 (c)). Steps (4)-(8) share one savepoint: any failure undoes them, goes to the Error Log and the job
	ends normally (U6b-fixes Sửa 2).
	"""
	if not policy.is_enabled():
		return
	if not authority.enter_agent_session():
		return
	ls = _current_settings()
	if not ls.resolve_on_tasks_done:
		return
	if not origin_configured(ls):
		_log_config_missing_daily(now_datetime())
		return
	frappe.db.savepoint(LIFECYCLE_SAVEPOINT)
	try:
		_resolve_if_tasks_done(ticket_name, ls)
	except Exception as exc:
		_undo_to(LIFECYCLE_SAVEPOINT)
		frappe.log_error(TITLE_LIFECYCLE_FAILED, f"ticket={ticket_name} error={type(exc).__name__}")


def _silent_f_candidates(cutoff) -> list[str]:
	"""Tickets not in the Resolved category with a bot message at or before `cutoff`, in one query (Sửa 15)."""
	communication = frappe.qb.DocType("Communication")
	ticket = frappe.qb.DocType(TICKET_DOCTYPE)
	return (
		frappe.qb.from_(communication)
		.join(ticket)
		.on(communication.reference_name == ticket.name)
		.select(ticket.name)
		.distinct()
		.where(communication.reference_doctype == TICKET_DOCTYPE)
		.where(communication.sent_or_received == "Sent")
		.where(communication.owner == AGENT_USER)
		.where(communication.creation <= cutoff)
		.where(ticket.status_category != RESOLVED_CATEGORY)
		.run(pluck=True)
	)


def _close_if_silent(ticket_name: str, ls: LifecycleSettings, cutoff) -> None:
	"""Steps (5)-(8) of scan_silent_f_tickets inside its SILENT_CLOSE_SAVEPOINT; the bot_action row, written last,
	is the one commit (the cycle key is the Closed status itself, U6b-fixes Sửa 2)."""
	refusal = status_change_refusal(ticket_name, ls)
	if refusal:
		_log_refusal(ticket_name, "close_silent_f", refusal)
		return
	if policy.latest_classification(ticket_name)[0] != CATEGORY_F:
		return
	if _closed_before(ticket_name):
		return
	since = silent_since(ticket_name)
	if since is None or since > cutoff:
		return
	# the cheap checks are done: only now the row lock, held until the scan's commit after this ticket
	if _locked_status_category(ticket_name) == RESOLVED_CATEGORY:
		return
	notice = NOTICE_SILENT_CLOSE.format(ticket=ticket_name, days=ls.close_silent_f_days)
	try:
		communication = send_to_requester(ticket_name, notice)
	except Exception as exc:
		# A-U6b-7: no notice, no close; the next scan tries again
		_undo_to(SILENT_CLOSE_SAVEPOINT)
		reason = REASON_NOTICE_FAILED.format(error=type(exc).__name__)
		run_log.write_bot_action(
			trigger=run_log.TRIGGER_SCHEDULED_JOB,
			ticket=ticket_name,
			actions=[
				run_log.action_entry(TOOL_REQUESTER_NOTICE, "Communication", None, False, reason=reason)
			],
		)
		return
	# the reply saved the ticket (Helpdesk's on_communication_update): read it again
	doc = frappe.get_doc(TICKET_DOCTYPE, ticket_name)
	before = doc.status
	doc.flags.erp_ai_silent_close = True
	doc.status = STATUS_CLOSED
	doc.save()
	content = COMMENT_SILENT_CLOSED.format(days=ls.close_silent_f_days)
	message = _say(ticket_name, content)
	run_log.write_bot_action(
		trigger=run_log.TRIGGER_SCHEDULED_JOB,
		ticket=ticket_name,
		actions=[
			run_log.action_entry(
				TOOL_REQUESTER_NOTICE, "Communication", communication, True, value_after={"content": notice}
			),
			run_log.action_entry(
				TOOL_CLOSE_SILENT_F,
				TICKET_DOCTYPE,
				ticket_name,
				True,
				value_before={"status": before},
				value_after={"status": STATUS_CLOSED},
			),
			run_log.action_entry(
				TOOL_LIFECYCLE_COMMENT, MESSAGE_DOCTYPE, message, True, value_after={"content": content}
			),
		],
	)


def scan_silent_f_tickets(now=None) -> None:
	"""AC-44, hourly: close each F ticket whose requester stayed silent `close_silent_f_days` after the bot's last
	message, with one notice to the requester sent before the status changes.

	Under the agent account; off switch: nothing written (AC-42 (a)); origin not configured: the daily row only
	(AC-42 (c)). Each ticket has its own savepoint: a failure undoes that ticket only (notice included), goes to
	the Error Log, and the scan goes on with the next ticket.
	"""
	if not policy.is_enabled():
		return
	if not authority.enter_agent_session():
		return
	ls = _current_settings()
	if not ls.close_silent_f:
		return
	now = get_datetime(now or now_datetime())
	if not origin_configured(ls):
		_log_config_missing_daily(now)
		return
	cutoff = now - timedelta(days=ls.close_silent_f_days)
	for ticket_name in _silent_f_candidates(cutoff):
		frappe.db.savepoint(SILENT_CLOSE_SAVEPOINT)
		try:
			_close_if_silent(ticket_name, ls, cutoff)
		except Exception as exc:
			_undo_to(SILENT_CLOSE_SAVEPOINT)
			frappe.log_error(TITLE_LIFECYCLE_FAILED, f"ticket={ticket_name} error={type(exc).__name__}")
		# skipped, failed or done: release this ticket's row lock before the next one
		if not frappe.flags.in_test:
			frappe.db.commit()
