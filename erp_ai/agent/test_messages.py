import json
from unittest.mock import patch

import frappe
from frappe.realtime import get_doc_room
from frappe.tests.utils import FrappeTestCase
from helpdesk.test_utils import make_ticket

from erp_ai.agent import lifecycle, messages, prompts, run_log
from erp_ai.agent.messages import (
	add_message,
	button_message,
	history,
	is_plan_approval,
	thread,
	typed_by_people,
)
from erp_ai.agent.ops_data import BA_NOTE_MARKER
from erp_ai.agent.prompts import APPROVE_STEPS_TEXT
from erp_ai.agent.tools import write_ticket
from erp_ai.agent.tools.write_ticket import GUIDANCE_MARKER
from erp_ai.constants import (
	AGENT_USER,
	CHANGE_STATUS_APPLIED,
	CHANGE_STATUS_APPLYING,
	CHANGE_STATUS_APPROVED,
	CHANGE_STATUS_PENDING,
	CHANGE_STATUS_UNDOING,
	MAX_ASK_STREAK,
	MESSAGE_DOCTYPE,
	PROPOSAL_DOCTYPE,
	ROLE_INSTRUCTOR,
)
from erp_ai.test_utils import pin_agent_roles, post_bot_guidance
from erp_ai.tests.test_result_confirm import INSTRUCTOR, ResultCase

NO_ROLE_USER = "messages.norole@example.com"
HUMAN_USER = "messages.human@example.com"


def _make_user(email):
	if frappe.db.exists("User", email):
		return
	user = frappe.new_doc("User")
	user.update({"email": email, "first_name": email.split("@")[0], "send_welcome_email": 0})
	user.insert(ignore_permissions=True)


