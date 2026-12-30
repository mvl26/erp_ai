"""CHG-020: a run knows whether the approval click ("Cho bot làm" since CHG-019) started it."""

from unittest.mock import patch

import frappe

from erp_ai.agent import authority, messages, prompts, runner
from erp_ai.agent.test_agent_runner import INSTRUCTOR, GuidanceTestBase
from erp_ai.test_utils import make_model_result, set_agent_settings

# CHG-019: the approval message is the "Cho bot làm" click's, the steps stored on the bot's message
APPROVAL = messages.order_text(["Tạo Task Sửa mẫu in (2 giờ)"])


class TestApprovalRun(GuidanceTestBase):
	def setUp(self):
		super().setUp()
		set_agent_settings(permission_level="L3", level_cap_a="L3", record_tools_enabled=1)
		self.latest_classification.return_value = ("A", 90)
		built = patch.object(runner, "build_initial_message", wraps=prompts.build_initial_message)
		self.build = built.start()
		self.addCleanup(built.stop)

	def _message(self, text, owner):
		with patch.object(frappe, "enqueue"):
			name = messages.add_message(self.ticket.name, text, trusted=True)
		frappe.db.set_value("ERP AI Message", name, "owner", owner, update_modified=False)
		return name

	def _comment_run(self, message_name, instructor):
		self.gateway.results = [make_model_result()]
		self.gateway.calls.clear()
		with patch.object(authority, "run_instructor", return_value=instructor):
			runner.run_for_ticket(self.ticket.name, "comment_mention", message_name=message_name)
		(call,) = [call for call in self.gateway.calls if call["task"] == "reason"]
		return call

	def test_only_a_comment_run_started_by_the_approval_text_is_an_approval_run(self):
		approval = self._message(APPROVAL, INSTRUCTOR)
		plain = self._message("Bot làm giúp", INSTRUCTOR)
		self.assertTrue(runner._approval_run(self.ticket.name, "comment_mention", approval))
		self.assertFalse(runner._approval_run(self.ticket.name, "comment_mention", plain))
		for trigger in ("ticket_insert", "requester_reply", "kb_draft"):
			with self.subTest(trigger=trigger):
				self.assertFalse(runner._approval_run(self.ticket.name, trigger, approval))

	def test_the_run_context_carries_approval_run(self):
		approval = self._message(APPROVAL, INSTRUCTOR)
		with (
			patch.object(runner, "grant", wraps=runner.grant) as granted,
			patch.object(authority, "run_instructor", return_value=INSTRUCTOR),
		):
			self.gateway.results = [make_model_result()]
			runner.run_for_ticket(self.ticket.name, "comment_mention", message_name=approval)
		self.assertTrue(granted.call_args_list[0].args[0].approval_run)

	def test_approval_message_opens_create_task_and_a_plain_one_does_not(self):
		for text, expected in ((APPROVAL, True), ("Bot tạo Task giúp", False)):
			with self.subTest(text=text):
				call = self._comment_run(self._message(text, INSTRUCTOR), INSTRUCTOR)
				self.assertIs("create_task" in {tool["name"] for tool in call["tools"]}, expected)

	def test_approval_text_from_a_person_without_the_right_names_create_task(self):
		call = self._comment_run(self._message(APPROVAL, "someone@example.com"), None)
		self.assertNotIn("create_task", {tool["name"] for tool in call["tools"]})
		self.assertIn("create_task", self.build.call_args.kwargs["instructor_tools"])

	def test_only_the_approval_run_is_told_its_turn_limit(self):
		# CHG-030: a cut run would leave the person without a word on what was done
		set_agent_settings(max_turns_per_run=7)
		for text, instructor, expected in (
			(APPROVAL, INSTRUCTOR, 7),
			(APPROVAL, None, None),  # typed by a person without the right: nothing to carry out
			("Bot làm giúp", INSTRUCTOR, None),
		):
			with self.subTest(text=text, instructor=instructor):
				self._comment_run(self._message(text, INSTRUCTOR), instructor)
				self.assertEqual(self.build.call_args.kwargs["approved_turns"], expected)

	def test_plain_message_run_carries_the_waiting_block_approval_run_does_not(self):
		for text, expected in (("Bot làm giúp", True), (APPROVAL, False)):
			with self.subTest(text=text):
				call = self._comment_run(self._message(text, INSTRUCTOR), INSTRUCTOR)
				self.assertIs(prompts.TASK_APPROVAL_BLOCK in call["system"][0]["text"], expected)
