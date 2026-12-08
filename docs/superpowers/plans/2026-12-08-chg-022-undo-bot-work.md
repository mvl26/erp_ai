# CHG-022 Undo Bot Work Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A person who may order the bot clicks "Gỡ" next to "Chưa đạt", sees what will be undone, clicks "Gỡ và làm lại": the records the bot created are deleted, the records it changed get their old values back, and the bot proposes another way that waits for "Cho bot làm".

**Architecture:** A new module `erp_ai/agent/undo_work.py` reads the ticket's `ERP AI Log` rows and computes the undo list (`plan`) and carries it out (`run`), writing one `bot_action` row. Two panel methods (`undo_preview`, `undo_work`) expose it; the second writes the person's "Gỡ và làm lại" message, which starts a run that the runner marks `redo_run`: no write tool, a task block asking for a different way with `approval_steps`.

**Tech Stack:** Frappe (Python), Helpdesk, the panel's HD Form Script (`erp_ai/public/js/agent_status_indicator.js`).

**Spec:** `docs/superpowers/specs/2026-12-08-undo-bot-work-design.md`

## Global Constraints

- **Start only after CHG-021 is complete on develop** (its plan `docs/superpowers/plans/2026-12-08-chg-021-no-bot-comments.md`, Task 8 committed). CHG-021 Task 6 adds `messages.button_message(shaped)`; every "tin mang nút" below means the message `button_message` returns and the `actions` `last_message_actions` gives it.
- Another session may share the checkout: commit only your own paths (`git commit -m … -- <paths>`); never `git add -A`, never stash or reset others' changes.
- Every new or changed behaviour gets a failing test first (CLAUDE.md rule 2); no skip or xfail (rule 3).
- Tests: from the bench root, `flock apps/erp_ai/.team/miyano-site.lock bench --site miyano run-tests --module <dotted module>`. Judge by the output: an `OK` line and no `FAILED`/`ERROR` line (run-tests exits 0 on failures).
- Commit after each task, message ending `(CHG-022)` and the line `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. No push, no prod.
- Message content is plain text; the panel renders with `textContent`, never `innerHTML`.
- The undo tool name in log entries is `undo_bot_work`. Only `entry_type = reason` rows are the bot's work; only `entry_type = bot_action` rows with `undo_bot_work` entries are undos.
- Fixed copy (Vietnamese, exact):
  - Item labels: `Xóa {doctype} {name}`; `Trả lại {doctype} {name}: {field labels joined ", "}`; kept record `{doctype} {name}`; kept method call `Hàm {method}`; kept proposal `Đề xuất {name}`.
  - Keep reasons: `đã submit`, `người đã sửa sau bot`, `gỡ tay`, `thiếu giá trị cũ`, `không rõ bản ghi`, `bot đã xóa, khôi phục tay từ Deleted Document`, `gọi hàm, không biết đã đổi gì`, `dùng nút trên thẻ đề xuất`, `không hoàn tác được`.
  - `prompts.UNDO_REDO_TEXT = "Gỡ và làm lại: tôi đã gỡ việc bot làm, bot đề xuất hướng khác."`; item lines `- Đã gỡ: {label}`, `- Giữ lại: {label} ({reason})`, `- Gỡ lỗi: {label} ({reason})`; at most `REDO_LINES_MAX = 30` item lines, then `- … và {n} việc khác`.
  - Panel errors: `UNDO_DENIED = "Chỉ người có vai trò ERP AI Instructor hoặc người được giao phiếu được gỡ việc của bot."`, `UNDO_STALE = "Việc của bot đã đổi, bấm Gỡ để xem lại."`, `UNDO_NOTHING = "Không còn việc nào của bot gỡ được trên phiếu này."`, `UNDO_BUSY = "Bot đang làm trên phiếu này; bấm Gỡ lại khi bot xong."`, `UNDO_ALL_FAILED = "Không gỡ được việc nào: {reasons}"`, agent account `"Tài khoản agent không được gỡ việc của bot."`.
  - Panel texts: `Gỡ`, `Gỡ và làm lại`, `Thôi`, `Bot sẽ gỡ:`, `Giữ lại:`, `Bản ghi bị xóa vẫn còn trong Deleted Document.`, `Không gỡ được; hãy thử lại.`

## Review Focus

- A record a person edited after the bot (a Task whose status they changed, a field they retyped) must stay as the person left it: listed under "Giữ lại", never deleted or overwritten (Task 1 tests both kinds).
- What is undone is exactly what the person saw: a bot run or a second click between preview and confirm makes the token stale and nothing is undone (Task 5 tests a new log row and a double click).
- One item that fails (a Task another record links to) must not stop or roll back the others (Task 2).
- The run the redo message starts must not write, even with "Toàn quyền" on: the new way waits for "Cho bot làm" (Task 4).
- "Gỡ" must show where it is needed most: under "còn N Task đang mở" (`blocked`), and undoing those Tasks lets the ticket be closed again later (Task 3).

---

### Task 1: The undo list (`undo_work.plan`)

**Files:**
- Create: `erp_ai/agent/undo_work.py`
- Modify: `erp_ai/agent/tools/site_api.py` (rename `_snapshot` to public `snapshot`, update its callers)
- Test: `erp_ai/agent/test_undo_work.py` (create)

**Interfaces:**
- Produces: `undo_work.TOOL_UNDO = "undo_bot_work"`.
- Produces: `undo_work.plan(ticket: str) -> dict` → `{"undo": list[Item], "keep": list[Item], "token": str}`; `Item = {"doctype": str, "name": str, "kind": "delete" | "restore" | "", "label": str, "reason": str (keep only), "fields": dict (restore only: fieldname → value before), "after": dict (restore only)}`. `undo` is ordered newest bot write first.
- Produces: `site_api.snapshot(doc, fields) -> dict` (the former `_snapshot`).

- [ ] **Step 1: Write the failing tests** in `test_undo_work.py`, class `TestPlan(FrappeTestCase)` (rollback cleanup, Administrator, `make_ticket`). Helper `_reason_row(ticket, entries, before=None, after=None)` writes a `reason` row through `erp_ai.test_utils.make_log_entry(entry_type="reason", trigger="comment_mention", ticket=…, actions=[run_log.action_entry(...)], value_before=…, value_after=…)`; records are real ToDo / Note rows inserted with `owner`/`modified_by` set to `AGENT_USER` via `frappe.db.set_value(..., update_modified=False)`.
  - `test_created_record_is_deleted`: an `api_create_record` ToDo entry → `undo == [{"kind": "delete", "label": "Xóa ToDo <name>", …}]`.
  - `test_create_task_entry_is_deleted`: a `create_task` Task entry → one `delete` item.
  - `test_changed_record_gets_the_value_before_the_first_bot_change`: two `api_update_record` rows on one Note (`title` "A"→"B", then "B"→"C", snapshots under `api_update_record#1`), current title "C" → one `restore` item, `fields == {"title": "A"}`, label `Trả lại Note <name>: Title`.
  - `test_created_then_changed_is_one_delete`.
  - `test_person_edit_after_the_bot_is_kept`: created record with `modified_by` a person → keep, reason `người đã sửa sau bot`; changed record whose current value differs from the last bot `after` → keep, same reason.
  - `test_submitted_deleted_and_method_calls_are_kept`: `docstatus = 1` → `đã submit`; `api_delete_record` → `bot đã xóa, khôi phục tay từ Deleted Document`; `api_submit_record` → `đã submit`; `api_call_method` (doctype `Method`, name the method) → label `Hàm <method>`, reason `gọi hàm, không biết đã đổi gì`.
  - `test_gone_record_is_not_listed`; `test_doctype_record_is_kept_to_undo_by_hand` (reason `gỡ tay`); `test_missing_snapshot_is_kept` (`thiếu giá trị cũ`).
  - `test_snapshot_key_offset_still_matches`: a row whose `actions` starts with a `post_comment` entry before the update entry while its snapshot key is `api_update_record#1` → still one correct `restore` item; two update entries for different records in one row pair with `#1` and `#2` in order.
  - `test_writes_before_an_undo_are_skipped`: a `bot_action` row with an ok `undo_bot_work` entry for the record, written after the bot's row → record not listed; a bot write after that undo → listed again.
  - `test_failed_entries_and_ticket_fields_are_ignored`: `ok: False` entries, `set_classification` / `set_resolution_hint` on the ticket → nothing.
  - `test_open_and_applied_proposals_are_kept`: a pending code proposal → keep `Đề xuất <name>` / `dùng nút trên thẻ đề xuất`; an applied bench command → `không hoàn tác được`; rejected or undone proposals → not listed.
  - `test_newest_first_and_token_changes_with_the_list`.
