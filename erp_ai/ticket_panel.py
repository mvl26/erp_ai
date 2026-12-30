"""Ticket-page panel (ADR-009, ADR-010, ADR-044): what the bot filled in on a ticket, the conversation with it,
the bot's status on the ticket, and the Duyệt / Từ chối buttons of the ticket's change proposals.

The ticket's fields are read under the caller's own permissions; the conversation and the bot's status are read
by ticket once the caller has passed the panel gate (ADR-010 Amendments 2 and 4). A decision passes the gate on
the proposal's own ticket, then the panel predicate, then its controller method in `PANEL_DECISIONS`
(ADR-044 QĐ 5).
"""

import frappe
from frappe import N_, _
from frappe.core.utils import html_to_plain_text
from frappe.utils import cstr, format_datetime
from helpdesk.utils import is_agent

from erp_ai.agent import bot_status, change_link, documents, lifecycle, messages, resolution_grades
from erp_ai.agent import undo_work as bot_undo
from erp_ai.agent.prompts import RESULT_APPROVED_TEXT, RESULT_REJECTED_TEXT
from erp_ai.constants import AGENT_USER, LOGGER_NAME, PANEL_MAX_MESSAGE_CHARS
from erp_ai.erp_ai_agent.doctype.erp_ai_change_proposal import erp_ai_change_proposal as proposal_form

TICKET_DOCTYPE = "HD Ticket"
# The three fields the bot classifies, with the wording its own "Đã làm" line uses for them.
CLASSIFICATION_LABELS = {"ticket_type": N_("Loại"), "agent_group": N_("Nhóm"), "priority": N_("Ưu tiên")}
# Display order: why it was classified so and how it was scored, what the run concluded and did, who and when.
AI_FIELDS = (
	"ai_classification_reason",
	"ai_confidence",
	"ai_confidence_pct",
	"ai_complexity",
	"ai_importance",
	"ai_score_reason",
	"ai_resolution_hint",
	"ai_analysis",
	"ai_done",
	"ai_pending",
	"ai_manual",
	"ai_classified_by",
	"ai_updated_at",
)


# ADR-044 QĐ 1 (CHG-008 design 3.2): what the panel's Duyệt / Từ chối buttons may do, each a controller method.
# FEAT-007 W2 adds its action here, not a method.
PANEL_DECISIONS = {
	# CHG-010: the panel approves through `panel_approve`, the only path that may approve a console script.
	change_link.ACTION_APPROVE: proposal_form.panel_approve,
	change_link.ACTION_REJECT: proposal_form.reject,
}


# CHG-019: the refusals of a "Cho bot làm" click, shown by the panel as they are.
ORDER_DENIED = N_("Chỉ người có vai trò ERP AI Instructor hoặc người được giao phiếu được cho bot làm.")
ORDER_STALE = N_("Bot đã có tin mới hơn hoặc tin này không còn chờ duyệt.")
# Final review: a click while a run of the ticket is open would merge into that run and never be read.
ORDER_BUSY = N_("Bot đang làm trên phiếu này; bấm Cho bot làm lại khi bot xong.")

# CHG-022: the refusals of "Gỡ" and "Gỡ và làm lại", shown by the panel as they are.
UNDO_DENIED = N_("Chỉ người có vai trò ERP AI Instructor hoặc người được giao phiếu được gỡ việc của bot.")
UNDO_STALE = N_("Việc của bot đã đổi, bấm Gỡ để xem lại.")
UNDO_NOTHING = N_("Không còn việc nào của bot gỡ được trên phiếu này.")
UNDO_BUSY = N_("Bot đang làm trên phiếu này; bấm Gỡ lại khi bot xong.")
UNDO_ALL_FAILED = N_("Không gỡ được việc nào: {reasons}")
# The button messages "Gỡ" sits under: the bot's result to confirm, or the result open Tasks or proposals hold back.
UNDO_ACTIONS = (messages.ACTION_CONFIRM, messages.ACTION_BLOCKED)
# FEAT-008 batch 2: the refusal of a grade click, shown by the panel as it is.
GRADE_DENIED = N_("Chỉ người được giao phiếu hoặc người có vai trò ERP AI Instructor được chấm hướng xử lý.")
# What the panel is shown of an item: the values a restore puts back stay on the server.
UNDO_ITEM_KEYS = ("doctype", "name", "kind", "label", "reason")


