import json
from functools import partial
from urllib.parse import quote

import frappe
from frappe.utils import format_datetime, get_fullname

from erp_ai.agent import lifecycle
from erp_ai.agent.prompts import (
	APPROVE_STEPS_TEXT,
	MAX_COMMENTS,
	RESULT_REJECTED_TEXTS,
	UNDO_REDO_TEXT,
)
from erp_ai.agent.redact import redact_secrets
from erp_ai.agent.run_status import announce_message
from erp_ai.constants import (
	AGENT_USER,
	CHANGE_STATUS_APPLIED,
	CHANGE_STATUS_APPLYING,
	CHANGE_STATUS_APPROVED,
	CHANGE_STATUS_PENDING,
	CHANGE_STATUS_UNDOING,
	DOCUMENT_DOCTYPE,
	LOG_DOCTYPE,
	MAX_ASK_STREAK,
	MESSAGE_DOCTYPE,
	PROPOSAL_DOCTYPE,
)

THREAD_LIMIT = 200
# CHG-022: the most item lines the message of "Gỡ và làm lại" holds; the rest is one count line.
REDO_LINES_MAX = 30
# CHG-022 (R18): the undo list could not be read for the button message; it shows no "Gỡ".
TITLE_UNDO_COUNT_FAILED = "erp_ai: CHG-022 đếm việc Gỡ lỗi"
# ADR-050: the kind of the bot's guidance message in the panel's thread (the script holds the same value); any other
# message has kind "".
KIND_GUIDANCE = "guidance"
# CHG-019: the kinds of the bot's reply stored on its message (`reply_kind`); notices and people's messages have none.
REPLY_KINDS = ("guidance", "de_xuat", "hoi")
# CHG-019: the line before the stored steps when the conversation is read back to the model.
STEPS_LABEL = "Các bước chờ duyệt:"


def add_message(
	ticket: str,
	content: str,
	*,
	run_id: str | None = None,
	source_comment: str | None = None,
	trusted: bool = False,
	approval_steps: list[str] | None = None,
	reply_kind: str | None = None,
) -> str:
	"""The one writer of ERP AI Message: one thing a person or the bot said in the ticket's conversation.
	Returns the row name; never commits.

	`trusted=True` inserts with `ignore_permissions=True`: only code that has already checked who may speak
	(the panel method, the @ai comment hook) passes it, never a bot tool. The owner is always the session user.
	CHG-019: `approval_steps` (the steps the bot waits to be approved for) and `reply_kind` (one of REPLY_KINDS)
	are the bot's only; the controller refuses them on anyone else's message.
	"""
	if not isinstance(content, str) or not content.strip():
		raise ValueError("content must be a non-empty string")
	if reply_kind not in (None, *REPLY_KINDS):
		raise ValueError(f"reply_kind must be one of {REPLY_KINDS}")
	doc = frappe.get_doc(
		{
			"doctype": MESSAGE_DOCTYPE,
			"ticket": ticket,
			"content": content,
			"run_id": run_id,
			"source_comment": source_comment,
			"approval_steps": json.dumps(list(approval_steps), ensure_ascii=False)
			if approval_steps
			else None,
			"reply_kind": reply_kind,
		}
	)
	doc.insert(ignore_permissions=trusted)
	# CHG-018: whoever has the ticket open is told once the row is committed, or its reload would not see it.
	frappe.db.after_commit.add(partial(announce_message, ticket))
	return doc.name


def _rows(ticket: str, limit: int) -> list:
	# The callers have checked read access on the ticket; the DocType itself is read-restricted.
	return frappe.get_all(
		MESSAGE_DOCTYPE,
		filters={"ticket": ticket},
		fields=["name", "owner", "creation", "content", "author_role", "approval_steps", "reply_kind"],
		order_by="creation desc, name desc",
		limit_page_length=limit,
	)


