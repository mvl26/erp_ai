"""FEAT-008 batch 2, AC-18 and AC-19: the monthly summary and the improvements a person approves."""

import json
from datetime import datetime
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from helpdesk.test_utils import make_ticket

from erp_ai import gateway
from erp_ai.agent import lesson_read, lessons, month_summary, policy
from erp_ai.agent.test_lessons import _make_user
from erp_ai.constants import (
	AGENT_USER,
	IMPROVEMENT_ADD,
	IMPROVEMENT_APPROVED,
	IMPROVEMENT_DISABLE,
	IMPROVEMENT_DOCTYPE,
	IMPROVEMENT_PENDING,
	IMPROVEMENT_REJECTED,
	IMPROVEMENT_STALE,
	LESSON_DOCTYPE,
	LESSON_SOURCE_OUTCOME,
	LESSON_STATUS_ACTIVE,
	LESSON_STATUS_DISABLED,
	LOG_DOCTYPE,
	ROLE_INSTRUCTOR,
	SUMMARY_DOCTYPE,
)
from erp_ai.erp_ai_agent.doctype.erp_ai_improvement import erp_ai_improvement
from erp_ai.test_utils import clear_lesson_store, keep_agent_settings, set_agent_settings

# Months long before any real row on the shared site.
IN_MONTH = datetime(2001, 2, 14, 10, 0)
BEFORE = datetime(2001, 1, 14, 10, 0)
NOW = datetime(2001, 3, 1, 8, 30)
NEXT = datetime(2001, 4, 1, 8, 30)
NAME = "SUM-2001-02"
REVIEWER = "erpai-summary-reviewer@example.com"
INSTRUCTOR = "erpai-summary-instructor@example.com"
FAKE_KEY = "sk-ant-api03-" + "Ab1" * 13 + "Z"
EXCLUDED_TITLE = "[mật]"


class SummaryCase(FrappeTestCase):
	def setUp(self):
		self.addCleanup(frappe.cache.hdel, "assignment_rule_map", "HD Ticket")
		self.addCleanup(frappe.db.rollback)
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user("Administrator")
		keep_agent_settings(self)
		clear_lesson_store()
		for doctype in (IMPROVEMENT_DOCTYPE, SUMMARY_DOCTYPE):
			frappe.db.delete(doctype)
		frappe.db.delete(LOG_DOCTYPE, {"creation": ("<", "2002-01-01")})
		_make_user(REVIEWER, "Desk User")
		_make_user(INSTRUCTOR, ROLE_INSTRUCTOR)
		set_agent_settings(
			enabled=0,
			lessons_enabled=1,
			excluded_teams="",
			excluded_title_prefixes=EXCLUDED_TITLE,
			monthly_reviewers=REVIEWER,
		)
		mail = patch.object(frappe, "sendmail")
		self.sendmail = mail.start()
		self.addCleanup(mail.stop)
		model = patch.object(gateway, "call_model", side_effect=AssertionError("no model call"))
		model.start()
		self.addCleanup(model.stop)

	def _ticket(self, subject="Máy in kẹt giấy", bot="IT", person=None, used=(), when=IN_MONTH, **fields):
		"""A ticket of `when` the bot put in team `bot`; `person` is the team a person corrected it to."""
		name = make_ticket(subject=subject).name
		frappe.db.set_value("HD Ticket", name, {"creation": when, **fields}, update_modified=False)
		row = frappe.new_doc(LOG_DOCTYPE)
		row.update(
			{
				"ticket": name,
				"run_id": f"ERPAI-TEST-{name}",
				"entry_type": "classify",
				"trigger": "ticket_insert",
				"predicted_category": "A",
				"predicted_agent_group": bot,
				"human_corrected_to": json.dumps({"agent_group": person}) if person else None,
				"lessons_used": json.dumps(list(used)) if used else None,
				"cost_usd": 0.5,
			}
		)
		row.set_new_name()
		row.db_insert()
		frappe.db.set_value(LOG_DOCTYPE, row.name, "creation", when, update_modified=False)
		return name

	def _run(self, now=NOW):
		month_summary.run_month_summary(now)
		self.assertFalse(
			frappe.db.exists("Error Log", {"method": month_summary.TITLE_FAILED}),
			frappe.db.get_value("Error Log", {"method": month_summary.TITLE_FAILED}, "error"),
		)

	def _summary(self):
		return frappe.get_doc(SUMMARY_DOCTYPE, NAME)

	def _improvements(self):
		return frappe.get_all(IMPROVEMENT_DOCTYPE, fields=["*"], order_by="name")

	def _lesson(self, key="test:weak"):
		return lessons._store(
			LESSON_SOURCE_OUTCOME, key, situation="Máy in", text="Chọn nhóm IT", authorized=True
		)

	def _decide(self, action, user=REVIEWER, name=None, **values):
		frappe.set_user(user)
		try:
			return erp_ai_improvement.decide(name or self._improvements()[0].name, action, **values)["status"]
		finally:
			frappe.set_user("Administrator")

	def _repeat(self, count=3, **fields):
		return [self._ticket(f"Hóa đơn sai {n}", person="Kế toán", **fields) for n in range(count)]


