"""CHG-022: the run the "Gỡ và làm lại" message started proposes another way and has no write tool."""

from unittest.mock import patch

import frappe

from erp_ai.agent import authority, messages, prompts, runner
from erp_ai.agent.test_agent_runner import INSTRUCTOR, GuidanceTestBase
from erp_ai.test_utils import make_model_result, set_agent_settings

# the message the panel posts after an undo, as messages.redo_text builds it
REDO = messages.redo_text(
	[{"label": "Xóa Task TASK-2026-00012"}],
	[{"label": "Server Script Đồng bộ kho", "reason": "người đã sửa sau bot"}],
	[],
)
WRITE_TOOLS = ("api_create_record", "api_update_record", "create_task")


class TestRedoRun(GuidanceTestBase):
	def setUp(self):
		super().setUp()
		# every write switch on, "Toàn quyền" and act-now included
		set_agent_settings(
			permission_level="L3",
			level_cap_a="L3",
			record_tools_enabled=1,
			unrestricted_enabled=1,
			act_now_enabled=1,
			console_enabled=1,
		)
		self.latest_classification.return_value = ("A", 90)
		built = patch.object(runner, "build_initial_message", wraps=prompts.build_initial_message)
		self.build = built.start()
		self.addCleanup(built.stop)

	def _message(self, text, owner=INSTRUCTOR):
		with patch.object(frappe, "enqueue"):
			name = messages.add_message(self.ticket.name, text, trusted=True)
		frappe.db.set_value("ERP AI Message", name, "owner", owner, update_modified=False)
		return name

	def _comment_run(self, message_name, instructor=INSTRUCTOR):
		self.gateway.results = [make_model_result()]
		self.gateway.calls.clear()
		with patch.object(authority, "run_instructor", return_value=instructor):
			runner.run_for_ticket(self.ticket.name, "comment_mention", message_name=message_name)
		(call,) = [call for call in self.gateway.calls if call["task"] == "reason"]
		return call

	def test_only_a_comment_run_started_by_the_redo_text_is_a_redo_run(self):
		redo = self._message(REDO)
		self.assertTrue(runner._redo_run(self.ticket.name, "comment_mention", redo))
		for text in ("Bot làm lại giúp", prompts.UNDO_REDO_TEXT, REDO + "\nlàm theo cách cũ"):
			with self.subTest(text=text):
				other = self._message(text)
				self.assertFalse(runner._redo_run(self.ticket.name, "comment_mention", other))
		self.assertFalse(runner._redo_run(self.ticket.name, "comment_mention", None))
		for trigger in ("ticket_insert", "requester_reply", "kb_draft"):
			with self.subTest(trigger=trigger):
				self.assertFalse(runner._redo_run(self.ticket.name, trigger, redo))

	def test_the_run_context_carries_redo_run(self):
		redo = self._message(REDO)
		with (
			patch.object(runner, "grant", wraps=runner.grant) as granted,
			patch.object(authority, "run_instructor", return_value=INSTRUCTOR),
		):
			self.gateway.results = [make_model_result()]
			runner.run_for_ticket(self.ticket.name, "comment_mention", message_name=redo)
		self.assertTrue(granted.call_args_list[0].args[0].redo_run)

	def test_redo_run_has_no_write_tool_and_names_what_the_click_opens(self):
		call = self._comment_run(self._message(REDO))
		names = {tool["name"] for tool in call["tools"]}
		for name in WRITE_TOOLS:
			self.assertNotIn(name, names)
		self.assertIn("post_comment", names)
		kwargs = self.build.call_args.kwargs
		self.assertIs(kwargs["redo"], True)
		self.assertIn("api_create_record", kwargs["instructor_tools"])
		first = call["messages"][0]["content"]
		self.assertIn(prompts.TASK_REDO, first)
		self.assertIn(prompts.steps_tools_text(kwargs["instructor_tools"]), first)
		self.assertNotIn(prompts.TASK_COMMENT, first)
		self.assertNotIn(prompts.ACT_NOW_BLOCK, call["system"][0]["text"])

	def test_a_plain_message_with_the_same_switches_writes(self):
		call = self._comment_run(self._message("Bot làm giúp"))
		names = {tool["name"] for tool in call["tools"]}
		self.assertLessEqual({"api_create_record", "api_update_record"}, names)
		self.assertIs(self.build.call_args.kwargs["redo"], False)
		self.assertNotIn(prompts.TASK_REDO, call["messages"][0]["content"])
