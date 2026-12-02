"""CHG-020: a run knows whether the "Duyệt hướng xử lý" click started it."""

from unittest.mock import patch

import frappe

from erp_ai.agent import authority, messages, runner
from erp_ai.agent.prompts import APPROVE_GUIDANCE_TEXT
from erp_ai.agent.test_agent_runner import INSTRUCTOR, GuidanceTestBase
from erp_ai.test_utils import make_model_result, set_agent_settings


class TestApprovalRun(GuidanceTestBase):
	def setUp(self):
		super().setUp()
		set_agent_settings(permission_level="L3", level_cap_a="L3", record_tools_enabled=1)
		self.latest_classification.return_value = ("A", 90)

	def _message(self, text, owner):
		with patch.object(frappe, "enqueue"):
			name = messages.add_message(self.ticket.name, text, trusted=True)
		frappe.db.set_value("ERP AI Message", name, "owner", owner, update_modified=False)
		return name

	def test_only_a_comment_run_started_by_the_approval_text_is_an_approval_run(self):
		approval = self._message(APPROVE_GUIDANCE_TEXT, INSTRUCTOR)
		plain = self._message("Bot làm giúp", INSTRUCTOR)
		self.assertTrue(runner._approval_run(self.ticket.name, "comment_mention", approval))
		self.assertFalse(runner._approval_run(self.ticket.name, "comment_mention", plain))
		for trigger in ("ticket_insert", "requester_reply", "kb_draft"):
			with self.subTest(trigger=trigger):
				self.assertFalse(runner._approval_run(self.ticket.name, trigger, approval))

	def test_the_run_context_carries_approval_run(self):
		approval = self._message(APPROVE_GUIDANCE_TEXT, INSTRUCTOR)
		with (
			patch.object(runner, "grant", wraps=runner.grant) as granted,
			patch.object(authority, "run_instructor", return_value=INSTRUCTOR),
		):
			self.gateway.results = [make_model_result()]
			runner.run_for_ticket(self.ticket.name, "comment_mention", message_name=approval)
		self.assertTrue(granted.call_args_list[0].args[0].approval_run)