- [ ] **Step 2: Run** `erp_ai.agent.test_undo_work`; expect FAIL (module not found).
- [ ] **Step 3: Implement** `plan` in `undo_work.py`, reading only through `frappe.get_all` on `LOG_DOCTYPE` / `PROPOSAL_DOCTYPE` and `frappe.get_doc` on the records. Pairing of a row's entries to its snapshots:

```python
# In one reason row: the ok entries of a generic write tool, in order, pair with the snapshot keys
# "<tool>#<n>" of that tool whose snapshot "name" is the entry's name, in n order. The key's n may not equal
# the entry's position (notices are put at the head of `actions` after numbering). Counts that differ for a
# (tool, name) → each of those entries is kept with "không rõ bản ghi".
```

  Group by `(doctype, name)` after dropping writes at or before the newest undo of that record. A create (`api_create_record`, `create_task`) makes a `delete` item; otherwise updates make one `restore` item: `fields` = per field the `before` of the earliest bot update that has it, `after` = per field the `after` of the latest; compare `after` with `site_api.snapshot(doc, fields)` minus `name`. Field labels from `frappe.get_meta(doctype).get_label(field)`. `token` = first 16 hex of `sha256` over the JSON of `[(doctype, name, kind, newest log row name)]` of `undo`.
- [ ] **Step 4: Run** `erp_ai.agent.test_undo_work`, `erp_ai.agent.tools.test_site_api`, `erp_ai.tests.test_architecture`; expect OK.
- [ ] **Step 5: Commit** `feat(undo): the list of the bot's records that can be undone on a ticket (CHG-022)`