def ask_streak(ticket: str, limit: int = MAX_ASK_STREAK) -> int:
	"""CHG-023: how many of the bot's latest replies on the ticket are questions in a row, newest first, reading at
	most `limit`. Only the bot's messages with a `reply_kind` count: its notices and people's messages neither count
	nor end the run; a proposal or a guidance ends it. Messages from before CHG-019 have no kind and are skipped."""
	kinds = frappe.get_all(
		MESSAGE_DOCTYPE,
		filters={"ticket": ticket, "owner": AGENT_USER, "reply_kind": ("is", "set")},
		pluck="reply_kind",
		order_by="creation desc, name desc",
		limit_page_length=limit,
	)
	streak = 0
	for kind in kinds:
		if kind != "hoi":
			break
		streak += 1
	return streak


def is_plan_approval(ticket: str, message_name: str | None) -> bool:
	"""CHG-020: the one place that says what an approval is. CHG-019: the "Cho bot làm" message of this ticket,
	`order_text` of its steps: APPROVE_STEPS_TEXT alone on the first line, then at least one "- " line and nothing
	else (spaces around the whole text aside)."""
	if not message_name:
		return False
	content = frappe.db.get_value(MESSAGE_DOCTYPE, {"name": message_name, "ticket": ticket}, "content")
	if content is None:
		return False
	first, *steps = content.strip().split("\n")
	return first == APPROVE_STEPS_TEXT and bool(steps) and all(step.startswith("- ") for step in steps)


def stored_steps(raw: str | None) -> list[str]:
	"""CHG-019: the steps stored on a message (a JSON list of strings); anything else reads as no steps."""
	try:
		steps = json.loads(raw) if raw else []
	except ValueError:
		return []
	if not isinstance(steps, list) or not all(isinstance(step, str) for step in steps):
		return []
	return steps


def order_text(steps: list[str]) -> str:
	"""CHG-019: the message of a "Cho bot làm" click: APPROVE_STEPS_TEXT, then one "- " line per stored step."""
	return APPROVE_STEPS_TEXT + "".join(f"\n- {step}" for step in steps)


def redo_text(done: list[dict], keep: list[dict], failed: list[dict]) -> str:
	"""CHG-022: the message of "Gỡ và làm lại": UNDO_REDO_TEXT, then a "- " line per item (undone, kept with its
	reason, failed with its reason), at most REDO_LINES_MAX of them and a count of the rest."""

	def one(text) -> str:  # a line break would end the "- " line: whitespace collapses to single spaces
		return " ".join(str(text).split())

	lines = (
		[f"- Đã gỡ: {one(item['label'])}" for item in done]
		+ [f"- Giữ lại: {one(item['label'])} ({one(item['reason'])})" for item in keep]
		+ [f"- Gỡ lỗi: {one(item['label'])} ({one(item['reason'])})" for item in failed]
	)
	if len(lines) > REDO_LINES_MAX:
		lines = lines[:REDO_LINES_MAX] + [f"- … và {len(lines) - REDO_LINES_MAX} việc khác"]
	return UNDO_REDO_TEXT + "".join(f"\n{line}" for line in lines)


def is_redo_order(ticket: str, message_name: str | None) -> bool:
	"""CHG-022: the "Gỡ và làm lại" message of this ticket, `redo_text` output: UNDO_REDO_TEXT alone on the first
	line, then at least one "- " line and nothing else."""
	if not message_name:
		return False
	content = frappe.db.get_value(MESSAGE_DOCTYPE, {"name": message_name, "ticket": ticket}, "content")
	if content is None:
		return False
	first, *lines = content.strip().split("\n")
	return first == UNDO_REDO_TEXT and bool(lines) and all(line.startswith("- ") for line in lines)


def _with_steps(content: str, raw_steps: str | None) -> str:
	steps = stored_steps(raw_steps)
	if not steps:
		return content
	return content + "\n" + STEPS_LABEL + "".join(f"\n- {step}" for step in steps)


def history(ticket: str, limit: int = MAX_COMMENTS) -> list[dict]:
	"""Newest first. The author is `owner` (set by the server); client-set fields are never read.
	CHG-019: a message with steps carries them after its content, so a later run knows what it offered."""
	return [
		{
			"name": row.name,
			"author": row.owner,
			"creation": row.creation,
			"content": _with_steps(row.content, row.approval_steps),
			"role_at_send": row.author_role,
		}
		for row in _rows(ticket, limit)
	]


