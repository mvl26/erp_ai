"""FEAT-008 batch 2, AC-7: a done ticket gives at most one lesson the bot drafts, `Chờ duyệt`, for one model call."""

import json
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import now_datetime
from helpdesk.test_utils import create_agent, make_ticket

from erp_ai import gateway
from erp_ai.agent import bot_status, lesson_draft, lesson_read, lessons, messages, policy, queue, runner
from erp_ai.constants import (
	AGENT_USER,
	GRADE_DOCTYPE,
	LESSON_DOCTYPE,
	LESSON_SOURCE_RESOLVED,
	LESSON_STATUS_PENDING,
	LOG_DOCTYPE,
	TRIGGER_LESSON_DRAFT,
)
from erp_ai.gateway import GatewayError
from erp_ai.test_utils import (
	FakeGateway,
	clear_lesson_store,
	keep_agent_settings,
	make_model_result,
	set_agent_settings,
)

HANDLER = "draft.handler@example.com"
FAKE_KEY = "sk-ant-api03-" + "Ab1" * 13 + "Z"
EXCLUDED_TITLE = "[mật]"
SUBJECT = "Máy in kẹt giấy"
JOB = "erp_ai.agent.runner.draft_lesson"


def reply(**fields):
	data = {
		"co_bai_hoc": True,
		"trieu_chung": "Máy in báo kẹt giấy liên tục",
		"nguyen_nhan": "Trục cuốn giấy mòn",
		"cach_xu_ly": "Thay trục cuốn rồi in thử",
		"nguoi_xac_nhan": True,
		**fields,
	}
	return make_model_result(text=json.dumps(data, ensure_ascii=False), cost_usd=0.02)


class DraftCase(FrappeTestCase):
	def setUp(self):
		self.addCleanup(frappe.cache.hdel, "assignment_rule_map", "HD Ticket")
		self.addCleanup(frappe.clear_cache, user=HANDLER)
		self.addCleanup(queue._clear_pending_job_ids)
		self.addCleanup(frappe.db.rollback)
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user("Administrator")
		keep_agent_settings(self)
		clear_lesson_store()
		set_agent_settings(
			enabled=1,
			permission_level="L1",
			lessons_enabled=1,
			lesson_draft_enabled=1,
			kb_draft_enabled=0,
			monthly_budget_usd=1000,
			excluded_teams="",
			excluded_title_prefixes=EXCLUDED_TITLE,
		)
		enqueue = patch.object(frappe, "enqueue")
		self.enqueue = enqueue.start()
		self.addCleanup(enqueue.stop)
		self.gateway = FakeGateway()
		model = patch.object(gateway, "call_model", self.gateway)
		model.start()
		self.addCleanup(model.stop)
		create_agent(HANDLER)
		self.ticket = self._ticket()

	def _ticket(self, subject=SUBJECT, category="Resolved", details="<p>Đã thay trục cuốn</p>", **fields):
		name = make_ticket(subject=subject, description="<p>Báo lỗi liên tục</p>").name
		values = {"status_category": category, "resolution_details": details, **fields}
		frappe.db.set_value("HD Ticket", name, values, update_modified=False)
		return name

	def _comment(self, content, user=HANDLER, ticket=None):
		frappe.set_user(user)
		try:
			frappe.get_doc("HD Ticket", ticket or self.ticket).add_comment("Comment", content)
		finally:
			frappe.set_user("Administrator")

	def _draft(self, *results, ticket=None):
		self.gateway.results = list(results) or [reply()]
		try:
			runner.draft_lesson(ticket or self.ticket)
		finally:
			frappe.set_user("Administrator")

	def _lessons(self, ticket=None):
		return frappe.get_all(LESSON_DOCTYPE, filters={"ticket": ticket or self.ticket}, fields=["*"])

	def _rows(self, ticket=None):
		return frappe.get_all(
			LOG_DOCTYPE,
			filters={"ticket": ticket or self.ticket, "trigger": TRIGGER_LESSON_DRAFT},
			fields=["*"],
			order_by="creation, name",
		)

	def _request(self) -> str:
		(call,) = self.gateway.calls
		return call["messages"][0]["content"]

	def _skipped(self, reason, ticket=None):
		self._draft(ticket=ticket)
		self.assertEqual(self.gateway.call_count, 0)
		self.assertEqual(self._lessons(ticket), [])
		(row,) = self._rows(ticket)
		self.assertEqual((row.entry_type, row.stop_reason), ("skip", reason))


