"""The change job: applies an approved proposal (one file + one local commit, one bench command, or one
console script run once in its own transaction, CHG-010) and undoes an applied code change. Runs in the
`long` queue, one job at a time across the bench."""

import dataclasses
import hashlib
import json
import os
import re
import time
import unicodedata

import frappe
from frappe.utils import cstr, get_fullname
from frappe.utils.file_lock import LockTimeoutError
from frappe.utils.synchronization import filelock

from erp_ai.agent import authority, change_text, policy
from erp_ai.agent.authority import NEVER_AUTHORITY
from erp_ai.agent.changes import block, file_writer, process_runner, result_comment, transitions
from erp_ai.agent.redact import redact_secrets
from erp_ai.agent.tools import change_guard, source
from erp_ai.constants import (
	BOT_GIT_EMAIL,
	CHANGE_OP_CREATE,
	CHANGE_OP_DELETE,
	CHANGE_OP_EDIT,
	CHANGE_OP_RENAME,
	CHANGE_STATUS_APPLIED,
	CHANGE_STATUS_APPLYING,
	CHANGE_STATUS_APPROVED,
	CHANGE_STATUS_FAILED,
	CHANGE_STATUS_STALE,
	CHANGE_STATUS_UNDOING,
	CHANGE_STATUS_UNDONE,
	COMMAND_TIMEOUT_S,
	LOGGER_NAME,
	PROPOSAL_DOCTYPE,
	ROLE_INSTRUCTOR,
	TITLE_CHANGE_FAILED,
)

LOCK_NAME = "erp_ai_change"
LOCK_TIMEOUT_S = 30
ACTION_APPLY = "apply"
ACTION_UNDO = "undo"
OUTCOME_SKIPPED = "skipped"

# Design 4.3 steps 3 and 4.2 (exact wording of the design table).
LOCK_BUSY = "đang có thay đổi khác chạy, không lấy được khóa"
WRONG_RUNNER = "sai người chạy job"
APPROVER_LOST_ROLE = "người duyệt không còn quyền"
SWITCH_OFF = "công tắc đang tắt"
DIGEST_CHANGED = "nội dung đề xuất đã bị sửa sau khi duyệt"
STORED_HASH_MISMATCH = "nội dung lưu không khớp dấu"
TARGET_CHANGED = "file đích đã đổi kể từ lúc đề xuất"
FILE_CHANGED_AFTER_APPLY = "file đã đổi sau khi áp dụng, không hoàn tác"
WRITE_MISMATCH = "đọc lại sau khi ghi không khớp"
BLOCK_WRITE_FAILED = "ghi mục {number} ({path}) lỗi, đã trả mọi file về như trước"
# Design table 3.2 (exact wording).
GIT_COMMIT_FAILED = "commit git lỗi, đã trả file về như trước"
GIT_COMMIT_TIMED_OUT_SUFFIX = " (quá thời gian)"
GIT_RESTORE_FAILED = "commit git lỗi và không trả lại được trạng thái kho, cần người kiểm"
GIT_COMMIT_MISMATCH = "commit không đúng nội dung đã duyệt, cần người kiểm"
# Design 3.5: the short reason taken from the git output after `GIT_COMMIT_FAILED`.
GIT_SHORT_REASON_MAX_CHARS = 120
# Design addendum 4 QĐ-D1, QĐ-D2: a word of the short reason that may hold a path, URL, email or key is masked.
GIT_MASKED_WORD = "…"
GIT_KEY_LIKE = re.compile(r"[A-Za-z0-9_+\-]{20,}")
GIT_BRANCH_CHANGED = "nhánh đang checkout đã đổi kể từ lúc đề xuất"
GIT_NOT_ANCESTOR = "commit áp dụng không còn nằm trong lịch sử nhánh đang checkout"
# Design 4.3 step 4 (exact wording); "quá thời gian" is AC-10's reason (design addendum 2 QĐ-A3).
COMMAND_FAILED = "lệnh trả mã {0}"
COMMAND_OUT_OF_TIME = "quá thời gian"
COMMAND_NOT_FOUND = "không tìm thấy bench trên máy chủ"
# Design 4.2 step 9: the reason of a block's command names it by its number and argv.
COMMAND_PREFIX = "lệnh {number} (bench {command}): "
# CHG-010: the console switch read again at apply time, and the prefix of a console run's failure reason.
CONSOLE_SWITCH_OFF = "công tắc chạy bench console đã tắt"
CONSOLE_PREFIX = "script console: "
# Design addendum 2 QĐ-A3: no process when under 1 s is left; no exit code (addendum 3 QĐ-B4).
_NOT_RUN = process_runner.CommandResult(
	exit_code=None, output="", duration_ms=0, timed_out=True, not_found=False
)


class _Stop(Exception):
	"""Ends a job with a final status and reason, and the git `fields` and log `before`/`after` to record."""

	def __init__(
		self,
		status: str,
		reason: str,
		result=None,
		*,
		fields=None,
		before=None,
		after=None,
		command_results=None,
	):
		super().__init__(reason)
		self.status = status
		self.reason = reason
		self.result = result
		self.fields = fields
		self.before = before
		self.after = after
		self.command_results = command_results


def run_change(proposal_name: str, action: str) -> None:
	"""Job entry (queued by `queue.enqueue_change_job`): `action` is `apply` or `undo` (design 4.3, 4.4).

	Ends with the proposal in a final state or untouched (a repeated job); writes one `erp_ai` log line.
	"""
	if action not in (ACTION_APPLY, ACTION_UNDO):
		raise ValueError(f"Unknown action: {action!r}")
	started = time.monotonic()
	deadline = started + COMMAND_TIMEOUT_S
	outcome = _locked_run(proposal_name, action, deadline)
	commit = "-"
	comment = "-"
	ops = commands = restart = "-"
	if outcome != OUTCOME_SKIPPED:
		commit_field = "apply_commit_sha" if action == ACTION_APPLY else "undo_commit_sha"
		commit = frappe.db.get_value(PROPOSAL_DOCTYPE, proposal_name, commit_field) or "-"
		comment = _post_result(proposal_name, action)
		ops, commands, restart = _log_counts(proposal_name)
	frappe.logger(LOGGER_NAME).info(
		"erp_ai change proposal=%s action=%s outcome=%s duration_ms=%d commit=%s comment=%s"
		" ops=%s commands=%s restart=%s",
		proposal_name,
		action,
		outcome,
		int((time.monotonic() - started) * 1000),
		commit,
		comment,
		ops,
		commands,
		restart,
	)