def _log_denied(method, ticket, reason):
	"""Ids and reasons only, never ticket content."""
	frappe.logger(LOGGER_NAME).info(f"erp_ai panel denied method={method} ticket={ticket} reason={reason}")


def _require_panel_access(ticket: str | None, *, method: str) -> None:
	"""Shared gate of the panel methods: an active agent who can read the ticket.

	`method` labels the caller ("get", "send", "decide", "result", "order", "undo" or "grade"): it names the log line, and
	every method but "get" also refuses the agent account. A missing ticket is a ticket nobody can read.
	"""
	if not is_agent():
		_log_denied(method, ticket, "not_agent")
		frappe.throw(_("Bạn không có quyền xem khu vực này của phiếu."), frappe.PermissionError)
	if (
		not ticket
		or not frappe.db.exists(TICKET_DOCTYPE, ticket)
		or not frappe.has_permission(TICKET_DOCTYPE, "read", doc=ticket)
	):
		_log_denied(method, ticket, "no_read")
		frappe.throw(_("Bạn không có quyền xem khu vực này của phiếu."), frappe.PermissionError)
	if method != "get" and frappe.session.user == AGENT_USER:
		_log_denied(method, ticket, "agent_user")
		if method == "result":
			frappe.throw(_("Tài khoản agent không được duyệt kết quả."), frappe.PermissionError)
		if method == "send":
			frappe.throw(_("Tài khoản agent không được gửi tin từ khu vực này."), frappe.PermissionError)
		if method == "order":
			frappe.throw(_("Tài khoản agent không được cho bot làm."), frappe.PermissionError)
		if method == "grade":
			frappe.throw(_("Tài khoản agent không được chấm hướng xử lý."), frappe.PermissionError)
		if method == "undo":
			frappe.throw(_("Tài khoản agent không được gỡ việc của bot."), frappe.PermissionError)
		frappe.throw(_("Tài khoản agent không được duyệt hoặc từ chối đề xuất."), frappe.PermissionError)


def _field_text(meta, doc, fieldname):
	value = doc.get(fieldname)
	if not value:
		return None
	fieldtype = meta.get_field(fieldname).fieldtype
	if fieldtype == "Text Editor":
		return html_to_plain_text(value) or None
	if fieldtype == "Datetime":
		return format_datetime(value)
	return cstr(value)


def _ai_fields(ticket: str) -> list[dict]:
	"""The ticket's own record: the classification the bot filled in, then the AI fields."""
	meta = frappe.get_meta(TICKET_DOCTYPE)
	doc = frappe.get_doc(TICKET_DOCTYPE, ticket)
	doc.apply_fieldlevel_read_permissions()
	labels = {**CLASSIFICATION_LABELS, **{name: meta.get_label(name) for name in AI_FIELDS}}
	return [
		{"fieldname": name, "label": _(label), "text": _field_text(meta, doc, name)}
		for name, label in labels.items()
	]