def typed_by_people(ticket: str, after=None, limit: int = MAX_COMMENTS) -> list[dict]:
	"""What people typed in the conversation after `after` (None: from the start), newest first, each with its
	`creation` and `content`. Not the bot's messages, and not the copy of an @ai comment: that comment is on the
	ticket and is read there."""
	filters = {"ticket": ticket, "owner": ("!=", AGENT_USER), "source_comment": ("is", "not set")}
	if after:
		filters["creation"] = (">", after)
	return frappe.get_all(
		MESSAGE_DOCTYPE,
		filters=filters,
		fields=["creation", "content"],
		order_by="creation desc, name desc",
		limit_page_length=limit,
	)


def add_order(ticket: str, steps: list[str]) -> str:
	"""CHG-019: the "Cho bot làm" click's message, the steps as stored on the bot's message (the panel method has
	checked who may and that the message is the newest)."""
	return add_message(ticket, order_text(steps), trusted=True)


def add_redo_order(ticket: str, text: str) -> str:
	"""CHG-022: the message of "Gỡ và làm lại", `redo_text` of what the undo did (the panel method has checked who
	may)."""
	return add_message(ticket, text, trusted=True)


def add_result_line(ticket: str, text: str) -> str:
	"""CHG-017: the fixed line of a person's verdict on the bot's result (the panel method has checked who may)."""
	return add_message(ticket, text, trusted=True)


def forget_ticket(ticket: str) -> None:
	"""Delete the whole conversation of a ticket that was deleted: it goes with its ticket, as the comments do."""
	frappe.db.delete(MESSAGE_DOCTYPE, {"ticket": ticket})


def _shown(row) -> tuple[str, str]:
	"""(kind, text) of a message for the panel: the bot's guidance is plain text of kind KIND_GUIDANCE (ADR-050); any
	other message is shown as stored, kind ""."""
	# Imported on call: write_ticket imports add_message from this module.
	from erp_ai.agent.tools.write_ticket import guidance_text

	if row.owner == AGENT_USER and (text := guidance_text(row.content)) is not None:
		return KIND_GUIDANCE, text
	return "", row.content


# CHG-017: the tools whose successful call leaves a record the person can open (runner.WRITE_TOOL_TARGETS).
LINKED_WRITE_TOOLS = (
	"api_create_record",
	"api_update_record",
	"api_submit_record",
	"create_task",
	"create_kb_draft",
	"create_document",
)
RESULT_LINKS_MAX = 10
# The ticket itself and the conversation (a document has its own button there) are where the person already is.
LINK_SKIP_DOCTYPES = ("HD Ticket", MESSAGE_DOCTYPE, DOCUMENT_DOCTYPE, "Comment", "Communication")


def _written_records(ticket: str) -> list[tuple[str, str]]:
	"""(doctype, name) of every record a successful LINKED_WRITE_TOOLS call wrote for this ticket, oldest first, once
	each, from the ticket's ERP AI Log rows."""
	rows = frappe.get_all(
		LOG_DOCTYPE,
		filters={"ticket": ticket, "actions": ("like", '%"ok": true%')},
		fields=["actions"],
		order_by="creation asc, name asc",
	)
	found = {}
	for row in rows:
		try:
			entries = json.loads(row.actions or "[]")
		except ValueError:
			continue
		for entry in entries if isinstance(entries, list) else []:
			if not isinstance(entry, dict):
				continue
			doctype, name = entry.get("doctype"), entry.get("name")
			if entry.get("tool") in LINKED_WRITE_TOOLS and entry.get("ok") and doctype and name:
				found[(doctype, str(name))] = None
	return list(found)


def result_links(ticket: str) -> list[dict]:
	"""CHG-017: the records the bot created or changed on this ticket, oldest first, each `{label, url}` of the
	desk form; only those the caller may read and that still exist, at most RESULT_LINKS_MAX."""
	links = []
	for doctype, name in _written_records(ticket):
		if (
			doctype in LINK_SKIP_DOCTYPES
			or not frappe.db.exists(doctype, name)
			or not frappe.has_permission(doctype, "read", doc=name)
		):
			continue
		slug = frappe.scrub(doctype).replace("_", "-")
		links.append({"label": f"{doctype} {name}", "url": f"/app/{slug}/{quote(name)}"})
	return links[:RESULT_LINKS_MAX]


