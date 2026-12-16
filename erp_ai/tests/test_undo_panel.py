"""CHG-022: the panel's "Gỡ" button: what it would undo (`undo_preview`), then "Gỡ và làm lại" (`undo_work`)."""

import json
from unittest.mock import patch

import frappe

from erp_ai import ticket_panel
from erp_ai.agent import bot_status, lifecycle, messages, run_log, undo_work
from erp_ai.agent.prompts import UNDO_REDO_TEXT
from erp_ai.constants import AGENT_USER, LOG_DOCTYPE, MESSAGE_DOCTYPE
from erp_ai.test_utils import make_log_entry, post_bot_guidance
from erp_ai.tests.test_result_confirm import CREATOR, INSTRUCTOR, PLAIN_AGENT, OrderCase


class UndoCase(OrderCase):
	"""A ticket whose bot run created records, and "Gỡ" / "Gỡ và làm lại" clicked as a given user."""

	def _bot_record(self, doctype, **values) -> str:
		frappe.set_user(AGENT_USER)
		try:
			return frappe.get_doc({"doctype": doctype, **values}).insert(ignore_permissions=True).name
		finally:
			frappe.set_user("Administrator")

	def _reason(self, tool, doctype, name):
		# the `reason` row of the bot's run that made the record; a generic write keeps its snapshot under <tool>#1
		make_log_entry(
			entry_type="reason",
			trigger="comment_mention",
			ticket=self.ticket,
			actions=[run_log.action_entry(tool, doctype, name, True, value_after={"x": 1})],
			value_before={f"{tool}#1": None},
			value_after={f"{tool}#1": {"name": name}},
		)

	def _bot_todo(self, description="ERPAI-TEST bot") -> str:
		todo = self._bot_record("ToDo", description=description)
		self._reason("api_create_record", "ToDo", todo)
		return todo

	def _as(self, user, method, *args):
		frappe.set_user(user)
		try:
			return method(self.ticket, *args)
		finally:
			frappe.set_user("Administrator")

	def _preview(self, user=INSTRUCTOR):
		return self._as(user, ticket_panel.undo_preview)

	def _undo(self, token, user=INSTRUCTOR):
		return self._as(user, ticket_panel.undo_work, token)

	def _logs(self, entry_type=None):
		filters = {"ticket": self.ticket}
		if entry_type:
			filters["entry_type"] = entry_type
		return frappe.get_all(LOG_DOCTYPE, filters=filters, fields=["name", "instructor", "actions"])

	def _refused(self, call, error, text):
		with self.assertRaises(error) as refused:
			call()
		self.assertIn(text, str(refused.exception))


class TestUndoPreview(UndoCase):
	def test_preview_lists_and_writes_nothing(self):
		post_bot_guidance(self.ticket)
		todo = self._bot_todo()
		counts = (self._count(), len(self._logs()))

		result = self._preview()

		self.assertEqual(
			result,
			{
				"undo": [{"doctype": "ToDo", "name": todo, "kind": "delete", "label": f"Xóa ToDo {todo}"}],
				"keep": [],
				"token": undo_work.plan(self.ticket)["token"],
			},
		)
		self.assertEqual((self._count(), len(self._logs())), counts)
		self.assertTrue(frappe.db.exists("ToDo", todo))
		self.enqueue.assert_not_called()

	def test_preview_keeps_the_values_of_a_restore_on_the_server(self):
		post_bot_guidance(self.ticket)
		note = self._bot_record("Note", title="B")
		key = "api_update_record#1"
		make_log_entry(
			entry_type="reason",
			trigger="comment_mention",
			ticket=self.ticket,
			actions=[
				run_log.action_entry(
					"api_update_record",
					"Note",
					note,
					True,
					value_before={"title": "A"},
					value_after={"title": "B"},
				)
			],
			value_before={key: {"name": note, "title": "A"}},
			value_after={key: {"name": note, "title": "B"}},
		)

		(item,) = self._preview()["undo"]

		# CHG-024: the case reads as Vietnamese, and the field label is in the reader's language (R6)
		self.assertEqual(
			item,
			{"doctype": "Note", "name": note, "kind": "restore", "label": f"Trả lại Note {note}: Tiêu đề"},
		)