class TestDraft(DraftCase):
	def test_one_pending_lesson_for_one_call(self):
		self._draft()

		(lesson,) = self._lessons()
		self.assertEqual(lesson.lesson_status, LESSON_STATUS_PENDING)
		self.assertEqual(lesson.lesson_source, LESSON_SOURCE_RESOLVED)
		self.assertEqual(lesson.author, AGENT_USER)
		self.assertEqual(lesson.situation, "Máy in kẹt giấy: Máy in báo kẹt giấy liên tục")
		self.assertEqual(
			lesson.lesson_text, "Nguyên nhân: Trục cuốn giấy mòn. Cách xử lý: Thay trục cuốn rồi in thử."
		)
		self.assertEqual([call["task"] for call in self.gateway.calls], ["reason"])
		self.assertNotIn("tools", self.gateway.calls[0])
		(row,) = self._rows()
		self.assertEqual((row.entry_type, row.stop_reason, row.cost_usd), ("reason", "end_turn", 0.02))
		self.assertIn(lesson.name, row.actions)

	def test_pending_lesson_is_not_read(self):
		self._draft()
		self.assertEqual(
			lesson_read.relevant_lessons(SUBJECT, "", max_lessons=5, max_chars=2000, scan_max=500), []
		)

	def test_a_person_approves_and_then_it_is_read_as_data(self):
		self._draft()
		(lesson,) = self._lessons()
		approver = "draft.approver@example.com"
		create_agent(approver)
		frappe.get_doc("User", approver).add_roles("System Manager")
		frappe.set_user(approver)
		lessons.transition(lesson.name, "approve")
		frappe.set_user("Administrator")
		(read,) = lesson_read.relevant_lessons(SUBJECT, "", max_lessons=5, max_chars=2000, scan_max=500)
		self.assertEqual((read["name"], read["role"]), (lesson.name, "dữ liệu"))

	def test_the_bot_still_writes_no_other_lesson(self):
		frappe.set_user(AGENT_USER)
		with self.assertRaises(frappe.PermissionError):
			lessons.record_wrong_hint(self.ticket, "h", "n")
		self._draft()
		(lesson,) = self._lessons()
		frappe.set_user(AGENT_USER)
		with self.assertRaises(frappe.PermissionError):
			lessons.transition(lesson.name, "approve")

	def test_cost_counts_in_the_month_and_not_in_the_daily_runs(self):
		before = policy.month_spend_usd()
		self._draft()
		self.assertAlmostEqual(policy.month_spend_usd() - before, 0.02)
		self.assertEqual(policy.runs_today(self.ticket), 0)

	def test_the_panel_shows_no_run(self):
		set_agent_settings(enabled=0)  # no creation run, so nothing else is on the panel
		drafted, skipped = self._ticket(), self._ticket(details="")
		set_agent_settings(enabled=1)
		for ticket in (drafted, skipped):
			frappe.db.delete(LOG_DOCTYPE, {"ticket": ticket})
			self._draft(ticket=ticket)
			self.assertEqual(len(self._rows(ticket)), 1)
			self.assertEqual(bot_status.panel_status(ticket, [])["state"], "never")

	def test_no_lesson_when_the_model_finds_none(self):
		self._draft(make_model_result(text='{"co_bai_hoc": false}'))
		self.assertEqual(self._lessons(), [])
		self.assertEqual(self._rows()[0].stop_reason, "no_lesson")

	def test_a_bad_reply_gives_no_lesson_and_keeps_the_cost(self):
		for text in ("xin chào", '{"co_bai_hoc": true}', '{"co_bai_hoc": true, "cach_xu_ly": 5}', "[]"):
			with self.subTest(text):
				ticket = self._ticket()
				self.gateway.calls.clear()
				self._draft(make_model_result(text=text, cost_usd=0.01), ticket=ticket)
				self.assertEqual(self._lessons(ticket), [])
				(row,) = self._rows(ticket)
				self.assertEqual((row.stop_reason, row.cost_usd), ("unparseable", 0.01))

	def test_a_gateway_error_is_logged_and_tried_again_on_the_next_close(self):
		self._draft(GatewayError("no_key"))
		(row,) = self._rows()
		self.assertEqual((row.entry_type, row.stop_reason), ("reason", "gateway_error"))
		self._draft()
		self.assertEqual(len(self._lessons()), 1)

	def test_never_raises(self):
		with patch.object(lesson_draft, "skip_reason", side_effect=RuntimeError):
			self._draft()
		self.assertEqual(self._lessons(), [])


