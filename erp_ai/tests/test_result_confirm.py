"""CHG-017: the Duyệt / Không duyệt buttons under the bot's finished work."""

from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from helpdesk.test_utils import create_agent, make_ticket

from erp_ai import ticket_panel
from erp_ai.agent import lifecycle, messages, prompts, run_log, undo_work
from erp_ai.constants import (
	AGENT_USER,
	EVENT_CALL_RECEIVED,
	EVENT_RUN_DONE,
	LOG_DOCTYPE,
	LOG_ENTRY_RUN_EVENT,
	MESSAGE_DOCTYPE,
	ROLE_INSTRUCTOR,
	SETTING_DOCTYPE,
	TRIGGER_COMMENT_MENTION,
)
from erp_ai.test_utils import (
	keep_agent_settings,
	make_log_entry,
	post_bot_guidance,
	read_as_vietnamese,
	set_agent_settings,
	set_result_confirm_ready,
	stub_job_states,
)

INSTRUCTOR = "result.instructor@example.com"
PLAIN_AGENT = "result.plain@example.com"
CREATOR = "result.creator@example.com"


def _say(ticket, text, user, reply_kind=None):
	frappe.set_user(user)
	try:
		return messages.add_message(ticket, text, trusted=True, reply_kind=reply_kind)
	finally:
		frappe.set_user("Administrator")


class ResultCase(FrappeTestCase):
	def setUp(self):
		for user in (INSTRUCTOR, PLAIN_AGENT, CREATOR, AGENT_USER):
			self.addCleanup(frappe.clear_cache, user=user)
		self.addCleanup(frappe.db.rollback)
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user("Administrator")
		keep_agent_settings(self)
		stub_job_states(self, {})
		set_result_confirm_ready()
		if not frappe.db.exists("Role", ROLE_INSTRUCTOR):
			frappe.get_doc({"doctype": "Role", "role_name": ROLE_INSTRUCTOR}).insert(ignore_permissions=True)
		for email in (INSTRUCTOR, PLAIN_AGENT, CREATOR):
			create_agent(email)
		frappe.get_doc("User", INSTRUCTOR).add_roles(ROLE_INSTRUCTOR)
		self.ticket = make_ticket(subject="ERPAI-TEST result", raised_by="result.requester@example.com").name
		frappe.db.set_value("HD Ticket", self.ticket, "owner", CREATOR, update_modified=False)
		enqueue = patch("erp_ai.handlers.enqueue_agent_run")
		self.enqueue = enqueue.start()
		self.addCleanup(enqueue.stop)

	def _flags(self):
		return [m["actions"] for m in messages.thread(self.ticket)]  # CHG-019: the newest message's buttons

	def _decide(self, action, user=INSTRUCTOR):
		frappe.set_user(user)
		try:
			return ticket_panel.decide_result(self.ticket, action)
		finally:
			frappe.set_user("Administrator")

	def _status(self):
		return frappe.db.get_value("HD Ticket", self.ticket, "status")