# CHG-019: the buttons of the newest message (`last_message_actions`).
ACTION_ORDER = "order"
ACTION_CONFIRM = "confirm"
ACTION_BLOCKED = "blocked"
BLOCKED_TEXT = (
	"Chưa chuyển phiếu sang Resolved được: còn {tasks} Task đang mở, {proposals} đề xuất chưa xong."
)
# A Task in another status is still open work of the ticket.
# The values of lifecycle.TASK_COMPLETED and TASK_CANCELLED: lifecycle is not loaded yet when this module is.
TASK_CLOSED_STATUSES = ("Completed", "Cancelled", "Template")
# A proposal in one of these is still waiting for a person or still being applied or undone.
PROPOSAL_OPEN_STATUSES = (
	CHANGE_STATUS_PENDING,
	CHANGE_STATUS_APPROVED,
	CHANGE_STATUS_APPLYING,
	CHANGE_STATUS_UNDOING,
)
# The bot's replies that may carry its result: the guidance and a de_xuat message; not a question nor a notice.
_RESULT_REPLY_KINDS = (KIND_GUIDANCE, "de_xuat")


def _is_result_reply(message: dict) -> bool:
	# A guidance written before CHG-019 has no reply_kind; its marker still makes it the guidance.
	return message["reply_kind"] in _RESULT_REPLY_KINDS or message["kind"] == KIND_GUIDANCE


def _proposal_count(ticket: str, operator: str, status) -> int:
	"""How many of the ticket's proposals have a status matching (`operator`, `status`); a read only (ADR-012: the
	state fields are written under agent/changes/ alone)."""
	return frappe.db.count(PROPOSAL_DOCTYPE, [["ticket", "=", ticket], ["change_status", operator, status]])


def _has_result(ticket: str, shaped: list[dict]) -> bool:
	"""The bot has a result on the ticket: a guidance with a "Đã làm" line, a record a write tool wrote, or one of the
	ticket's proposals applied."""
	# Imported on call: write_ticket imports add_message from this module.
	from erp_ai.agent.tools.write_ticket import guidance_has_done

	return (
		any(m["kind"] == KIND_GUIDANCE and guidance_has_done(m["text"]) for m in shaped)
		or bool(_written_records(ticket))
		or bool(_proposal_count(ticket, "=", CHANGE_STATUS_APPLIED))
	)


def _rejected_unanswered(shaped: list[dict]) -> bool:
	"""The newest person's message is the "Chưa đạt" text: the bot is to find out what fell short (CHG-017)."""
	people = [m for m in shaped if not m["is_bot"]]
	return bool(people) and people[-1]["text"].strip() in RESULT_REJECTED_TEXTS


def _blockers(ticket: str) -> dict | None:
	"""The ticket's open work that keeps it from being closed: `{text, tasks}` with the counts and a link to each open
	Task the caller may read (a proposal is only counted: its card is in the thread); nothing open → None."""
	tasks = frappe.get_all(
		"Task",
		filters={"ai_ticket": ticket, "status": ("not in", TASK_CLOSED_STATUSES)},
		pluck="name",
		order_by="creation asc",
		ignore_permissions=True,
	)
	proposals = _proposal_count(ticket, "in", PROPOSAL_OPEN_STATUSES)
	if not tasks and not proposals:
		return None
	return {
		"text": BLOCKED_TEXT.format(tasks=len(tasks), proposals=proposals),
		"tasks": [
			{"label": f"Task {name}", "url": f"/app/task/{quote(name)}"}
			for name in tasks
			if frappe.has_permission("Task", "read", doc=name)
		],
	}