def _log_counts(proposal_name: str) -> tuple[int, int, str]:
	"""Design 4.2 step 12 (STD-OPS-5): the stored item and command counts and the `restart_status` (`-`)."""
	doc = frappe.get_doc(PROPOSAL_DOCTYPE, proposal_name)
	return len(block.operations_of(doc)), len(block.commands_of(doc)), doc.get("restart_status") or "-"


def _post_result(proposal_name: str, action: str) -> str:
	"""Say the result line in the ticket's conversation after the final status was committed (AC-28, CHG-001 design
	4). CHG-021: the bot says it, in `authority.agent_session` (the change itself ran as the approver, ADR-013); no
	agent account → nothing written.

	Returns the message name, `-` when nothing was written, or `error`.
	"""
	with authority.agent_session() as entered:
		if not entered:
			return "-"
		try:
			name = result_comment.post_result(proposal_name)
			frappe.db.commit()
		except Exception as exc:
			# STD-ERR-1: the final status is already committed and is the job's real result; a failed result line
			# only loses that line (rolled back), so it is logged and the job ends normally instead of re-raising.
			frappe.db.rollback()
			frappe.log_error(
				result_comment.TITLE_RESULT_COMMENT_FAILED,
				f"proposal={proposal_name} action={action} error={type(exc).__name__}",
			)
			return "error"
	return name or "-"


def _locked_run(proposal_name: str, action: str, deadline: float) -> str:
	"""Steps 2 to 5 of design 4.3 (4.4 for undo); returns the final status, or `OUTCOME_SKIPPED`."""
	waiting = CHANGE_STATUS_APPROVED if action == ACTION_APPLY else CHANGE_STATUS_UNDOING
	row = frappe.db.get_value(
		PROPOSAL_DOCTYPE, proposal_name, ["change_status", "decided_by", "undo_by"], as_dict=True
	)
	if row is None or row.change_status != waiting:
		return OUTCOME_SKIPPED
	actor = row.decided_by if action == ACTION_APPLY else row.undo_by
	try:
		with filelock(LOCK_NAME, timeout=LOCK_TIMEOUT_S, is_global=True):
			return _run_in_lock(proposal_name, action, actor, deadline)
	except LockTimeoutError:
		if not transitions.finish(
			proposal_name, waiting, CHANGE_STATUS_FAILED, step="fail", actor=actor, reason=LOCK_BUSY
		):
			return OUTCOME_SKIPPED
		frappe.db.commit()
		return CHANGE_STATUS_FAILED


def _run_in_lock(proposal_name: str, action: str, actor: str, deadline: float) -> str:
	if action == ACTION_APPLY:
		if not transitions.begin_apply(proposal_name):
			return OUTCOME_SKIPPED
		expected = CHANGE_STATUS_APPLYING
	else:
		status = frappe.db.get_value(PROPOSAL_DOCTYPE, proposal_name, "change_status")
		if status != CHANGE_STATUS_UNDOING:
			return OUTCOME_SKIPPED
		expected = CHANGE_STATUS_UNDOING
	# The running state is durable before any check, file or process (ADR-013 decision 5).
	frappe.db.commit()
	proposal = frappe.get_doc(PROPOSAL_DOCTYPE, proposal_name)
	outcome = CHANGE_STATUS_FAILED
	try:
		outcome = _run(proposal, action, actor, deadline)
	except _Stop as stop:
		transitions.finish(
			proposal_name,
			expected,
			stop.status,
			step="stale" if stop.status == CHANGE_STATUS_STALE else "fail",
			actor=actor,
			reason=stop.reason,
			result=stop.result,
			fields=stop.fields,
			before=stop.before,
			after=stop.after,
			command_results=stop.command_results,
		)
		outcome = stop.status
	except Exception as exc:
		frappe.db.rollback()
		frappe.log_error(
			TITLE_CHANGE_FAILED, f"proposal={proposal_name} action={action} error={type(exc).__name__}"
		)
		transitions.finish(
			proposal_name,
			expected,
			CHANGE_STATUS_FAILED,
			step="fail",
			actor=actor,
			reason=type(exc).__name__,
		)
	frappe.db.commit()
	return outcome


def _run(proposal, action: str, actor: str, deadline: float) -> str:
	if action == ACTION_UNDO:
		_undo_code(proposal, actor, _recheck(proposal, action), deadline)
		return CHANGE_STATUS_UNDONE
	if block.is_console(proposal):
		# CHG-010: its own checks before `_recheck`, which reads the code switch; that switch never stops it.
		_recheck_console(proposal)
		_run_console(proposal, deadline)
		return CHANGE_STATUS_APPLIED
	check = _recheck_block(proposal, _recheck(proposal, action))
	old_head = _precheck_block(proposal, check, deadline) if block.is_block(proposal) else None
	if not block.is_block(proposal):
		if check.targets:
			_apply_code(proposal, check.targets[0], actor, deadline)
		else:
			_apply_command(proposal, actor, deadline)
	elif (
		len(check.targets) == 1
		and check.targets[0].op.kind == CHANGE_OP_EDIT
		and not block.commands_of(proposal)
	):
		_apply_code(proposal, check.targets[0], actor, deadline)
	elif not check.targets:
		_run_block_commands(proposal, actor, deadline)
	else:
		_commit_block(proposal, check, old_head, actor, deadline)
	return CHANGE_STATUS_APPLIED


def _has_authority(user) -> bool:
	return bool(user) and user not in NEVER_AUTHORITY and ROLE_INSTRUCTOR in frappe.get_roles(user)