class TestMessages(FrappeTestCase):
	def setUp(self):
		self.addCleanup(frappe.db.rollback)
		self.addCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user("Administrator")
		_make_user(NO_ROLE_USER)
		_make_user(HUMAN_USER)
		self.ticket = make_ticket().name

	def count(self):
		return frappe.db.count(MESSAGE_DOCTYPE, {"ticket": self.ticket})

	def _person_message(self, text, ticket=None) -> str:
		with patch.object(frappe, "enqueue"):
			return add_message(ticket or self.ticket, text, trusted=True)

	def test_is_plan_approval_exact_text_after_strip(self):
		# CHG-019: the approval is the "Cho bot làm" message: its first line, then one "- " line per step
		order = messages.order_text(["Tạo Task A (2 giờ)", "Tạo Task B (1 giờ)"])
		for text, expected in (
			(order, True),
			(f"  {order}\n", True),
			(f"{order}\nvà tạo thêm Task", False),
			(APPROVE_STEPS_TEXT, False),
			(f"{APPROVE_STEPS_TEXT} - A", False),
			("ok duyệt", False),
			(
				"Duyệt hướng xử lý: bot làm ngay các bước trong hướng xử lý gần nhất, đúng phạm vi đã nêu.",
				False,
			),
		):
			with self.subTest(text=text):
				self.assertIs(is_plan_approval(self.ticket, self._person_message(text)), expected)

	def test_is_plan_approval_reads_only_this_tickets_message(self):
		other = make_ticket().name
		name = self._person_message(messages.order_text(["A"]), ticket=other)  # CHG-019
		self.assertFalse(is_plan_approval(self.ticket, name))
		self.assertFalse(is_plan_approval(self.ticket, None))
		self.assertFalse(is_plan_approval(self.ticket, "no-such-message"))

	def test_add_message_publishes_doc_update_to_the_ticket_room(self):
		room = get_doc_room("HD Ticket", self.ticket)
		with patch.object(frappe, "publish_realtime") as publish:
			add_message(self.ticket, "xin chao", trusted=True)
			self.assertEqual([c for c in publish.call_args_list if c.kwargs.get("room") == room], [])
			frappe.db.after_commit.run()
		sent = [c for c in publish.call_args_list if c.kwargs.get("room") == room]
		self.assertEqual(len(sent), 1)
		args = sent[0].args
		self.assertEqual(args[0], "doc_update")
		self.assertEqual((args[1]["doctype"], args[1]["name"]), ("HD Ticket", self.ticket))

	def test_trusted_insert_owned_by_session_user(self):
		frappe.set_user(NO_ROLE_USER)
		name = add_message(self.ticket, "xin chào", trusted=True)
		self.assertEqual(frappe.db.get_value(MESSAGE_DOCTYPE, name, "owner"), NO_ROLE_USER)

	def test_untrusted_insert_needs_create_permission(self):
		frappe.set_user(NO_ROLE_USER)
		with self.assertRaises(frappe.PermissionError):
			add_message(self.ticket, "xin chào")
		frappe.set_user("Administrator")
		self.assertEqual(self.count(), 0)

	def test_agent_account_inserts_untrusted(self):
		pin_agent_roles(self)
		frappe.set_user(AGENT_USER)
		name = add_message(self.ticket, "trả lời")
		self.assertTrue(frappe.db.exists(MESSAGE_DOCTYPE, name))

	def test_run_id_and_source_comment_are_stored(self):
		name = add_message(self.ticket, "x", run_id="run-1", source_comment="comment-1", trusted=True)
		row = frappe.db.get_value(MESSAGE_DOCTYPE, name, ["run_id", "source_comment"], as_dict=True)
		self.assertEqual((row.run_id, row.source_comment), ("run-1", "comment-1"))

	def test_content_with_markup_stored_verbatim(self):
		text = "<b>x</b> & y < z"
		name = add_message(self.ticket, text, trusted=True)
		self.assertEqual(frappe.db.get_value(MESSAGE_DOCTYPE, name, "content"), text)
		self.assertEqual(thread(self.ticket)[-1]["text"], text)

	def test_rejects_blank_content(self):
		for content in ("  ", "", None, 7):
			with self.subTest(content=content), self.assertRaises(ValueError):
				add_message(self.ticket, content, trusted=True)
		self.assertEqual(self.count(), 0)

	def test_add_message_stores_steps_and_reply_kind_of_the_bot(self):
		pin_agent_roles(self)
		frappe.set_user(AGENT_USER)
		name = add_message(
			self.ticket, "**Nhận định:** x", approval_steps=["Tạo đề xuất lệnh bench"], reply_kind="de_xuat"
		)
		frappe.set_user("Administrator")
		row = frappe.db.get_value(MESSAGE_DOCTYPE, name, ["approval_steps", "reply_kind"], as_dict=True)
		self.assertEqual(json.loads(row.approval_steps), ["Tạo đề xuất lệnh bench"])
		self.assertEqual(row.reply_kind, "de_xuat")

	def test_person_message_cannot_carry_steps_or_kind(self):
		for extra in ({"approval_steps": ["x"]}, {"reply_kind": "hoi"}):
			with self.subTest(extra=extra), self.assertRaises(frappe.ValidationError):
				add_message(self.ticket, "xin chào", trusted=True, **extra)
		self.assertEqual(self.count(), 0)

	def test_add_message_refuses_an_unknown_reply_kind(self):
		pin_agent_roles(self)
		frappe.set_user(AGENT_USER)
		with self.assertRaises(ValueError):
			add_message(self.ticket, "x", reply_kind="khac")
		frappe.set_user("Administrator")
		self.assertEqual(self.count(), 0)

	def test_history_appends_the_steps(self):
		pin_agent_roles(self)
		frappe.set_user(AGENT_USER)
		add_message(self.ticket, "Kế hoạch", approval_steps=["Bước A", "Bước B"], reply_kind="de_xuat")
		frappe.set_user("Administrator")
		self.assertEqual(
			history(self.ticket)[0]["content"], "Kế hoạch\nCác bước chờ duyệt:\n- Bước A\n- Bước B"
		)

	def test_stored_steps_tolerates_garbage(self):
		for raw, expected in ((None, []), ("", []), ("{}", []), ("[1]", []), ("x", []), ('["a"]', ["a"])):
			with self.subTest(raw=raw):
				self.assertEqual(messages.stored_steps(raw), expected)

	def test_history_newest_first_with_limit(self):
		names = [add_message(self.ticket, f"tin {i}", trusted=True) for i in range(3)]
		for i, name in enumerate(names):
			frappe.db.set_value(MESSAGE_DOCTYPE, name, "creation", f"2001-01-0{i + 1} 10:00:00")
		rows = history(self.ticket, limit=2)
		self.assertEqual([row["name"] for row in rows], [names[2], names[1]])
		# BUG-009: plus the role the author had when the message was sent
		self.assertEqual(set(rows[0]), {"name", "author", "creation", "content", "role_at_send"})
		self.assertEqual(rows[0]["author"], "Administrator")
		self.assertEqual(rows[0]["content"], "tin 2")

	def test_thread_oldest_first_marks_the_bot(self):
		frappe.set_user(HUMAN_USER)
		human = add_message(self.ticket, "hỏi", trusted=True)
		frappe.set_user(AGENT_USER)
		bot = add_message(self.ticket, "trả lời", trusted=True)
		for i, name in enumerate((human, bot)):
			frappe.db.set_value(MESSAGE_DOCTYPE, name, "creation", f"2001-01-0{i + 1} 10:00:00")
		frappe.set_user("Administrator")
		rows = thread(self.ticket)
		self.assertEqual([row["name"] for row in rows], [human, bot])
		self.assertEqual([row["is_bot"] for row in rows], [False, True])
		# CHG-010: each thread row also carries the raw creation time, so the panel can order cards among rows
		# ADR-050: and its kind, "" for a message shown as stored; CHG-016: and whether it can be approved
		self.assertEqual(
			set(rows[0]),
			{
				"name",
				"author",
				"is_bot",
				"created_at",
				"created",
				"text",
				"kind",
				# CHG-019: approvable and result_confirmable gave way to the actions of the newest message
				"approval_steps",
				"reply_kind",
				"actions",
				"blockers",
				"result_links",
				"undo_count",
			},
		)
		self.assertEqual(
			[row["created"] for row in rows],
			[str(frappe.db.get_value(MESSAGE_DOCTYPE, name, "creation")) for name in (human, bot)],
		)
		self.assertEqual([row["kind"] for row in rows], ["", ""])
		self.assertEqual(rows[0]["text"], "hỏi")
		self.assertEqual(rows[0]["author"], frappe.utils.get_fullname(HUMAN_USER))

	def test_typed_by_people_leaves_out_the_bot_and_comment_copies(self):
		add_message(self.ticket, "người gõ", trusted=True)
		add_message(self.ticket, "bản chép của comment", source_comment="comment-1", trusted=True)
		frappe.set_user(AGENT_USER)
		add_message(self.ticket, "bot đáp", trusted=True)
		frappe.set_user("Administrator")

		rows = typed_by_people(self.ticket)

		self.assertEqual([row["content"] for row in rows], ["người gõ"])
		self.assertEqual(set(rows[0]), {"creation", "content"})

	def test_typed_by_people_after_a_time_newest_first_with_limit(self):
		names = [add_message(self.ticket, f"tin {i}", trusted=True) for i in range(4)]
		for i, name in enumerate(names):
			frappe.db.set_value(MESSAGE_DOCTYPE, name, "creation", f"2001-01-0{i + 1} 10:00:00")

		rows = typed_by_people(self.ticket, after="2001-01-01 10:00:00", limit=2)

		self.assertEqual([row["content"] for row in rows], ["tin 3", "tin 2"])
		self.assertEqual(len(typed_by_people(self.ticket)), 4)

	def test_add_message_never_commits(self):
		with patch.object(frappe.db, "commit", side_effect=AssertionError("commit")):
			add_message(self.ticket, "xin chào", trusted=True)