class TestNumbers(SummaryCase):
	def test_the_months_numbers(self):
		self._ticket(person="IT", status_category="Resolved", ai_resolution_hint="<p>Khởi động lại</p>")
		self._ticket(person="Kế toán")
		self._ticket(used=["AILSN-1"])
		self._ticket(person="IT", when=BEFORE)
		self._ticket(when=datetime(2001, 3, 1, 0, 0))
		self._run()
		doc = self._summary()
		self.assertEqual(
			(doc.month, str(doc.period_start), str(doc.period_end)), ("2001-02", "2001-02-01", "2001-02-28")
		)
		self.assertEqual((doc.ticket_count, doc.done_count, doc.classified_count), (3, 1, 3))
		self.assertEqual((doc.labeled_count, doc.correct_count, doc.accuracy), (2, 1, "50%"))
		self.assertEqual(doc.accuracy_before, "100%")
		self.assertEqual((doc.hint_right, doc.hint_ungraded, doc.lesson_ticket_count), (0, 1, 1))
		self.assertEqual(doc.cost_usd, 1.5)
		self.assertEqual(doc.improvement_count, 0)

	def test_an_empty_month_has_its_row_and_no_made_up_accuracy(self):
		self._run()
		doc = self._summary()
		self.assertEqual((doc.ticket_count, doc.accuracy, doc.accuracy_before), (0, "", ""))
		self.assertEqual(self._improvements(), [])
		self.assertIn("chưa có", self.sendmail.call_args.kwargs["message"])

	def test_tickets_the_bot_must_not_take_are_in_no_number(self):
		self._repeat(3, ai_opt_out=1)
		for n in range(3):
			self._ticket(f"{EXCLUDED_TITLE} lương {n}", person="Kế toán")
		self._run()
		doc = self._summary()
		self.assertEqual((doc.ticket_count, doc.classified_count, doc.labeled_count), (0, 0, 0))
		self.assertEqual(self._improvements(), [])

	def test_second_run_changes_nothing(self):
		self._repeat()
		self._run()
		self._run()
		self.assertEqual((frappe.db.count(SUMMARY_DOCTYPE), len(self._improvements())), (1, 1))
		self.assertEqual(self.sendmail.call_count, 1)

	def test_a_failure_leaves_nothing_and_the_next_run_works(self):
		self._repeat()
		self.sendmail.side_effect = RuntimeError
		month_summary.run_month_summary(NOW)
		self.assertEqual((frappe.db.count(SUMMARY_DOCTYPE), len(self._improvements())), (0, 0))
		frappe.db.delete("Error Log", {"method": month_summary.TITLE_FAILED})
		self.sendmail.side_effect = None
		self._run()
		self.assertEqual(len(self._improvements()), 1)

	def test_mail_goes_to_the_reviewers_and_escapes(self):
		for n in range(3):
			self._ticket(f"T{n}", bot="<b>IT</b>", person="Kế toán")
		self._run()
		sent = self.sendmail.call_args.kwargs
		self.assertEqual(sent["recipients"], [REVIEWER])
		self.assertNotIn("<b>IT</b>", sent["message"])
		self.assertIn(NAME, sent["message"])

	def test_no_reviewer_no_mail(self):
		set_agent_settings(monthly_reviewers="")
		self._run()
		self.sendmail.assert_not_called()
		self.assertTrue(frappe.db.exists(SUMMARY_DOCTYPE, NAME))