class TestUndoRefused(UndoCase):
	def test_only_an_order_giver_may_preview_or_undo(self):
		post_bot_guidance(self.ticket)
		todo = self._bot_todo()
		token = undo_work.plan(self.ticket)["token"]
		self.assertEqual(
			ticket_panel.UNDO_DENIED,
			"Chỉ người có vai trò ERP AI Instructor hoặc người được giao phiếu được gỡ việc của bot.",
		)
		# the ticket's creator may close it, not order the bot
		for user in (CREATOR, PLAIN_AGENT):
			with self.subTest(user=user):
				self._refused(lambda: self._preview(user), frappe.PermissionError, ticket_panel.UNDO_DENIED)
				self._refused(
					lambda: self._undo(token, user), frappe.PermissionError, ticket_panel.UNDO_DENIED
				)
		for call in (lambda: self._preview(AGENT_USER), lambda: self._undo(token, AGENT_USER)):
			self._refused(call, frappe.PermissionError, "Tài khoản agent không được gỡ việc của bot.")
		self.assertTrue(frappe.db.exists("ToDo", todo))
		self.assertEqual(self._count(), 1)
		self.assertEqual(self._logs("bot_action"), [])
		self.enqueue.assert_not_called()

	def test_refused_without_a_confirm_or_blocked_message(self):
		self.assertEqual(ticket_panel.UNDO_NOTHING, "Không còn việc nào của bot gỡ được trên phiếu này.")
		# a confirm with nothing of the bot's work to undo
		post_bot_guidance(self.ticket)
		self.assertEqual(self._flags(), ["confirm"])
		empty = undo_work.plan(self.ticket)["token"]
		self._refused(self._preview, frappe.ValidationError, ticket_panel.UNDO_NOTHING)
		self._refused(lambda: self._undo(empty), frappe.ValidationError, ticket_panel.UNDO_NOTHING)

		# the bot's newest message waits for "Cho bot làm": no "Gỡ" under it
		todo = self._bot_todo()
		self._bot(steps=list(self.STEPS))
		self.assertEqual(self._flags(), ["", "order"])
		token = undo_work.plan(self.ticket)["token"]
		self._refused(self._preview, frappe.ValidationError, ticket_panel.UNDO_NOTHING)
		# the "Gỡ" the person clicked is no longer under the newest message: what they saw is gone
		self._refused(lambda: self._undo(token), frappe.ValidationError, ticket_panel.UNDO_STALE)

		self.assertTrue(frappe.db.exists("ToDo", todo))
		self.assertEqual(self._count(), 2)
		self.assertEqual(self._logs("bot_action"), [])
		self.enqueue.assert_not_called()

	def test_stale_token_is_refused_and_nothing_undone(self):
		self.assertEqual(ticket_panel.UNDO_STALE, "Việc của bot đã đổi, bấm Gỡ để xem lại.")
		post_bot_guidance(self.ticket)
		first = self._bot_todo("ERPAI-TEST first")
		seen = self._preview()["token"]
		# a bot run wrote again between the preview and the click
		second = self._bot_todo("ERPAI-TEST second")

		self._refused(lambda: self._undo(seen), frappe.ValidationError, ticket_panel.UNDO_STALE)

		self.assertTrue(frappe.db.exists("ToDo", first))
		self.assertTrue(frappe.db.exists("ToDo", second))
		self.assertEqual(self._count(), 1)
		self.assertEqual(self._logs("bot_action"), [])
		self.enqueue.assert_not_called()

		# looked again, then a double click: the second click undoes nothing more
		token = self._preview()["token"]
		self._undo(token)
		self._refused(lambda: self._undo(token), frappe.ValidationError, ticket_panel.UNDO_STALE)
		self.assertEqual(len(self._logs("bot_action")), 1)
		self.assertEqual(self._count(), 2)
		self.enqueue.assert_called_once()

	def test_refused_while_the_bot_runs_or_is_off(self):
		self.assertEqual(ticket_panel.UNDO_BUSY, "Bot đang làm trên phiếu này; bấm Gỡ lại khi bot xong.")
		post_bot_guidance(self.ticket)
		todo = self._bot_todo()
		token = undo_work.plan(self.ticket)["token"]

		with patch.object(bot_status, "panel_status", return_value={"state": bot_status.STATE_RUNNING}):
			self._refused(lambda: self._undo(token), frappe.ValidationError, ticket_panel.UNDO_BUSY)
		with patch.object(lifecycle, "order_refusal", return_value=lifecycle.ORDER_OFF):
			self._refused(lambda: self._undo(token), frappe.ValidationError, lifecycle.ORDER_OFF)

		self.assertTrue(frappe.db.exists("ToDo", todo))
		self.assertEqual(self._count(), 1)
		self.assertEqual(self._logs("bot_action"), [])
		self.enqueue.assert_not_called()