def _proposal(ticket: str, status: str) -> str:
	name = f"ERPAI-TEST-CP-{frappe.generate_hash(length=8)}"
	frappe.get_doc(
		{"doctype": PROPOSAL_DOCTYPE, "name": name, "ticket": ticket, "change_status": status}
	).db_insert()
	return name


def _open_task(ticket: str, status: str = "Open") -> str:
	task = frappe.get_doc(
		{
			"doctype": "Task",
			"subject": "ERPAI-TEST open",
			"description": "x",
			"ai_ticket": ticket,
			"status": status,
		}
	)
	task.insert(ignore_permissions=True)
	return task.name


class TestLastMessageActions(ResultCase):
	"""CHG-019: only the newest message of the thread carries buttons, and only when it is the bot's."""

	def _bot(self, text, reply_kind="de_xuat", steps=None):
		frappe.set_user(AGENT_USER)
		try:
			return add_message(self.ticket, text, trusted=True, approval_steps=steps, reply_kind=reply_kind)
		finally:
			frappe.set_user("Administrator")

	def _person(self, text, user=INSTRUCTOR):
		frappe.set_user(user)
		try:
			return add_message(self.ticket, text, trusted=True)
		finally:
			frappe.set_user("Administrator")

	def _actions(self):
		return [m["actions"] for m in thread(self.ticket)]

	def _last(self):
		return thread(self.ticket)[-1]

	def test_order_stays_under_the_reply_when_a_notice_follows(self):
		# CHG-021: a notice of the bot (no reply kind) is no reply: the buttons stay under the newest reply
		self._bot("Kế hoạch", steps=["Bước A"])
		self.assertEqual(self._actions(), ["order"])
		frappe.set_user(AGENT_USER)
		write_ticket._say(self.ticket, "Nhắc hạn: phiếu còn dưới 24 giờ tới hạn.")
		frappe.set_user("Administrator")
		self._bot(f"{BA_NOTE_MARKER}\nPhân tích", reply_kind=None)
		rows = thread(self.ticket)
		self.assertEqual([m["actions"] for m in rows], ["order", "", ""])
		self.assertEqual(rows[0]["approval_steps"], ["Bước A"])
		self.assertEqual(rows[1]["approval_steps"], [])
		self.assertEqual(button_message(rows)["name"], rows[0]["name"])

	def test_a_person_after_the_notices_takes_the_buttons_away(self):
		self._bot("Kế hoạch", steps=["Bước A"])
		self._bot("Nhắc hạn: phiếu đã quá hạn.", reply_kind=None)
		self._person("Khoan đã")
		self.assertEqual(self._actions(), ["", "", ""])
		self.assertEqual(button_message(thread(self.ticket))["name"], thread(self.ticket)[-1]["name"])

	def test_confirm_stays_when_a_result_line_follows(self):
		post_bot_guidance(self.ticket)
		self._bot("kết quả đề xuất CP-1: Đã áp dụng", reply_kind=None)
		self.assertEqual(self._actions(), ["confirm", ""])

	def test_a_run_status_notice_still_takes_the_buttons_away(self):
		# CHG-019 kept: a status notice of a run (limit, budget, failed run, ask fallback) says the bot's state changed
		for kind, prefix in write_ticket.NOTICE_PREFIXES.items():
			with self.subTest(kind=kind):
				frappe.db.delete(MESSAGE_DOCTYPE, {"ticket": self.ticket})
				self._bot("Kế hoạch", steps=["Bước A"])
				self._bot(f"{prefix} lý do", reply_kind=None)
				self.assertEqual(self._actions(), ["", ""])
				frappe.db.delete(MESSAGE_DOCTYPE, {"ticket": self.ticket})
				post_bot_guidance(self.ticket)
				self._bot(f"{prefix} lý do", reply_kind=None)
				self.assertEqual(self._actions(), ["", ""])

	def test_only_notices_give_no_button(self):
		self._bot("Bot đã phân loại phiếu.", reply_kind=None)
		self.assertEqual(self._actions(), [""])
		self.assertIsNone(button_message(thread(self.ticket)))
		self.assertIsNone(button_message([]))

	def test_a_question_with_steps_gets_the_order_button(self):
		# CHG-019 Task 9: the ask-only question of an act_now site may carry steps
		self._bot("Hóa đơn nào cần sửa?", reply_kind="hoi", steps=["Tạo đề xuất lệnh bench"])
		self.assertEqual(self._actions(), ["order"])

	def test_a_person_message_last_gets_no_button(self):
		self._bot("Kế hoạch", steps=["Bước A"])
		self._person("Thêm bước B")
		self.assertEqual(self._actions(), ["", ""])

	def test_question_and_notice_get_no_button(self):
		post_bot_guidance(self.ticket)
		self.assertEqual(self._actions(), ["confirm"])
		self._bot("Bước này cần số hóa đơn nào?", reply_kind="hoi")
		self.assertEqual(self._last()["actions"], "")
		self._bot("Thông báo của hệ thống", reply_kind=None)
		self.assertEqual(self._last()["actions"], "")
		self._bot("Đã làm xong phần còn lại. Độ tin cậy: 90%")
		self.assertEqual(self._last()["actions"], "confirm")

	def test_confirm_needs_a_result(self):
		post_bot_guidance(self.ticket, done=())
		self.assertEqual(self._actions(), [""])
		frappe.db.delete(MESSAGE_DOCTYPE, {"ticket": self.ticket})
		post_bot_guidance(self.ticket)
		self.assertEqual(self._actions(), ["confirm"])

	def test_an_applied_proposal_or_a_logged_write_is_a_result(self):
		post_bot_guidance(self.ticket, done=())
		_proposal(self.ticket, CHANGE_STATUS_APPLIED)
		self.assertEqual(self._actions(), ["confirm"])
		frappe.db.delete(PROPOSAL_DOCTYPE, {"ticket": self.ticket})
		self.assertEqual(self._actions(), [""])
		run_log.write_bot_action(
			trigger=run_log.TRIGGER_SCHEDULED_JOB,
			ticket=self.ticket,
			actions=[run_log.action_entry("api_update_record", "Role", ROLE_INSTRUCTOR, True)],
		)
		self.assertEqual(self._actions(), ["confirm"])

	def test_a_pending_section_no_longer_hides_the_button(self):
		# CHG-019: the proposal's own status is read instead of the guidance's "Chờ duyệt" list
		post_bot_guidance(self.ticket, pending=["Đề xuất CP-1"])
		self.assertEqual(self._actions(), ["confirm"])

	def test_open_task_blocks_closing(self):
		post_bot_guidance(self.ticket)
		task = _open_task(self.ticket)
		last = self._last()
		self.assertEqual(last["actions"], "blocked")
		self.assertEqual(
			last["blockers"]["text"],
			"Chưa chuyển phiếu sang Resolved được: còn 1 Task đang mở, 0 đề xuất chưa xong.",
		)
		self.assertEqual(last["blockers"]["tasks"], [{"label": f"Task {task}", "url": f"/app/task/{task}"}])
		self.assertEqual(last["result_links"], [])
		frappe.db.set_value("Task", task, "status", "Completed")
		last = self._last()
		self.assertEqual((last["actions"], last["blockers"]), ("confirm", None))
		frappe.db.set_value("Task", task, "status", "Cancelled")
		self.assertEqual(self._last()["actions"], "confirm")

	def test_pending_proposal_blocks_closing(self):
		post_bot_guidance(self.ticket)
		for status in (
			CHANGE_STATUS_PENDING,
			CHANGE_STATUS_APPROVED,
			CHANGE_STATUS_APPLYING,
			CHANGE_STATUS_UNDOING,
		):
			with self.subTest(status=status):
				frappe.db.delete(PROPOSAL_DOCTYPE, {"ticket": self.ticket})
				_proposal(self.ticket, status)
				last = self._last()
				self.assertEqual(last["actions"], "blocked")
				self.assertEqual(
					last["blockers"],
					{
						"text": "Chưa chuyển phiếu sang Resolved được: còn 0 Task đang mở, 1 đề xuất chưa xong.",
						"tasks": [],
					},
				)

	def test_a_task_the_viewer_may_not_read_is_counted_not_linked(self):
		post_bot_guidance(self.ticket)
		_open_task(self.ticket)
		with patch("frappe.has_permission", side_effect=lambda doctype, *a, **k: doctype != "Task"):
			last = self._last()
		self.assertEqual(last["actions"], "blocked")
		self.assertIn("còn 1 Task đang mở", last["blockers"]["text"])
		self.assertEqual(last["blockers"]["tasks"], [])

	def test_no_confirm_right_after_an_unanswered_rejection(self):
		post_bot_guidance(self.ticket)
		self._person(prompts.RESULT_REJECTED_TEXT)
		self._bot("Kết quả chưa đạt ở điểm nào? Độ tin cậy: 90%")
		self.assertEqual(self._last()["actions"], "")
		self._person("Thiếu mục C")
		self._bot("Đã làm C. Độ tin cậy: 90%")
		self.assertEqual(self._last()["actions"], "confirm")

	def test_no_confirm_once_resolved(self):
		post_bot_guidance(self.ticket)
		frappe.db.set_value(
			"HD Ticket", self.ticket, "status", lifecycle.STATUS_RESOLVED, update_modified=False
		)
		self.assertEqual(self._actions(), [""])

	def test_guidance_with_held_steps_gets_the_order_button(self):
		post_bot_guidance(self.ticket, steps=("Tạo đề xuất lệnh bench",))
		(guidance,) = thread(self.ticket)
		self.assertEqual(
			(guidance["approval_steps"], guidance["actions"]), (["Tạo đề xuất lệnh bench"], "order")
		)

	def test_old_offer_sentence_gives_no_button(self):
		old = 'Bấm "Duyệt hướng xử lý" trong ngăn "Trao đổi với bot" thì bot làm ngay'
		self._bot(
			f"{GUIDANCE_MARKER}\n**Nhận định:** A\n**Hướng xử lý:** {old}: bước sửa A.", reply_kind=None
		)
		rows = thread(self.ticket)
		self.assertEqual([m["actions"] for m in rows], [""])
		self.assertNotIn("approvable", rows[0])