class TestProposals(SummaryCase):
	def test_three_same_corrections_give_one_proposal(self):
		tickets = self._repeat()
		self._ticket(person="Kho")
		self._ticket(person="Kho")
		self._run()
		(row,) = self._improvements()
		self.assertEqual(
			(row.improvement_kind, row.improvement_status), (IMPROVEMENT_ADD, IMPROVEMENT_PENDING)
		)
		self.assertEqual((row.summary, row.ticket_count), (NAME, 3))
		self.assertEqual(row.reason, "Bot chọn Nhóm IT, người sửa thành Nhóm Kế toán ở 3 phiếu.")
		self.assertEqual(
			sorted(row.situation.split("; ")), ["Hóa đơn sai 0", "Hóa đơn sai 1", "Hóa đơn sai 2"]
		)
		for ticket in tickets:
			self.assertIn(f"{ticket}: Hóa đơn sai", row.evidence)
		self.assertEqual(frappe.db.count(LESSON_DOCTYPE), 0)

	def test_secrets_are_masked(self):
		for _n in range(3):
			self._ticket(f"Khóa {FAKE_KEY}", person="Kế toán")
		self._run()
		(row,) = self._improvements()
		self.assertNotIn(FAKE_KEY, frappe.as_json(row))

	def test_a_weak_lesson_is_proposed_off(self):
		weak, good, rare = self._lesson("t:1"), self._lesson("t:2"), self._lesson("t:3")
		teams = ("Kế toán", "Kho", "Nhân sự")  # three different corrections: no repeated mistake
		for person in (*teams, "IT", None):
			self._ticket(person=person, used=[weak])
		for person in ("Kế toán", "Kho", "IT", "IT", None):
			self._ticket(person=person, used=[good])
		for person in ("Nhân sự", "Mua hàng"):
			self._ticket(person=person, used=[rare])
		self._run()
		(row,) = self._improvements()
		self.assertEqual((row.improvement_kind, row.lesson, row.ticket_count), (IMPROVEMENT_DISABLE, weak, 5))
		self.assertIn("3 phiếu bị người sửa", row.reason)
		self.assertEqual(lessons.active_lessons([weak])[weak].lesson_text, "Chọn nhóm IT")

	def test_learning_off_gives_numbers_only(self):
		self._repeat()
		set_agent_settings(lessons_enabled=0)
		self._run()
		self.assertEqual((self._summary().labeled_count, self._improvements()), (3, []))

	def test_the_next_month_does_not_repeat_what_waits_or_is_in_use(self):
		again = datetime(2001, 3, 10)
		self._repeat()
		self._run()
		self._repeat(when=again)
		self._run(NEXT)
		self.assertEqual(len(self._improvements()), 1)

		frappe.db.delete(SUMMARY_DOCTYPE, {"name": "SUM-2001-03"})
		self._decide("approve")
		self._run(NEXT)
		self.assertEqual(len(self._improvements()), 1)

	def test_a_rejected_one_comes_back_with_new_tickets(self):
		self._repeat()
		self._run()
		self._decide("reject")
		self._repeat(when=datetime(2001, 3, 10))
		self._run(NEXT)
		self.assertEqual(len(self._improvements()), 2)