def _recheck(proposal, action: str) -> tuple[str, ...]:
	"""Design 4.2 step 1 (4.4 step 2 for undo): the first failing row ends the job as `Lỗi` with its reason.

	Runner, role, switch (apply only, G-1) and digest. Undo then runs the guard of its target against
	`undo_by`, allowing the proposal's own app so undo stays possible after the app left the list; apply runs
	`_recheck_block` on what this returns. Returns the apps the guard allows.
	"""
	runner = proposal.decided_by if action == ACTION_APPLY else proposal.undo_by
	if frappe.session.user != runner:
		raise _Stop(CHANGE_STATUS_FAILED, WRONG_RUNNER)
	if not _has_authority(runner):
		raise _Stop(CHANGE_STATUS_FAILED, APPROVER_LOST_ROLE)
	if action == ACTION_APPLY:
		settings = policy.current_change_settings()
		if not settings.enabled:
			raise _Stop(CHANGE_STATUS_FAILED, SWITCH_OFF)
		allowed_apps = settings.allowed_apps
	else:
		allowed_apps = (proposal.app,)
	if transitions.content_digest(proposal) != proposal.approved_digest:
		raise _Stop(CHANGE_STATUS_FAILED, DIGEST_CHANGED)
	if action == ACTION_UNDO:
		# The applied file exists at undo time, so the guard sees it as a changed file then.
		guard = change_guard.check_write_path(
			proposal.file_path, allowed_apps, new_file=False, read_git=False
		)
		if guard.reason:
			raise _Stop(CHANGE_STATUS_FAILED, guard.reason)
	return allowed_apps


def _recheck_console(proposal) -> None:
	"""CHG-010: the apply-time checks of a console proposal; the first failing one ends the job as `Lỗi`.

	Runner, role, the console switch read fresh (`code_change_enabled` is not read), digest, the script rules
	on the stored script, then the stored command against the running site. Nothing runs before this passes.
	"""
	if frappe.session.user != proposal.decided_by:
		raise _Stop(CHANGE_STATUS_FAILED, WRONG_RUNNER)
	if not _has_authority(proposal.decided_by):
		raise _Stop(CHANGE_STATUS_FAILED, APPROVER_LOST_ROLE)
	if not policy.console_enabled_now():
		raise _Stop(CHANGE_STATUS_FAILED, CONSOLE_SWITCH_OFF)
	if transitions.content_digest(proposal) != proposal.approved_digest:
		raise _Stop(CHANGE_STATUS_FAILED, DIGEST_CHANGED)
	reason = change_guard.check_console_script(proposal.content_after)
	if reason:
		raise _Stop(CHANGE_STATUS_FAILED, reason)
	if block.commands_of(proposal) != [change_guard.console_args(frappe.local.site)]:
		raise _Stop(CHANGE_STATUS_FAILED, change_guard.CMD_OTHER_SITE)


def _run_console(proposal, deadline: float) -> None:
	"""CHG-010: the approved script once, in a child process with what is left of the job's budget (NFR-3),
	then `Đã áp dụng` with its result; a failure is `Lỗi` with `CONSOLE_PREFIX` and the command reason.

	Under 1 s left the child is not started (recorded as timed out, no exit code). The output is masked
	with `redact_secrets` before anything stores it: the proposal, `command_results` and the log row.
	"""
	args = change_guard.console_args(frappe.local.site)
	limit = int(deadline - time.monotonic())
	if limit < 1:
		raise _Stop(
			CHANGE_STATUS_FAILED,
			CONSOLE_PREFIX + COMMAND_OUT_OF_TIME,
			command_results=[_command_entry(args, _NOT_RUN)],
		)
	result = process_runner.run_console(proposal.content_after, frappe.local.site, limit)
	result = dataclasses.replace(result, output=redact_secrets(result.output))
	results = [_command_entry(args, result)]
	failure = _command_failure(result)
	if failure is not None:
		raise _Stop(CHANGE_STATUS_FAILED, CONSOLE_PREFIX + failure, result, command_results=results)
	transitions.finish(
		proposal.name,
		CHANGE_STATUS_APPLYING,
		CHANGE_STATUS_APPLIED,
		step="apply",
		actor=proposal.decided_by,
		result=result,
		command_results=results,
	)


def _sha256_text(text: str) -> str:
	return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _apply_message(proposal, operations, approver: str) -> tuple[str, str]:
	"""(subject, body) of the apply commit, labelled as the proposal controller labels its preview (design 3.7)."""
	if block.is_block(proposal):
		return change_text.apply_message(
			proposal.name,
			cstr(proposal.ticket),
			change_text.block_label(operations),
			approver,
			operations=operations,
		)
	return change_text.apply_message(proposal.name, cstr(proposal.ticket), cstr(proposal.file_path), approver)


def _recheck_block(proposal, allowed_apps) -> change_guard.BlockCheck:
	"""Design 4.2 steps 2 to 3 on the adapter's items and commands, for a block and for the old shape alike.

	`check_block` at apply time (`legacy` for the old shape) → `Lỗi` with its item or command prefix; then
	every row's stored text against its hashes (`STORED_HASH_MISMATCH`) and the commit preview against
	`commit_message` (`DIGEST_CHANGED`). Nothing is written before this passes. Returns the `BlockCheck`.
	"""
	operations = block.operations_of(proposal)
	check = change_guard.check_block(
		operations,
		block.commands_of(proposal),
		allowed_apps,
		frappe.local.site,
		at_apply=True,
		diff_text=cstr(proposal.diff),
		legacy=not block.is_block(proposal),
	)
	if check.reason:
		raise _Stop(CHANGE_STATUS_FAILED, check.reason)
	for operation in operations:
		if (operation.after is not None and _sha256_text(operation.after) != operation.after_hash) or (
			operation.before is not None and _sha256_text(operation.before) != operation.base_hash
		):
			raise _Stop(CHANGE_STATUS_FAILED, STORED_HASH_MISMATCH)
	if operations:
		# The real message with the approver put back as the placeholder is the stored preview (design 3.9);
		# `apply_message` only places the approver in its own line, so building it with the placeholder is that.
		preview = change_text.message_text(
			*_apply_message(proposal, operations, change_text.APPROVER_PLACEHOLDER)
		)
		if preview != proposal.commit_message:
			raise _Stop(CHANGE_STATUS_FAILED, DIGEST_CHANGED)
	return check