class TestRedoText(FrappeTestCase):
	"""CHG-022: the message of "Gỡ và làm lại"."""

	def setUp(self):
		self.addCleanup(frappe.db.rollback)
		self.addCleanup(frappe.set_user, "Administrator")
		self.ticket = make_ticket(subject="ERPAI-TEST redo").name

	def _post(self, text, ticket=None):
		return messages.add_message(ticket or self.ticket, text, trusted=True)

	def test_header_then_done_kept_failed_lines_in_that_order(self):
		text = messages.redo_text(
			[{"label": "Xóa ToDo 1"}],
			[{"label": "Task 2", "reason": "đã submit"}],
			[{"label": "Xóa Task 3", "reason": "lỗi"}],
		)

		self.assertEqual(
			text.split("\n"),
			[
				prompts.UNDO_REDO_TEXT,
				"- Đã gỡ: Xóa ToDo 1",
				"- Giữ lại: Task 2 (đã submit)",
				"- Gỡ lỗi: Xóa Task 3 (lỗi)",
			],
		)

	def test_more_than_thirty_lines_are_cut(self):
		done = [{"label": f"Xóa ToDo {i}"} for i in range(35)]

		lines = messages.redo_text(done, [], []).split("\n")

		self.assertEqual(len(lines), 1 + 30 + 1)
		self.assertEqual(lines[30], "- Đã gỡ: Xóa ToDo 29")
		self.assertEqual(lines[-1], "- … và 5 việc khác")

	def test_is_redo_order(self):
		text = messages.redo_text([{"label": "Xóa ToDo 1"}], [], [])
		other = make_ticket(subject="ERPAI-TEST redo other").name
		cases = {
			"redo": (self._post(text), True),
			"header only": (self._post(prompts.UNDO_REDO_TEXT), False),
			"order": (self._post(messages.order_text(["Bước A"])), False),
			"typed": (self._post("Gỡ và làm lại\n- Đã gỡ: x"), False),
			"loose line": (self._post(text + "\nthêm"), False),
		}
		for label, (name, expected) in cases.items():
			with self.subTest(label):
				self.assertIs(messages.is_redo_order(self.ticket, name), expected)
		self.assertIs(messages.is_redo_order(other, cases["redo"][0]), False)
		self.assertIs(messages.is_redo_order(self.ticket, None), False)

	def test_a_newline_in_a_label_or_reason_stays_on_its_line(self):
		text = messages.redo_text(
			[{"label": "Xóa ToDo 1\n- x"}],
			[{"label": "Task 2", "reason": "a\n\tb"}],
			[{"label": "Xóa Task 3", "reason": "lỗi\nchi tiết"}],
		)

		self.assertEqual(
			text.split("\n"),
			[
				prompts.UNDO_REDO_TEXT,
				"- Đã gỡ: Xóa ToDo 1 - x",
				"- Giữ lại: Task 2 (a b)",
				"- Gỡ lỗi: Xóa Task 3 (lỗi chi tiết)",
			],
		)
		self.assertIs(messages.is_redo_order(self.ticket, self._post(text)), True)

	def test_add_redo_order_writes_the_message(self):
		text = messages.redo_text([{"label": "Xóa ToDo 1"}], [], [])

		name = messages.add_redo_order(self.ticket, text)

		self.assertIs(messages.is_redo_order(self.ticket, name), True)