class TestResultButtonsShown(ResultCase):
	def test_shown_under_a_guidance_with_done_work_and_nothing_pending(self):
		post_bot_guidance(self.ticket)

		self.assertEqual(self._flags(), ["confirm"])  # CHG-019

	def test_not_shown_when_nothing_was_done(self):
		# CHG-019: a "Chờ duyệt" list no longer hides the buttons (the proposals' own status does, test_messages)
		post_bot_guidance(self.ticket, done=())
		self.assertEqual(self._flags(), [""])

	def test_not_shown_once_the_ticket_is_resolved_or_closed(self):
		post_bot_guidance(self.ticket)
		for status in (lifecycle.STATUS_RESOLVED, lifecycle.STATUS_CLOSED):
			with self.subTest(status=status):
				frappe.db.set_value("HD Ticket", self.ticket, "status", status, update_modified=False)
				self.assertEqual(self._flags(), [""])  # CHG-019

	def test_not_shown_where_the_bot_must_not_change_the_status(self):
		post_bot_guidance(self.ticket)
		frappe.db.set_value("HD Ticket", self.ticket, "ai_score_reason", "Chỉ đạo BGĐ", update_modified=False)

		self.assertEqual(self._flags(), [""])  # CHG-019

	def test_shown_when_the_origin_field_is_not_configured_but_not_on_a_category_e_ticket(self):
		post_bot_guidance(self.ticket)
		set_agent_settings(field_origin="", origin_board_value="")
		frappe.db.value_cache.pop(SETTING_DOCTYPE, None)
		self.assertEqual(self._flags(), ["confirm"])  # CHG-019

		with patch("erp_ai.agent.policy.latest_classification", return_value=("E", 0)):
			self.assertEqual(self._flags(), [""])  # CHG-019

	def test_confirm_stays_when_a_notice_of_the_bot_follows(self):
		# CHG-021: the result line of a proposal or a reminder is a message of the bot, after its reply
		post_bot_guidance(self.ticket)
		_say(self.ticket, "kết quả đề xuất CP-1: Đã áp dụng", AGENT_USER)
		self.assertEqual(self._flags(), ["confirm", ""])

		self.assertIn("message", self._decide("reject"))

	def test_hidden_while_the_bot_is_to_answer_and_after_a_reject_until_the_person_answers(self):
		# CHG-019: the buttons sit under the newest message only, and only under a reply of the bot
		post_bot_guidance(self.ticket)
		_say(self.ticket, "Thêm việc B", INSTRUCTOR)
		self.assertEqual(self._flags(), ["", ""])
		_say(self.ticket, "Đã làm B", AGENT_USER, "de_xuat")
		self.assertEqual(self._flags(), ["", "", "confirm"])
		_say(self.ticket, prompts.RESULT_REJECTED_TEXT, INSTRUCTOR)
		_say(self.ticket, "Kết quả chưa đạt ở điểm nào?", AGENT_USER, "de_xuat")
		self.assertNotIn("confirm", self._flags())
		_say(self.ticket, "Thiếu mục C", INSTRUCTOR)
		_say(self.ticket, "Đã làm C", AGENT_USER, "de_xuat")
		self.assertEqual(self._flags()[-1], "confirm")


class TestApproveResult(ResultCase):
	def test_instructor_approve_resolves_the_ticket_and_closes_the_conversation_quietly(self):
		post_bot_guidance(self.ticket)

		result = self._decide("approve")

		self.assertEqual(result["status"], lifecycle.STATUS_RESOLVED)
		self.assertEqual(self._status(), lifecycle.STATUS_RESOLVED)
		last = messages.thread(self.ticket)[-1]
		self.assertEqual((last["text"], last["is_bot"]), (prompts.RESULT_APPROVED_TEXT, False))
		self.enqueue.assert_not_called()
		row = frappe.get_all(
			LOG_DOCTYPE,
			filters={"ticket": self.ticket, "entry_type": run_log.ENTRY_TYPE_BOT_ACTION},
			fields=["instructor", "actions"],
		)[0]
		self.assertEqual(row.instructor, INSTRUCTOR)
		self.assertIn(lifecycle.TOOL_RESOLVE_ON_RESULT_APPROVED, row.actions)
		self.assertNotIn("confirm", self._flags())  # CHG-019

	def test_the_creator_may_approve_without_the_instructor_role(self):
		post_bot_guidance(self.ticket)

		self._decide("approve", user=CREATOR)

		self.assertEqual(self._status(), lifecycle.STATUS_RESOLVED)

	def test_nobody_else_may_decide_and_nothing_is_written(self):
		post_bot_guidance(self.ticket)
		before = self._status()
		for user in (PLAIN_AGENT, AGENT_USER, "Guest"):
			for action in ("approve", "reject"):
				with self.subTest(user=user, action=action), self.assertRaises(frappe.PermissionError):
					self._decide(action, user=user)
		self.assertEqual(self._status(), before)
		self.assertEqual(len(messages.thread(self.ticket)), 1)

	def test_refused_without_finished_work_or_with_an_unknown_action(self):
		with self.assertRaises(frappe.ValidationError):
			self._decide("approve")
		post_bot_guidance(self.ticket, done=(), pending=["Đề xuất CP-1"])
		with self.assertRaises(frappe.ValidationError):
			self._decide("approve")
		with self.assertRaises(frappe.ValidationError):
			self._decide("resolve")
		self.assertNotEqual(self._status(), lifecycle.STATUS_RESOLVED)


