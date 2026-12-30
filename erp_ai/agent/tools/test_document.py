"""CHG-029: `create_document`, its grant, its record and its download."""

import dataclasses
import io
from unittest.mock import patch

import docx
import frappe
from frappe.tests.utils import FrappeTestCase
from helpdesk.test_utils import make_ticket

from erp_ai import ticket_documents, ticket_panel
from erp_ai.agent import documents
from erp_ai.agent.policy import PermissionSwitches
from erp_ai.agent.redact import MASK
from erp_ai.agent.tools import registry
from erp_ai.agent.tools.registry import GrantInputs, ToolContext
from erp_ai.constants import AGENT_USER, DOCUMENT_DOCTYPE, MESSAGE_DOCTYPE, SETTING_DOCTYPE
from erp_ai.test_utils import keep_agent_settings, pin_agent_roles, set_agent_settings

EXCLUDED_TEAM = "CHG-029 Nhóm loại trừ"
ARGS = {"title": "ERPAI-TEST Hướng dẫn", "format": "docx", "content": "## Bước\n\n1. Mở phiếu"}


def _granted(**fields) -> bool:
	inputs = {
		"effective_level": "L1",
		"main_path_level": "L1",
		"has_instructor": False,
		"document_enabled": True,
	}
	grant = registry.grant(GrantInputs(**{**inputs, "switches": PermissionSwitches(), **fields}))
	has_tool = "create_document" in grant.names()
	assert grant.document_block == has_tool
	return has_tool


class DocumentCase(FrappeTestCase):
	def setUp(self):
		guard = patch.object(frappe.db, "commit", side_effect=AssertionError("test must not commit"))
		guard.start()
		self.addCleanup(guard.stop)
		self.addCleanup(frappe.db.rollback)
		keep_agent_settings(self)
		pin_agent_roles(self)
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user("Administrator")
		set_agent_settings(excluded_teams=EXCLUDED_TEAM, excluded_title_prefixes="")
		frappe.db.value_cache.pop(SETTING_DOCTYPE, None)
		self.ticket = str(make_ticket(subject="ERPAI-TEST document", description="ERPAI-TEST").name)
		self.ctx = ToolContext(
			ticket_name=self.ticket,
			effective_level="L1",
			instructor=None,
			run_id=f"erpai-test-{frappe.generate_hash(length=10)}",
			category_mapping={},
			agent_user=AGENT_USER,
			document_enabled=True,
		)

	def _create(self, ctx=None, **args) -> dict:
		frappe.set_user(AGENT_USER)
		try:
			return registry.execute_tool("create_document", {**ARGS, **args}, ctx or self.ctx)
		finally:
			frappe.set_user("Administrator")

	def _file(self, document):
		name = frappe.db.get_value(
			"File", {"attached_to_doctype": DOCUMENT_DOCTYPE, "attached_to_name": document}, "name"
		)
		return frappe.get_doc("File", name)


class TestGrant(FrappeTestCase):
	def test_switch_level_and_runs(self):
		self.assertTrue(_granted())
		self.assertTrue(_granted(effective_level="L3", main_path_level="L3"))
		for off in (
			{"document_enabled": False},
			{"effective_level": "L0"},
			{"below_threshold": True},
			{"kb_draft_run": True},
			{"redo_run": True},
		):
			with self.subTest(off=off):
				self.assertFalse(_granted(**off))

	def test_title_is_asked_for_with_its_accents(self):
		# The first run on the real model named its files "Huong dan doi kho giay…".
		spec = next(spec for spec in registry._all_specs() if spec.name == "create_document")
		self.assertIn("tiếng Việt có dấu", spec.schema["input_schema"]["properties"]["title"]["description"])

	def test_context_passes_the_switch(self):
		self.assertIs(ToolContext.__dataclass_fields__["document_enabled"].default, False)

	def test_setting_reader_is_off_by_default(self):
		self.assertFalse(documents.enabled(frappe._dict()))
		self.assertFalse(documents.enabled(frappe._dict(document_enabled="0")))
		self.assertTrue(documents.enabled(frappe._dict(document_enabled=1)))