@frappe.whitelist(methods=["POST"])
def get_panel_data(ticket: str) -> dict:
	"""Everything the panel shows for `ticket`, read after the panel gate; writes nothing (ADR-010 QĐ 5).

	Output: exactly {"ticket", "ai_fields", "messages", "proposals", "bot_status", "viewer", "grading"} (ADR-044
	Amendment 1); `grading` is `resolution_grades.panel_view`, None while there is no hint of a done ticket to grade;
	`bot_status` is `bot_status.panel_status` for the ticket and its messages: the status line and the system
	lines anchored under the messages (CHG-009 design 3.1), never a message itself. CHG-019: `viewer` is
	{"can_order", "can_confirm"}, whether the caller may click "Cho bot làm" and the close buttons; the server
	checks again on the click.
	Errors: ValidationError (missing ticket); PermissionError (not an active agent, or no read on the ticket).
	"""
	if not isinstance(ticket, str) or not ticket.strip():
		frappe.throw(_("Thiếu mã phiếu."), frappe.ValidationError)
	ticket = ticket.strip()
	_require_panel_access(ticket, method="get")
	made = documents.by_message(ticket)
	# CHG-029: the file a message of the bot hands over, None on any other message
	thread = [{**message, "document": made.get(message["name"])} for message in messages.thread(ticket)]
	proposals = proposal_form.panel_cards(ticket)
	status = bot_status.panel_status(ticket, [message["name"] for message in thread])
	frappe.logger(LOGGER_NAME).debug(
		f"erp_ai panel read ticket={ticket} messages={len(thread)} proposals={len(proposals)}"
	)
	return {
		"ticket": ticket,
		"ai_fields": _ai_fields(ticket),
		"messages": thread,
		"proposals": proposals,
		"bot_status": status,
		"viewer": {
			"can_order": lifecycle.order_giver(frappe.session.user, ticket),
			"can_confirm": lifecycle.result_confirmer(frappe.session.user, ticket),
		},
		"grading": resolution_grades.panel_view(ticket, frappe.session.user),
	}


@frappe.whitelist(methods=["POST"])
def send_message(ticket: str, text: str) -> dict:
	"""Add the typed text to the ticket's conversation with the bot, owned by the caller (B-6).

	Input: ticket name; text, 1-PANEL_MAX_MESSAGE_CHARS characters after strip().
	Output: {"message": <ERP AI Message name>}. The text is stored as typed, with no keyword and no markup.
	The message handler decides whether the agent runs; the panel only writes the message.
	Errors: PermissionError (not an active agent, no read on the ticket, or the agent account);
	ValidationError (missing ticket, empty or too long text); FrappeTypeError (text not a string).
	"""
	if not isinstance(ticket, str) or not ticket.strip():
		frappe.throw(_("Thiếu mã phiếu."), frappe.ValidationError)
	ticket = ticket.strip()
	_require_panel_access(ticket, method="send")
	if not isinstance(text, str) or not text.strip():
		frappe.throw(_("Nội dung tin trống."), frappe.ValidationError)
	text = text.strip()
	if len(text) > PANEL_MAX_MESSAGE_CHARS:
		frappe.throw(_("Tin dài quá {0} ký tự.").format(PANEL_MAX_MESSAGE_CHARS), frappe.ValidationError)
	name = messages.add_message(ticket, text, trusted=True)
	frappe.logger(LOGGER_NAME).info(f"erp_ai panel send ticket={ticket} message={name}")
	return {"message": name}


@frappe.whitelist(methods=["POST"])
def decide_proposal(name=None, action=None) -> dict:
	"""Approve or reject change proposal `name` from the ticket panel, as the session user (ADR-044 QĐ 5).

	Input: `name` of the proposal; `action`, a key of `PANEL_DECISIONS`. No ticket: the gate reads the proposal's
	own ticket from its record. Neither has a type annotation on purpose: Frappe would refuse a wrong type with its
	own error before the checks below, which answer it as design 3.2 says.
	Output: {"name", "status"}, the result of the controller's `panel_approve` / `reject` (CHG-010:
	`panel_approve` is the approval itself; the form's `approve` refuses a console proposal, else calls it).
	Errors, checked in this order, each writing nothing: ValidationError (`action` not a key of
	`PANEL_DECISIONS`); DoesNotExistError (no such proposal); PermissionError (the panel gate on the proposal's
	ticket, which also refuses the agent account; then the panel predicate: role, not pending, one-click switch
	off, or for a console proposal the console switch off). InvalidTransition: a second call that passed the predicate before the first one wrote.
	"""
	if not isinstance(action, str) or action not in PANEL_DECISIONS:
		frappe.throw(_("Hành động không hợp lệ."), frappe.ValidationError)
	head = proposal_form.proposal_head(name)
	_require_panel_access(head.ticket, method="decide")
	refusal = proposal_form.panel_decision_refusal(head.change_status, console=head.is_console)
	if refusal is not None:
		frappe.logger(LOGGER_NAME).info(f"erp_ai panel decide refused proposal={name} reason={refusal}")
		frappe.throw(_(proposal_form.PANEL_REFUSALS[refusal]), frappe.PermissionError)
	result = PANEL_DECISIONS[action](name)
	frappe.logger(LOGGER_NAME).info(
		f"erp_ai panel decide proposal={name} action={action} status={result['status']}"
	)
	return result