class TestRejectResult(ResultCase):
	def test_reject_sends_the_fixed_message_and_calls_the_bot_without_changing_the_status(self):
		post_bot_guidance(self.ticket)
		before = self._status()

		result = self._decide("reject")

		self.assertEqual(self._status(), before)
		row = frappe.db.get_value(MESSAGE_DOCTYPE, result["message"], ["owner", "content"], as_dict=True)
		self.assertEqual((row.owner, row.content), (INSTRUCTOR, prompts.RESULT_REJECTED_TEXT))
		self.enqueue.assert_called_once()
		self.assertEqual(self.enqueue.call_args.args[:2], (self.ticket, TRIGGER_COMMENT_MENTION))

	def test_the_reject_message_gets_the_ask_one_question_task(self):
		def task(content):
			conversation = [{"author": "A", "role": "chỉ thị", "content": content}]
			return prompts.build_initial_message(
				{"subject": "s"}, [], TRIGGER_COMMENT_MENTION, None, conversation=conversation
			)

		rejected, other = task(prompts.RESULT_REJECTED_TEXT), task("Thêm việc B")

		self.assertIn(prompts.TASK_RESULT_REJECTED, rejected)
		self.assertNotIn(prompts.TASK_COMMENT, rejected)
		self.assertIn(prompts.TASK_COMMENT, other)
		self.assertNotIn(prompts.TASK_RESULT_REJECTED, other)


class TestResultLinks(ResultCase):
	def _log(self, *entries):
		run_log.write_bot_action(
			trigger=run_log.TRIGGER_SCHEDULED_JOB,
			ticket=self.ticket,
			actions=[run_log.action_entry(tool, doctype, name, ok) for tool, doctype, name, ok in entries],
		)

	def test_links_to_what_the_bot_wrote_above_the_buttons_and_nothing_else(self):
		post_bot_guidance(self.ticket)
		self._log(
			("api_update_record", "Role", ROLE_INSTRUCTOR, True),
			("api_update_record", "Role", "No such role", True),
			("api_delete_record", "Role", "Desk User", True),
			("api_update_record", "Role", "Guest", False),
			("api_update_record", "HD Ticket", self.ticket, True),
		)

		(guidance,) = messages.thread(self.ticket)

		self.assertEqual(guidance["actions"], "confirm")  # CHG-019
		self.assertEqual(
			guidance["result_links"],
			[{"label": f"Role {ROLE_INSTRUCTOR}", "url": "/app/role/ERP%20AI%20Instructor"}],
		)

	def test_a_record_the_reader_may_not_open_is_not_linked(self):
		post_bot_guidance(self.ticket)
		self._log(("api_update_record", "Role", ROLE_INSTRUCTOR, True))

		with patch("frappe.has_permission", side_effect=lambda doctype, *a, **k: doctype != "Role"):
			(guidance,) = messages.thread(self.ticket)

		self.assertEqual(guidance["result_links"], [])


class TestUndoCount(ResultCase):
	"""CHG-022: the button message says how many records "Gỡ" would undo."""

	def _bot_record(self, doctype, **values) -> str:
		frappe.set_user(AGENT_USER)
		try:
			return frappe.get_doc({"doctype": doctype, **values}).insert(ignore_permissions=True).name
		finally:
			frappe.set_user("Administrator")

	def _reason(self, tool, doctype, name):
		make_log_entry(
			entry_type="reason",
			trigger="comment_mention",
			ticket=self.ticket,
			actions=[run_log.action_entry(tool, doctype, name, True, value_after={"x": 1})],
			value_before={f"{tool}#1": None},
			value_after={f"{tool}#1": {"name": name}},
		)

	def test_confirm_counts_what_can_be_undone(self):
		post_bot_guidance(self.ticket)
		todo = self._bot_record("ToDo", description="ERPAI-TEST bot")
		self._reason("api_create_record", "ToDo", todo)

		(guidance,) = messages.thread(self.ticket)

		self.assertEqual((guidance["actions"], guidance["undo_count"]), ("confirm", 1))

	def test_blocked_counts_the_open_task_the_bot_created(self):
		post_bot_guidance(self.ticket)
		task = self._bot_record("Task", subject="ERPAI-TEST bot task", description="x", ai_ticket=self.ticket)
		self._reason("create_task", "Task", task)

		(guidance,) = messages.thread(self.ticket)

		self.assertEqual((guidance["actions"], guidance["undo_count"]), ("blocked", 1))

	def test_nothing_left_of_the_bots_work_counts_zero(self):
		post_bot_guidance(self.ticket)

		(guidance,) = messages.thread(self.ticket)

		self.assertEqual((guidance["actions"], guidance["undo_count"]), ("confirm", 0))

	def test_an_error_in_the_undo_list_counts_zero_and_is_logged(self):
		# R18: one record plan() cannot read must not break the panel
		post_bot_guidance(self.ticket)
		todo = self._bot_record("ToDo", description="ERPAI-TEST bot")
		self._reason("api_create_record", "ToDo", todo)

		queued = list(frappe.local.message_log)

		def plan(ticket):
			frappe.throw("bản ghi hỏng")

		with patch.object(undo_work, "plan", side_effect=plan), patch.object(frappe, "log_error") as logged:
			(guidance,) = messages.thread(self.ticket)
			frappe.set_user(INSTRUCTOR)
			try:
				panel = ticket_panel.get_panel_data(self.ticket)
			finally:
				frappe.set_user("Administrator")

		self.assertEqual((guidance["actions"], guidance["undo_count"]), ("confirm", 0))
		self.assertEqual(
			(panel["messages"][-1]["actions"], panel["messages"][-1]["undo_count"]), ("confirm", 0)
		)
		undo_logs = [
			call.kwargs for call in logged.call_args_list if "CHG-022" in call.kwargs.get("title", "")
		]
		self.assertEqual(len(undo_logs), 2)
		self.assertIn(f"ticket={self.ticket}", undo_logs[0]["message"])
		# the error's message does not reach the reader as a dialog
		self.assertEqual(frappe.local.message_log, queued)

	def test_an_order_message_counts_zero(self):
		todo = self._bot_record("ToDo", description="ERPAI-TEST bot")
		self._reason("api_create_record", "ToDo", todo)
		_say(self.ticket, "Kế hoạch", AGENT_USER, "de_xuat")
		name = frappe.get_all(MESSAGE_DOCTYPE, filters={"ticket": self.ticket}, pluck="name")[0]
		frappe.db.set_value(MESSAGE_DOCTYPE, name, "approval_steps", '["Bước A"]')

		(order,) = messages.thread(self.ticket)

		self.assertEqual((order["actions"], order["undo_count"]), ("order", 0))