def is_notice(message: dict) -> bool:
	"""CHG-021: a message of the bot that is no reply (no reply kind, not the guidance): a route line, a reminder, the
	BA note, an automatic close, a proposal's result line. A status notice of a run (`write_ticket.NOTICE_PREFIXES`:
	limit, budget, failed run, ask fallback) is none: it says the bot's state changed, so it still takes the buttons
	away (CHG-019)."""
	# Imported on call: write_ticket imports add_message from this module.
	from erp_ai.agent.tools.write_ticket import NOTICE_PREFIXES

	return (
		message["is_bot"]
		and not message["reply_kind"]
		and message["kind"] != KIND_GUIDANCE
		and not (message["text"] or "").startswith(tuple(NOTICE_PREFIXES.values()))
	)


def button_message(shaped: list[dict]) -> dict | None:
	"""CHG-021: the message of `shaped` (the thread, oldest first) that may carry the buttons: the newest one once the
	notices of the bot at the end are set aside, so a notice never takes the buttons of the reply before it; None
	when the thread holds nothing else."""
	for message in reversed(shaped):
		if not is_notice(message):
			return message
	return None


def last_message_actions(ticket: str, shaped: list[dict]) -> dict:
	"""CHG-019: the buttons of `button_message(shaped)` (CHG-021: the newest message but the bot's notices at the
	end): `{actions, blockers, result_links, undo_count}` (CHG-022: how many records "Gỡ" would undo, 0 unless
	"confirm" or "blocked"), `actions` one of "order" (its steps wait for "Cho bot làm"), "confirm"
	(the result may be confirmed), "blocked" (the result waits for open Tasks or proposals, `blockers` says which) or
	"" (no button).

	Only a message of the bot gets one. "order" when it has steps; else a reply of the bot (guidance or de_xuat)
	gets "confirm" or "blocked" when the ticket has a result, no "Chưa đạt" is left unanswered and a person may still
	resolve it (`lifecycle.result_refusal`)."""
	none = {"actions": "", "blockers": None, "result_links": [], "undo_count": 0}
	last = button_message(shaped)
	if last is None or not last["is_bot"]:
		return none
	if last["approval_steps"]:
		return {**none, "actions": ACTION_ORDER}
	if (
		not _is_result_reply(last)
		or _rejected_unanswered(shaped)
		or lifecycle.result_refusal(ticket)
		or not _has_result(ticket, shaped)
	):
		return none
	undo_count = _undo_count(ticket)
	if blockers := _blockers(ticket):
		return {**none, "actions": ACTION_BLOCKED, "blockers": blockers, "undo_count": undo_count}
	return {
		**none,
		"actions": ACTION_CONFIRM,
		"result_links": result_links(ticket),
		"undo_count": undo_count,
	}


def _undo_count(ticket: str) -> int:
	"""How many records "Gỡ" would undo; 0, and an Error Log row, when the list cannot be read (R18: one record
	plan() fails on must not break the panel)."""
	# Imported on call: write_ticket imports add_message from this module.
	from erp_ai.agent import undo_work

	queued = len(frappe.local.message_log)
	try:
		return len(undo_work.plan(ticket)["undo"])
	except Exception:
		# frappe.throw queued its message before raising; left there it reaches the reader as an error dialog
		del frappe.local.message_log[queued:]
		frappe.log_error(
			title=TITLE_UNDO_COUNT_FAILED,
			message=f"ticket={ticket}\n{redact_secrets(frappe.get_traceback())}",
		)
		return 0


def thread(ticket: str) -> list[dict]:
	"""The newest THREAD_LIMIT messages, oldest first, shaped for the panel; CHG-019: each with its stored steps and
	reply kind, and only `button_message` with the buttons `last_message_actions` gives it (CHG-021)."""
	shaped = []
	for row in reversed(_rows(ticket, THREAD_LIMIT)):
		kind, text = _shown(row)
		shaped.append(
			{
				"name": row.name,
				"author": get_fullname(row.owner),
				"is_bot": row.owner == AGENT_USER,
				"created_at": format_datetime(row.creation),
				"created": str(row.creation),
				"text": text,
				"kind": kind,
				"approval_steps": stored_steps(row.approval_steps),
				"reply_kind": row.reply_kind or "",
				"actions": "",
				"blockers": None,
				"result_links": [],
				"undo_count": 0,
			}
		)
	if (carrier := button_message(shaped)) is not None:
		carrier.update(last_message_actions(ticket, shaped))
	return shaped