def _precheck_block(proposal, check: change_guard.BlockCheck, deadline: float) -> str | None:
	"""Design 4.2 steps 4 to 5 for a block, before any byte is written; returns `old_head` once every row passed.

	Step 4 compares every row first: an edit, a deletion and a rename source must hash to `base_hash`, a
	created file and a rename target must not `lexists` → else `Hết hiệu lực` naming the item. Step 5 then
	reads git for every path: a refusal is `Lỗi` naming the item, a branch other than `target_branch` is
	`Hết hiệu lực`. Every path must show the same HEAD, else `Lỗi` naming the item with `GIT_ERROR`
	(design addendum-8 A8-1, A8-2); that HEAD is the `old_head` returned, `None` for a block without
	items. The one-file path keeps the HEAD it reads itself.
	"""
	paths = []
	for number, target in enumerate(check.targets, start=1):
		operation = target.op
		prefix = change_guard.OP_PREFIX.format(number=number, path=operation.path)
		if operation.kind == CHANGE_OP_CREATE:
			existing, new = None, (target.full_path,)
		elif operation.kind == CHANGE_OP_RENAME:
			existing, new = target.full_path, (target.full_new_path,)
		else:
			existing, new = target.full_path, ()
		if (existing is not None and file_writer.sha256_of(existing) != operation.base_hash) or any(
			os.path.lexists(full) for full in new
		):
			raise _Stop(CHANGE_STATUS_STALE, prefix + TARGET_CHANGED)
		paths.extend((prefix, full, full in new) for full in (existing, *new) if full is not None)
	old_head = None
	for prefix, full, new_file in paths:
		state = source.read_git_state(full, new_file=new_file, limit_s=_git_limit(deadline))
		if state.refusal:
			raise _Stop(CHANGE_STATUS_FAILED, prefix + state.refusal)
		if state.branch != proposal.target_branch:
			raise _Stop(CHANGE_STATUS_STALE, GIT_BRANCH_CHANGED)
		if old_head is not None and state.head != old_head:
			raise _Stop(CHANGE_STATUS_FAILED, prefix + source.GIT_ERROR)
		old_head = state.head
	return old_head


class _ItemRefused(Exception):
	"""A read-back hash other than `after_hash`, or a `git add` that did not go through (design 4.2 step 6)."""


def _write_block(proposal, check: change_guard.BlockCheck, old_head: str):
	"""Design 4.2 step 6: every item by `idx` through `file_writer`, then `git_add_new` one path at a time for
	each created file and rename target, with the give-back log kept in memory.

	An error at item k, a wrong read-back hash or a failed `git add` gives everything back in reverse and
	ends `Lỗi` with `BLOCK_WRITE_FAILED` naming item k, or `GIT_RESTORE_FAILED` when the give-back did not
	hold. Returns the give-back (True when it held) for a later step that has to undo the writes, and the
	full paths of the folders `make_parents` made, in the order they were made.
	"""
	app_dir = os.path.join(source.get_source_root(), check.app)
	steps, staged, created = [], [], []

	def give_back(expected_head: str = old_head) -> bool:
		return _give_back_block(proposal, app_dir, expected_head, steps, staged, created)

	number = 0
	try:
		for target in check.targets:
			number += 1
			_write_item(target, app_dir, steps, created)
		number = 0
		for target in check.targets:
			number += 1
			for full in _staged_paths(target):
				rel = os.path.relpath(full, app_dir)
				if _failed(process_runner.git_add_new(app_dir, rel, source.GIT_TIMEOUT_S)):
					raise _ItemRefused(rel)
				staged.append(rel)
	except Exception as exc:
		frappe.log_error(
			TITLE_CHANGE_FAILED,
			f"proposal={proposal.name} action=apply item={number} error={type(exc).__name__}",
		)
		reason = BLOCK_WRITE_FAILED.format(number=number, path=check.targets[number - 1].op.path)
		raise _Stop(CHANGE_STATUS_FAILED, reason if give_back() else GIT_RESTORE_FAILED) from exc
	return give_back, created


def _commit_ends(target) -> tuple[tuple[str, bytes | None], ...]:
	"""`(full path, bytes in the commit)` of each path an item puts in the block commit (design 4.2 step 7):
	the `after` bytes for an edit, a created file and a rename target, `None` for a deletion and a rename
	source."""
	operation = target.op
	if operation.kind == CHANGE_OP_DELETE:
		return ((target.full_path, None),)
	after = operation.after.encode("utf-8")
	if operation.kind == CHANGE_OP_RENAME:
		return ((target.full_path, None), (target.full_new_path, after))
	return ((target.full_path, after),)


def _commit_block(
	proposal, check: change_guard.BlockCheck, old_head: str, actor: str, deadline: float
) -> None:
	"""Design 4.2 steps 6 to 10 for a block with items: write every item, one `commit --only` of every path
	(both ends of a rename), the post-check, the git fields recorded and committed, then the commands.

	A commit that fails with HEAD unchanged gives every item back as step 6; once the bot commit exists
	nothing is given back (design-addendum-3 QĐ-B2). Log rows carry `{"head", "files"}` before and
	`{"commit", "branch", "files"}` after (design 6 "Quan sát").
	"""
	give_back, created = _write_block(proposal, check, old_head)
	source_root = source.get_source_root()
	repo = os.path.join(source_root, check.app)
	ends = {}
	before_files = {}
	for target in check.targets:
		if target.op.kind != CHANGE_OP_CREATE:
			before_files[os.path.relpath(target.full_path, repo)] = target.op.base_hash
		for full, blob in _commit_ends(target):
			ends[os.path.relpath(full, repo)] = (full, blob)

	def record(commit, branch):
		after_paths = {rel: full for rel, (full, _blob) in ends.items()}
		return _commit_record("apply_commit_sha", before_files, after_paths, old_head, commit, branch)

	def given_back(reason: str, expected_head: str):
		held = give_back(expected_head)
		raise _Stop(
			CHANGE_STATUS_FAILED, reason if held else GIT_RESTORE_FAILED, before=record(None, None)["before"]
		)

	committed = False
	summary = None
	try:
		subject, body = _apply_message(proposal, block.operations_of(proposal), _person(actor))
		result = process_runner.git_commit_only(
			repo, tuple(sorted(ends)), subject, body, _git_limit(deadline)
		)
		if _failed(result):
			summary = _commit_landed(
				repo, old_head, lambda head: given_back(_commit_failed_reason(result), head)
			)
		committed = True
		blobs = {rel: blob for rel, (_full, blob) in ends.items()}
		summary = _postcheck(repo, old_head, proposal.target_branch, blobs, summary, record)
		values = record(summary.commit, summary.branch)
		# The upstream is read again after the commit, so the count already holds the bot commit.
		state = source.read_git_state(
			check.targets[0].full_path, new_file=False, limit_s=_git_limit(deadline)
		)
		if state.refusal:
			raise _Stop(CHANGE_STATUS_FAILED, state.refusal, **values)
		transitions.record_commit(
			proposal.name,
			CHANGE_STATUS_APPLYING,
			fields={
				**values["fields"],
				"applied_branch": summary.branch,
				"applied_ahead_count": state.ahead_count,
				"created_dirs": [os.path.relpath(folder, source_root) for folder in created],
			},
		)
		frappe.db.commit()
		_run_block_commands(proposal, actor, deadline, before=values["before"], after=values["after"])
	except _Stop:
		raise
	except Exception as exc:
		if committed:
			_fail_after_commit(proposal, ACTION_APPLY, repo, old_head, summary, exc, record)
		_give_back_after_crash(proposal, repo, old_head, give_back)
		raise