### Task 2: Carry out the undo (`undo_work.run`)

**Files:**
- Modify: `erp_ai/agent/undo_work.py`
- Test: `erp_ai/agent/test_undo_work.py`

**Interfaces:**
- Consumes: `plan(ticket)` items (Task 1).
- Produces: `undo_work.run(ticket: str, person: str, items: list[dict]) -> {"done": list[Item], "failed": list[Item]}` (a failed item carries `reason`). Writes one `bot_action` row when `items` is not empty.

- [ ] **Step 1: Write the failing tests**, class `TestRun`:
  - `test_delete_removes_the_record_and_keeps_a_deleted_document`.
  - `test_restore_puts_back_plain_fields_and_child_tables`: a User the bot gave a role (snapshot `roles` rows) gets its old roles back; a Note gets its old title.
  - `test_one_failure_does_not_stop_the_others`: three items, the middle one's delete raises (`patch` `frappe.delete_doc` to raise `frappe.LinkExistsError` for that name) → `done` has two, `failed` has one with a short reason, the other two records are really gone.
  - `test_log_row_names_the_person_and_each_item`: one `bot_action` row, `instructor == person`, one `undo_bot_work` entry per item with `ok`, `value_before` (the values before the undo), `value_after` (restored values, None for a delete), `reason` on a failure; then `plan(ticket)` lists none of the done items.
  - `test_runs_as_the_caller_without_the_agent_account`: the deleted/restored records' `modified_by` (restore) is the caller; no `AGENT_USER` session switch.
- [ ] **Step 2: Run** `erp_ai.agent.test_undo_work`; expect FAIL.
- [ ] **Step 3: Implement** `run`: each item in savepoint `erp_ai_undo` with `registry.release_savepoint` / `registry.rollback_to_savepoint` (a commit inside, Custom Field DDL, keeps the work like `site_api._write`); delete with `frappe.delete_doc(doctype, name, ignore_permissions=True)`; restore with `doc.set(field, value)` per field then `doc.flags.ignore_permissions = True; doc.save()`. Failure reason: `strip_html(str(exc))` cut to 140 characters, else the exception class name. Log through `run_log.write_bot_action(trigger=run_log.TRIGGER_SCHEDULED_JOB, ticket=…, instructor=person, actions=[run_log.action_entry(TOOL_UNDO, …)])`, written after every item.
- [ ] **Step 4: Run** `erp_ai.agent.test_undo_work`, `erp_ai.tests.test_architecture`; expect OK.
- [ ] **Step 5: Commit** `feat(undo): undo the listed records as the person who clicked, one log row (CHG-022)`