class TestCreateDocument(DocumentCase):
	def test_file_is_private_and_off_the_ticket(self):
		result = self._create()
		self.assertTrue(result["ok"], result)
		row = frappe.get_doc(DOCUMENT_DOCTYPE, result["document"])
		self.assertEqual((row.ticket, row.run_id, row.owner), (self.ticket, self.ctx.run_id, AGENT_USER))
		file = self._file(row.name)
		self.assertEqual(file.is_private, 1)
		content = docx.Document(io.BytesIO(file.get_content()))
		self.assertEqual(content.paragraphs[0].text, ARGS["title"])
		self.assertFalse(
			frappe.db.exists("File", {"attached_to_doctype": "HD Ticket", "attached_to_name": self.ticket})
		)

	def test_message_in_the_thread_names_the_file(self):
		result = self._create()
		row = frappe.get_doc(DOCUMENT_DOCTYPE, result["document"])
		message = frappe.get_doc(MESSAGE_DOCTYPE, row.message)
		self.assertEqual((message.ticket, message.owner), (self.ticket, AGENT_USER))
		self.assertIn("ERPAI-TEST Hướng dẫn.docx", message.content)

	def test_secrets_are_masked_in_every_format(self):
		secret = "password: Bimat12345"
		md = self._create(format="md", content=secret, title="ERPAI-TEST md")
		text = self._file(md["document"]).get_content()
		text = text.decode() if isinstance(text, bytes) else text
		self.assertNotIn("Bimat12345", text)
		self.assertIn(MASK, text)
		sheets = [{"name": "A", "columns": ["Ghi chú"], "rows": [[secret]]}]
		with patch.object(documents.document_files, "build_xlsx", return_value=b"x") as build:
			frappe.set_user(AGENT_USER)
			args = {"title": "ERPAI-TEST x", "format": "xlsx", "sheets": sheets}
			registry.execute_tool("create_document", args, self.ctx)
		self.assertNotIn("Bimat12345", str(build.call_args))

	def test_column_named_secret_masks_its_cells(self):
		sheets = [{"name": "A", "columns": ["User", "api_key"], "rows": [["an", "Zx81Qp"]]}]
		self.assertEqual(documents.masked_sheets(sheets)[0]["rows"], [["an", MASK]])

	def test_bad_arguments_are_refused(self):
		sheet = {"name": "A", "columns": ["a"], "rows": [[1]]}
		for args in (
			{"format": "pptx"},
			{"content": "  "},
			{"format": "xlsx"},
			{"format": "xlsx", "sheets": []},
			{"format": "xlsx", "sheets": [{**sheet, "rows": [[1, 2]]}]},
			{"format": "xlsx", "sheets": [{**sheet, "rows": [[{"a": 1}]]}]},
			{"format": "xlsx", "sheets": [{**sheet, "columns": []}]},
			{"format": "xlsx", "sheets": [{"name": "A"}]},
			{"title": "\x00 \x01"},
		):
			with self.subTest(args=args):
				self.assertFalse(self._create(**args)["ok"])
		self.assertEqual(frappe.db.count(DOCUMENT_DOCTYPE, {"ticket": self.ticket}), 0)

	def test_limit_per_run(self):
		for _n in range(documents.MAX_PER_RUN):
			self.assertTrue(self._create()["ok"])
		self.assertFalse(self._create()["ok"])
		other = dataclasses.replace(self.ctx, run_id=self.ctx.run_id + "-2")
		self.assertTrue(self._create(ctx=other)["ok"])

	def test_excluded_ticket_is_refused(self):
		frappe.db.set_value("HD Ticket", self.ticket, "agent_group", EXCLUDED_TEAM)
		self.assertFalse(self._create()["ok"])

	def test_document_is_never_edited(self):
		row = frappe.get_doc(DOCUMENT_DOCTYPE, self._create()["document"])
		row.title = "khác"
		with self.assertRaises(frappe.ValidationError):
			row.save()

	def test_deleting_the_ticket_deletes_document_and_file(self):
		document = self._create()["document"]
		file = self._file(document).name
		frappe.delete_doc("HD Ticket", self.ticket, force=False)
		self.assertFalse(frappe.db.exists(DOCUMENT_DOCTYPE, document))
		self.assertFalse(frappe.db.exists("File", file))


class TestDownload(DocumentCase):
	def setUp(self):
		super().setUp()
		self.document = self._create()["document"]

	def test_panel_message_carries_the_download_link(self):
		with patch.object(ticket_panel, "is_agent", return_value=True):
			thread = ticket_panel.get_panel_data(self.ticket)["messages"]
		linked = [message["document"] for message in thread if message["document"]]
		self.assertEqual(
			linked,
			[
				{
					"file_name": "ERPAI-TEST Hướng dẫn.docx",
					"url": f"/api/method/erp_ai.ticket_documents.download?name={self.document}",
				}
			],
		)

	def test_agent_downloads_the_file(self):
		with patch.object(ticket_panel, "is_agent", return_value=True):
			ticket_documents.download(self.document)
		response = frappe.local.response
		self.assertEqual((response.type, response.filename), ("download", "ERPAI-TEST Hướng dẫn.docx"))
		self.assertTrue(response.filecontent.startswith(b"PK"))

	def test_refused_without_the_panel_gate(self):
		with patch.object(ticket_panel, "is_agent", return_value=False):
			with self.assertRaises(frappe.PermissionError):
				ticket_documents.download(self.document)
			with self.assertRaises(frappe.PermissionError):
				ticket_documents.download("khong-co")

	def test_requester_cannot_read_the_file_itself(self):
		user = f"erpai-test-{frappe.generate_hash(length=8)}@miyano.invalid"
		frappe.get_doc(
			{
				"doctype": "User",
				"email": user,
				"first_name": "T",
				"send_welcome_email": 0,
				"user_type": "Website User",
			}
		).insert(ignore_permissions=True)
		frappe.db.set_value("HD Ticket", self.ticket, "raised_by", user)
		self.assertFalse(self._file(self.document).has_permission("read", user=user))