def _staged_paths(target) -> tuple[str, ...]:
	"""The paths of an item that `git add` stages before the commit: a created file, a rename target."""
	if target.op.kind == CHANGE_OP_CREATE:
		return (target.full_path,)
	if target.op.kind == CHANGE_OP_RENAME:
		return (target.full_new_path,)
	return ()


def _write_item(target, app_dir: str, steps: list, created: list) -> None:
	"""One row of the design 4.2 step 6 table. Each step done is logged in `steps` as its give-back
	`(full, before, new_file, base_hash)`: `before` written back, or the file removed when `before` is None;
	the folders `make_parents` made go to `created`."""
	operation = target.op
	if operation.kind == CHANGE_OP_DELETE:
		file_writer.remove_file(target.full_path)
		steps.append((target.full_path, operation.before, True, operation.base_hash))
		return
	if operation.kind == CHANGE_OP_EDIT:
		written = file_writer.write_atomic(target.full_path, operation.after, new_file=False)
		steps.append((target.full_path, operation.before, False, operation.base_hash))
	else:
		full = target.full_path if operation.kind == CHANGE_OP_CREATE else target.full_new_path
		created.extend(file_writer.make_parents(full, app_dir))
		written = file_writer.write_atomic(full, operation.after, new_file=True)
		steps.append((full, None, True, None))
	if written != operation.after_hash:
		raise _ItemRefused(WRITE_MISMATCH)
	if operation.kind == CHANGE_OP_RENAME:
		file_writer.remove_file(target.full_path)
		steps.append((target.full_path, operation.before, True, operation.base_hash))


def _give_back_block(proposal, app_dir: str, expected_head: str, steps, staged, created) -> bool:
	"""Design 4.2 step 6 give-back in reverse: every file back (`before` with its read-back hash, or the file
	created removed), every staged path unstaged, the folders made removed. True when every step held, every
	file written back is clean in git and HEAD is `expected_head` (`old_head`, or a person's commit that
	`_commit_landed` found); a step that fails does not stop the rest.
	"""
	held = True
	for full, before, new_file, base_hash in reversed(steps):
		try:
			if before is None:
				file_writer.remove_file(full)
				held = not os.path.lexists(full) and held
			else:
				held = file_writer.write_atomic(full, before, new_file=new_file) == base_hash and held
		except Exception as exc:
			held = _give_back_broke(proposal, exc)
	for rel in reversed(staged):
		try:
			held = not _failed(process_runner.git_unstage_new(app_dir, rel, source.GIT_TIMEOUT_S)) and held
		except Exception as exc:
			held = _give_back_broke(proposal, exc)
	try:
		held = set(file_writer.remove_empty_dirs(list(created))) == set(created) and held
		held = source.git_head(app_dir) == expected_head and held
		for full, before, _new_file, _base_hash in steps:
			if before is not None:
				held = source.read_git_state(full, new_file=False).refusal is None and held
	except Exception as exc:
		held = _give_back_broke(proposal, exc)
	return held


def _give_back_broke(proposal, exc: Exception) -> bool:
	"""A give-back step that broke leaves the repo state unknown, which is what `GIT_RESTORE_FAILED` says."""
	frappe.log_error(
		TITLE_CHANGE_FAILED, f"proposal={proposal.name} action=give_back error={type(exc).__name__}"
	)
	return False


def _failed(result) -> bool:
	return result.timed_out or result.exit_code != 0


def _git_short_line(output: str) -> str:
	"""The last non-empty line of `output`, cleaned then cut to `GIT_SHORT_REASON_MAX_CHARS` (addendum 4 QĐ-D1).

	Control characters become spaces and whitespace collapses; a word holding `/` `\\` `@` `=` `~` or a
	key-like run becomes `GIT_MASKED_WORD`; the cut comes after the masking. Nothing left → "".
	"""
	# Lines end at `\n` only: a `\r` (git progress) is a control character, made a space below.
	lines = [line for line in (output or "").split("\n") if line.strip()]
	if not lines:
		return ""
	text = "".join(" " if unicodedata.category(char) == "Cc" else char for char in lines[-1])
	words = [
		GIT_MASKED_WORD if any(char in word for char in "/\\@=~") or GIT_KEY_LIKE.search(word) else word
		for word in text.split()
	]
	return " ".join(words)[:GIT_SHORT_REASON_MAX_CHARS]


def _commit_failed_reason(result) -> str:
	"""`GIT_COMMIT_FAILED`, ` (quá thời gian)` on a timeout, then the cleaned last git output line (design 3.5)."""
	reason = GIT_COMMIT_FAILED + (GIT_COMMIT_TIMED_OUT_SUFFIX if result.timed_out else "")
	short = _git_short_line(result.output)
	return f"{reason}: {short}" if short else reason


def _git_limit(deadline: float) -> int:
	"""`limit_s` of a git write: at most `GIT_TIMEOUT_S`, cut by the job deadline, never below 1 (design 3.5)."""
	return min(source.GIT_TIMEOUT_S, max(1, int(deadline - time.monotonic())))


def _person(user: str) -> str:
	return change_text.safe_person_name(get_fullname(user))