@frappe.whitelist(methods=["POST"])
def approve_steps(ticket: str, message: str) -> dict:
	"""CHG-019: "Cho bot làm" under the bot's newest reply (`messages.button_message`, CHG-021: the bot's notices
	after it do not count): the steps stored on it join the conversation as the caller's message
	(`messages.order_text`), which calls the bot like any message; the run checks the caller's right to order again
	(BUG-009).

	Input: ticket name; `message`, the name of the bot's message whose steps are ordered.
	Output: {"message": <ERP AI Message name>}.
	Errors, each writing nothing: ValidationError (missing ticket; `message` is not the ticket's button message,
	not the bot's, or has no steps: ORDER_STALE; the bot is off, does not take the ticket or still runs on it:
	`lifecycle.order_refusal`, ORDER_BUSY); PermissionError (the panel gate, the agent account, or no right to
	order: ORDER_DENIED).
	"""
	if not isinstance(ticket, str) or not ticket.strip():
		frappe.throw(_("Thiếu mã phiếu."), frappe.ValidationError)
	ticket = ticket.strip()
	_require_panel_access(ticket, method="order")
	if not lifecycle.order_giver(frappe.session.user, ticket):
		_log_denied("order", ticket, "not_instructor")
		frappe.throw(_(ORDER_DENIED), frappe.PermissionError)
	last = messages.button_message(messages.thread(ticket))
	if last is None or last["name"] != message or last["actions"] != messages.ACTION_ORDER:
		frappe.throw(_(ORDER_STALE), frappe.ValidationError)
	# Final review: a click that cannot start its own run is refused, so the order is not written and lost.
	if refusal := lifecycle.order_refusal(ticket):
		frappe.throw(_(refusal), frappe.ValidationError)
	if bot_status.panel_status(ticket, [])["state"] == bot_status.STATE_RUNNING:
		frappe.throw(_(ORDER_BUSY), frappe.ValidationError)
	name = messages.add_order(ticket, last["approval_steps"])
	frappe.logger(LOGGER_NAME).info(f"erp_ai panel order ticket={ticket} message={message} order={name}")
	return {"message": name}


RESULT_ACTIONS = ("approve", "reject")


