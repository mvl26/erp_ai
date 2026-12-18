"""CHG-022: the list of the bot's work on a ticket that "Gỡ" undoes, and what it keeps (`undo_work.plan`)."""

import json
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import now_datetime
from helpdesk.test_utils import make_ticket

from erp_ai.agent import redact, run_log, runner, undo_work
from erp_ai.agent.tools import site_api
from erp_ai.agent.tools.registry import ToolContext, execute_tool
from erp_ai.agent.undo_work import TOOL_UNDO, plan
from erp_ai.constants import (
	AGENT_USER,
	CHANGE_KIND_CODE,
	CHANGE_KIND_COMMAND,
	CHANGE_STATUS_APPLIED,
	CHANGE_STATUS_PENDING,
	CHANGE_STATUS_REJECTED,
	CHANGE_STATUS_UNDONE,
	PROPOSAL_DOCTYPE,
)
from erp_ai.test_utils import make_log_entry

CREATE = "api_create_record"
UPDATE = "api_update_record"
DELETE = "api_delete_record"
SUBMIT = "api_submit_record"
METHOD = "api_call_method"
CREATE_TASK = "create_task"
CUT_MARKER = "[đã cắt]"
PERSON = "undo.person@example.com"
UNTRACKED = "Contact"  # a DocType that keeps no Version, which the agent account may write


def _entry(tool, doctype, name, ok=True, before=None, after=None):
	return run_log.action_entry(
		tool, doctype, name, ok, value_before=before, value_after=after, reason=None if ok else "lỗi"
	)


def _reason_row(ticket, entries, before=None, after=None) -> str:
	"""One `reason` row of the bot's run on `ticket`, with its snapshot columns."""
	return make_log_entry(
		entry_type="reason",
		trigger="comment_mention",
		ticket=ticket,
		actions=entries,
		value_before=before,
		value_after=after,
	)


def _bot_write(ticket, tool, doctype, name, before=None, after=None) -> str:
	"""One `reason` row holding one ok call of a generic write tool, its snapshot under `<tool>#1` as the runner
	keeps it: `before`/`after` are the record's fields (no snapshot for a missing side)."""
	key = f"{tool}#1"
	return _reason_row(
		ticket,
		[_entry(tool, doctype, name, before=before, after=after)],
		before={key: None if before is None else {"name": name, **before}},
		after={key: None if after is None else {"name": name, **after}},
	)


def _undo_row(ticket, doctype, name, ok=True) -> str:
	return run_log.write_bot_action(
		trigger=run_log.TRIGGER_SCHEDULED_JOB,
		ticket=ticket,
		actions=[run_log.action_entry(TOOL_UNDO, doctype, name, ok, reason=None if ok else "lỗi")],
	)


def _as_agent(save):
	"""Run `save` as the agent account, as a run of the bot does: the record's owner, modified_by and the Version
	Frappe writes for it are the agent's."""
	frappe.set_user(AGENT_USER)
	try:
		return save()
	finally:
		frappe.set_user("Administrator")


def _bot_record(doctype, **values) -> str:
	"""A real record as the bot leaves it: created by the agent account."""
	return _as_agent(
		lambda: frappe.get_doc({"doctype": doctype, **values}).insert(ignore_permissions=True).name
	)


def _make_user(email) -> None:
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": email.split("@")[0], "send_welcome_email": 0}
		).insert(ignore_permissions=True)


def _bot_run(ticket, *calls) -> str:
	"""One run of the bot on `ticket`: its record tools really called as the agent account, and their one `reason`
	row, as the runner keeps it. Returns the name of the last record written."""
	context = ToolContext(
		ticket_name=ticket,
		effective_level="L3",
		instructor=PERSON,
		run_id="ERPAI-TEST-run",
		category_mapping={},
		agent_user=AGENT_USER,
		change_enabled=True,
		record_tools=True,
	)
	actions, before, after = [], {}, {}
	for tool, arguments in calls:
		outcome = _as_agent(lambda tool=tool, arguments=arguments: execute_tool(tool, arguments, context))
		if not outcome.get("ok"):
			raise AssertionError(outcome)
		actions.append(runner._action(tool, context, outcome, True, arguments))
		runner._record_snapshot(tool, outcome, len(actions), before, after)
	_reason_row(ticket, actions, before=before, after=after)
	return actions[-1]["name"]


def _create_contact():
	return CREATE, {
		"doctype": UNTRACKED,
		"values": {"first_name": f"ERPAI-TEST {frappe.generate_hash(length=8)}"},
	}


def _update_contact(name, **values):
	return UPDATE, {"doctype": UNTRACKED, "name": name, "values": values}


def _person_edit(doctype, name, **values) -> None:
	"""A person (the session user) changes the record in Desk."""
	doc = frappe.get_doc(doctype, name)
	doc.update(values)
	doc.save()


def _comment(doctype, name) -> None:
	"""The session user comments on the record in Desk."""
	frappe.get_doc(doctype, name).add_comment("Comment", "ERPAI-TEST người ghi chú")


def _attach(doctype, name) -> str:
	"""The session user attaches a file to the record by its link, as Desk's "Attach" does (no file on disk)."""
	return (
		frappe.get_doc(
			{
				"doctype": "File",
				"file_url": "https://files.miyano.test/erpai-test.pdf",
				"attached_to_doctype": doctype,
				"attached_to_name": name,
			}
		)
		.insert(ignore_permissions=True)
		.name
	)


def _assign(doctype, name) -> str:
	"""The session user assigns the record, as Desk's "Assign to" does (one ToDo)."""
	return (
		frappe.get_doc(
			{
				"doctype": "ToDo",
				"allocated_to": "Administrator",
				"reference_type": doctype,
				"reference_name": name,
				"description": "ERPAI-TEST giao việc",
			}
		)
		.insert(ignore_permissions=True)
		.name
	)


def _drop_comments(doctype, name, comment_type) -> None:
	"""Remove the comment Frappe added with a file or an assignment, so only that record points at `name`."""
	frappe.db.delete(
		"Comment", {"reference_doctype": doctype, "reference_name": name, "comment_type": comment_type}
	)