### Task 3: The redo message and `undo_count` on the button message

**Files:**
- Modify: `erp_ai/agent/prompts.py` (`UNDO_REDO_TEXT`), `erp_ai/agent/messages.py`
- Test: `erp_ai/agent/test_messages.py`, `erp_ai/tests/test_result_confirm.py`

**Interfaces:**
- Consumes: `undo_work.plan` (Task 1), imported inside the function (messages is imported by write_ticket).
- Produces: `messages.redo_text(done: list[dict], keep: list[dict], failed: list[dict]) -> str`; `messages.add_redo_order(ticket: str, text: str) -> str` (as `add_order`); `messages.is_redo_order(ticket: str, message_name: str | None) -> bool` (first line exactly `UNDO_REDO_TEXT`, at least one following line, every following line starts with `- `).
- Produces: `last_message_actions(...)` result gains `"undo_count": int` (0 unless `actions` is `confirm` or `blocked`); `thread()` rows default `"undo_count": 0`.

- [ ] **Step 1: Write the failing tests**:
  - `test_messages.py`: `redo_text` gives the header then `- Đã gỡ:`, `- Giữ lại: … (…)`, `- Gỡ lỗi: … (…)` lines in that order; 35 items → 30 lines then `- … và 5 việc khác`; `is_redo_order` is True for `redo_text` output, False for the header alone, for `order_text(...)`, for a typed "Gỡ và làm lại" without lines, and for another ticket's message.
  - `test_result_confirm.py` (ResultCase): a guidance with done work and a bot-created ToDo in a `reason` row → the button message has `actions == "confirm"` and `undo_count == 1`; with an open Task the bot created (`create_task` entry) → `actions == "blocked"` and `undo_count == 1`; nothing the bot wrote is left → `undo_count == 0`; an `order` message → `undo_count == 0`.
- [ ] **Step 2: Run** `erp_ai.agent.test_messages`, `erp_ai.tests.test_result_confirm`; expect FAIL.
- [ ] **Step 3: Implement**; compute `undo_count = len(undo_work.plan(ticket)["undo"])` only in the `confirm` and `blocked` branches.
- [ ] **Step 4: Run** both modules and `erp_ai.tests.test_ticket_panel`; expect OK.
- [ ] **Step 5: Commit** `feat(messages): the redo message and the undo count under the bot's result (CHG-022)`

### Task 4: The redo run proposes, it does not write

**Files:**
- Modify: `erp_ai/agent/tools/registry.py` (`GrantInputs.redo_run`, `ToolContext.redo_run`, `grant_inputs`, `GRANT_TABLE`, `unrestricted_granted`, `task_approval_block`), `erp_ai/agent/runner.py` (`_redo_run`, context, `_instructor_tools`, `build_initial_message` call), `erp_ai/agent/prompts.py` (`TASK_REDO`, `build_initial_message(..., redo: bool = False)`)
- Test: `erp_ai/agent/test_runner_redo.py` (create, on `GuidanceTestBase` like `test_runner_task_approval.py`), `erp_ai/agent/tools/test_registry.py`, `erp_ai/agent/test_prompts.py`

**Interfaces:**
- Consumes: `messages.is_redo_order` (Task 3).
- Produces: `runner._redo_run(ticket_name, trigger, message_name) -> bool` (`comment_mention` and `is_redo_order`); `ToolContext.redo_run` / `GrantInputs.redo_run: bool = False`.

- [ ] **Step 1: Write the failing tests**:
  - registry: with L3, an instructor and every switch on (`record_tools`, `code_change`, `console`, `unrestricted`, `act_now`), `redo_run=True` grants none of the groups `task_write`, `change_propose`, `console_propose`, `site_admin`, `site_unrestricted`, still grants `read` and `ticket_write`; `act_now_block` is False; `task_approval_block` is True when the same inputs without `redo_run` and with `approval_run` would grant `task_write`.
  - runner: `_redo_run` True only for a `comment_mention` run whose message is `redo_text` output; the reason call's tools hold no `api_create_record`, `api_update_record`, `create_task`; `build_initial_message` got `redo=True` and `instructor_tools` naming `api_create_record`.
  - prompts: with `redo=True` on `comment_mention` the task holds `TASK_REDO`, not `TASK_COMMENT` and not `no_instructor_text(...)`, and holds `steps_tools_text(instructor_tools)`; `TASK_REDO` contains `approval_steps` and `kind=hoi`.