class TestUndoWork(UndoCase):
	def test_undo_work_deletes_logs_and_sends_the_redo_message(self):
		post_bot_guidance(self.ticket)
		todo = self._bot_todo()
		token = self._preview()["token"]

		result = self._undo(token)

		self.assertFalse(frappe.db.exists("ToDo", todo))
		(row,) = self._logs("bot_action")
		self.assertEqual(row.instructor, INSTRUCTOR)
		self.assertEqual(
			[(entry["tool"], entry["name"], entry["ok"]) for entry in json.loads(row.actions)],
			[("undo_bot_work", todo, True)],
		)
		newest = messages.thread(self.ticket)[-1]["name"]
		self.assertEqual(result, {"message": newest, "done": 1, "failed": 0})
		message = frappe.db.get_value(MESSAGE_DOCTYPE, newest, ["owner", "content"], as_dict=True)
		self.assertEqual(message.owner, INSTRUCTOR)
		self.assertEqual(message.content, f"{UNDO_REDO_TEXT}\n- Đã gỡ: Xóa ToDo {todo}")
		self.assertTrue(messages.is_redo_order(self.ticket, newest))
		self.enqueue.assert_called_once()

	def test_all_failed_writes_no_message(self):
		post_bot_guidance(self.ticket)
		older = self._bot_todo("ERPAI-TEST older")
		newer = self._bot_todo("ERPAI-TEST newer")
		token = undo_work.plan(self.ticket)["token"]

		def linked(doctype, name, *args, **kwargs):
			raise frappe.LinkExistsError(f"{name} is linked")

		with (
			patch.object(frappe, "delete_doc", side_effect=linked),
			self.assertRaises(frappe.ValidationError) as failed,
		):
			self._undo(token)

		self.assertEqual(
			str(failed.exception), f"Không gỡ được việc nào: {newer} is linked; {older} is linked"
		)
		self.assertTrue(frappe.db.exists("ToDo", older))
		self.assertTrue(frappe.db.exists("ToDo", newer))
		self.assertEqual(self._count(), 1)
		self.enqueue.assert_not_called()
		(row,) = self._logs("bot_action")
		self.assertEqual(
			[(entry["name"], entry["ok"]) for entry in json.loads(row.actions)],
			[(newer, False), (older, False)],
		)

	def test_blocked_ticket_undo_of_open_tasks_unblocks(self):
		post_bot_guidance(self.ticket)
		task = self._bot_record("Task", subject="ERPAI-TEST bot task", description="x", ai_ticket=self.ticket)
		self._reason("create_task", "Task", task)
		(guidance,) = messages.thread(self.ticket)
		self.assertEqual((guidance["actions"], guidance["undo_count"]), ("blocked", 1))

		preview = self._preview()
		self.assertEqual([item["label"] for item in preview["undo"]], [f"Xóa Task {task}"])
		self._undo(preview["token"])

		self.assertFalse(frappe.db.exists("Task", task))
		# the bot answers the redo message with another way: nothing keeps the ticket open any more
		self._bot("Hướng khác. Độ tin cậy: 90%")
		newest = messages.last_message_actions(self.ticket, messages.thread(self.ticket))
		self.assertEqual((newest["actions"], newest["blockers"]), ("confirm", None))