class TestSource(DraftCase):
	"""Direction B: everything said on the ticket is read, and a way only the bot named is marked so."""

	def test_the_request_carries_what_was_said_and_who_said_it(self):
		frappe.db.set_value("HD Ticket", self.ticket, "ai_resolution_hint", "<p>Khởi động lại máy in</p>")
		self._comment("<p>Trục cuốn mòn rồi</p>")
		self._draft()
		request = self._request()
		for text in ("Báo lỗi liên tục", "Đã thay trục cuốn", "Khởi động lại máy in", "Trục cuốn mòn rồi"):
			self.assertIn(text, request)
		self.assertIn("chưa ai xác nhận", request)
		self.assertNotIn(HANDLER, request)

	def test_the_grade_replaces_the_unverified_label(self):
		hint = "Khởi động lại máy in"
		frappe.db.set_value("HD Ticket", self.ticket, "ai_resolution_hint", f"<p>{hint}</p>")
		doc = frappe.get_doc(
			{
				"doctype": GRADE_DOCTYPE,
				"ticket": self.ticket,
				"grade": "Một phần",
				"note": "Phải thay trục",
				"hint": hint,
				"graded_by": "Administrator",
				"graded_at": now_datetime(),
			}
		)
		doc.flags.erp_ai_grade_store = True
		doc.insert(ignore_permissions=True)
		self._draft()
		self.assertIn("Phải thay trục", self._request())
		self.assertIn("Một phần", self._request())
		self.assertNotIn("chưa ai xác nhận", self._request())

	def test_only_the_bots_hint_is_marked_for_the_approver(self):
		ticket = self._ticket(details="", ai_resolution_hint="<p>Khởi động lại máy in</p>")
		# the model claims a person confirmed it, the ticket has no word of any person
		self._draft(reply(nguoi_xac_nhan=True), ticket=ticket)
		(lesson,) = self._lessons(ticket)
		self.assertTrue(lesson.lesson_text.startswith(lesson_draft.UNVERIFIED_MARK), lesson.lesson_text)

	def test_the_model_can_say_no_person_confirmed(self):
		self._draft(reply(nguoi_xac_nhan=False))
		self.assertTrue(self._lessons()[0].lesson_text.startswith(lesson_draft.UNVERIFIED_MARK))

	def test_a_long_answer_keeps_the_mark_and_part_of_every_section(self):
		long = "dài " * 1000
		self._draft(reply(trieu_chung=long, nguyen_nhan=long, cach_xu_ly=long, nguoi_xac_nhan=False))
		(lesson,) = self._lessons()
		self.assertLessEqual(len(lesson.lesson_text), lessons.TEXT_MAX)
		for part in (lesson_draft.UNVERIFIED_MARK, "Nguyên nhân: ", "Cách xử lý: "):
			self.assertIn(part, lesson.lesson_text)

	def test_an_unknown_cause_is_said(self):
		self._draft(reply(nguyen_nhan=None))
		self.assertIn("Nguyên nhân: chưa rõ.", self._lessons()[0].lesson_text)

	def test_secrets_reach_neither_the_model_nor_the_lesson(self):
		self._comment(f"<p>khóa {FAKE_KEY}</p>")
		self._draft(reply(cach_xu_ly=f"Dùng khóa {FAKE_KEY}"))
		self.assertNotIn(FAKE_KEY, self._request())
		self.assertNotIn(FAKE_KEY, self._lessons()[0].lesson_text)

	def test_the_bots_conversation_is_read(self):
		ticket = self._ticket(details="")
		frappe.set_user(AGENT_USER)
		messages.add_message(ticket, "Đã đổi máy in mặc định")
		frappe.set_user("Administrator")
		self._draft(ticket=ticket)
		self.assertIn("Đã đổi máy in mặc định", self._request())