class OrderCase(ResultCase):
	"""CHG-019: a bot message with steps, and "Cho bot làm" clicked as a given user."""

	def setUp(self):
		super().setUp()
		read_as_vietnamese(self)
		# The ticket-creation run make_ticket queued never ends in a test: its open call would read as a run in
		# progress, which refuses every click (TestApproveStepsNeedsItsOwnRun).
		frappe.db.delete(LOG_DOCTYPE, {"ticket": self.ticket, "entry_type": LOG_ENTRY_RUN_EVENT})

	STEPS = ("Tạo đề xuất lệnh bench cho 00044", "Báo kết quả trên phiếu")

	def _bot(self, text="Kế hoạch. Độ tin cậy: 90%", steps=None, reply_kind="de_xuat"):
		frappe.set_user(AGENT_USER)
		try:
			return messages.add_message(
				self.ticket, text, trusted=True, approval_steps=steps, reply_kind=reply_kind
			)
		finally:
			frappe.set_user("Administrator")

	def _order(self, message, user=INSTRUCTOR):
		frappe.set_user(user)
		try:
			return ticket_panel.approve_steps(self.ticket, message)
		finally:
			frappe.set_user("Administrator")

	def _count(self):
		return frappe.db.count(MESSAGE_DOCTYPE, {"ticket": self.ticket})