@frappe.whitelist(methods=["POST"])
def decide_result(ticket: str, action: str) -> dict:
	"""CHG-017: the person's verdict on the bot's finished work, from the buttons under its guidance.

	Input: ticket name; `action` "approve" (the ticket moves to Resolved through `lifecycle`, and one closing line
	joins the conversation) or "reject" (the fixed text `RESULT_REJECTED_TEXT` joins it as the person's message,
	which calls the bot: it asks what fell short).
	Output: {"message": <ERP AI Message name>} and, for approve, "status".
	Errors, each writing nothing: ValidationError (missing ticket, `action` unknown, no finished work to confirm
	under the newest message, open Tasks or proposals left (CHG-019: the text names how many), or the ticket may not
	change status); PermissionError (the panel gate, the agent account, or not the ticket's creator nor an ERP AI
	Instructor).
	"""
	if not isinstance(ticket, str) or not ticket.strip():
		frappe.throw(_("Thiếu mã phiếu."), frappe.ValidationError)
	ticket = ticket.strip()
	if not isinstance(action, str) or action not in RESULT_ACTIONS:
		frappe.throw(_("Hành động không hợp lệ."), frappe.ValidationError)
	_require_panel_access(ticket, method="result")
	if not lifecycle.result_confirmer(frappe.session.user, ticket):
		_log_denied("result", ticket, "not_confirmer")
		frappe.throw(
			_("Chỉ người tạo phiếu hoặc người có vai trò ERP AI Instructor được duyệt kết quả."),
			frappe.PermissionError,
		)
	newest = messages.last_message_actions(ticket, messages.thread(ticket))
	if newest["actions"] == messages.ACTION_BLOCKED:
		frappe.throw(newest["blockers"]["text"], frappe.ValidationError)
	if newest["actions"] != messages.ACTION_CONFIRM:
		frappe.throw(_("Bot chưa có kết quả nào để duyệt trên phiếu này."), frappe.ValidationError)
	if action == "reject":
		name = messages.add_result_line(ticket, RESULT_REJECTED_TEXT)
		frappe.logger(LOGGER_NAME).info(f"erp_ai panel result ticket={ticket} action=reject message={name}")
		return {"message": name}
	lifecycle.resolve_by_person(ticket, frappe.session.user)
	name = messages.add_result_line(ticket, RESULT_APPROVED_TEXT)
	frappe.logger(LOGGER_NAME).info(f"erp_ai panel result ticket={ticket} action=approve message={name}")
	return {"message": name, "status": lifecycle.STATUS_RESOLVED}


@frappe.whitelist(methods=["POST"])
def grade_resolution(ticket=None, grade=None, note="") -> dict:
	"""FEAT-008 batch 2: the caller's grade of the bot's "Hướng xử lý" on a done ticket; a new grade replaces the old.

	Input: ticket name; `grade`, one of `GRADES`; `note`, the right way, required unless `Đúng`. No type annotations,
	so a wrong type is answered by the checks below and not by Frappe.
	Output: {"grade"}.
	Errors, each writing nothing: ValidationError (missing ticket, or `resolution_grades.grade` refuses the values or
	finds nothing to grade); PermissionError (the panel gate, the agent account, or not a handler: GRADE_DENIED).
	"""
	if not isinstance(ticket, str) or not ticket.strip():
		frappe.throw(_("Thiếu mã phiếu."), frappe.ValidationError)
	ticket = ticket.strip()
	_require_panel_access(ticket, method="grade")
	if not resolution_grades.can_grade(frappe.session.user, ticket):
		_log_denied("grade", ticket, "not_handler")
		frappe.throw(_(GRADE_DENIED), frappe.PermissionError)
	result = resolution_grades.grade(ticket, grade, note)
	frappe.logger(LOGGER_NAME).info(f"erp_ai panel grade ticket={ticket} grade={result['grade']}")
	return result


def _undo_gate(ticket, *, no_button: str) -> str:
	"""CHG-022: the checks "Gỡ" and "Gỡ và làm lại" share, in this order, each writing nothing: a ticket is given, the
	panel gate (which refuses the agent account), the right to order the bot (UNDO_DENIED), and the button message
	of the thread offers "Gỡ" (`actions` confirm or blocked; else `no_button`, ValidationError). Returns the ticket."""
	if not isinstance(ticket, str) or not ticket.strip():
		frappe.throw(_("Thiếu mã phiếu."), frappe.ValidationError)
	ticket = ticket.strip()
	_require_panel_access(ticket, method="undo")
	if not lifecycle.order_giver(frappe.session.user, ticket):
		_log_denied("undo", ticket, "not_instructor")
		frappe.throw(_(UNDO_DENIED), frappe.PermissionError)
	# `thread` gives the button message the actions of `messages.last_message_actions`
	last = messages.button_message(messages.thread(ticket))
	if last is None or last["actions"] not in UNDO_ACTIONS:
		frappe.throw(_(no_button), frappe.ValidationError)
	return ticket


