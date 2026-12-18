"""CHG-022: what the "Gỡ" button undoes of the bot's work on a ticket, and what it keeps (`plan`), and the undo (`run`).

The bot's work is the ok entries of the ticket's `reason` rows of ERP AI Log; a generic write keeps its full values
before and after in the same row's `value_before`/`value_after`, under `<tool>#<n>`. An earlier undo is an ok
`undo_bot_work` entry of a `bot_action` row: the bot's writes of that record up to it are not listed again.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise

import frappe
from frappe import _
from frappe.model import data_fieldtypes, table_fields
from frappe.utils import get_datetime, strip_html

from erp_ai.agent import run_log
from erp_ai.agent.redact import redact_secrets
from erp_ai.agent.run_log import ENTRY_TYPE_BOT_ACTION
from erp_ai.agent.tools import site_api
from erp_ai.agent.tools.registry import release_savepoint, rollback_to_savepoint
from erp_ai.constants import (
	AGENT_USER,
	CHANGE_KIND_COMMAND,
	CHANGE_STATUS_APPLIED,
	CHANGE_STATUS_APPLYING,
	CHANGE_STATUS_APPROVED,
	CHANGE_STATUS_PENDING,
	CHANGE_STATUS_UNDOING,
	LOG_DOCTYPE,
	PROPOSAL_DOCTYPE,
)

TOOL_UNDO = "undo_bot_work"
ENTRY_TYPE_REASON = "reason"
CREATE_TOOLS = ("api_create_record", "create_task")
UPDATE_TOOL = "api_update_record"
METHOD_TOOL = "api_call_method"
DELETE_TOOL = "api_delete_record"
SUBMIT_TOOL = "api_submit_record"
# The tools whose call keeps its full snapshot under `<tool>#<n>`: runner.GENERIC_WRITE_TOOLS, kept equal by a test
# rather than imported, so reading this list never loads the runner (the model gateway and every tool).
SNAPSHOT_TOOLS = ("api_create_record", UPDATE_TOOL, DELETE_TOOL, SUBMIT_TOOL)
KIND_DELETE = "delete"
KIND_RESTORE = "restore"
REASON_SUBMITTED = "đã submit"
REASON_PERSON_EDIT = "người đã sửa sau bot"
REASON_EDIT_UNKNOWN = "không rõ người có sửa giữa hai lần bot ghi"
REASON_BY_HAND = "gỡ tay"
REASON_NO_OLD_VALUE = "thiếu giá trị cũ"
REASON_UNKNOWN = "không rõ bản ghi"
REASON_PROPOSAL_CARD = "dùng nút trên thẻ đề xuất"
REASON_NOT_UNDOABLE = "không hoàn tác được"
# The bot's work this button never undoes, whatever the record holds now, and why.
KEPT_TOOL_REASONS = {
	METHOD_TOOL: "gọi hàm, không biết đã đổi gì",
	DELETE_TOOL: "bot đã xóa, khôi phục tay từ Deleted Document",
	SUBMIT_TOOL: REASON_SUBMITTED,
}
WORK_TOOLS = (*CREATE_TOOLS, UPDATE_TOOL, *KEPT_TOOL_REASONS)
# Schema records the bot created or changed, never deleted or restored here: deleting a DocType drops its table and
# every record in it, a Custom Field its column and what people typed in it; saving either runs the DocType's DDL,
# which commits (R19); a Property Setter changes another DocType's fields. A person undoes them by hand.
BY_HAND_DOCTYPES = ("DocType", "Custom Field", "Property Setter")
# R17: the run's own ticket is never listed, whatever the bot wrote to it (spec "Không làm": the ticket's own changes
# stay; a restore would save it as the person and record a lesson), as set_classification is not.
TICKET_DOCTYPE = "HD Ticket"
# A proposal not done yet or applied: its own card rejects or undoes it.
KEPT_PROPOSAL_STATUSES = (
	CHANGE_STATUS_PENDING,
	CHANGE_STATUS_APPROVED,
	CHANGE_STATUS_APPLYING,
	CHANGE_STATUS_UNDOING,
	CHANGE_STATUS_APPLIED,
)
TOKEN_LENGTH = 16
SAVEPOINT = "erp_ai_undo"
REASON_MAX = 140
# ADR-024 Ràng buộc 1 (CHG-022): the one product reader of Version. A Version of a record the bot created, written by
# someone else, keeps the record; Version only ever adds a reason to keep, never makes anything undone.
VERSION_DOCTYPE = "Version"
# R14: what Frappe adds to a record without touching its `modified` or writing a Version (a comment; a file and its
# "Attachment" comment; an assignment and its "Assigned" comment), and delete_doc deletes with the record, none of it
# into Deleted Document: (DocType, column naming the record's DocType, column naming the record).
ADDED_TO_RECORD = (
	("Comment", "reference_doctype", "reference_name"),
	("File", "attached_to_doctype", "attached_to_name"),
	("ToDo", "reference_type", "reference_name"),
)


@dataclass(frozen=True)
class _Write:
	"""One ok call of the bot on a record: its entry, the log row holding it (name, creation), and its snapshots."""

	tool: str
	row: str
	at: datetime
	entry: dict
	before: dict | None = None
	after: dict | None = None
	# a generic write whose snapshot could not be told apart from the others of its row
	unpaired: bool = False


def plan(ticket: str) -> dict:
	"""The bot's work on `ticket` that "Gỡ" undoes, and what it keeps: `{"undo", "keep", "token"}`.

	Each record the bot wrote (since its newest undo) gives at most one item: a record it created a `delete` item,
	one it only changed a `restore` item (`fields`: each field's value before the bot's first change of it, `after`:
	its value after the bot's last), or a kept item (`kind` "", with `reason`). A record no longer there is not
	listed, save one the bot deleted without having created it; nor is `ticket` itself (R17). The ticket's proposals
	not done yet or applied are kept. `undo` and the kept records are newest bot write first. `token` changes
	whenever `undo` does, or a newer bot write is made on one of its records.
	"""
	undo, keep, stamps = [], [], []
	for (doctype, name), writes in reversed(_bot_writes(ticket).items()):
		if (doctype, name) == (TICKET_DOCTYPE, ticket):
			continue
		item = _item(doctype, name, writes)
		if item is None:
			continue
		if item["kind"]:
			undo.append(item)
			stamps.append((doctype, name, item["kind"], writes[-1].row))
		else:
			keep.append(item)
	keep.extend(_kept_proposals(ticket))
	return {"undo": undo, "keep": keep, "token": _token(stamps)}


def run(ticket: str, person: str, items: list[dict]) -> dict:
	"""Undo `items` (items of `plan(ticket)["undo"]`) as the session user, `person`, and log it in one `bot_action`
	row when `items` is not empty: `{"done": [item], "failed": [item with "reason"]}`.

	Each item is done in its own savepoint, so one that fails leaves nothing of its own behind and does not stop the
	others; a commit inside it (DDL, which `plan` no longer lists: R19) keeps what it did, as `site_api._write` does.
	Raises the item's error when its savepoint is gone, without a log row. A failed item's `reason` is the log
	entry's, secrets masked (R20)."""
	done, failed, entries = [], [], []
	for item in items:
		before, after, reason = _undo_item(item)
		if reason is None:
			done.append(item)
		else:
			failed.append({**item, "reason": reason})
		entries.append(
			run_log.action_entry(
				TOOL_UNDO,
				item["doctype"],
				item["name"],
				reason is None,
				reason=reason,
				value_before=before,
				value_after=after,
				instructor=person,
			)
		)
	if entries:
		run_log.write_bot_action(
			trigger=run_log.TRIGGER_SCHEDULED_JOB, ticket=ticket, instructor=person, actions=entries
		)
	return {"done": done, "failed": failed}


def _undo_item(item: dict) -> tuple[dict | None, dict | None, str | None]:
	"""Do one item: `(values before, values after, None)`, or `(values before or None, None, reason)` when it fails."""
	before = None
	queued = len(frappe.local.message_log)
	frappe.db.savepoint(SAVEPOINT)
	try:
		doc = frappe.get_doc(item["doctype"], item["name"])
		fields = _value_fields(doc) if item["kind"] == KIND_DELETE else list(item["fields"])
		before = site_api.snapshot(doc, fields)
		if item["kind"] == KIND_DELETE:
			frappe.delete_doc(item["doctype"], item["name"], ignore_permissions=True)
			after = None
		else:
			for field, value in item["fields"].items():
				doc.set(field, value)
			doc.flags.ignore_permissions = True
			doc.save()
			after = site_api.snapshot(doc, fields)
	except Exception as exc:
		# frappe.throw queued its message before raising; left there it reaches the person as an error dialog
		del frappe.local.message_log[queued:]
		if not rollback_to_savepoint(SAVEPOINT):
			# the savepoint is gone (a commit inside the item, or a deadlock rolled back everything): what is done
			# or kept is not known, so no row claims it
			raise
		return before, None, _failure_reason(exc)
	release_savepoint(SAVEPOINT)
	return before, after, None


def _value_fields(doc) -> list:
	return [
		field.fieldname
		for field in doc.meta.fields
		if field.fieldtype in data_fieldtypes or field.fieldtype in table_fields
	]


def _failure_reason(exc: Exception) -> str:
	"""The error's text, its secrets masked (R20): `failed[].reason` and the log entry's are this one text. Masked
	before the cut, so the cut never leaves part of a secret; masked again after it, so a cut through a mask reads as
	the log entry has it (action_entry masks its reason once more)."""
	text = redact_secrets(strip_html(str(exc)).strip())
	return redact_secrets(text[:REASON_MAX]) or type(exc).__name__


def _bot_writes(ticket: str) -> dict:
	"""`{(doctype, name): [_Write]}` of the bot's ok writes on `ticket` since each record's newest undo, oldest first;
	the dict is in the order of each record's newest write."""
	writes = {}
	rows = frappe.get_all(
		LOG_DOCTYPE,
		filters={"ticket": ticket, "entry_type": ("in", (ENTRY_TYPE_REASON, ENTRY_TYPE_BOT_ACTION))},
		fields=["name", "creation", "entry_type", "actions", "value_before", "value_after"],
		order_by="creation asc, name asc",
	)
	for row in rows:
		entries = _loaded(row.actions, list)
		if row.entry_type == ENTRY_TYPE_BOT_ACTION:
			for entry in entries:
				if _is_ok(entry, (TOOL_UNDO,)):
					writes.pop(_record(entry), None)
			continue
		for write in _row_writes(row, entries):
			record = _record(write.entry)
			# moved to the end: the dict stays in the order of each record's newest write
			writes[record] = [*writes.pop(record, []), write]
	return writes


def _row_writes(row, entries: list) -> list:
	"""The bot's ok writes in one `reason` row, each with its snapshots.

	In one reason row: the ok entries of a generic write tool, in order, pair with the snapshot keys "<tool>#<n>" of
	that tool whose snapshot "name" is the entry's name, in n order. The key's n may not equal the entry's position
	(notices are put at the head of `actions` after numbering). Counts that differ for a (tool, name) → each of those
	entries is kept with "không rõ bản ghi".
	"""
	before, after = _loaded(row.value_before, dict), _loaded(row.value_after, dict)
	work = [entry for entry in entries if _is_ok(entry, WORK_TOOLS)]
	entries_of = {}
	for index, entry in enumerate(work):
		if entry["tool"] in SNAPSHOT_TOOLS:
			entries_of.setdefault((entry["tool"], _record(entry)[1]), []).append(index)
	keys = {}
	for (tool, name), indexes in entries_of.items():
		named = _snapshot_keys(tool, before, after).get(name, [])
		for position, index in enumerate(indexes):
			keys[index] = named[position] if len(named) == len(indexes) else None
	return [
		_Write(
			entry["tool"],
			row.name,
			get_datetime(row.creation),
			entry,
			before=before.get(keys[index]) if keys.get(index) else None,
			after=after.get(keys[index]) if keys.get(index) else None,
			unpaired=index in keys and keys[index] is None,
		)
		for index, entry in enumerate(work)
	]


def _snapshot_keys(tool: str, before: dict, after: dict) -> dict:
	"""`{record name: [key]}` of the keys `<tool>#<n>` of one row's snapshots, each list in n order."""
	numbered = []
	for key in {**before, **after}:
		prefix, _, number = key.partition("#")
		if prefix == tool and number.isdigit():
			numbered.append((int(number), key))
	by_name = {}
	for _number, key in sorted(numbered):
		snapshot = after.get(key) or before.get(key)
		if isinstance(snapshot, dict):
			by_name.setdefault(str(snapshot.get("name")), []).append(key)
	return by_name


def _item(doctype: str, name: str, writes: list) -> dict | None:
	"""The one item of a record the bot wrote, or None when the record is no longer there or the bot changed none
	of its fields. The item names the record as the log does, so an undo entry for it matches it again.

	A record the bot deleted and had not created is kept even though it is gone: a person restores it by hand. Any
	other record no longer there is not listed, whatever the bot did to it."""
	tools = {write.tool for write in writes}
	created = bool(tools & set(CREATE_TOOLS))
	if METHOD_TOOL in tools:
		return _kept(doctype, name, KEPT_TOOL_REASONS[METHOD_TOOL], f"Hàm {name}")
	if DELETE_TOOL in tools and not created:
		return _kept(doctype, name, KEPT_TOOL_REASONS[DELETE_TOOL])
	try:
		doc = frappe.get_doc(doctype, name)
	# ImportError: its DocType is gone too (Frappe finds no controller for it)
	except (frappe.DoesNotExistError, ImportError):
		return None
	for tool in (DELETE_TOOL, SUBMIT_TOOL):
		if tool in tools:
			return _kept(doctype, name, KEPT_TOOL_REASONS[tool])
	if any(write.unpaired for write in writes):
		return _kept(doctype, name, REASON_UNKNOWN)
	if doctype in BY_HAND_DOCTYPES:
		return _kept(doctype, name, REASON_BY_HAND)
	if created:
		return _delete_item(doc, doctype, name, writes)
	return _restore_item(doc, doctype, name, writes)


def _delete_item(doc, doctype: str, name: str, writes: list) -> dict:
	"""A record the bot created: deleted, unless it is submitted or someone else changed it or added to it: what is
	stored now, or what one of the bot's later updates found, was written by another (`_written_by_another`; BUG-011),
	a Version of it is not the agent's, or a comment, file or assignment on it is not the agent's (R14: delete_doc
	would delete it too). Kept too when an update's log row does not say what it found (written before BUG-011) and
	the DocType keeps no Version to read instead."""
	if doc.docstatus != 0:
		return _kept(doctype, name, REASON_SUBMITTED)
	found = [
		(write.before or {}, previous.at) for previous, write in pairwise(writes) if write.tool == UPDATE_TOOL
	]
	known = [(before, since) for before, since in found if set(site_api.SNAPSHOT_LAST_WRITE) <= before.keys()]
	if (
		_written_by_another(doc.modified_by, doc.modified, writes[-1].at)
		or any(
			_written_by_another(before["modified_by"], before["modified"], since) for before, since in known
		)
		or _changed_by_another(doctype, name)
		or _added_by_another(doctype, name)
	):
		return _kept(doctype, name, REASON_PERSON_EDIT)
	if len(known) < len(found) and not doc.meta.track_changes:
		return _kept(doctype, name, REASON_EDIT_UNKNOWN)
	return {"doctype": doctype, "name": name, "kind": KIND_DELETE, "label": f"Xóa {doctype} {name}"}


def _written_by_another(modified_by: str, modified, since: datetime) -> bool:
	"""A record last written by `modified_by` at `modified` was changed by someone else since the bot's write logged
	at `since` (the creation of its row on this ticket): a person wrote it last, or anyone wrote it later (a run on
	another ticket, which may hide a person's edit before it)."""
	return modified_by != AGENT_USER or get_datetime(modified) > since


def _changed_by_another(doctype: str, name: str) -> bool:
	"""A Version of the record was written by someone other than the agent account; a DocType that keeps no Version
	gives False."""
	return bool(
		frappe.db.exists(
			VERSION_DOCTYPE, {"ref_doctype": doctype, "docname": name, "owner": ("!=", AGENT_USER)}
		)
	)


def _added_by_another(doctype: str, name: str) -> bool:
	"""A comment, file or assignment pointing at the record was made by someone other than the agent account."""
	return any(
		frappe.db.exists(added, {type_column: doctype, name_column: name, "owner": ("!=", AGENT_USER)})
		for added, type_column, name_column in ADDED_TO_RECORD
	)


def _restore_item(doc, doctype: str, name: str, writes: list) -> dict | None:
	"""A record the bot only changed: each changed field back to its value before the bot's first change of it,
	unless the record is submitted, an old value is missing, someone changed a field between two bot writes, or a
	field no longer holds what the bot left."""
	if doc.docstatus != 0:
		return _kept(doctype, name, REASON_SUBMITTED)
	values = _restore_values(writes)
	if isinstance(values, str):
		return _kept(doctype, name, values)
	fields, after = values
	if not fields:
		return None
	current = site_api.snapshot(doc, list(fields))
	current.pop("name", None)
	if current != after:
		return _kept(doctype, name, REASON_PERSON_EDIT)
	meta = frappe.get_meta(doctype)
	labels = ", ".join(_(meta.get_label(field)) for field in fields)
	return {
		"doctype": doctype,
		"name": name,
		"kind": KIND_RESTORE,
		"label": f"Trả lại {doctype} {name}: {labels}",
		"fields": fields,
		"after": after,
	}


def _restore_values(writes: list) -> tuple[dict, dict] | str:
	"""`(fields, after)` of the bot's updates of one record, oldest first, or the reason to keep the record:
	REASON_NO_OLD_VALUE when a changed field has no value before the bot's first change of it or after its last;
	REASON_PERSON_EDIT when a field held, before a bot update, another value than the bot's previous update of it
	left (R15: a person, or the bot on another ticket, changed it in between; going back to the first value would
	undo that too)."""
	fields, after = {}, {}
	for write in writes:
		before_snapshot, after_snapshot = write.before or {}, write.after or {}
		changed = _changed_fields(write.entry, before_snapshot, after_snapshot)
		if changed is None:
			return REASON_NO_OLD_VALUE
		for field in changed:
			if field not in after_snapshot or (field not in fields and field not in before_snapshot):
				return REASON_NO_OLD_VALUE
			if field not in fields:
				fields[field] = before_snapshot[field]
			elif field in before_snapshot and before_snapshot[field] != after[field]:
				return REASON_PERSON_EDIT
			after[field] = after_snapshot[field]
	return fields, after


def _changed_fields(entry: dict, before_snapshot: dict, after_snapshot: dict) -> list | None:
	"""The fields one update changed: its snapshot's (less the record's name and last writer), and each one its entry
	shows with another value after (a value the tool forced); None when the runner cut the entry's values."""
	shown_before, shown_after = entry.get("value_before"), entry.get("value_after")
	if not isinstance(shown_before, dict) or not isinstance(shown_after, dict):
		return None
	not_fields = ("name", *site_api.SNAPSHOT_LAST_WRITE)
	changed = [field for field in {**before_snapshot, **after_snapshot} if field not in not_fields]
	changed.extend(
		field
		for field, value in shown_after.items()
		if field != "name" and field not in changed and shown_before.get(field) != value
	)
	return changed


def _kept_proposals(ticket: str) -> list:
	rows = frappe.get_all(
		PROPOSAL_DOCTYPE,
		# list filters: a dict keyed by a state field reads as a write of it (ADR-012 architecture rule)
		filters=[["ticket", "=", ticket], ["change_status", "in", KEPT_PROPOSAL_STATUSES]],
		fields=["name", "change_status", "change_kind"],
		order_by="creation asc, name asc",
	)
	return [
		_kept(
			PROPOSAL_DOCTYPE,
			row.name,
			REASON_NOT_UNDOABLE
			if row.change_status == CHANGE_STATUS_APPLIED and row.change_kind == CHANGE_KIND_COMMAND
			else REASON_PROPOSAL_CARD,
			f"Đề xuất {row.name}",
		)
		for row in rows
	]


def _kept(doctype: str, name: str, reason: str, label: str | None = None) -> dict:
	return {
		"doctype": doctype,
		"name": name,
		"kind": "",
		"label": label or f"{doctype} {name}",
		"reason": reason,
	}


def _token(stamps: list) -> str:
	"""First TOKEN_LENGTH hex digits of the sha256 of `[(doctype, name, kind, newest log row)]` of the undo list."""
	text = json.dumps(stamps, ensure_ascii=False)
	return hashlib.sha256(text.encode("utf-8")).hexdigest()[:TOKEN_LENGTH]


def _is_ok(entry, tools: tuple) -> bool:
	return (
		isinstance(entry, dict)
		and entry.get("tool") in tools
		and entry.get("ok") is True
		and bool(entry.get("doctype"))
		and bool(entry.get("name"))
	)


def _record(entry: dict) -> tuple[str, str]:
	return str(entry["doctype"]), str(entry["name"])


def _loaded(text, kind: type):
	"""The JSON `text` of a log column as `kind` (list or dict); empty when it is not one."""
	try:
		value = json.loads(text) if text else None
	except ValueError:
		return kind()
	return value if isinstance(value, kind) else kind()