def _commit_record(
	field: str, before_files: dict, after_paths: dict, old_head: str, commit: str | None, branch: str | None
) -> dict:
	"""`fields`, `before` and `after` of a `finish` after the commit ran (design 6 "Quan sát", ADR-040 QĐ 2).

	`field` is `apply_commit_sha` or `undo_commit_sha`; `before_files` maps a path in the repo to its sha256
	before the job, `after_paths` maps a path in the repo to its full path, hashed now (`None`: not on disk).
	Without a commit sha, neither `fields` nor `after` carries one.
	"""
	after = {}
	fields = {}
	if commit:
		fields[field] = commit
		after["commit"] = commit
	after["branch"] = branch
	after["files"] = {rel: file_writer.sha256_of(full) for rel, full in after_paths.items()}
	return {"fields": fields, "before": {"head": old_head, "files": before_files}, "after": after}


def _apply_record(operation, state, full_path: str, commit: str | None, branch: str | None) -> dict:
	rel = state.rel_in_repo
	return _commit_record(
		"apply_commit_sha", {rel: operation.base_hash}, {rel: full_path}, state.head, commit, branch
	)


def _undo_record(proposal, state, full_path: str, commit: str | None, branch: str | None) -> dict:
	rel = state.rel_in_repo
	return _commit_record(
		"undo_commit_sha", {rel: proposal.after_hash}, {rel: full_path}, state.head, commit, branch
	)


def _apply_postcheck(proposal, operation, state, full_path: str, summary=None):
	"""Design 4.3 step 3.5 (ADR-022 decision 1 step 5); returns the `CommitSummary` of the bot commit."""
	return _postcheck(
		state.repo_root,
		state.head,
		proposal.target_branch,
		{state.rel_in_repo: operation.after.encode("utf-8")},
		summary,
		lambda commit, branch: _apply_record(operation, state, full_path, commit, branch),
	)


def _postcheck(repo: str, old_head: str, branch: str, blobs: dict, summary, record):
	"""The post-check of design 4.2 step 7 (4.4 step 6 for undo); returns the `CommitSummary` of the bot commit.

	The commit must have one parent with `old_head` as its ancestor, exactly the paths of `blobs`, `branch`,
	and for each path its `blobs` bytes (`None`: not in the tree). The bot commit exists (the commit command
	exited 0, or HEAD moved to a bot commit whose `summary` is given), so no file is given back and history
	is never rewritten (design-addendum-3 QĐ-B2 item 1): a check that fails or cannot be read ends the job as
	`Lỗi` `GIT_COMMIT_MISMATCH` with `record(commit, branch)`, keeping the commit sha when it is known.
	"""
	try:
		if summary is None:
			summary = source.git_commit_summary(repo)
		matches = (
			len(summary.parents) == 1
			and source.git_is_ancestor(repo, old_head, summary.parents[0]) is True
			and set(summary.paths) == set(blobs)
			and summary.branch == branch
			and all(source.git_blob(repo, summary.commit, rel) == blob for rel, blob in blobs.items())
		)
	except RuntimeError:
		# git could not be read: the check is not passed (QĐ-B2 item 1), the reason below says so.
		matches = False
	if matches:
		return summary
	if summary is not None:
		commit, branch = summary.commit, summary.branch
	else:
		head = source.git_head(repo)
		commit, branch = (head if head not in (None, old_head) else None), None
	raise _Stop(CHANGE_STATUS_FAILED, GIT_COMMIT_MISMATCH, **record(commit, branch))


def _apply_code(proposal, target, actor: str, deadline: float) -> None:
	"""Design 4.3 step 4.3 for the one file item `target` that passed `_recheck_block`: file hash, git
	pre-read, write, commit, post-check, done."""
	operation = target.op
	new_file = operation.kind == CHANGE_OP_CREATE
	full = target.full_path
	# D-19: the file hash first, git after; a stale target never reaches git.
	on_disk = file_writer.sha256_of(full)
	if new_file and (on_disk is not None or os.path.lexists(full)):
		raise _Stop(CHANGE_STATUS_STALE, TARGET_CHANGED)
	if not new_file and on_disk != operation.base_hash:
		raise _Stop(CHANGE_STATUS_STALE, TARGET_CHANGED)
	# Git pre-check (design 4.3 step 4.3 item 2): a git refusal is `Lỗi` (AC-18, ADR-022 decision 7); only
	# a changed branch is `Hết hiệu lực` (spec D-1, ADR-022 decision 6). A held `index.lock` is refused at
	# once and never removed; `limit_s` bounds every git read by the job deadline (NFR-3).
	state = source.read_git_state(full, new_file=new_file, limit_s=_git_limit(deadline))
	if state.refusal:
		raise _Stop(CHANGE_STATUS_FAILED, state.refusal)
	if state.branch != proposal.target_branch:
		raise _Stop(CHANGE_STATUS_STALE, GIT_BRANCH_CHANGED)
	repo, rel, old_head = state.repo_root, state.rel_in_repo, state.head
	added = committed = False
	summary = None

	def restore() -> bool:
		"""Design 4.3 step 3.6: `content_before` back (read-back hash = `base_hash`), or the new file removed
		and unstaged when `git add` went through."""
		if new_file:
			file_writer.remove_file(full)
			return not added or not _failed(process_runner.git_unstage_new(repo, rel, source.GIT_TIMEOUT_S))
		return file_writer.write_atomic(full, operation.before, new_file=False) == operation.base_hash

	def give_back(reason: str, expected_head: str):
		"""Design 4.3 step 3.6, then `Lỗi` with `reason`, or `GIT_RESTORE_FAILED` when the repo is not as before."""
		if not _give_back(proposal, full, repo, restore, new_file=new_file, expected_head=expected_head):
			reason = GIT_RESTORE_FAILED
		raise _Stop(CHANGE_STATUS_FAILED, reason)

	written = file_writer.write_atomic(full, operation.after, new_file=new_file)
	try:
		if written != operation.after_hash:
			give_back(WRITE_MISMATCH, old_head)
		if new_file:
			result = process_runner.git_add_new(repo, rel, source.GIT_TIMEOUT_S)
			if _failed(result):
				give_back(_commit_failed_reason(result), old_head)
			added = True
		subject, body = _apply_message(proposal, (operation,), _person(actor))
		result = process_runner.git_commit_only(repo, (rel,), subject, body, _git_limit(deadline))
		if _failed(result):
			summary = _commit_landed(
				repo, old_head, lambda head: give_back(_commit_failed_reason(result), head)
			)
		committed = True
		summary = _apply_postcheck(proposal, operation, state, full, summary)
		record = _apply_record(operation, state, full, summary.commit, summary.branch)
		transitions.finish(
			proposal.name,
			CHANGE_STATUS_APPLYING,
			CHANGE_STATUS_APPLIED,
			step="apply",
			actor=actor,
			fields={
				**record["fields"],
				"applied_branch": summary.branch,
				"applied_ahead_count": state.ahead_count + 1 if state.upstream_ref else 0,
			},
			before=record["before"],
			after=record["after"],
		)
	except _Stop:
		raise
	except Exception as exc:
		# Design-addendum-3 QĐ-B2 item 4: an unexpected error gives the file back only while no bot commit is
		# known, and only once HEAD is proven unchanged (D-17).
		if committed:
			_fail_after_commit(
				proposal,
				ACTION_APPLY,
				repo,
				old_head,
				summary,
				exc,
				lambda commit, branch: _apply_record(operation, state, full, commit, branch),
			)
		_give_back_after_crash(
			proposal,
			repo,
			old_head,
			lambda: _give_back(proposal, full, repo, restore, new_file=new_file, expected_head=old_head),
		)
		raise