class TestAskStreak(FrappeTestCase):
	"""CHG-023: the bot's questions in a row on the ticket, newest first, read from the kind of its replies; its
	notices and people's messages neither count nor break the run of questions."""

	def setUp(self):
		self.addCleanup(frappe.db.rollback)
		self.addCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user("Administrator")
		pin_agent_roles(self)
		_make_user(HUMAN_USER)
		self.ticket = make_ticket().name
		self.day = 0

	def _say(self, user, kind=None):
		frappe.set_user(user)
		with patch.object(frappe, "enqueue"):
			name = add_message(self.ticket, f"tin {self.day}", trusted=True, reply_kind=kind)
		frappe.set_user("Administrator")
		self.day += 1
		frappe.db.set_value(MESSAGE_DOCTYPE, name, "creation", f"2001-01-{self.day:02d} 10:00:00")

	def test_no_message_is_no_streak(self):
		self.assertEqual(messages.ask_streak(self.ticket), 0)

	def test_two_questions_in_a_row(self):
		self._say(AGENT_USER, "hoi")
		self._say(AGENT_USER, "hoi")
		self.assertEqual(messages.ask_streak(self.ticket), 2)

	def test_a_proposal_ends_the_streak(self):
		self._say(AGENT_USER, "hoi")
		self._say(AGENT_USER, "de_xuat")
		self._say(AGENT_USER, "hoi")
		self.assertEqual(messages.ask_streak(self.ticket), 1)
		self._say(AGENT_USER, "guidance")
		self.assertEqual(messages.ask_streak(self.ticket), 0)

	def test_notices_and_people_do_not_break_the_streak(self):
		self._say(AGENT_USER, "hoi")
		self._say(AGENT_USER)  # a notice of the bot: no reply_kind
		self._say(HUMAN_USER)
		self._say(AGENT_USER, "hoi")
		self.assertEqual(messages.ask_streak(self.ticket), 2)

	def test_old_messages_without_a_kind_do_not_count(self):
		self._say(AGENT_USER)
		self._say(AGENT_USER)
		self._say(AGENT_USER, "hoi")
		self.assertEqual(messages.ask_streak(self.ticket), 1)

	def test_reads_at_most_the_limit(self):
		for _ in range(MAX_ASK_STREAK + 2):
			self._say(AGENT_USER, "hoi")
		self.assertEqual(messages.ask_streak(self.ticket), MAX_ASK_STREAK)
		self.assertEqual(messages.ask_streak(self.ticket, limit=MAX_ASK_STREAK + 2), MAX_ASK_STREAK + 2)