class TestSkips(DraftCase):
	def test_nothing_about_the_resolution(self):
		self._skipped("no_resolution_content", self._ticket(details=""))

	def test_the_requesters_own_email_is_no_resolution(self):
		ticket = self._ticket(details="")
		frappe.get_doc(
			{
				"doctype": "Communication",
				"communication_type": "Communication",
				"sent_or_received": "Received",
				"reference_doctype": "HD Ticket",
				"reference_name": ticket,
				"content": "Vẫn chưa in được",
			}
		).insert(ignore_permissions=True)
		frappe.db.set_value("HD Ticket", ticket, "status_category", "Resolved")  # Helpdesk reopened it
		self._skipped("no_resolution_content", ticket)

	def test_switches(self):
		for fields, reason in (
			({"enabled": 0}, "agent_disabled"),
			({"lesson_draft_enabled": 0}, "lesson_draft_off"),
			({"lessons_enabled": 0}, "lesson_draft_off"),
			({"permission_level": "L0"}, "level_L0"),
			({"monthly_budget_usd": -1}, "over_budget"),
		):
			with self.subTest(fields):
				before = {name: frappe.db.get_single_value("ERP AI Setting", name) for name in fields}
				set_agent_settings(**fields)
				frappe.clear_document_cache("ERP AI Setting", "ERP AI Setting")
				self._skipped(reason, self._ticket())
				set_agent_settings(**before)

	def test_tickets_the_bot_must_not_take(self):
		self._skipped("not_sendable:opted_out", self._ticket(ai_opt_out=1))
		self._skipped("not_sendable:excluded_title", self._ticket(subject=f"{EXCLUDED_TITLE} lương"))

	def test_reopened_before_the_job_ran(self):
		self._skipped("not_closed", self._ticket(category="Open"))

	def test_drafted_once_also_when_the_first_time_gave_nothing(self):
		self._draft()
		self._draft()
		self.assertEqual((self.gateway.call_count, len(self._lessons())), (1, 1))

		ticket = self._ticket()
		self.gateway.calls.clear()
		self._draft(make_model_result(text='{"co_bai_hoc": false}'), ticket=ticket)
		self._draft(ticket=ticket)
		self.assertEqual((self.gateway.call_count, self._lessons(ticket)), (1, []))


class TestTrigger(DraftCase):
	"""The hook of a real save queues the job, or leaves it."""

	def setUp(self):
		super().setUp()
		self.ticket = self._ticket(category="Open")

	def _set_status(self, status, ticket=None, **flags):
		doc = frappe.get_doc("HD Ticket", ticket or self.ticket)
		doc.status = status
		doc.flags.update(flags)
		doc.save(ignore_permissions=True)

	def _jobs(self):
		return [call.kwargs for call in self.enqueue.call_args_list if call.args[:1] == (JOB,)]

	def test_done_queues_one_job(self):
		self._set_status("Replied")
		self.assertEqual(self._jobs(), [])
		self._set_status("Resolved")
		self._set_status("Closed")
		(job,) = self._jobs()
		self.assertEqual(job["ticket_name"], self.ticket)
		self.assertTrue(job["enqueue_after_commit"] and job["deduplicate"])
		self.assertEqual(self.gateway.call_count, 0)

	def test_no_job(self):
		self._set_status("Closed", erp_ai_silent_close=True)
		self._set_status("Resolved", self._ticket(category="Open", ai_opt_out=1))
		set_agent_settings(lesson_draft_enabled=0)
		self._set_status("Resolved", self._ticket(category="Open"))
		set_agent_settings(lesson_draft_enabled=1, lessons_enabled=0)
		self._set_status("Resolved", self._ticket(category="Open"))
		self.assertEqual(self._jobs(), [])

	def test_second_close_queues_nothing(self):
		self._set_status("Resolved")
		self._draft()
		queue._clear_pending_job_ids()
		self._set_status("Open")
		self._set_status("Closed")
		self.assertEqual(len(self._jobs()), 1)

	def test_off_by_default(self):
		field = frappe.get_meta("ERP AI Setting").get_field("lesson_draft_enabled")
		self.assertEqual((field.fieldtype, field.default), ("Check", "0"))