def _give_back(proposal, full: str, repo: str, restore, *, new_file: bool, expected_head: str) -> bool:
	"""Design 4.3 step 3.6 (4.4 step 6 for undo); True when the file, the index entry of the target and HEAD
	are as before.

	`restore()` puts the file back and is True when its read-back hash (or the removal) holds; HEAD must
	still be `expected_head` and git must accept the target (`new_file`: as git sees the target then).
	"""
	try:
		return (
			restore()
			and source.git_head(repo) == expected_head
			and source.read_git_state(full, new_file=new_file).refusal is None
		)
	except Exception as exc:
		# The give-back itself broke: the repo state is unknown, which is what `GIT_RESTORE_FAILED` says.
		frappe.log_error(
			TITLE_CHANGE_FAILED, f"proposal={proposal.name} action=give_back error={type(exc).__name__}"
		)
		return False


def _commit_landed(repo: str, old_head: str, give_back):
	"""Design 4.3 step 3.4 after a failed or timed-out commit; returns the `CommitSummary` of a bot commit.

	HEAD unchanged → `give_back(old_head)`; HEAD moved to a person's commit → `give_back(head_now)`; HEAD
	unreadable, or moved and its summary unreadable → `Lỗi` `GIT_ERROR` without giving back (QĐ-B2 item 2).
	"""
	head_now = source.git_head(repo)
	if head_now is None:
		raise _Stop(CHANGE_STATUS_FAILED, source.GIT_ERROR)
	if head_now == old_head:
		give_back(old_head)
	try:
		summary = source.git_commit_summary(repo)
	except RuntimeError:
		raise _Stop(CHANGE_STATUS_FAILED, source.GIT_ERROR) from None
	if summary.author_email != BOT_GIT_EMAIL:
		give_back(head_now)
	return summary


def _fail_after_commit(proposal, action: str, repo: str, old_head: str, summary, exc: Exception, record):
	"""QĐ-B2 items 1 and 4: the bot commit exists, so the file stays; `Lỗi` with the class name, keeping the
	commit sha when known (`summary`, else a HEAD that moved off `old_head`) with its QĐ-B5 log values from
	`record(commit, branch)`."""
	frappe.db.rollback()
	frappe.log_error(
		TITLE_CHANGE_FAILED, f"proposal={proposal.name} action={action} error={type(exc).__name__}"
	)
	if summary is not None:
		commit, branch = summary.commit, summary.branch
	else:
		head = source.git_head(repo)
		commit, branch = (head if head not in (None, old_head) else None), None
	raise _Stop(CHANGE_STATUS_FAILED, type(exc).__name__, **record(commit, branch)) from exc


def _give_back_after_crash(proposal, repo: str, old_head: str, give_back):
	"""QĐ-B2 item 4 with no bot commit known: `give_back()` only when HEAD is still `old_head` (D-17).

	The caller re-raises the original error, which ends the job as `Lỗi` with its class name; a give-back
	that was skipped or did not hold is recorded in the error log so a person checks the repo.
	"""
	try:
		restored = source.git_head(repo) == old_head and give_back()
	except Exception as exc:
		# Never hide the first error behind one from giving back; record this one and go on.
		frappe.log_error(
			TITLE_CHANGE_FAILED, f"proposal={proposal.name} action=give_back error={type(exc).__name__}"
		)
		return
	if not restored:
		frappe.log_error(TITLE_CHANGE_FAILED, f"proposal={proposal.name} action=give_back restored=False")