class TestApproveSteps(OrderCase):
	"""CHG-019: "Cho bot làm" sends the steps stored on the bot's newest message, as the person who clicked."""

	def test_approve_steps_sends_the_stored_steps_as_the_clicker(self):
		message = self._bot(steps=list(self.STEPS))

		result = self._order(message)

		row = frappe.db.get_value(MESSAGE_DOCTYPE, result["message"], ["owner", "content"], as_dict=True)
		self.assertEqual(row.owner, INSTRUCTOR)
		self.assertEqual(
			row.content,
			"Cho bot làm các bước sau, đúng phạm vi đã nêu:\n"
			"- Tạo đề xuất lệnh bench cho 00044\n- Báo kết quả trên phiếu",
		)
		self.assertEqual(prompts.APPROVE_STEPS_TEXT, "Cho bot làm các bước sau, đúng phạm vi đã nêu:")
		self.enqueue.assert_called_once()
		self.assertEqual(self.enqueue.call_args.args[:2], (self.ticket, TRIGGER_COMMENT_MENTION))

	def test_approve_steps_needs_the_right_to_order(self):
		message = self._bot(steps=list(self.STEPS))
		with self.assertRaises(frappe.PermissionError) as denied:
			self._order(message, user=PLAIN_AGENT)
		self.assertIn(ticket_panel.ORDER_DENIED, str(denied.exception))
		self.assertEqual(
			ticket_panel.ORDER_DENIED,
			"Chỉ người có vai trò ERP AI Instructor hoặc người được giao phiếu được cho bot làm.",
		)
		with self.assertRaises(frappe.PermissionError) as agent:
			self._order(message, user=AGENT_USER)
		self.assertIn("Tài khoản agent không được cho bot làm.", str(agent.exception))
		self.assertEqual(self._count(), 1)
		self.enqueue.assert_not_called()

	def test_approve_steps_refuses_an_older_message(self):
		older = self._bot(steps=list(self.STEPS))
		self._bot("Hết lượt chạy hôm nay.", reply_kind=None)
		without = self._bot("Kế hoạch không có bước. Độ tin cậy: 90%")
		for message in (older, without, "no-such-message"):
			with self.subTest(message=message), self.assertRaises(frappe.ValidationError) as stale:
				self._order(message)
			self.assertIn(ticket_panel.ORDER_STALE, str(stale.exception))
		self.assertEqual(ticket_panel.ORDER_STALE, "Bot đã có tin mới hơn hoặc tin này không còn chờ duyệt.")
		self.assertEqual(self._count(), 3)

	def test_approve_steps_accepts_the_reply_a_notice_follows(self):
		# CHG-021: a reminder or a result line of the bot comes after the steps; the click still orders them
		message = self._bot(steps=list(self.STEPS))
		self._bot("Nhắc hạn: phiếu đã quá hạn.", reply_kind=None)
		self.assertEqual([m["actions"] for m in messages.thread(self.ticket)], ["order", ""])

		self.assertIn("message", self._order(message))
		self.assertEqual(self._count(), 3)
		self.enqueue.assert_called_once()

	def test_second_click_is_refused(self):
		message = self._bot(steps=list(self.STEPS))
		self._order(message)
		with self.assertRaises(frappe.ValidationError):
			self._order(message)
		self.assertEqual(self._count(), 2)
		self.enqueue.assert_called_once()

	def test_approve_steps_on_another_ticket_message_is_stale(self):
		other = make_ticket(subject="ERPAI-TEST other").name
		frappe.set_user(AGENT_USER)
		try:
			message = messages.add_message(
				other, "x", trusted=True, approval_steps=["A"], reply_kind="de_xuat"
			)
		finally:
			frappe.set_user("Administrator")
		self._bot(steps=list(self.STEPS))
		with self.assertRaises(frappe.ValidationError):
			self._order(message)


class TestApproveStepsNeedsItsOwnRun(OrderCase):
	"""Final review: a click that could not start its own run (bot off, ticket not taken, a run still open) would be
	written and never read, and the button would be gone; it is refused, nothing written, the button stays."""

	def _refused(self, message, text):
		with self.assertRaises(frappe.ValidationError) as refused:
			self._order(message)
		self.assertIn(text, str(refused.exception))
		self.assertEqual(self._count(), 1)
		self.enqueue.assert_not_called()
		self.assertEqual(messages.thread(self.ticket)[-1]["actions"], "order")

	def test_refused_while_a_run_of_the_ticket_is_open(self):
		message = self._bot(steps=list(self.STEPS))
		run_log.record_event(
			ticket=self.ticket, trigger=TRIGGER_COMMENT_MENTION, code=EVENT_CALL_RECEIVED, run_id="run-open"
		)
		self._refused(message, ticket_panel.ORDER_BUSY)
		self.assertEqual(
			ticket_panel.ORDER_BUSY, "Bot đang làm trên phiếu này; bấm Cho bot làm lại khi bot xong."
		)
		run_log.record_event(
			ticket=self.ticket, trigger=TRIGGER_COMMENT_MENTION, code=EVENT_RUN_DONE, run_id="run-open"
		)
		self._order(message)
		self.enqueue.assert_called_once()

	def test_refused_when_the_bot_is_off_or_the_ticket_not_taken(self):
		message = self._bot(steps=list(self.STEPS))
		set_agent_settings(enabled=0)
		self._refused(message, lifecycle.ORDER_OFF)
		set_agent_settings(enabled=1)
		frappe.db.set_value("HD Ticket", self.ticket, "subject", "[NOAI] x", update_modified=False)
		with patch("erp_ai.agent.policy.send_refusal", return_value="opted_out"):
			self._refused(message, lifecycle.ORDER_OFF)