def _proposal(ticket, status, kind) -> str:
	name = f"ERPAI-TEST-CP-{frappe.generate_hash(length=8)}"
	frappe.get_doc(
		{
			"doctype": PROPOSAL_DOCTYPE,
			"name": name,
			"ticket": ticket,
			"change_status": status,
			"change_kind": kind,
		}
	).db_insert()
	return name


def _delete(doctype, name):
	return {"doctype": doctype, "name": name, "kind": "delete", "label": f"Xóa {doctype} {name}"}


def _restore(doctype, name, labels, fields, after):
	return {
		"doctype": doctype,
		"name": name,
		"kind": "restore",
		"label": f"Trả lại {doctype} {name}: {labels}",
		"fields": fields,
		"after": after,
	}


def _kept(doctype, name, reason, label=None):
	return {
		"doctype": doctype,
		"name": name,
		"kind": "",
		"label": label or f"{doctype} {name}",
		"reason": reason,
	}


class TestPlan(FrappeTestCase):
	def setUp(self):
		self.addCleanup(frappe.db.rollback)
		self.addCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user("Administrator")
		self.ticket = make_ticket(subject="ERPAI-TEST undo").name

	def test_snapshot_tools_are_the_runner_generic_write_tools(self):
		# the tools whose calls keep a `<tool>#<n>` snapshot; undo_work does not import the runner
		self.assertEqual(set(undo_work.SNAPSHOT_TOOLS), set(runner.GENERIC_WRITE_TOOLS))

	def test_created_record_is_deleted(self):
		todo = _bot_record("ToDo", description="ERPAI-TEST bot")
		_bot_write(self.ticket, CREATE, "ToDo", todo, after={"description": "ERPAI-TEST bot"})

		result = plan(self.ticket)

		self.assertEqual(result["undo"], [_delete("ToDo", todo)])
		self.assertEqual(result["keep"], [])

	def test_create_task_entry_is_deleted(self):
		task = _bot_record("Task", subject="ERPAI-TEST bot task", description="x", ai_ticket=self.ticket)
		_reason_row(
			self.ticket, [_entry(CREATE_TASK, "Task", task, after={"subject": "ERPAI-TEST bot task"})]
		)

		self.assertEqual(plan(self.ticket)["undo"], [_delete("Task", task)])

	def test_changed_record_gets_the_value_before_the_first_bot_change(self):
		note = _bot_record("Note", title="C")
		_bot_write(self.ticket, UPDATE, "Note", note, before={"title": "A"}, after={"title": "B"})
		_bot_write(self.ticket, UPDATE, "Note", note, before={"title": "B"}, after={"title": "C"})

		result = plan(self.ticket)

		self.assertEqual(result["undo"], [_restore("Note", note, "Title", {"title": "A"}, {"title": "C"})])
		self.assertEqual(result["keep"], [])

	def test_created_then_changed_is_one_delete(self):
		todo = _bot_record("ToDo", description="B")
		_bot_write(self.ticket, CREATE, "ToDo", todo, after={"description": "A"})
		_bot_write(self.ticket, UPDATE, "ToDo", todo, before={"description": "A"}, after={"description": "B"})

		result = plan(self.ticket)

		self.assertEqual(result["undo"], [_delete("ToDo", todo)])
		self.assertEqual(result["keep"], [])

	def test_person_edit_after_the_bot_is_kept(self):
		task = _bot_record("Task", subject="ERPAI-TEST bot task", description="x", ai_ticket=self.ticket)
		_reason_row(
			self.ticket, [_entry(CREATE_TASK, "Task", task, after={"subject": "ERPAI-TEST bot task"})]
		)
		_person_edit("Task", task, status="Working")
		note = _bot_record("Note", title="B")
		_bot_write(self.ticket, UPDATE, "Note", note, before={"title": "A"}, after={"title": "B"})
		_person_edit("Note", note, title="Người gõ lại")

		result = plan(self.ticket)

		self.assertEqual(result["undo"], [])
		self.assertEqual(
			result["keep"],
			[_kept("Note", note, "người đã sửa sau bot"), _kept("Task", task, "người đã sửa sau bot")],
		)

	def test_submitted_deleted_and_method_calls_are_kept(self):
		created = _bot_record("Note", title="x")
		frappe.db.set_value("Note", created, "docstatus", 1, update_modified=False)
		_bot_write(self.ticket, CREATE, "Note", created, after={"title": "x"})
		changed = _bot_record("Note", title="B")
		frappe.db.set_value("Note", changed, "docstatus", 1, update_modified=False)
		_bot_write(self.ticket, UPDATE, "Note", changed, before={"title": "A"}, after={"title": "B"})
		_bot_write(self.ticket, DELETE, "ToDo", "ERPAI-TEST-deleted", before={"description": "x"})
		submitted = _bot_record("ToDo", description="y")
		_bot_write(self.ticket, SUBMIT, "ToDo", submitted, before={"docstatus": 0}, after={"docstatus": 1})
		method = "frappe.client.set_value"
		_reason_row(self.ticket, [_entry(METHOD, "Method", method, after={"doctype": "ToDo"})])

		result = plan(self.ticket)

		self.assertEqual(result["undo"], [])
		self.assertEqual(
			result["keep"],
			[
				_kept("Method", method, "gọi hàm, không biết đã đổi gì", label=f"Hàm {method}"),
				_kept("ToDo", submitted, "đã submit"),
				_kept("ToDo", "ERPAI-TEST-deleted", "bot đã xóa, khôi phục tay từ Deleted Document"),
				_kept("Note", changed, "đã submit"),
				_kept("Note", created, "đã submit"),
			],
		)

	def test_gone_record_is_not_listed(self):
		todo = _bot_record("ToDo", description="x")
		_bot_write(self.ticket, CREATE, "ToDo", todo, after={"description": "x"})
		frappe.delete_doc("ToDo", todo)
		_bot_write(
			self.ticket, UPDATE, "Note", "ERPAI-TEST-gone", before={"title": "A"}, after={"title": "B"}
		)
		_reason_row(
			self.ticket, [_entry(CREATE_TASK, "Task", "TASK-ERPAI-TEST-gone", after={"subject": "x"})]
		)
		# its DocType is gone too
		_bot_write(self.ticket, CREATE, "ERPAI-TEST DocType đã xóa", "x", after={"title": "x"})

		result = plan(self.ticket)

		self.assertEqual((result["undo"], result["keep"]), ([], []))

	def test_record_gone_after_any_bot_write_is_not_listed(self):
		# R7: the bot created then deleted it; a write without its own snapshot; a submit; all of records now gone
		made = _bot_record("ToDo", description="x")
		_bot_write(self.ticket, CREATE, "ToDo", made, after={"description": "x"})
		_bot_write(self.ticket, DELETE, "ToDo", made, before={"description": "x"})
		frappe.delete_doc("ToDo", made)
		_reason_row(
			self.ticket,
			[_entry(UPDATE, "Note", "ERPAI-TEST-gone-unpaired", before={"title": "A"}, after={"title": "B"})],
		)
		_bot_write(
			self.ticket,
			SUBMIT,
			"ToDo",
			"ERPAI-TEST-gone-submitted",
			before={"docstatus": 0},
			after={"docstatus": 1},
		)

		result = plan(self.ticket)

		self.assertEqual((result["undo"], result["keep"]), ([], []))

	def test_person_edit_between_two_bot_writes_is_kept(self):
		# R10, case (i): a person changed the Task the bot created, then a later bot run on this ticket changed it
		# again; the agent wrote last, before this ticket's newest row, so only the Task's Version shows the edit.
		# Frappe skips Version under tests (`ignore_version` defaults to `in_test`): these saves ask for it, as a
		# request outside tests gets it.
		self.assertTrue(frappe.get_meta("Task").track_changes)
		task = _bot_record("Task", subject="ERPAI-TEST bot task", description="A", ai_ticket=self.ticket)
		_reason_row(
			self.ticket, [_entry(CREATE_TASK, "Task", task, after={"subject": "ERPAI-TEST bot task"})]
		)
		_make_user(PERSON)
		frappe.set_user(PERSON)
		try:
			doc = frappe.get_doc("Task", task)
			doc.status = "Working"
			doc.save(ignore_permissions=True, ignore_version=False)
		finally:
			frappe.set_user("Administrator")
		self.assertTrue(
			frappe.db.exists("Version", {"ref_doctype": "Task", "docname": task, "owner": PERSON})
		)

		def bot_update():
			doc = frappe.get_doc("Task", task)
			doc.description = "B"
			doc.save(ignore_permissions=True, ignore_version=False)

		_as_agent(bot_update)
		_bot_write(self.ticket, UPDATE, "Task", task, before={"description": "A"}, after={"description": "B"})
		self.assertEqual(frappe.db.get_value("Task", task, "modified_by"), AGENT_USER)

		result = plan(self.ticket)

		self.assertEqual(result["undo"], [])
		self.assertEqual(result["keep"], [_kept("Task", task, "người đã sửa sau bot")])

	def test_person_edit_between_two_bot_writes_is_kept_without_a_version(self):
		# BUG-011: the DocType keeps no Version and the agent wrote last, so only what the bot's second write found
		# there shows the person's edit, of a field the bot never touched
		self.assertFalse(frappe.get_meta(UNTRACKED).track_changes)
		contact = _bot_run(self.ticket, _create_contact())
		_person_edit(UNTRACKED, contact, designation="Người gõ")
		_bot_run(self.ticket, _update_contact(contact, department="Bot ghi"))
		self.assertEqual(frappe.db.get_value(UNTRACKED, contact, "modified_by"), AGENT_USER)

		result = plan(self.ticket)

		self.assertEqual(result["undo"], [])
		self.assertEqual(result["keep"], [_kept(UNTRACKED, contact, "người đã sửa sau bot")])

	def test_person_edit_the_bot_then_changed_from_another_ticket_is_kept(self):
		# BUG-011: the other ticket's run hides the person as the last writer, but its write is newer than this
		# ticket's row
		contact = _bot_run(self.ticket, _create_contact())
		_person_edit(UNTRACKED, contact, designation="Người gõ")
		other = make_ticket(subject="ERPAI-TEST undo other").name
		_bot_run(other, _update_contact(contact, department="Phiếu khác"))
		_bot_run(self.ticket, _update_contact(contact, department="Bot ghi"))

		result = plan(self.ticket)

		self.assertEqual(result["undo"], [])
		self.assertEqual(result["keep"], [_kept(UNTRACKED, contact, "người đã sửa sau bot")])

	def test_record_only_the_bot_wrote_is_deleted_without_a_version(self):
		# the same DocType, nobody else in between: in two runs, and twice in one run
		two_runs = _bot_run(self.ticket, _create_contact())
		_bot_run(self.ticket, _update_contact(two_runs, department="Bot ghi"))
		_bot_run(
			self.ticket,
			_update_contact(two_runs, department="Bot ghi 2"),
			_update_contact(two_runs, department="Bot ghi 3"),
		)

		result = plan(self.ticket)

		self.assertEqual(result["undo"], [_delete(UNTRACKED, two_runs)])
		self.assertEqual(result["keep"], [])

	def test_old_row_that_cannot_show_an_edit_in_between_is_kept(self):
		# BUG-011: a row written before the snapshot named the last writer, and no Version to read instead
		contact = _bot_record(UNTRACKED, first_name="ERPAI-TEST bot", department="B")
		_bot_write(self.ticket, CREATE, UNTRACKED, contact, after={"department": "A"})
		_bot_write(
			self.ticket, UPDATE, UNTRACKED, contact, before={"department": "A"}, after={"department": "B"}
		)

		result = plan(self.ticket)

		self.assertEqual(result["undo"], [])
		self.assertEqual(
			result["keep"], [_kept(UNTRACKED, contact, "không rõ người có sửa giữa hai lần bot ghi")]
		)

	def test_the_last_writer_in_a_snapshot_is_not_a_changed_field(self):
		contact = _bot_record(UNTRACKED, first_name="ERPAI-TEST bot", department="A")
		_bot_run(self.ticket, _update_contact(contact, department="B"))

		self.assertEqual(
			plan(self.ticket)["undo"],
			[_restore(UNTRACKED, contact, "Department", {"department": "A"}, {"department": "B"})],
		)

	def _bot_task(self) -> str:
		task = _bot_record("Task", subject="ERPAI-TEST bot task", description="x", ai_ticket=self.ticket)
		_reason_row(
			self.ticket, [_entry(CREATE_TASK, "Task", task, after={"subject": "ERPAI-TEST bot task"})]
		)
		return task

	def _assert_kept_by_person(self, task):
		# Frappe added it without touching the Task's `modified` or writing a Version: only what points at it shows it
		self.assertEqual(frappe.db.get_value("Task", task, "modified_by"), AGENT_USER)
		self.assertFalse(frappe.db.exists("Version", {"ref_doctype": "Task", "docname": task}))
		result = plan(self.ticket)
		self.assertEqual(result["undo"], [])
		self.assertEqual(result["keep"], [_kept("Task", task, "người đã sửa sau bot")])

	def test_person_comment_on_a_created_record_is_kept(self):
		# R14: delete_doc would delete the person's comment with the Task, outside Deleted Document
		task = self._bot_task()
		_comment("Task", task)

		self._assert_kept_by_person(task)

	def test_person_attachment_on_a_created_record_is_kept(self):
		# R14: delete_doc would delete the person's file with the Task
		task = self._bot_task()
		_attach("Task", task)
		_drop_comments("Task", task, "Attachment")

		self._assert_kept_by_person(task)

	def test_person_assignment_on_a_created_record_is_kept(self):
		# R14: delete_doc would delete the person's assignment with the Task
		task = self._bot_task()
		_assign("Task", task)
		_drop_comments("Task", task, "Assigned")

		self._assert_kept_by_person(task)

	def test_the_bots_own_comment_file_and_assignment_still_delete(self):
		task = self._bot_task()
		_as_agent(lambda: (_comment("Task", task), _attach("Task", task), _assign("Task", task)))
		for doctype, column in (
			("Comment", "reference_name"),
			("File", "attached_to_name"),
			("ToDo", "reference_name"),
		):
			self.assertTrue(frappe.db.exists(doctype, {column: task}))

		self.assertEqual(plan(self.ticket)["undo"], [_delete("Task", task)])

	def test_person_edit_between_two_bot_updates_is_kept(self):
		# R15: bot A → B, a person corrects it to P, bot P → C: undoing to A would lose P
		corrected = _bot_record("Note", title="C")
		_bot_write(self.ticket, UPDATE, "Note", corrected, before={"title": "A"}, after={"title": "B"})
		_bot_write(self.ticket, UPDATE, "Note", corrected, before={"title": "P"}, after={"title": "C"})
		# B → X by the bot on another ticket in between: undoing to A here would undo that ticket's change too
		shared = _bot_record("Note", title="C")
		_bot_write(self.ticket, UPDATE, "Note", shared, before={"title": "A"}, after={"title": "B"})
		other = make_ticket(subject="ERPAI-TEST undo other").name
		_bot_write(other, UPDATE, "Note", shared, before={"title": "B"}, after={"title": "X"})
		_bot_write(self.ticket, UPDATE, "Note", shared, before={"title": "X"}, after={"title": "C"})

		result = plan(self.ticket)

		self.assertEqual(result["undo"], [])
		self.assertEqual(
			result["keep"],
			[_kept("Note", shared, "người đã sửa sau bot"), _kept("Note", corrected, "người đã sửa sau bot")],
		)

	def test_two_updates_of_one_record_in_one_row_pair_by_key_number(self):
		# the first call's snapshot is `#1`, whatever order the column holds the keys in
		note = _bot_record("Note", title="C")
		first, second = f"{UPDATE}#1", f"{UPDATE}#2"
		_reason_row(
			self.ticket,
			[
				_entry(UPDATE, "Note", note, before={"title": "A"}, after={"title": "B"}),
				_entry(UPDATE, "Note", note, before={"title": "B"}, after={"title": "C"}),
			],
			before={second: {"name": note, "title": "B"}, first: {"name": note, "title": "A"}},
			after={second: {"name": note, "title": "C"}, first: {"name": note, "title": "B"}},
		)

		result = plan(self.ticket)

		self.assertEqual(result["undo"], [_restore("Note", note, "Title", {"title": "A"}, {"title": "C"})])
		self.assertEqual(result["keep"], [])

	def test_key_numbers_sort_as_numbers(self):
		# `#10` is the later call, though it sorts before `#2` as text
		note = _bot_record("Note", title="C")
		earlier, later = f"{UPDATE}#2", f"{UPDATE}#10"
		_reason_row(
			self.ticket,
			[
				_entry(UPDATE, "Note", note, before={"title": "A"}, after={"title": "B"}),
				_entry(UPDATE, "Note", note, before={"title": "B"}, after={"title": "C"}),
			],
			before={earlier: {"name": note, "title": "A"}, later: {"name": note, "title": "B"}},
			after={earlier: {"name": note, "title": "B"}, later: {"name": note, "title": "C"}},
		)

		result = plan(self.ticket)

		self.assertEqual(result["undo"], [_restore("Note", note, "Title", {"title": "A"}, {"title": "C"})])
		self.assertEqual(result["keep"], [])

	def test_the_tickets_own_changes_are_never_listed(self):
		# R17: the record tool changed the run's own ticket; "Gỡ" leaves the ticket alone (a restore would save it as
		# the person and record a lesson), as it does set_classification
		subject = frappe.db.get_value("HD Ticket", self.ticket, "subject")
		_bot_write(
			self.ticket,
			UPDATE,
			"HD Ticket",
			self.ticket,
			before={"subject": "ERPAI-TEST cũ"},
			after={"subject": subject},
		)

		result = plan(self.ticket)

		self.assertEqual((result["undo"], result["keep"]), ([], []))

	def test_schema_records_the_bot_changed_are_kept_to_undo_by_hand(self):
		# R19: saving a DocType or a Custom Field runs DDL (which commits), a Property Setter changes another
		# DocType's fields: a person undoes them
		self.addCleanup(frappe.clear_cache, doctype="Note")
		_bot_write(
			self.ticket,
			UPDATE,
			"DocType",
			"Note",
			before={"description": "ERPAI-TEST cũ"},
			after={"description": frappe.db.get_value("DocType", "Note", "description")},
		)
		field = frappe.db.get_value("Custom Field", {"dt": "Task", "fieldname": "ai_ticket"})
		_bot_write(
			self.ticket,
			UPDATE,
			"Custom Field",
			field,
			before={"label": "ERPAI-TEST cũ"},
			after={"label": frappe.db.get_value("Custom Field", field, "label")},
		)
		setter = frappe.get_doc(
			{
				"doctype": "Property Setter",
				"doctype_or_field": "DocField",
				"doc_type": "Note",
				"field_name": "title",
				"property": "bold",
				"property_type": "Check",
				"value": "1",
			}
		).insert(ignore_permissions=True)
		_bot_write(
			self.ticket, UPDATE, "Property Setter", setter.name, before={"value": "0"}, after={"value": "1"}
		)
		made = _bot_record(
			"Property Setter",
			doctype_or_field="DocField",
			doc_type="Note",
			field_name="public",
			property="bold",
			property_type="Check",
			value="1",
		)
		_bot_write(self.ticket, CREATE, "Property Setter", made, after={"value": "1"})

		result = plan(self.ticket)

		self.assertEqual(result["undo"], [])
		self.assertEqual(
			result["keep"],
			[
				_kept("Property Setter", made, "gỡ tay"),
				_kept("Property Setter", setter.name, "gỡ tay"),
				_kept("Custom Field", field, "gỡ tay"),
				_kept("DocType", "Note", "gỡ tay"),
			],
		)

	def test_record_changed_after_this_ticket_last_named_it_is_kept(self):
		# R4 (b): created on this ticket, then changed by the bot in a run on another ticket
		todo = _bot_record("ToDo", description="A")
		_bot_write(self.ticket, CREATE, "ToDo", todo, after={"description": "A"})
		other = make_ticket(subject="ERPAI-TEST undo other").name
		frappe.db.set_value(
			"ToDo",
			todo,
			{"description": "B", "modified": now_datetime(), "modified_by": AGENT_USER},
			update_modified=False,
		)
		_bot_write(other, UPDATE, "ToDo", todo, before={"description": "A"}, after={"description": "B"})

		result = plan(self.ticket)

		self.assertEqual(result["undo"], [])
		self.assertEqual(result["keep"], [_kept("ToDo", todo, "người đã sửa sau bot")])

	def test_doctype_record_is_kept_to_undo_by_hand(self):
		_bot_write(self.ticket, CREATE, "DocType", "Note", after={"module": "Desk"})

		result = plan(self.ticket)

		self.assertEqual(result["undo"], [])
		self.assertEqual(result["keep"], [_kept("DocType", "Note", "gỡ tay")])

	def test_custom_field_record_is_kept_to_undo_by_hand(self):
		# R5: deleting a Custom Field drops its column and what people typed in it
		field = frappe.db.get_value("Custom Field", {"dt": "Task", "fieldname": "ai_ticket"})
		_bot_write(self.ticket, CREATE, "Custom Field", field, after={"dt": "Task", "fieldname": "ai_ticket"})

		result = plan(self.ticket)

		self.assertEqual(result["undo"], [])
		self.assertEqual(result["keep"], [_kept("Custom Field", field, "gỡ tay")])

	def test_field_labels_are_translated(self):
		# R6: the label is in the reader's language, as Desk shows it
		self.addCleanup(setattr, frappe.local, "lang", frappe.local.lang)
		frappe.local.lang = "vi"
		note = _bot_record("Note", title="B")
		_bot_write(self.ticket, UPDATE, "Note", note, before={"title": "A"}, after={"title": "B"})

		(item,) = plan(self.ticket)["undo"]

		self.assertEqual(item["label"], f"Trả lại Note {note}: Tiêu đề")

	def test_missing_snapshot_is_kept(self):
		# the call changed `public` too (its entry says so), but its snapshot holds no old value of it
		wider = _bot_record("Note", title="B", public=1)
		key = f"{UPDATE}#1"
		_reason_row(
			self.ticket,
			[
				_entry(
					UPDATE,
					"Note",
					wider,
					before={"title": "A", "public": 0},
					after={"title": "B", "public": 1},
				)
			],
			before={key: {"name": wider, "title": "A"}},
			after={key: {"name": wider, "title": "B"}},
		)
		# the snapshot before the call is missing
		no_before = _bot_record("Note", title="B")
		_reason_row(
			self.ticket,
			[_entry(UPDATE, "Note", no_before, before={"title": "A"}, after={"title": "B"})],
			after={key: {"name": no_before, "title": "B"}},
		)
		# the runner cut the entry's values to fit the column: what the call changed is not known
		cut = _bot_record("Note", title="B")
		entry = _entry(UPDATE, "Note", cut, before={"title": "A"}, after={"title": "B"})
		entry["value_before"] = entry["value_after"] = CUT_MARKER
		_reason_row(
			self.ticket,
			[entry],
			before={key: {"name": cut, "title": "A"}},
			after={key: {"name": cut, "title": "B"}},
		)

		result = plan(self.ticket)

		self.assertEqual(result["undo"], [])
		self.assertEqual(
			result["keep"],
			[
				_kept("Note", cut, "thiếu giá trị cũ"),
				_kept("Note", no_before, "thiếu giá trị cũ"),
				_kept("Note", wider, "thiếu giá trị cũ"),
			],
		)

	def test_entry_without_exactly_its_snapshot_is_kept(self):
		# no snapshot names the record
		lone = _bot_record("Note", title="B")
		_reason_row(self.ticket, [_entry(UPDATE, "Note", lone, before={"title": "A"}, after={"title": "B"})])
		# two calls on one record, one snapshot: which call it belongs to is not known
		twice = _bot_record("ToDo", description="B")
		key = f"{UPDATE}#1"
		_reason_row(
			self.ticket,
			[
				_entry(UPDATE, "ToDo", twice, before={"description": "0"}, after={"description": "A"}),
				_entry(UPDATE, "ToDo", twice, before={"description": "A"}, after={"description": "B"}),
			],
			before={key: {"name": twice, "description": "0"}},
			after={key: {"name": twice, "description": "A"}},
		)

		result = plan(self.ticket)

		self.assertEqual(result["undo"], [])
		self.assertEqual(
			result["keep"],
			[_kept("ToDo", twice, "không rõ bản ghi"), _kept("Note", lone, "không rõ bản ghi")],
		)

	def test_snapshot_key_offset_still_matches(self):
		# a notice put at the head of `actions` after numbering: the update is entry 2, its key still `#1`
		note = _bot_record("Note", title="B")
		key = f"{UPDATE}#1"
		_reason_row(
			self.ticket,
			[
				_entry("post_comment", "Comment", "ERPAI-TEST-notice", after={"content": "x"}),
				_entry(UPDATE, "Note", note, before={"title": "A"}, after={"title": "B"}),
			],
			before={key: {"name": note, "title": "A"}},
			after={key: {"name": note, "title": "B"}},
		)
		first, second = _bot_record("Note", title="B1"), _bot_record("Note", title="B2")
		_reason_row(
			self.ticket,
			[
				_entry(UPDATE, "Note", first, before={"title": "A1"}, after={"title": "B1"}),
				_entry(UPDATE, "Note", second, before={"title": "A2"}, after={"title": "B2"}),
			],
			before={
				f"{UPDATE}#1": {"name": first, "title": "A1"},
				f"{UPDATE}#2": {"name": second, "title": "A2"},
			},
			after={
				f"{UPDATE}#1": {"name": first, "title": "B1"},
				f"{UPDATE}#2": {"name": second, "title": "B2"},
			},
		)

		result = plan(self.ticket)

		self.assertEqual(
			result["undo"],
			[
				_restore("Note", second, "Title", {"title": "A2"}, {"title": "B2"}),
				_restore("Note", first, "Title", {"title": "A1"}, {"title": "B1"}),
				_restore("Note", note, "Title", {"title": "A"}, {"title": "B"}),
			],
		)
		self.assertEqual(result["keep"], [])

	def test_writes_before_an_undo_are_skipped(self):
		todo = _bot_record("ToDo", description="A")
		_bot_write(self.ticket, CREATE, "ToDo", todo, after={"description": "A"})
		failed = _bot_record("ToDo", description="F")
		_bot_write(self.ticket, CREATE, "ToDo", failed, after={"description": "F"})
		_undo_row(self.ticket, "ToDo", todo)
		_undo_row(self.ticket, "ToDo", failed, ok=False)

		self.assertEqual(plan(self.ticket)["undo"], [_delete("ToDo", failed)])

		# a bot write after the undo is listed again, on its own
		frappe.db.set_value("ToDo", todo, "description", "B", update_modified=False)
		_bot_write(self.ticket, UPDATE, "ToDo", todo, before={"description": "A"}, after={"description": "B"})

		self.assertEqual(
			plan(self.ticket)["undo"],
			[
				_restore("ToDo", todo, "Description", {"description": "A"}, {"description": "B"}),
				_delete("ToDo", failed),
			],
		)

	def test_failed_entries_and_ticket_fields_are_ignored(self):
		todo = _bot_record("ToDo", description="x")
		task = _bot_record("Task", subject="ERPAI-TEST bot task", description="x", ai_ticket=self.ticket)
		_reason_row(
			self.ticket,
			[
				_entry(CREATE, "ToDo", todo, ok=False),
				_entry(CREATE_TASK, "Task", task, ok=False),
				_entry(
					"set_classification",
					"HD Ticket",
					self.ticket,
					before={"priority": "Low"},
					after={"priority": "High"},
				),
				_entry(
					"set_resolution_hint", "HD Ticket", self.ticket, before={"hint": ""}, after={"hint": "x"}
				),
			],
		)
		# a write named in a row that is not the bot's run, or in another ticket's row
		run_log.write_bot_action(
			trigger=run_log.TRIGGER_SCHEDULED_JOB,
			ticket=self.ticket,
			actions=[_entry(CREATE_TASK, "Task", task, after={"subject": "x"})],
		)
		other = make_ticket(subject="ERPAI-TEST undo other").name
		_reason_row(other, [_entry(CREATE_TASK, "Task", task, after={"subject": "x"})])

		result = plan(self.ticket)

		self.assertEqual((result["undo"], result["keep"]), ([], []))
		self.assertEqual(plan(other)["undo"], [_delete("Task", task)])

	def test_open_and_applied_proposals_are_kept(self):
		pending = _proposal(self.ticket, CHANGE_STATUS_PENDING, CHANGE_KIND_CODE)
		pending_command = _proposal(self.ticket, CHANGE_STATUS_PENDING, CHANGE_KIND_COMMAND)
		applied_code = _proposal(self.ticket, CHANGE_STATUS_APPLIED, CHANGE_KIND_CODE)
		applied_command = _proposal(self.ticket, CHANGE_STATUS_APPLIED, CHANGE_KIND_COMMAND)
		for status in (CHANGE_STATUS_REJECTED, CHANGE_STATUS_UNDONE):
			_proposal(self.ticket, status, CHANGE_KIND_CODE)

		result = plan(self.ticket)

		self.assertEqual(result["undo"], [])
		self.assertCountEqual(
			result["keep"],
			[
				_kept(PROPOSAL_DOCTYPE, pending, "dùng nút trên thẻ đề xuất", label=f"Đề xuất {pending}"),
				_kept(
					PROPOSAL_DOCTYPE,
					pending_command,
					"dùng nút trên thẻ đề xuất",
					label=f"Đề xuất {pending_command}",
				),
				_kept(
					PROPOSAL_DOCTYPE,
					applied_code,
					"dùng nút trên thẻ đề xuất",
					label=f"Đề xuất {applied_code}",
				),
				_kept(
					PROPOSAL_DOCTYPE,
					applied_command,
					"không hoàn tác được",
					label=f"Đề xuất {applied_command}",
				),
			],
		)

	def test_newest_first_and_token_changes_with_the_list(self):
		older = _bot_record("ToDo", description="a")
		_bot_write(self.ticket, CREATE, "ToDo", older, after={"description": "a"})
		newer = _bot_record("ToDo", description="b")
		_bot_write(self.ticket, CREATE, "ToDo", newer, after={"description": "b"})

		first = plan(self.ticket)

		self.assertEqual([item["name"] for item in first["undo"]], [newer, older])
		self.assertRegex(first["token"], r"^[0-9a-f]{16}$")
		self.assertEqual(plan(self.ticket)["token"], first["token"])

		# a newer bot write on the older record puts it first
		frappe.db.set_value("ToDo", older, "description", "a2", update_modified=False)
		_bot_write(
			self.ticket, UPDATE, "ToDo", older, before={"description": "a"}, after={"description": "a2"}
		)
		second = plan(self.ticket)
		self.assertEqual([item["name"] for item in second["undo"]], [older, newer])
		self.assertNotEqual(second["token"], first["token"])

		# same items in the same order, but a newer bot write: the token changes
		frappe.db.set_value("ToDo", older, "description", "a3", update_modified=False)
		_bot_write(
			self.ticket, UPDATE, "ToDo", older, before={"description": "a2"}, after={"description": "a3"}
		)
		third = plan(self.ticket)
		self.assertEqual(third["undo"], second["undo"])
		self.assertNotEqual(third["token"], second["token"])

		# a person's edit takes a record off the list
		_person_edit("ToDo", newer, description="người sửa")
		fourth = plan(self.ticket)
		self.assertEqual([item["name"] for item in fourth["undo"]], [older])
		self.assertNotEqual(fourth["token"], third["token"])