- [ ] **Step 2: Run** the three modules; expect FAIL.
- [ ] **Step 3: Implement**. `TASK_REDO` (exact): `"Người dùng đã gỡ việc bạn làm trên phiếu: tin cuối của khối conversation liệt kê việc đã gỡ và việc giữ lại. Hướng cũ không đạt, không làm lại y như cũ. Đăng bằng post_comment kind=de_xuat một hướng xử lý khác, nói ngắn khác hướng cũ ở đâu; bước bot làm ghi vào approval_steps để người bấm Cho bot làm. Không rõ vì sao hướng cũ sai thì hỏi người dùng đúng một câu bằng post_comment kind=hoi thay vì đoán."` `_instructor_tools`: when `inputs.redo_run`, the tools `grant(replace(inputs, redo_run=False))` adds over `granted`. `task_approval_block` evaluates the Task row with `redo_run=False`.
- [ ] **Step 4: Run** the three modules, `erp_ai.agent.test_runner_task_approval`, `erp_ai.agent.test_runner_no_instructor`, `erp_ai.tests.test_architecture`; expect OK.
- [ ] **Step 5: Commit** `feat(agent): the run after Gỡ và làm lại has no write tool and proposes another way (CHG-022)`

### Task 5: Panel methods and the "Gỡ" button

**Files:**
- Modify: `erp_ai/ticket_panel.py`, `erp_ai/constants.py` (`PANEL_METHODS` += `"erp_ai.ticket_panel.undo_preview"`, `"erp_ai.ticket_panel.undo_work"`)
- Modify: `erp_ai/public/js/agent_status_indicator.js` (texts at the top, the `confirm` and `blocked` branches of the message row, an `undoBox` builder, the `undo_preview` / `undo_work` calls, the `TEXT_HELP` sentence naming the buttons)
- One task because `test_architecture` pins both sides: the whitelisted panel methods equal `PANEL_METHODS`, and every name in it is called by the script.
- Test: `erp_ai/tests/test_undo_panel.py` (create; classes build on `erp_ai.tests.test_result_confirm.OrderCase`)

**Interfaces:**
- Consumes: `undo_work.plan`, `undo_work.run`, `messages.redo_text`, `messages.add_redo_order`, `last_message_actions(...)["actions"]`, `message.undo_count`, `viewer.can_order`.
- Produces: `undo_preview(ticket: str) -> {"undo", "keep", "token"}` (POST, writes nothing); `undo_work(ticket: str, token: str) -> {"message": str, "done": int, "failed": int}` (POST). `_require_panel_access(ticket, method="undo")` refuses the agent account with its own text.

- [ ] **Step 1: Write the failing tests**:
  - `test_preview_lists_and_writes_nothing`: counts of messages and log rows unchanged.
  - `test_only_an_order_giver_may_preview_or_undo`: the ticket's creator without the instructor role (`CREATOR`) and `PLAIN_AGENT` → `PermissionError` `UNDO_DENIED`; the agent account → `PermissionError`.
  - `test_refused_without_a_confirm_or_blocked_message` (a bot `order` message newest) and when `undo` is empty → `ValidationError` `UNDO_NOTHING`.
  - `test_undo_work_deletes_logs_and_sends_the_redo_message`: record gone, one `bot_action` row, newest message is the clicker's and `is_redo_order` is True, `enqueue_agent_run` called once.
  - `test_stale_token_is_refused_and_nothing_undone`: preview, then a new `reason` row creating another record → `undo_work(old token)` raises `UNDO_STALE`, both records still there; a second `undo_work` with the first token after a successful one → `UNDO_STALE`.
  - `test_refused_while_the_bot_runs_or_is_off`: `bot_status.panel_status` patched to `STATE_RUNNING` → `UNDO_BUSY`; `lifecycle.order_refusal` returning text → that text; nothing undone in both.
  - `test_all_failed_writes_no_message`: every delete raises → `ValidationError` starting `Không gỡ được việc nào:`; no new message; the `bot_action` row with the failures exists.
  - `test_blocked_ticket_undo_of_open_tasks_unblocks`: bot-created open Task (`create_task` entry) → `actions == "blocked"`; after `undo_work` the Task is gone and `messages.last_message_actions` no longer reports it among blockers once the bot answers again (post a bot `de_xuat` without steps and check `actions == "confirm"`).