class TestViewer(ResultCase):
	"""CHG-019: the panel says who may click: an order needs the right to order, a confirm the right to confirm."""

	def _viewer(self, user):
		frappe.set_user(user)
		try:
			return ticket_panel.get_panel_data(self.ticket)["viewer"]
		finally:
			frappe.set_user("Administrator")

	def test_viewer_flags(self):
		self.assertEqual(self._viewer(INSTRUCTOR), {"can_order": True, "can_confirm": True})
		self.assertEqual(self._viewer(PLAIN_AGENT), {"can_order": False, "can_confirm": False})
		self.assertEqual(self._viewer(CREATOR), {"can_order": False, "can_confirm": True})


class TestDecideResultBlocked(ResultCase):
	def test_decide_result_refused_while_blocked(self):
		post_bot_guidance(self.ticket)
		task = frappe.get_doc(
			{"doctype": "Task", "subject": "ERPAI-TEST open", "description": "x", "ai_ticket": self.ticket}
		).insert(ignore_permissions=True)
		before = self._status()
		for action in ("approve", "reject"):
			with self.subTest(action=action), self.assertRaises(frappe.ValidationError) as blocked:
				self._decide(action)
			self.assertIn(
				"Chưa chuyển phiếu sang Resolved được: còn 1 Task đang mở, 0 đề xuất chưa xong.",
				str(blocked.exception),
			)
		self.assertEqual(self._status(), before)
		self.assertEqual(len(messages.thread(self.ticket)), 1)
		frappe.db.set_value("Task", task.name, "status", "Completed")
		self._decide("approve")
		self.assertEqual(self._status(), lifecycle.STATUS_RESOLVED)


class TestResultTexts(ResultCase):
	"""CHG-019: new fixed texts for the two close buttons; the texts written before still mean the same."""

	OLD_APPROVED = "Đã duyệt kết quả: phiếu chuyển sang Resolved."
	OLD_REJECTED = "Không duyệt kết quả: bot hỏi tôi chưa đạt ở điểm nào."

	def test_new_texts(self):
		self.assertEqual(prompts.RESULT_APPROVED_TEXT, "Đã xác nhận xong: phiếu chuyển sang Resolved.")
		self.assertEqual(prompts.RESULT_REJECTED_TEXT, "Chưa đạt: bot hỏi tôi chưa đạt ở điểm nào.")
		self.assertEqual(prompts.RESULT_APPROVED_TEXTS, (prompts.RESULT_APPROVED_TEXT, self.OLD_APPROVED))
		self.assertEqual(prompts.RESULT_REJECTED_TEXTS, (prompts.RESULT_REJECTED_TEXT, self.OLD_REJECTED))
		# the task of the run a "Chưa đạt" click starts names the button by its new name
		self.assertIn("Người dùng bấm Chưa đạt cho kết quả bạn đã làm", prompts.TASK_RESULT_REJECTED)

	def test_old_approved_text_calls_no_run(self):
		for text in (self.OLD_APPROVED, f" {prompts.RESULT_APPROVED_TEXT}\n"):
			with self.subTest(text=text):
				_say(self.ticket, text, INSTRUCTOR)
		self.enqueue.assert_not_called()

	def test_old_rejected_text_still_blocks_the_confirm_and_asks_what_fell_short(self):
		post_bot_guidance(self.ticket)
		_say(self.ticket, self.OLD_REJECTED, INSTRUCTOR)
		_say(self.ticket, "Kết quả chưa đạt ở điểm nào?", AGENT_USER, "de_xuat")
		self.assertNotIn("confirm", self._flags())
		conversation = [{"author": "A", "role": "chỉ thị", "content": self.OLD_REJECTED}]
		task = prompts.build_initial_message(
			{"subject": "s"}, [], TRIGGER_COMMENT_MENTION, None, conversation=conversation
		)
		self.assertIn(prompts.TASK_RESULT_REJECTED, task)

	def test_the_buttons_write_the_new_texts(self):
		post_bot_guidance(self.ticket)
		rejected = self._decide("reject")["message"]
		self.assertEqual(
			frappe.db.get_value(MESSAGE_DOCTYPE, rejected, "content"), prompts.RESULT_REJECTED_TEXT
		)
		_say(self.ticket, "Thiếu mục C", INSTRUCTOR)
		_say(self.ticket, "Đã làm C", AGENT_USER, "de_xuat")
		approved = self._decide("approve")["message"]
		self.assertEqual(
			frappe.db.get_value(MESSAGE_DOCTYPE, approved, "content"), prompts.RESULT_APPROVED_TEXT
		)