class TestRun(FrappeTestCase):
	def setUp(self):
		self.addCleanup(frappe.db.rollback)
		self.addCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user("Administrator")
		_make_user(PERSON)
		self.ticket = make_ticket(subject="ERPAI-TEST undo run").name

	def _bot_row(self):
		return frappe.get_all(
			"ERP AI Log",
			filters={"ticket": self.ticket, "entry_type": "bot_action"},
			fields=["name", "instructor", "actions"],
		)

	def test_delete_removes_the_record_and_keeps_a_deleted_document(self):
		todo = _bot_record("ToDo", description="ERPAI-TEST bot")

		result = undo_work.run(self.ticket, PERSON, [_delete("ToDo", todo)])

		self.assertEqual(result, {"done": [_delete("ToDo", todo)], "failed": []})
		self.assertFalse(frappe.db.exists("ToDo", todo))
		self.assertTrue(
			frappe.db.exists("Deleted Document", {"deleted_doctype": "ToDo", "deleted_name": todo})
		)

	def test_restore_puts_back_plain_fields_and_child_tables(self):
		user = "undo.roles@example.com"
		_make_user(user)
		doc = frappe.get_doc("User", user)
		doc.append("roles", {"role": "Blogger"})
		doc.save(ignore_permissions=True)
		before = site_api.snapshot(frappe.get_doc("User", user), ["roles"])
		self.assertTrue(before["roles"])
		# the bot replaced the role
		doc = frappe.get_doc("User", user)
		doc.set("roles", [{"role": "Newsletter Manager"}])
		doc.save(ignore_permissions=True)
		after = site_api.snapshot(frappe.get_doc("User", user), ["roles"])
		note = _bot_record("Note", title="B")
		self.assertNotEqual(before["roles"], after["roles"])

		result = undo_work.run(
			self.ticket,
			PERSON,
			[
				_restore("User", user, "Roles", {"roles": before["roles"]}, {"roles": after["roles"]}),
				_restore("Note", note, "Title", {"title": "A"}, {"title": "B"}),
			],
		)

		self.assertEqual(result["failed"], [])
		self.assertEqual(len(result["done"]), 2)
		self.assertEqual(
			frappe.get_all("Has Role", filters={"parent": user, "parenttype": "User"}, pluck="role"),
			["Blogger"],
		)
		self.assertEqual(frappe.db.get_value("Note", note, "title"), "A")

	def test_one_failure_does_not_stop_the_others(self):
		names = [_bot_record("ToDo", description=f"ERPAI-TEST {n}") for n in range(3)]
		real = frappe.delete_doc

		def delete_doc(doctype, name, *args, **kwargs):
			if name == names[1]:
				raise frappe.LinkExistsError("<b>Task</b> links to it")
			return real(doctype, name, *args, **kwargs)

		with patch.object(frappe, "delete_doc", side_effect=delete_doc):
			result = undo_work.run(self.ticket, PERSON, [_delete("ToDo", name) for name in names])

		self.assertEqual([item["name"] for item in result["done"]], [names[0], names[2]])
		self.assertEqual([item["name"] for item in result["failed"]], [names[1]])
		failed = result["failed"][0]
		self.assertTrue(0 < len(failed["reason"]) <= 140)
		self.assertNotIn("<b>", failed["reason"])
		self.assertFalse(frappe.db.exists("ToDo", names[0]))
		self.assertTrue(frappe.db.exists("ToDo", names[1]))
		self.assertFalse(frappe.db.exists("ToDo", names[2]))

	def test_a_failed_item_leaves_no_message_for_the_person(self):
		todo = _bot_record("ToDo", description="ERPAI-TEST bot")
		queued = list(frappe.local.message_log)

		def delete_doc(*args, **kwargs):
			frappe.throw("Cannot delete: linked", frappe.LinkExistsError)

		with patch.object(frappe, "delete_doc", side_effect=delete_doc):
			result = undo_work.run(self.ticket, PERSON, [_delete("ToDo", todo)])

		self.assertEqual(len(result["failed"]), 1)
		self.assertEqual(frappe.local.message_log, queued)

	def test_a_failed_item_is_rolled_back_and_the_others_stay_done(self):
		first = _bot_record("ToDo", description="ERPAI-TEST first")
		broken = _bot_record("ToDo", description="ERPAI-TEST broken")
		last = _bot_record("ToDo", description="ERPAI-TEST last")
		real = frappe.delete_doc

		def delete_doc(doctype, name, *args, **kwargs):
			if name == broken:
				frappe.db.set_value("ToDo", broken, "description", "half done")
				frappe.throw("no", frappe.LinkExistsError)
			return real(doctype, name, *args, **kwargs)

		with patch.object(frappe, "delete_doc", side_effect=delete_doc):
			result = undo_work.run(
				self.ticket, PERSON, [_delete("ToDo", name) for name in (first, broken, last)]
			)

		self.assertEqual([item["name"] for item in result["done"]], [first, last])
		self.assertEqual(frappe.db.get_value("ToDo", broken, "description"), "ERPAI-TEST broken")

	def test_a_lost_savepoint_raises_and_logs_nothing(self):
		todo = _bot_record("ToDo", description="ERPAI-TEST bot")

		with (
			patch.object(frappe, "delete_doc", side_effect=frappe.QueryDeadlockError()),
			patch.object(undo_work, "rollback_to_savepoint", return_value=False),
			self.assertRaises(frappe.QueryDeadlockError),
		):
			undo_work.run(self.ticket, PERSON, [_delete("ToDo", todo)])

		self.assertEqual(self._bot_row(), [])

	def test_a_failed_reason_has_its_secrets_masked(self):
		# R20: the reason reaches the redo message (the panel and the model) as the log entry has it
		secret = "sk-live-1234567890abcdef1234"
		cut = "sk-abcdefghijklmnopqrstuvwxyz"
		for text, hidden in (
			(f"Không kết nối được: api_key={secret} bị từ chối", secret),
			# the reason is cut to 140 characters: a secret across the cut leaves no part of it
			(f"{'x' * 130} {cut}", cut[:6]),
		):
			with self.subTest(text=text):
				frappe.db.delete("ERP AI Log", {"ticket": self.ticket, "entry_type": "bot_action"})
				todo = _bot_record("ToDo", description="ERPAI-TEST bot")
				with patch.object(frappe, "delete_doc", side_effect=frappe.ValidationError(text)):
					result = undo_work.run(self.ticket, PERSON, [_delete("ToDo", todo)])

				(failed,) = result["failed"]
				self.assertNotIn(hidden, failed["reason"])
				self.assertIn(redact.MASK, failed["reason"])
				(row,) = self._bot_row()
				(entry,) = json.loads(row.actions)
				self.assertEqual(entry["reason"], failed["reason"])

	def test_failure_without_a_message_gives_the_exception_class(self):
		todo = _bot_record("ToDo", description="ERPAI-TEST bot")

		with patch.object(frappe, "delete_doc", side_effect=frappe.ValidationError()):
			result = undo_work.run(self.ticket, PERSON, [_delete("ToDo", todo)])

		self.assertEqual(result["failed"][0]["reason"], "ValidationError")

	def test_log_row_names_the_person_and_each_item(self):
		done = _bot_record("ToDo", description="ERPAI-TEST bot")
		_bot_write(self.ticket, CREATE, "ToDo", done, after={"description": "ERPAI-TEST bot"})
		note = _bot_record("Note", title="B")
		_bot_write(self.ticket, UPDATE, "Note", note, before={"title": "A"}, after={"title": "B"})
		stuck = _bot_record("ToDo", description="ERPAI-TEST stuck")
		_bot_write(self.ticket, CREATE, "ToDo", stuck, after={"description": "ERPAI-TEST stuck"})
		items = plan(self.ticket)["undo"]
		real = frappe.delete_doc

		def delete_doc(doctype, name, *args, **kwargs):
			if name == stuck:
				raise frappe.LinkExistsError("liên kết")
			return real(doctype, name, *args, **kwargs)

		with patch.object(frappe, "delete_doc", side_effect=delete_doc):
			result = undo_work.run(self.ticket, PERSON, items)

		rows = self._bot_row()
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].instructor, PERSON)
		entries = {entry["name"]: entry for entry in json.loads(rows[0].actions)}
		self.assertEqual(len(entries), 3)
		self.assertTrue(all(entry["tool"] == TOOL_UNDO for entry in entries.values()))
		self.assertEqual(entries[done]["doctype"], "ToDo")
		self.assertTrue(entries[done]["ok"])
		self.assertEqual(entries[done]["value_before"]["description"], "ERPAI-TEST bot")
		self.assertIsNone(entries[done]["value_after"])
		self.assertTrue(entries[note]["ok"])
		self.assertEqual(entries[note]["value_before"], {"name": note, "title": "B"})
		self.assertEqual(entries[note]["value_after"], {"name": note, "title": "A"})
		self.assertFalse(entries[stuck]["ok"])
		self.assertEqual(entries[stuck]["reason"], result["failed"][0]["reason"])
		# the done items are no longer listed; the failed one still is
		self.assertEqual([item["name"] for item in plan(self.ticket)["undo"]], [stuck])

	def test_no_items_writes_no_row(self):
		self.assertEqual(undo_work.run(self.ticket, PERSON, []), {"done": [], "failed": []})
		self.assertEqual(self._bot_row(), [])

	def test_runs_as_the_caller_without_the_agent_account(self):
		note = _bot_record("Note", title="B")
		todo = _bot_record("ToDo", description="ERPAI-TEST bot")
		frappe.set_user(PERSON)
		users = []
		real = frappe.delete_doc

		def delete_doc(*args, **kwargs):
			users.append(frappe.session.user)
			return real(*args, **kwargs)

		with patch.object(frappe, "delete_doc", side_effect=delete_doc):
			result = undo_work.run(
				self.ticket,
				PERSON,
				[_restore("Note", note, "Title", {"title": "A"}, {"title": "B"}), _delete("ToDo", todo)],
			)

		self.assertEqual(len(result["done"]), 2)
		self.assertEqual(users, [PERSON])
		self.assertEqual(frappe.session.user, PERSON)
		self.assertEqual(frappe.db.get_value("Note", note, "modified_by"), PERSON)
		self.assertEqual(frappe.db.get_value("Deleted Document", {"deleted_name": todo}, "owner"), PERSON)