class TestDecision(SummaryCase):
	def test_approve_adds_the_lesson_the_approver_worded(self):
		self._repeat()
		self._run()
		status = self._decide("approve", situation="Hóa đơn sai", lesson_text="Hóa đơn thì chọn Nhóm Kế toán")
		self.assertEqual(status, IMPROVEMENT_APPROVED)
		(row,) = self._improvements()
		self.assertEqual((row.reviewed_by, row.lesson_text), (REVIEWER, "Hóa đơn thì chọn Nhóm Kế toán"))
		self.assertTrue(row.reviewed_at)
		lesson = frappe.get_doc(LESSON_DOCTYPE, row.lesson)
		self.assertEqual((lesson.lesson_status, lesson.author), (LESSON_STATUS_ACTIVE, REVIEWER))
		(read,) = lesson_read.relevant_lessons(
			"Hóa đơn tháng 3", "", max_lessons=5, max_chars=2000, scan_max=500
		)
		self.assertEqual(
			(read["name"], read["role"], read["text"]), (lesson.name, "dữ liệu", row.lesson_text)
		)

	def test_reject_changes_nothing(self):
		self._repeat()
		self._run()
		self.assertEqual(self._decide("reject"), IMPROVEMENT_REJECTED)
		self.assertEqual(frappe.db.count(LESSON_DOCTYPE), 0)
		self.assertEqual(self._improvements()[0].reviewed_by, REVIEWER)

	def test_approve_turns_the_weak_lesson_off_once(self):
		weak = self._lesson()
		for person in ("Kế toán", "Kho", "Nhân sự", None, None):
			self._ticket(person=person, used=[weak])
		self._run()
		self.assertEqual(self._decide("approve"), IMPROVEMENT_APPROVED)
		lesson = frappe.get_doc(LESSON_DOCTYPE, weak)
		self.assertEqual((lesson.lesson_status, lesson.reviewed_by), (LESSON_STATUS_DISABLED, REVIEWER))
		with self.assertRaises(frappe.ValidationError):
			self._decide("approve")

	def test_a_lesson_already_off_makes_the_proposal_stale(self):
		weak = self._lesson()
		for person in ("Kế toán", "Kho", "Nhân sự", None, None):
			self._ticket(person=person, used=[weak])
		self._run()
		frappe.set_user(INSTRUCTOR)
		lessons.transition(weak, "disable")
		self.assertEqual(self._decide("approve"), IMPROVEMENT_STALE)

	def test_a_quoted_ticket_now_excluded_makes_it_stale(self):
		ticket = self._repeat()[0]
		self._run()
		frappe.db.set_value("HD Ticket", ticket, "ai_opt_out", 1)
		self.assertEqual(self._decide("approve"), IMPROVEMENT_STALE)
		self.assertEqual(frappe.db.count(LESSON_DOCTYPE), 0)

	def test_who_may_not_decide(self):
		self._repeat()
		self._run()
		for user in (INSTRUCTOR, AGENT_USER, "Guest"):
			for action in ("approve", "reject"):
				with self.subTest((user, action)), self.assertRaises(frappe.PermissionError):
					self._decide(action, user=user)
		self.assertEqual(self._improvements()[0].improvement_status, IMPROVEMENT_PENDING)
		self.assertEqual(frappe.db.count(LESSON_DOCTYPE), 0)

	def test_bad_calls_change_nothing(self):
		self._repeat()
		self._run()
		for values in ({"action": "xóa"}, {"action": "approve", "lesson_text": "  "}):
			with self.subTest(values), self.assertRaises(frappe.ValidationError):
				self._decide(**values)
		set_agent_settings(lessons_enabled=0)
		with self.assertRaises(frappe.ValidationError):
			self._decide("approve")
		self.assertEqual(self._improvements()[0].improvement_status, IMPROVEMENT_PENDING)

	def test_rows_change_only_through_the_store(self):
		self._repeat()
		self._run()
		for doc in (self._summary(), frappe.get_doc(IMPROVEMENT_DOCTYPE, self._improvements()[0].name)):
			with self.subTest(doc.doctype), self.assertRaises(frappe.ValidationError):
				doc.save(ignore_permissions=True)


class TestThresholds(FrappeTestCase):
	def test_edges(self):
		self.assertEqual([policy.is_repeated_mistake(n) for n in (2, 3)], [False, True])
		self.assertEqual(
			[policy.is_weak_lesson(*pair) for pair in ((4, 4), (5, 2), (5, 3), (6, 3))],
			[False, False, True, True],
		)