def _undo_code(proposal, actor: str, allowed_apps, deadline: float) -> None:
	"""Design 4.4 steps 3 to 7: file hash, git pre-read, write back, one undo commit, post-check, done."""
	new_file = bool(proposal.is_new_file)
	guard = change_guard.check_write_path(proposal.file_path, allowed_apps, new_file=False, read_git=False)
	if guard.reason:
		raise _Stop(CHANGE_STATUS_FAILED, guard.reason)
	full = guard.full_path
	if file_writer.sha256_of(full) != proposal.after_hash:
		raise _Stop(CHANGE_STATUS_FAILED, FILE_CHANGED_AFTER_APPLY)
	# Git pre-check (design 4.4 step 4): a git refusal is `Lỗi`. No "same branch" check: the undo commits on
	# the branch checked out now, only when the apply commit is in its history (ADR-022 decision 6).
	state = source.read_git_state(full, new_file=False, limit_s=_git_limit(deadline))
	if state.refusal:
		raise _Stop(CHANGE_STATUS_FAILED, state.refusal)
	repo, rel, old_head = state.repo_root, state.rel_in_repo, state.head
	in_history = source.git_is_ancestor(repo, str(proposal.apply_commit_sha or ""), old_head)
	if in_history is None:
		raise _Stop(CHANGE_STATUS_FAILED, source.GIT_ERROR)
	if not in_history:
		raise _Stop(CHANGE_STATUS_FAILED, GIT_NOT_ANCESTOR)
	committed = False
	summary = None

	def restore() -> bool:
		"""Design 4.4 step 6: the applied bytes back (a new file is created again), read-back hash = `after_hash`."""
		return (
			file_writer.write_atomic(full, proposal.content_after, new_file=new_file) == proposal.after_hash
		)

	def give_back(reason: str, expected_head: str):
		"""Design 4.4 step 6, then `Lỗi` with `reason`, or `GIT_RESTORE_FAILED` when the repo is not as before.

		The target is back in the tree of HEAD (the apply commit), so git checks it as a changed file."""
		if not _give_back(proposal, full, repo, restore, new_file=False, expected_head=expected_head):
			reason = GIT_RESTORE_FAILED
		raise _Stop(CHANGE_STATUS_FAILED, reason)

	if new_file:
		file_writer.remove_file(full)
		if os.path.lexists(full):
			raise _Stop(CHANGE_STATUS_FAILED, WRITE_MISMATCH)
	elif file_writer.write_atomic(full, proposal.content_before, new_file=False) != proposal.base_hash:
		give_back(WRITE_MISMATCH, old_head)
	try:
		subject, body = change_text.undo_message(
			proposal.name,
			str(proposal.ticket or ""),
			proposal.file_path,
			str(proposal.apply_commit_sha or ""),
			_person(actor),
		)
		result = process_runner.git_commit_only(repo, (rel,), subject, body, _git_limit(deadline))
		if _failed(result):
			# Design 4.4 step 6 follows 4.3 step 3.4 (D-17, design-addendum-3 QĐ-B2 items 2 and 3).
			summary = _commit_landed(
				repo, old_head, lambda head: give_back(_commit_failed_reason(result), head)
			)
		committed = True
		# D-18: the undo commit of a new file has the path deleted from the tree.
		restored = None if new_file else (proposal.content_before or "").encode("utf-8")
		summary = _postcheck(
			repo,
			old_head,
			state.branch,
			{rel: restored},
			summary,
			lambda commit, branch: _undo_record(proposal, state, full, commit, branch),
		)
		record = _undo_record(proposal, state, full, summary.commit, summary.branch)
		transitions.finish(
			proposal.name,
			CHANGE_STATUS_UNDOING,
			CHANGE_STATUS_UNDONE,
			step="undo",
			actor=actor,
			fields=record["fields"],
			before=record["before"],
			after=record["after"],
		)
	except _Stop:
		raise
	except Exception as exc:
		# Design-addendum-3 QĐ-B2 item 4 on the undo side, as in `_apply_code`.
		if committed:
			_fail_after_commit(
				proposal,
				ACTION_UNDO,
				repo,
				old_head,
				summary,
				exc,
				lambda commit, branch: _undo_record(proposal, state, full, commit, branch),
			)
		_give_back_after_crash(
			proposal,
			repo,
			old_head,
			lambda: _give_back(proposal, full, repo, restore, new_file=False, expected_head=old_head),
		)
		raise


def _apply_command(proposal, actor: str, deadline: float) -> None:
	"""Design 4.3 step 4: one bench run with the job's remaining budget; no git call (ADR-022 QĐ 1)."""
	args = json.loads(proposal.command_args)
	limit = int(deadline - time.monotonic())
	if limit < 1:
		raise _Stop(CHANGE_STATUS_FAILED, COMMAND_OUT_OF_TIME, _NOT_RUN)
	result = process_runner.run_bench(args, limit)
	failure = _command_failure(result)
	if failure is not None:
		raise _Stop(CHANGE_STATUS_FAILED, failure, result)
	transitions.finish(
		proposal.name,
		CHANGE_STATUS_APPLYING,
		CHANGE_STATUS_APPLIED,
		step="apply",
		actor=actor,
		result=result,
	)


def _command_failure(result) -> str | None:
	"""Design 4.3 step 4, in its order: timed out, bench not found, non-zero exit; `None` when it passed."""
	if result.timed_out:
		return COMMAND_OUT_OF_TIME
	if result.not_found:
		return COMMAND_NOT_FOUND
	if result.exit_code != 0:
		return COMMAND_FAILED.format(result.exit_code)
	return None


def _commands_to_run(proposal) -> list[list[str]]:
	"""The stored commands in order, without the `restart` that ends the list (design 4.2 steps 9, 11)."""
	commands = block.commands_of(proposal)
	if commands and commands[-1] == [change_guard.RESTART_COMMAND]:
		return commands[:-1]
	return commands


def _command_entry(args: list[str], result) -> dict:
	"""One element of `command_results` (plan "Shared constraints")."""
	return {
		"args": args,
		"exit_code": result.exit_code,
		"duration_ms": result.duration_ms,
		"timed_out": result.timed_out,
		"output": result.output,
	}


def _run_block_commands(proposal, actor: str, deadline: float, *, before=None, after=None) -> None:
	"""Design 4.2 steps 9 and 10: the block's commands in stored order, each with what is left of the job's
	budget (NFR-3), then `Đã áp dụng` with `command_results`.

	Under 1 s left, command j is not run (recorded as timed out, no exit code); command j failing or
	timing out stops the rest: `Lỗi` with `lệnh j (bench …): <reason>`, nothing given back (A-33). The
	scalar result fields are those of the last command run. No command → `Đã áp dụng` with the commit's
	`before`/`after` only. `restart` is not run here.
	"""
	commands = _commands_to_run(proposal)
	if not commands:
		transitions.finish(
			proposal.name,
			CHANGE_STATUS_APPLYING,
			CHANGE_STATUS_APPLIED,
			step="apply",
			actor=actor,
			before=before,
			after=after,
		)
		return
	results = []
	last = None
	for number, args in enumerate(commands, start=1):
		prefix = COMMAND_PREFIX.format(number=number, command=" ".join(args))
		limit = int(deadline - time.monotonic())
		if limit < 1:
			results.append(_command_entry(args, _NOT_RUN))
			raise _Stop(
				CHANGE_STATUS_FAILED,
				prefix + COMMAND_OUT_OF_TIME,
				last,
				before=before,
				command_results=results,
			)
		last = process_runner.run_bench(args, limit)
		results.append(_command_entry(args, last))
		failure = _command_failure(last)
		if failure is not None:
			raise _Stop(CHANGE_STATUS_FAILED, prefix + failure, last, before=before, command_results=results)
	transitions.finish(
		proposal.name,
		CHANGE_STATUS_APPLYING,
		CHANGE_STATUS_APPLIED,
		step="apply",
		actor=actor,
		result=last,
		before=before,
		command_results=results,
	)
