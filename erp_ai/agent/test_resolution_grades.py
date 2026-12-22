"""FEAT-008 batch 2: a person grades the bot's "Hướng xử lý" once the ticket is done."""

from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import now_datetime
from helpdesk.test_utils import create_agent, make_ticket

from erp_ai import ticket_panel
from erp_ai.agent import resolution_grades
from erp_ai.constants import (
	AGENT_USER,
	GRADE_DOCTYPE,
	GRADE_PARTIAL,
	GRADE_RIGHT,
	GRADE_WRONG,
	LESSON_DOCTYPE,
	LESSON_SOURCE_CORRECTION,
	LESSON_STATUS_ACTIVE,
	LESSON_STATUS_DISABLED,
	LESSON_STATUS_PENDING,
	ROLE_INSTRUCTOR,
)
from erp_ai.test_utils import (
	clear_lesson_store,
	keep_agent_settings,
	read_as_vietnamese,
	set_agent_settings,
)

INSTRUCTOR = "grade.instructor@example.com"
HANDLER = "grade.handler@example.com"
OTHER = "grade.other@example.com"
FAKE_KEY = "sk-ant-api03-" + "Ab1" * 13 + "Z"
HINT = "<p>Khởi động lại máy in</p><p>rồi in thử</p>"
NOTE = "Phải thay trục cuốn giấy"


def _assign(ticket, user, assigned_by="Administrator", status="Open"):
	"""An assignment as the DB holds it; no hook runs, since another app of the site makes a Task from a new ToDo."""
	todo = frappe.new_doc("ToDo")
	todo.update(
		{
			"allocated_to": user,
			"assigned_by": assigned_by,
			"status": status,
			"reference_type": "HD Ticket",
			"reference_name": ticket,
			"description": "ERPAI-TEST",
		}
	)
	todo.set_new_name()
	todo.db_insert()
	frappe.db.set_value("HD Ticket", ticket, "_assign", frappe.as_json([user]), update_modified=False)


class GradeCase(FrappeTestCase):
	def setUp(self):
		read_as_vietnamese(self)
		self.addCleanup(frappe.cache.hdel, "assignment_rule_map", "HD Ticket")
		for user in (INSTRUCTOR, HANDLER, OTHER):
			self.addCleanup(frappe.clear_cache, user=user)
		self.addCleanup(frappe.db.rollback)
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user("Administrator")
		keep_agent_settings(self)
		clear_lesson_store()
		set_agent_settings(enabled=0, lessons_enabled=1, excluded_teams="", excluded_title_prefixes="")
		for email in (INSTRUCTOR, HANDLER, OTHER):
			create_agent(email)
		frappe.get_doc("User", INSTRUCTOR).add_roles(ROLE_INSTRUCTOR)
		self.ticket = self._ticket()

	def _ticket(self, hint=HINT, category="Resolved") -> str:
		name = make_ticket(subject="Máy in kẹt giấy", description="<p>Báo lỗi liên tục</p>").name
		frappe.db.set_value(
			"HD Ticket",
			name,
			{"ai_resolution_hint": hint, "status_category": category},
			update_modified=False,
		)
		return name

	def _grade(self, grade, note="", user=INSTRUCTOR, ticket=None):
		frappe.set_user(user)
		try:
			return ticket_panel.grade_resolution(ticket or self.ticket, grade, note)
		finally:
			frappe.set_user("Administrator")

	def _view(self, user=INSTRUCTOR):
		frappe.set_user(user)
		try:
			return ticket_panel.get_panel_data(self.ticket)["grading"]
		finally:
			frappe.set_user("Administrator")

	def _row(self):
		return frappe.db.get_value(
			GRADE_DOCTYPE, {"ticket": self.ticket}, ["grade", "note", "hint", "graded_by"], as_dict=True
		)

	def _lessons(self):
		return frappe.get_all(
			LESSON_DOCTYPE,
			filters={"ticket": self.ticket},
			fields=["lesson_status", "lesson_source", "lesson_text", "situation"],
		)

	def _set(self, **values):
		frappe.db.set_value("HD Ticket", self.ticket, values, update_modified=False)


class TestWhenTheGradeIsAsked(GradeCase):
	def test_asked_only_on_a_done_ticket_with_a_hint(self):
		self.assertEqual(
			self._view(),
			{
				"can_grade": True,
				"grade": None,
				"grade_text": None,
				"note": None,
				"graded_by": None,
				"graded_at": None,
			},
		)
		for values in (
			{"status_category": "Open"},
			{"status_category": "Paused"},
			{"status_category": "Resolved", "ai_resolution_hint": "<p> </p>"},
		):
			with self.subTest(values=values):
				self._set(**values)
				self.assertIsNone(self._view())
				with self.assertRaises(frappe.ValidationError):
					self._grade(GRADE_RIGHT)
		self.assertIsNone(self._row())

	def test_a_new_hint_asks_again(self):
		self._grade(GRADE_RIGHT)
		self.assertEqual(self._view()["grade"], GRADE_RIGHT)
		self._set(ai_resolution_hint="<p>Hướng khác</p>")
		self.assertIsNone(self._view()["grade"])
		self._grade(GRADE_PARTIAL, NOTE)
		self.assertEqual((self._row().grade, self._row().hint), (GRADE_PARTIAL, "Hướng khác"))
		self.assertEqual(frappe.db.count(GRADE_DOCTYPE, {"ticket": self.ticket}), 1)