- [ ] **Step 2: Run** `erp_ai.tests.test_undo_panel`; expect FAIL.
- [ ] **Step 3: Implement the methods**: checks in the order panel gate → `lifecycle.order_giver` → button message `actions` in (`confirm`, `blocked`) → (`undo_work` only) `lifecycle.order_refusal`, running state, token; `plan["undo"]` empty → `UNDO_NOTHING`. After `run`: no `done` → throw `UNDO_ALL_FAILED` with the failed reasons joined by `; `; else `add_redo_order(ticket, redo_text(done, plan["keep"], failed))`. One logger info line per call: `erp_ai panel undo ticket=… done=… failed=…` (codes and numbers only).
- [ ] **Step 4: Implement the button**. In `confirm` (after "Chưa đạt") and in `blocked` (in a new actions row under the Task links): when `viewer?.can_order && message?.undo_count > 0`, a `danger` button `Gỡ`. Click → `undo_preview` → keep `{ticket, message: message.name, data}` in `state.panel.undoPreview` and redraw; the row of that message then shows `Bot sẽ gỡ:` + one `- label` per `undo`, `Giữ lại:` + `- label (reason)` per `keep` (only when non-empty), the Deleted Document note when any `undo` item is a delete, and buttons `Gỡ và làm lại` (`danger`) / `Thôi`. `Thôi` clears the preview. Confirm → `undo_work {ticket, token}`, one call at a time (`panel.deciding`), errors through `refusalText(error, "Không gỡ được; hãy thử lại.")` into `errorEl`, then clear the preview and `reload()`. Every handler wrapped in `try/catch` (ADR-009 decision 4). A preview for another ticket or message is ignored.
- [ ] **Step 5: Run** `erp_ai.tests.test_undo_panel`, `erp_ai.tests.test_ticket_panel`, `erp_ai.tests.test_result_confirm`, `erp_ai.tests.test_architecture`; expect OK. Then reinstall the script on miyano under the lock: `flock apps/erp_ai/.team/miyano-site.lock bench --site miyano execute erp_ai.install._ensure_agent_status_script`, and restart web and workers (kill -TERM gunicorn master and workers; supervisor relaunches).
- [ ] **Step 6: Check in the browser** (miyano:8000, see memory "Local browser testing"): on a ticket where the bot created a Task, as an ERP AI Instructor: "Gỡ" shows under "còn 1 Task đang mở"; the list shows `Xóa Task …`; "Thôi" closes it; "Gỡ và làm lại" removes the Task and the redo message appears; as the ticket creator without the role, no "Gỡ".
- [ ] **Step 7: Commit** `feat(panel): the Gỡ button shows what will be undone, then Gỡ và làm lại (CHG-022)`

### Task 6: Docs and the whole-app run

**Files:**
- Modify: `README.md` (section "Hoàn tác bằng tay" and the panel buttons text), `CHANGELOG.md` (Unreleased: Added), `docs/team/adr/ADR-050.md` (next Amendment number after CHG-021's)

- [ ] **Step 1:** README: the bot's created/changed records can be undone with "Gỡ" (who, what stays, Deleted Document); "Hoàn tác bằng tay" stays for deletes, submits, method calls and records a person edited. CHANGELOG: one entry naming the button, who may click, what is undone and kept, the redo run without write tools; no migrate needed, restart and script reinstall needed. ADR-050 amendment: the third result button and the `redo_run` gate.
- [ ] **Step 2: Run the whole app** in one lock hold: `flock apps/erp_ai/.team/miyano-site.lock bench --site miyano run-tests --app erp_ai`. Known before this change: 4 Raven tests and one `test_install` test fail; compare any other failure with develop before this plan's first commit.
- [ ] **Step 3: Commit** `docs: CHG-022 in README, CHANGELOG, ADR-050 (CHG-022)`