def _shown_item(item: dict) -> dict:
	return {key: item[key] for key in UNDO_ITEM_KEYS if key in item}


@frappe.whitelist(methods=["POST"])
def undo_preview(ticket: str) -> dict:
	"""CHG-022: what "Gỡ" would undo of the bot's work on the ticket, and what it keeps (`undo_work.plan`); writes
	nothing.

	Input: ticket name.
	Output: {"undo", "keep", "token"}: each item {doctype, name, kind, label} and, for a kept one, its reason (the
	values a restore puts back stay on the server); `token` goes back with "Gỡ và làm lại".
	Errors, each writing nothing: ValidationError (missing ticket; the button message offers no "Gỡ", or nothing is
	left to undo: UNDO_NOTHING); PermissionError (the panel gate, the agent account, or no right to order:
	UNDO_DENIED).
	"""
	ticket = _undo_gate(ticket, no_button=UNDO_NOTHING)
	plan = bot_undo.plan(ticket)
	if not plan["undo"]:
		frappe.throw(_(UNDO_NOTHING), frappe.ValidationError)
	frappe.logger(LOGGER_NAME).info(
		f"erp_ai panel undo_preview ticket={ticket} undo={len(plan['undo'])} keep={len(plan['keep'])}"
	)
	return {
		"undo": [_shown_item(item) for item in plan["undo"]],
		"keep": [_shown_item(item) for item in plan["keep"]],
		"token": plan["token"],
	}


@frappe.whitelist(methods=["POST"])
def undo_work(ticket: str, token: str) -> dict:
	"""CHG-022: "Gỡ và làm lại": undo, as the caller, what `undo_preview` listed (one `bot_action` row, written by
	`undo_work.run`), then the caller's message saying what was undone, kept and failed (`messages.redo_text`), which
	calls the bot: it proposes another way.

	Input: ticket name; `token`, the one `undo_preview` gave.
	Output: {"message": <ERP AI Message name>, "done": <items undone>, "failed": <items that failed>}.
	Errors: ValidationError, each writing nothing (missing ticket; the button message no longer offers "Gỡ", or the
	bot's work changed since the preview, a second click among them: UNDO_STALE; the bot is off or does not take the
	ticket: `lifecycle.order_refusal`; a run of the ticket still open: UNDO_BUSY; nothing left to undo:
	UNDO_NOTHING); PermissionError (the panel gate, the agent account, or no right to order: UNDO_DENIED);
	ValidationError UNDO_ALL_FAILED when no item could be undone: its log row stays, no message is written.
	"""
	ticket = _undo_gate(ticket, no_button=UNDO_STALE)
	# As "Cho bot làm": a click that cannot start its own run is refused, so the redo message is not lost.
	if refusal := lifecycle.order_refusal(ticket):
		frappe.throw(_(refusal), frappe.ValidationError)
	if bot_status.panel_status(ticket, [])["state"] == bot_status.STATE_RUNNING:
		frappe.throw(_(UNDO_BUSY), frappe.ValidationError)
	plan = bot_undo.plan(ticket)
	if plan["token"] != token:
		frappe.throw(_(UNDO_STALE), frappe.ValidationError)
	if not plan["undo"]:
		frappe.throw(_(UNDO_NOTHING), frappe.ValidationError)
	result = bot_undo.run(ticket, frappe.session.user, plan["undo"])
	done, failed = result["done"], result["failed"]
	frappe.logger(LOGGER_NAME).info(
		f"erp_ai panel undo ticket={ticket} done={len(done)} failed={len(failed)}"
	)
	if not done:
		reasons = "; ".join(item["reason"] for item in failed)
		frappe.throw(_(UNDO_ALL_FAILED).format(reasons=reasons), frappe.ValidationError)
	name = messages.add_redo_order(ticket, messages.redo_text(done, plan["keep"], failed))
	return {"message": name, "done": len(done), "failed": len(failed)}