class TestWhoGrades(GradeCase):
	def test_the_handler_and_an_instructor_only(self):
		_assign(self.ticket, HANDLER)
		self.assertTrue(self._view(HANDLER)["can_grade"])
		self.assertFalse(self._view(OTHER)["can_grade"])
		with self.assertRaises(frappe.PermissionError):
			self._grade(GRADE_RIGHT, user=OTHER)
		self.assertIsNone(self._row())
		self._grade(GRADE_RIGHT, user=HANDLER)
		self.assertEqual(self._row().graded_by, HANDLER)

	def test_the_handler_still_grades_once_the_assignment_is_closed(self):
		_assign(self.ticket, HANDLER, status="Closed")
		self.assertTrue(self._view(HANDLER)["can_grade"])

	def test_the_agent_account_never_grades(self):
		self.assertFalse(resolution_grades.can_grade(AGENT_USER, self.ticket))
		self.assertFalse(resolution_grades.can_grade("Guest", self.ticket))

	def test_the_row_is_written_by_the_panel_only(self):
		doc = frappe.get_doc({"doctype": GRADE_DOCTYPE, "ticket": self.ticket, "grade": GRADE_RIGHT})
		with self.assertRaises(frappe.ValidationError):
			doc.insert(ignore_permissions=True)


class TestGrade(GradeCase):
	def test_partial_and_wrong_need_the_right_way(self):
		for grade in (GRADE_PARTIAL, GRADE_WRONG):
			with self.subTest(grade=grade), self.assertRaises(frappe.ValidationError):
				self._grade(grade, "  ")
		for grade, note in (("Tốt", NOTE), (None, NOTE), (GRADE_WRONG, 5), (GRADE_WRONG, "x" * 501)):
			with self.subTest(grade=grade, note=str(note)[:9]), self.assertRaises(frappe.ValidationError):
				self._grade(grade, note)
		self.assertIsNone(self._row())

	def test_the_row_keeps_what_was_graded(self):
		result = self._grade(GRADE_PARTIAL, f"Dùng {FAKE_KEY}  để thử")
		self.assertEqual(result, {"grade": GRADE_PARTIAL})
		row = self._row()
		self.assertEqual((row.grade, row.hint), (GRADE_PARTIAL, "Khởi động lại máy in rồi in thử"))
		self.assertNotIn(FAKE_KEY, row.note)
		self.assertEqual(self._view()["grade_text"], GRADE_PARTIAL)

	def test_the_grade_goes_with_its_ticket(self):
		self._grade(GRADE_RIGHT)
		frappe.delete_doc("HD Ticket", self.ticket, force=False)
		self.assertFalse(frappe.db.exists(GRADE_DOCTYPE, {"ticket": self.ticket}))


class TestWrongTeaches(GradeCase):
	def test_only_wrong_makes_a_lesson(self):
		self._grade(GRADE_RIGHT)
		self._grade(GRADE_PARTIAL, NOTE)
		self.assertEqual(self._lessons(), [])
		self._grade(GRADE_WRONG, NOTE)
		(lesson,) = self._lessons()
		self.assertEqual(
			(lesson.lesson_status, lesson.lesson_source), (LESSON_STATUS_ACTIVE, LESSON_SOURCE_CORRECTION)
		)
		self.assertIn(NOTE, lesson.lesson_text)
		self.assertIn("Khởi động lại máy in", lesson.lesson_text)
		self.assertIn("Máy in kẹt giấy", lesson.situation)

	def test_the_right_way_survives_a_long_hint(self):
		self._set(ai_resolution_hint="<p>" + "dài " * 1000 + "</p>")
		note = "n" * 499 + "!"
		self._grade(GRADE_WRONG, note)
		self.assertIn(note, self._lessons()[0].lesson_text)

	def test_a_handler_without_authority_makes_a_pending_lesson(self):
		_assign(self.ticket, HANDLER, assigned_by=HANDLER)
		self._grade(GRADE_WRONG, NOTE, user=HANDLER)
		self.assertEqual(self._lessons()[0].lesson_status, LESSON_STATUS_PENDING)

	def test_a_wrong_taken_back_and_given_again(self):
		self._grade(GRADE_WRONG, NOTE)
		self._grade(GRADE_RIGHT)
		self.assertEqual([row.lesson_status for row in self._lessons()], [LESSON_STATUS_DISABLED])
		self._grade(GRADE_WRONG, "Gọi hãng")
		(lesson,) = self._lessons()
		self.assertEqual(lesson.lesson_status, LESSON_STATUS_ACTIVE)
		self.assertIn("Gọi hãng", lesson.lesson_text)

	def test_a_lesson_failure_keeps_the_grade(self):
		with patch("erp_ai.agent.lessons._store", side_effect=RuntimeError("boom")):
			self._grade(GRADE_WRONG, NOTE)
		self.assertEqual(self._row().grade, GRADE_WRONG)


class TestGradedTickets(GradeCase):
	def test_done_tickets_with_a_hint_created_in_the_range(self):
		start = now_datetime() + timedelta(days=4000)

		def at(ticket, days):
			frappe.db.set_value(
				"HD Ticket", ticket, "creation", start + timedelta(days=days), update_modified=False
			)
			return ticket

		graded, stale, waiting = (at(self._ticket(), 1) for _ in range(3))
		at(self._ticket(category="Open"), 1)
		at(self._ticket(hint=""), 1)
		at(self._ticket(), 9)
		self._grade(GRADE_RIGHT, ticket=graded)
		self._grade(GRADE_RIGHT, ticket=stale)
		frappe.db.set_value("HD Ticket", stale, "ai_resolution_hint", "Hướng mới", update_modified=False)
		self.assertEqual(
			resolution_grades.done_tickets(start, start + timedelta(days=5)),
			{graded: GRADE_RIGHT, stale: None, waiting: None},
		)
