# Clear panel buttons (CHG-019) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** In the "Trao đổi với bot" panel the bot declares the steps it waits to be approved for; the system stores them on the message and puts "Cho bot làm" under the newest message only, for the people who may click it; the close-ticket buttons get clear names, sit under the newest message and are refused while work is still open.

**Architecture:** Two read-only fields on `ERP AI Message` (`approval_steps`, `reply_kind`) written only by `messages.add_message`. `post_comment` gains `approval_steps`; the guidance run holds them with the analysis. One function `messages.last_message_actions` decides the buttons of the newest message (`order` / `confirm` / `blocked` / none) and is shared by `messages.thread`, `ticket_panel.approve_steps` and `ticket_panel.decide_result`. The panel script draws from `actions` + `viewer` and shows the server's refusal text. The exact-sentence match (`APPROVE_GUIDANCE_OFFER`) goes away.

**Tech Stack:** Frappe 15 (Python 3, tabs), Helpdesk HD Form Script (plain JS), Frappe test runner on the shared dev site `miyano`.

**Spec:** `docs/superpowers/specs/2026-11-20-panel-buttons-design.md` (CHG-019; the user chose direction A on 2026-11-20). It lives on branch `feat/hieu/reply-approve-buttons` (commit 1ac2af1) until Task 0 merges it.

## Global Constraints

- Work on `develop` in the main checkout `/home/miyano/frappe-bench/apps/erp_ai`. No worktree, no new branch (the user's rule). Other sessions may edit this checkout: before each commit run `git status --short` and stage only this task's files by name, never `git add -A`.
- Tests from `/home/miyano/frappe-bench`: `flock apps/erp_ai/.team/miyano-site.lock bench --site miyano run-tests --module <dotted.module>`. Bash timeout ≥ 900000 ms. `run-tests` exits 0 on failures: a module passes only with an `OK` line and no `FAILED` line. Never `bench migrate`, never the whole app.
- Pre-existing failures, not regressions: `test_install.test_instructor_role_has_desk_access_and_makes_system_user`, `test_agent_runner.TestRunnerRecordSnapshots.test_create_user_snapshot_lists_both_roles`, `test_tasks` admin_role / bot_created_user alarm (all from Raven's `Raven User` role).
- TDD per `CLAUDE.md`: failing test first, seen failing for the right reason. No skip/xfail. An existing assertion changes only where a task says so, with a `# CHG-019: ...` comment on the changed line(s).
- Python indented with tabs, style of the surrounding file. Vietnamese strings exactly as written in this plan and the spec.
- Commits small, conventional, ending `(CHG-019)` and `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. `pre-commit run --files <changed files>` before each commit. Never push.
- The two new fields are written only by `messages.add_message`; a bot tool never passes `trusted=True` (existing rule, checked by `test_architecture`).
- Not in scope (spec "Không làm"): the proposal card buttons and flow, who has the right to order (`authority.is_instruction`) or to confirm (`lifecycle.result_confirmer`), closing outside the panel, ticket 43454.

## Open decision (ask the user before Task 9)

The ticket that started this (2026-11-27, Sales Invoice 00044/00052) ran **below the confidence threshold**. The spec refuses `approval_steps` in such a run, so that ticket would still get no "Cho bot làm". When `act_now` is on, an instructor's message never runs below the threshold (`policy.is_below_confidence`), so a click would open the tools. Task 9 lets the ask-only run's question carry steps when `act_now` is on; do it only if the user says yes.

## Review Focus

1. The bot posts something after the message with steps (a "hết lượt" notice, a route line, its own next answer) → "Cho bot làm" moves off the old message and `approve_steps` on the old message is refused (Task 3 `test_order_only_on_the_last_message`, Task 4 `test_approve_steps_refuses_an_older_message`).
2. Double click or two people clicking → the second call finds the newest message is the person's order, not the bot's, and is refused; one order message only (Task 4 `test_second_click_is_refused`).
3. A person without the right calls `approve_steps` or `decide_result` directly (hidden button bypassed) → PermissionError with the reason, nothing written (Task 4 `test_approve_steps_needs_the_right_to_order`).
4. Model-written steps with a newline, 201 characters, 9 items or markup → refused before anything is posted; the panel shows steps with `textContent` only (Task 2 `test_approval_steps_shape_is_checked`; Task 7 uses `textContent`).
5. Messages written before this change: an old guidance with the old offer sentence gets no button; the old texts "Đã duyệt kết quả: …" / "Không duyệt kết quả: …" still do not call the bot / still count as a rejection (Task 3 `test_old_offer_sentence_gives_no_button`, Task 6 `test_old_result_texts_still_recognised`).

---

### Task 0: Bring the spec onto develop

**Files:**
- Create: `docs/superpowers/plans/2026-11-30-chg-019-panel-buttons.md` (this file, already written)

- [ ] **Step 1:** `git -C /home/miyano/frappe-bench/apps/erp_ai merge --no-ff feat/hieu/reply-approve-buttons -m "merge: feat/hieu/reply-approve-buttons the CHG-019 panel buttons spec"` (adds only `docs/superpowers/specs/2026-11-20-panel-buttons-design.md`; `git merge-tree` showed it clean on 2026-11-30).
- [ ] **Step 2:** Commit this plan: `git add docs/superpowers/plans/2026-11-30-chg-019-panel-buttons.md && git commit -m "docs(plan): CHG-019 panel buttons implementation plan (CHG-019)"`.

### Task 1: Message fields, the one writer, the history

**Files:**
- Modify: `erp_ai/erp_ai_agent/doctype/erp_ai_message/erp_ai_message.json` (two fields after `author_role`)
- Modify: `erp_ai/erp_ai_agent/doctype/erp_ai_message/erp_ai_message.py`
- Modify: `erp_ai/agent/messages.py` (`add_message`, `_rows`, `history`)
- Test: `erp_ai/agent/test_messages.py`, `erp_ai/erp_ai_agent/doctype/erp_ai_message/test_erp_ai_message.py`, `erp_ai/tests/test_doctype_descriptions.py` (runs the description rules)

**Interfaces:**
- Produces: `messages.REPLY_KINDS = ("guidance", "de_xuat", "hoi")`; `messages.STEPS_LABEL = "Các bước chờ duyệt:"`; `messages.add_message(ticket, content, *, run_id=None, source_comment=None, trusted=False, approval_steps: list[str] | None = None, reply_kind: str | None = None) -> str`; `messages.stored_steps(raw: str | None) -> list[str]` (JSON list of strings, anything else → `[]`). `_rows` also returns `approval_steps`, `reply_kind`.

- [ ] **Step 1: Write the failing tests** (in `TestMessages`):

```python
def test_add_message_stores_steps_and_reply_kind_of_the_bot(self):
	frappe.set_user(AGENT_USER)
	name = add_message(self.ticket, "**Nhận định:** x", approval_steps=["Tạo đề xuất lệnh bench"], reply_kind="de_xuat")
	frappe.set_user("Administrator")
	row = frappe.db.get_value(MESSAGE_DOCTYPE, name, ["approval_steps", "reply_kind"], as_dict=True)
	self.assertEqual(json.loads(row.approval_steps), ["Tạo đề xuất lệnh bench"])
	self.assertEqual(row.reply_kind, "de_xuat")

def test_person_message_cannot_carry_steps_or_kind(self):
	for extra in ({"approval_steps": ["x"]}, {"reply_kind": "hoi"}):
		with self.subTest(extra=extra), self.assertRaises(frappe.ValidationError):
			add_message(self.ticket, "xin chào", trusted=True, **extra)
	self.assertEqual(self.count(), 0)

def test_history_appends_the_steps(self):
	frappe.set_user(AGENT_USER)
	add_message(self.ticket, "Kế hoạch", approval_steps=["Bước A", "Bước B"], reply_kind="de_xuat")
	frappe.set_user("Administrator")
	self.assertEqual(history(self.ticket)[0]["content"], "Kế hoạch\nCác bước chờ duyệt:\n- Bước A\n- Bước B")

def test_stored_steps_tolerates_garbage(self):
	for raw, expected in ((None, []), ("", []), ("{}", []), ("[1]", []), ("x", []), ('["a"]', ["a"])):
		with self.subTest(raw=raw):
			self.assertEqual(messages.stored_steps(raw), expected)
```

Also in `test_erp_ai_message.py`: an `ERP AI Message` inserted by `frappe.get_doc(...).insert()` as a person with `reply_kind="hoi"` raises `frappe.ValidationError` (the controller guards every insert path, not only `add_message`).

- [ ] **Step 2:** Run `erp_ai.agent.test_messages` → FAIL (`unexpected keyword argument 'approval_steps'`).
- [ ] **Step 3: Implement.**
  - JSON: `approval_steps` Long Text, `read_only: 1`, label "Các bước chờ duyệt", description "Hệ thống tự ghi, không sửa được. Các bước bot sẽ làm khi người có quyền ra lệnh bấm Cho bot làm, dạng JSON danh sách chữ; rỗng với tin không chờ duyệt."; `reply_kind` Select, options `"\nguidance\nde_xuat\nhoi"`, `read_only: 1`, label "Loại tin trả lời", description "Hệ thống tự ghi, không sửa được. Loại tin trả lời của bot: guidance (hướng xử lý), de_xuat (nhận định, đề xuất), hoi (câu hỏi); rỗng với tin của người và thông báo của hệ thống." Bump `modified`.
  - Controller `before_insert`: after `author_role`, if `self.approval_steps or self.reply_kind` and `self.owner != AGENT_USER` → `frappe.throw(_("Chỉ tin của bot có các bước chờ duyệt hoặc loại tin trả lời."))`.
  - `add_message`: `reply_kind` not in `(None, *REPLY_KINDS)` → `ValueError`; steps stored as `json.dumps(steps, ensure_ascii=False)` when non-empty, else `None`.
  - `history`: content + `"\n" + STEPS_LABEL + "".join(f"\n- {s}" for s in steps)` when the row has steps.
- [ ] **Step 4:** Load the meta: from `/home/miyano/frappe-bench`, `flock apps/erp_ai/.team/miyano-site.lock bench --site miyano execute frappe.reload_doc --kwargs "{'module': 'ERP AI agent', 'dt': 'doctype', 'dn': 'erp_ai_message', 'force': True}"` (additive: two columns).
- [ ] **Step 5:** Run `erp_ai.agent.test_messages`, `erp_ai.erp_ai_agent.doctype.erp_ai_message.test_erp_ai_message`, `erp_ai.tests.test_doctype_descriptions` → OK.
- [ ] **Step 6:** Commit `feat(messages): a bot message stores its approval steps and reply kind (CHG-019)`.

### Task 2: `post_comment` declares the steps

**Files:**
- Modify: `erp_ai/agent/tools/write_ticket.py` (`post_comment` schema, `post_comment_tool`, `_say`, `_post_message`, `_ask_below_threshold`, `hold_analysis`, `post_guidance`; new `held_steps`)
- Test: `erp_ai/agent/tools/test_write_ticket.py`

**Interfaces:**
- Consumes: Task 1 `add_message(..., approval_steps=, reply_kind=)`.
- Produces: `MAX_APPROVAL_STEPS = 8`, `APPROVAL_STEP_MAX_CHARS = 200`; `REASON_STEPS_KIND = "approval_steps chỉ đi với kind=de_xuat"`, `REASON_STEPS_BELOW = "độ tin cậy dưới ngưỡng: không khai được approval_steps"`, `REASON_STEPS_SHAPE = "approval_steps phải có 1–8 bước, mỗi bước một dòng, 1–200 ký tự"`; `_say(ticket_name, content, run_id=None, *, approval_steps=None, reply_kind=None)`; `_post_message(content, ctx, *, approval_steps=None, reply_kind=None)`; `hold_analysis(run_id, content, steps: list[str] | None = None)` (a later hold replaces analysis **and** steps); `held_steps(run_id) -> list[str]`. Reply kinds written: guidance message `"guidance"`, posted `de_xuat` / `hoi` comments their kind, every other `_say` (route, notices, fallback) none.

- [ ] **Step 1: Write the failing tests:**
  - `test_approval_steps_shape_is_checked`: calling `post_comment_tool` directly with an above-threshold work-only ctx, each of `[]`, `["a\nb"]`, `["a\rb"]`, `["x" * 201]`, `["  "]`, `["a"] * 9`, `"a"` (not a list) → `ok` False with `REASON_STEPS_SHAPE`, and no new `ERP AI Message`.
  - `test_approval_steps_only_with_de_xuat`: `kind="hoi"` with steps → `REASON_STEPS_KIND`, nothing posted.
  - `test_approval_steps_refused_below_threshold`: below-threshold ctx, `kind="hoi"`, steps → `REASON_STEPS_BELOW` (checked before `_ask_below_threshold`), nothing posted, the run has not asked (`asked_in_run` False).
  - `test_work_only_reply_stores_steps`: work-only run, `de_xuat` with `approval_steps=["Tạo đề xuất lệnh bench cho 00044, 00052"]` → the message row has those steps and `reply_kind == "de_xuat"`.
  - `test_guidance_run_keeps_the_latest_held_steps`: collector open; hold with `["A"]`, then hold with `["B", "C"]`; `post_guidance` → the guidance row has `["B", "C"]`, `reply_kind == "guidance"`. A second hold without steps clears them (`held_steps` → `[]`).
  - `test_question_is_stored_as_hoi`: below-threshold question → `reply_kind == "hoi"`, no steps.
- [ ] **Step 2:** Run `erp_ai.agent.tools.test_write_ticket` → the new tests FAIL.
- [ ] **Step 3: Implement.** Schema property `"approval_steps": {"type": "array", "maxItems": MAX_APPROVAL_STEPS, "items": {"type": "string", "minLength": 1, "maxLength": APPROVAL_STEP_MAX_CHARS}}`, not required. Description sentence appended: "approval_steps (chỉ kind=de_xuat): các bước bot sẽ làm bằng tool khi người có quyền ra lệnh bấm Cho bot làm, mỗi bước một dòng; việc người làm tay không ghi vào đây." In `post_comment_tool` the steps check goes right after the kind check and before `ctx.below_threshold`: present (`"approval_steps" in args`) → below threshold → `REASON_STEPS_BELOW`; kind ≠ `de_xuat` → `REASON_STEPS_KIND`; then the handler checks the whole shape itself (the registry's schema check does not run on a direct call): a list of 1–`MAX_APPROVAL_STEPS` strings, each 1–`APPROVAL_STEP_MAX_CHARS` characters after `strip()` and without `"\n"` or `"\r"`, else `REASON_STEPS_SHAPE`. Steps are stripped before storing. `_hold_or_refuse(content, ctx, steps)` passes them to `hold_analysis`; `post_guidance` reads `held_steps(run_id)`.
- [ ] **Step 4:** Run `erp_ai.agent.tools.test_write_ticket`, `erp_ai.agent.tools.test_registry` → OK.
- [ ] **Step 5:** Commit `feat(post_comment): the bot declares the steps it waits to be approved for (CHG-019)`.

### Task 3: The buttons of the newest message

**Files:**
- Modify: `erp_ai/agent/messages.py` (`thread`; replace `result_confirmable`, `_has_done_and_nothing_pending`; refactor `result_links`' log scan)
- Modify: `erp_ai/agent/tools/write_ticket.py` (new `guidance_has_done(text) -> bool`: a real "Đã làm" list, the "Chờ duyệt" rule dropped; `guidance_work_done` stays only if another caller needs it, else remove)
- Modify: `erp_ai/ticket_panel.py:213` (the one line of `decide_result` that reads `result_confirmable` now reads `last_message_actions(ticket, messages.thread(ticket))["actions"] == "confirm"`, so the module stays green; Task 4 adds the blocked refusal)
- Test: `erp_ai/agent/test_messages.py`, `erp_ai/tests/test_result_confirm.py` (its `_flags` helper reads `result_confirmable`: change it to `actions`, `# CHG-019:`)

**Interfaces:**
- Consumes: Task 1 fields; Task 2 writers.
- Produces: `messages.BLOCKED_TEXT = "Chưa đóng phiếu được: còn {tasks} Task đang mở, {proposals} đề xuất chưa xong."`; `messages.last_message_actions(ticket: str, shaped: list[dict]) -> dict` with keys `actions` (`"order"`, `"confirm"`, `"blocked"`, `""`), `blockers` (`None` or `{"text": str, "tasks": [{"label", "url"}]}`), `result_links` (list). `thread(ticket)` gives every message `name, author, is_bot, created_at, created, text, kind, approval_steps (list), reply_kind (str), actions, blockers, result_links`; only the last message can have non-empty `actions`. Keys `approvable`, `result_confirmable` are gone.

Rules of `last_message_actions` (spec §3, in this order):
1. No messages, or the last is not the bot's → `""`.
2. The last has steps → `"order"`.
3. The last is a reply (`reply_kind` in `guidance`, `de_xuat`, or an old row with `kind == KIND_GUIDANCE`), the ticket has a result (its guidance has a "Đã làm" line, **or** a successful `LINKED_WRITE_TOOLS` call in the ticket's `ERP AI Log`, **or** a proposal of the ticket in `CHANGE_STATUS_APPLIED`), the newest person's message is not a rejection text, and `lifecycle.result_refusal(ticket)` is None:
   - open Tasks (`ai_ticket` = ticket, status not in `Completed`, `Cancelled`, `Template`) or proposals of the ticket in `CHANGE_STATUS_PENDING`, `CHANGE_STATUS_APPROVED`, `CHANGE_STATUS_APPLYING`, `CHANGE_STATUS_UNDOING` → `"blocked"`, `blockers.text` = `BLOCKED_TEXT` with both counts (all open ones), `blockers.tasks` = the open Tasks the viewer may read, each `{"label": f"Task {name}", "url": f"/app/task/{quote(name)}"}`;
   - else `"confirm"` with `result_links`.
4. Otherwise `""`.

- [ ] **Step 1: Write the failing tests** (new class `TestLastMessageActions` in `test_messages.py`, reusing `post_bot_guidance` and the `ResultCase`-style setup of `test_result_confirm.py`):
  - `test_order_only_on_the_last_message`: bot `de_xuat` with steps → last `actions == "order"`; then the bot says a notice (`write_ticket._say`) → no message has `"order"`, the older one still lists its `approval_steps`.
  - `test_question_and_notice_get_no_button`: last is `reply_kind="hoi"` or a plain `_say` notice → `""`.
  - `test_confirm_needs_a_result`: guidance with no "Đã làm" and no log/proposal → `""`; with a "Đã làm" line → `"confirm"`; with only an applied proposal → `"confirm"`.
  - `test_open_task_blocks_closing`: guidance with a done line + one open Task linked by `ai_ticket` → `"blocked"`, `blockers.text == "Chưa đóng phiếu được: còn 1 Task đang mở, 0 đề xuất chưa xong."`, one task link; the Task `Completed` → `"confirm"`.
  - `test_pending_proposal_blocks_closing`: a proposal of the ticket `Chờ duyệt` → `"blocked"` with `0 Task … 1 đề xuất`.
  - `test_no_confirm_right_after_an_unanswered_rejection`: person sends `prompts.RESULT_REJECTED_TEXT`, bot answers → `""`.
  - `test_old_offer_sentence_gives_no_button`: an old guidance whose text holds `'Bấm "Duyệt hướng xử lý" trong ngăn "Trao đổi với bot" thì bot làm ngay'` and no steps, no "Đã làm" → `""`, and no message dict has the key `approvable`.
- [ ] **Step 2:** Run `erp_ai.agent.test_messages` → FAIL (`KeyError: 'actions'`).
- [ ] **Step 3: Implement** `last_message_actions` and the new `thread`; move the log scan of `result_links` into `_written_records(ticket) -> list[tuple[str, str]]` used by both the result rule and `result_links`. `messages.py` no longer imports `APPROVE_GUIDANCE_OFFER`.
- [ ] **Step 4:** Update `test_result_confirm.py` `_flags` and its assertions to read `actions == "confirm"` (each changed line `# CHG-019:`); any test there asserting the "Chờ duyệt means no button" rule changes to the proposal-status rule above. Run `erp_ai.agent.test_messages`, `erp_ai.tests.test_result_confirm`, `erp_ai.tests.test_ticket_panel` → OK.
- [ ] **Step 5:** Commit `feat(panel): the newest message alone decides the buttons; closing waits for open Tasks and proposals (CHG-019)`.

### Task 4: Panel server — who sees, "Cho bot làm", closing checks

**Files:**
- Modify: `erp_ai/ticket_panel.py` (`_require_panel_access`, `get_panel_data`, new `approve_steps`, `decide_result`)
- Modify: `erp_ai/agent/prompts.py` (add `APPROVE_STEPS_TEXT` only; Task 5 writes the rules that use it)
- Test: `erp_ai/tests/test_ticket_panel.py`, `erp_ai/tests/test_result_confirm.py`

**Interfaces:**
- Consumes: Task 3 `last_message_actions`, `thread`.
- Produces: `prompts.APPROVE_STEPS_TEXT = "Cho bot làm các bước sau, đúng phạm vi đã nêu:"`; `ticket_panel.approve_steps(ticket: str, message: str) -> {"message": str}` (whitelisted, POST); `get_panel_data` output keys exactly `ticket, ai_fields, messages, proposals, bot_status, viewer` with `viewer = {"can_order": bool, "can_confirm": bool}`; refusal texts `ORDER_DENIED = "Chỉ người có vai trò ERP AI Instructor hoặc người được giao phiếu được cho bot làm."`, `ORDER_STALE = "Bot đã có tin mới hơn hoặc tin này không còn chờ duyệt."`, agent account on `method="order"`: "Tài khoản agent không được cho bot làm.".

- [ ] **Step 1: Write the failing tests:**
  - `test_viewer_flags`: instructor → `{"can_order": True, "can_confirm": True}`; plain agent who is neither creator nor assignee → both False; ticket creator (plain agent) → `can_confirm` True only.
  - `test_approve_steps_sends_the_stored_steps_as_the_clicker`: bot message with `["A", "B"]` last; instructor calls → one new message owned by the instructor, content `"Cho bot làm các bước sau, đúng phạm vi đã nêu:\n- A\n- B"`, `enqueue_agent_run` called once.
  - `test_approve_steps_needs_the_right_to_order`: plain agent → `frappe.PermissionError` with `ORDER_DENIED`, no message; the agent account → PermissionError.
  - `test_approve_steps_refuses_an_older_message`: bot posts a newer message → `frappe.ValidationError` `ORDER_STALE`; a message without steps → same.
  - `test_second_click_is_refused`: two calls in a row → the second raises `ORDER_STALE`; one order message.
  - `test_decide_result_refused_while_blocked`: guidance done + open Task → `decide_result(ticket, "approve")` raises `frappe.ValidationError` whose message equals the `blockers.text`; status unchanged.
- [ ] **Step 2:** Run `erp_ai.tests.test_ticket_panel` → FAIL.
- [ ] **Step 3: Implement.** `approve_steps`: strip/validate `ticket` as `send_message` does; `_require_panel_access(ticket, method="order")`; `authority.is_instruction(frappe.session.user, ticket)` false → `_log_denied("order", ticket, "not_instructor")` and PermissionError `ORDER_DENIED`; take `thread(ticket)`, the last item must have `name == message` and `actions == "order"`, else ValidationError `ORDER_STALE`; text from the **stored** steps; `messages.add_message(ticket, text, trusted=True)`; one info log line with ids only (`erp_ai panel order ticket=… message=…`). `decide_result`: replace the `result_confirmable` check with `last_message_actions(ticket, thread(ticket))`: `"blocked"` → ValidationError with `blockers["text"]`; not `"confirm"` → the existing "Bot chưa có kết quả nào để duyệt trên phiếu này." Update `get_panel_data`'s docstring keys.
- [ ] **Step 4:** Run `erp_ai.tests.test_ticket_panel`, `erp_ai.tests.test_result_confirm`, `erp_ai.tests.test_architecture` → OK (the architecture checks of whitelisted panel methods and the gate may need the new method listed; change only those pins, `# CHG-019:`).
- [ ] **Step 5:** Commit `feat(panel): "Cho bot làm" sends the stored steps; the panel tells who may click (CHG-019)`.

### Task 5: Prompts — declare steps, obey the order, know the tools a click opens

**Files:**
- Modify: `erp_ai/agent/prompts.py` (`OWN_DECISIONS_BLOCK`, `NO_OK_APPROVAL`, remove `APPROVE_GUIDANCE_OFFER` and `APPROVE_GUIDANCE_TEXT`, add `STEPS_TOOLS_TEMPLATE`, `steps_tools_text`, `build_initial_message`)
- Modify: `erp_ai/test_utils.py` (`post_bot_guidance`: drop `offer`, add `steps: tuple[str, ...] = ()` held with the analysis) and its callers
- Test: `erp_ai/agent/test_prompts.py`, `erp_ai/agent/test_agent_runner.py` (only assertions that pin the removed sentences)

**Interfaces:**
- Consumes: Task 2 `approval_steps`; Task 4 `APPROVE_STEPS_TEXT`; `runner._instructor_tools` (unchanged).
- Produces: `prompts.STEPS_TOOLS_TEMPLATE = "Người có quyền bấm Cho bot làm thì lượt sau có thêm tool: {tools}; bước cần các tool này ghi vào approval_steps."`, `prompts.steps_tools_text(tools) -> str`.

New prompt sentences (exact):
- In `OWN_DECISIONS_BLOCK`, the bullet starting "- Duyệt chỉ dành cho việc bot sẽ làm." becomes: `- Còn bước bot làm được bằng tool (kể cả tool chỉ mở khi có người ra lệnh) mà chưa làm trong lượt này thì ghi từng bước vào approval_steps của post_comment; không viết câu mời bấm nút, không nhắc chữ duyệt trong nội dung. Chỉ còn việc người làm tay thì không dùng approval_steps. Việc bot làm được ngay (soạn, phân tích, ghi trên phiếu) thì làm luôn trong lượt này, không để chờ duyệt. Không bảo người viết comment chỉ thị.`
- The bullet about `APPROVE_GUIDANCE_TEXT` becomes: `- Tin bắt đầu bằng "{APPROVE_STEPS_TEXT}" của người ra lệnh (role "chỉ thị") là lệnh làm ngay đúng các bước liệt kê trong tin, bằng tool được cấp; xong thì liệt kê từng bản ghi đã tạo, sửa, xóa, hủy. Tin đó từ người không có role "chỉ thị" thì không làm gì, chỉ nói cần người có quyền bấm Cho bot làm.`
- `NO_OK_APPROVAL`'s last sentence becomes: `Riêng tin bắt đầu bằng "{APPROVE_STEPS_TEXT}" của người ra lệnh là lệnh làm các bước trong tin (mục TỰ QUYẾT).`
- `build_initial_message`: `instructor_tools` non-empty → `task += "\n" + steps_tools_text(instructor_tools)` for **every** trigger; the BUG-010 `no_instructor_text` line stays, still only on `TRIGGER_COMMENT_MENTION`. (`_instructor_tools` already returns `()` with an instructor, in an ask-only run and in the KB draft.)

- [ ] **Step 1: Write the failing tests** in `test_prompts.py`: `test_own_decisions_declares_steps_not_a_sentence` (block contains "ghi từng bước vào approval_steps", does not contain "Duyệt hướng xử lý"; `hasattr(prompts, "APPROVE_GUIDANCE_OFFER")` is False); `test_order_message_is_the_stored_steps` (the block and `NO_OK_APPROVAL` contain `APPROVE_STEPS_TEXT`); `test_steps_tools_line_on_every_trigger` (for `TRIGGER_TICKET_INSERT`, `TRIGGER_COMMENT_MENTION`, `TRIGGER_REQUESTER_REPLY` with `instructor_tools=("propose_bench_command",)` the task text contains `steps_tools_text(...)`; with `()` it does not; the BUG-010 line only on the mention trigger).
- [ ] **Step 2:** Run `erp_ai.agent.test_prompts` → FAIL.
- [ ] **Step 3: Implement**; grep `APPROVE_GUIDANCE_OFFER|APPROVE_GUIDANCE_TEXT` across `erp_ai/` and fix every Python caller (`test_utils.post_bot_guidance`, tests using `offer=True` → `steps=(...)`). The JS constant is Task 7's.
- [ ] **Step 4:** Run `erp_ai.agent.test_prompts`, `erp_ai.agent.test_agent_runner`, `erp_ai.agent.test_runner_routing`, `erp_ai.tests.test_result_confirm`, `erp_ai.agent.test_messages` → OK.
- [ ] **Step 5:** Commit `feat(prompts): the bot lists its steps in approval_steps; "Cho bot làm" is the order (CHG-019)`.

### Task 6: Fixed result texts, old ones still recognised

**Files:**
- Modify: `erp_ai/agent/prompts.py`, `erp_ai/handlers.py:284`, `erp_ai/agent/messages.py` (rejection rule), `erp_ai/ticket_panel.py`
- Test: `erp_ai/tests/test_result_confirm.py`

**Interfaces:**
- Produces: `RESULT_APPROVED_TEXT = "Đã xác nhận xong: phiếu chuyển sang Resolved."`, `RESULT_REJECTED_TEXT = "Chưa đạt: bot hỏi tôi chưa đạt ở điểm nào."`, `RESULT_APPROVED_TEXTS = (RESULT_APPROVED_TEXT, "Đã duyệt kết quả: phiếu chuyển sang Resolved.")`, `RESULT_REJECTED_TEXTS = (RESULT_REJECTED_TEXT, "Không duyệt kết quả: bot hỏi tôi chưa đạt ở điểm nào.")`. New rows are written with the new texts; every reader compares with `in …_TEXTS` after `strip()`.

- [ ] **Step 1: Write the failing test** `test_old_result_texts_still_recognised`: a person's message with the old approved text → handler logs `skipped` / `result_approved`, no run; the old rejected text as the newest person message → `last_message_actions` gives no confirm, and `build_initial_message` picks `TASK_RESULT_REJECTED`; `decide_result(…, "approve")` writes the new approved text.
- [ ] **Step 2:** Run `erp_ai.tests.test_result_confirm` → FAIL.
- [ ] **Step 3:** Implement the tuples and switch the three readers (`handlers.message_after_insert`, `messages.last_message_actions`, `prompts.build_initial_message`).
- [ ] **Step 4:** Run `erp_ai.tests.test_result_confirm`, `erp_ai.agent.test_prompts`, `erp_ai.agent.test_messages`, `erp_ai.tests.test_handlers` (if present; else the module that tests `message_after_insert`, found with `grep -rln message_after_insert erp_ai --include=test_*.py`) → OK.
- [ ] **Step 5:** Commit `feat(panel): "Xác nhận xong, đóng phiếu" and "Chưa đạt"; the old texts still count (CHG-019)`.

### Task 7: The panel script

**Files:**
- Modify: `erp_ai/public/js/agent_status_indicator.js` (constants at the top, `messageRow`, the thread render near `newestGuidance`, `resultButton`, new order button)
- Test: `erp_ai/tests/test_architecture.py` (static scans of the script)

**Interfaces:**
- Consumes: Task 3 message keys; Task 4 `viewer`, `approve_steps`; refusals as frappe-ui errors (`error.exc_type`, `error.messages: string[]`, see `apps/helpdesk/desk/node_modules/frappe-ui/src/utils/frappeRequest.ts:29-34`).

Decisions:
- Constants: `TEXT_ORDER = "Cho bot làm"`, `TEXT_RESULT_APPROVE = "Xác nhận xong, đóng phiếu"`, `TEXT_RESULT_REJECT = "Chưa đạt"`, `TEXT_STEPS_TITLE = "Các bước chờ duyệt:"`, `TEXT_ORDER_WHO = "Người có vai trò ERP AI Instructor hoặc người được giao phiếu bấm Cho bot làm."`, `TEXT_CONFIRM_WHO = "Người tạo phiếu hoặc người có vai trò ERP AI Instructor xác nhận đóng phiếu."`, `TEXT_ORDER_FAILED = "Không gửi được lệnh cho bot; hãy thử lại."`. Remove `TEXT_APPROVE_GUIDANCE`, `APPROVE_GUIDANCE_TEXT`, the `newestGuidance` scan.
- `TEXT_BOT_GUIDANCE`: replace its last sentence with `Nhận định và hướng xử lý của bot là tin trong ngăn này. Bot còn bước tự làm được thì dưới tin mới nhất có danh sách các bước và nút "Cho bot làm" cho người có vai trò ERP AI Instructor hoặc người được giao phiếu; bot làm xong thì có nút "Xác nhận xong, đóng phiếu".`
- Every message with `approval_steps` shows `TEXT_STEPS_TITLE` and one line per step (`textContent`, smaller text class), button or not.
- Only the last message gets actions: `order` + `viewer.can_order` → blue button; `order` without the right → muted line `TEXT_ORDER_WHO`; `confirm` + `viewer.can_confirm` → links box (as today) + green + red buttons; `confirm` without the right → `TEXT_CONFIRM_WHO`; `blocked` → line `blockers.text` + one link per `blockers.tasks` item (`/app/` check as for result links).
- Order click: `state.call("erp_ai.ticket_panel.approve_steps", { ticket, message: message.name })`, one call at a time (reuse the `deciding` guard), then `reload()`.
- A refusal shows the server's sentence: `exc_type` is `PermissionError` or `ValidationError` and `messages[0]` is a string → that text (as `textContent`); anything else → the fixed `TEXT_ORDER_FAILED` / `TEXT_RESULT_FAILED`. The proposal card keeps its fixed sentence (D-2, out of scope).

- [ ] **Step 1:** Write failing scans in `test_architecture.py`: the script contains `erp_ai.ticket_panel.approve_steps`, `TEXT_ORDER`, `"Xác nhận xong, đóng phiếu"`; does not contain `Duyệt hướng xử lý`, `newestGuidance`, `approvable`, `result_confirmable`; steps are drawn with `textContent` (no `innerHTML` added — the existing no-innerHTML scan must still pass).
- [ ] **Step 2:** Run `erp_ai.tests.test_architecture` → FAIL.
- [ ] **Step 3:** Implement; then `pre-commit run --files erp_ai/public/js/agent_status_indicator.js` (prettier, eslint).
- [ ] **Step 4:** Run `erp_ai.tests.test_architecture`, `erp_ai.tests.test_install` (the form script is installed from this file) → OK except the Raven test listed in Global Constraints.
- [ ] **Step 5:** Commit `feat(panel): steps under the bot's message, "Cho bot làm" and the close buttons only under the newest one (CHG-019)`.

### Task 8: Docs, live check on miyano

**Files:**
- Modify: `README.md` (the panel paragraph), `CHANGELOG.md` (Changed; "cần `bench migrate`": two fields on ERP AI Message), `docs/team/adr/ADR-050.md` (Amendment: no offer sentence; buttons under the newest message only; steps stored on the message)

- [ ] **Step 1:** Write the three doc changes in the files' own style (Vietnamese).
- [ ] **Step 2:** Run every module touched by Tasks 1–7 once more under the lock: `erp_ai.agent.test_messages`, `erp_ai.erp_ai_agent.doctype.erp_ai_message.test_erp_ai_message`, `erp_ai.agent.tools.test_write_ticket`, `erp_ai.agent.tools.test_registry`, `erp_ai.agent.test_prompts`, `erp_ai.agent.test_agent_runner`, `erp_ai.agent.test_runner_routing`, `erp_ai.tests.test_ticket_panel`, `erp_ai.tests.test_result_confirm`, `erp_ai.tests.test_architecture`, `erp_ai.tests.test_doctype_descriptions`, `erp_ai.tests.test_install` → OK apart from the listed Raven failures. Then `pre-commit run --all-files`.
- [ ] **Step 3:** Put the new script on miyano: `flock apps/erp_ai/.team/miyano-site.lock bench --site miyano execute erp_ai.install._ensure_agent_status_script`; restart web and workers as in the `restart-after-merge` memory (kill -TERM, supervisor relaunches).
- [ ] **Step 4:** Live check on `miyano:8000` (memory `local-browser-testing`): a ticket where the bot replied with steps shows the steps and "Cho bot làm" for an instructor, the "who may click" line for a plain agent; a click adds the order message and starts a run. Report what was seen; if the browser is not available, say so and stop at Step 3.
- [ ] **Step 5:** Commit `docs: CHG-019 panel buttons in README, CHANGELOG, ADR-050 (CHG-019)`. Do not push; report the commits and that prod needs `bench migrate` + human approval.

### Task 9 (only if the user says yes to the open decision): steps on the ask-only question when act_now is on

**Files:**
- Modify: `erp_ai/agent/tools/write_ticket.py` (`post_comment_tool`), `erp_ai/agent/prompts.py` (`ASK_ONLY_BLOCK`), `erp_ai/agent/runner.py` (`_instructor_tools`)
- Test: `erp_ai/agent/tools/test_write_ticket.py`, `erp_ai/agent/test_prompts.py`, `erp_ai/agent/test_agent_runner.py`

- [ ] **Step 1: Failing tests:** below threshold with `ctx.act_now` True, `kind="hoi"` with steps → posted, steps stored, `reply_kind == "hoi"`, still one question per run; with `act_now` False → `REASON_STEPS_BELOW`. `_instructor_tools` of a below-threshold run without instructor and with `act_now` → the tools of `grant(replace(inputs, has_instructor=True, below_threshold=False))` not already granted; without `act_now` → `()`. `ASK_ONLY_BLOCK` built with act_now gets one line: `Người có quyền bấm Cho bot làm thì lượt sau có đủ tool: bước bot sẽ làm khi đó ghi vào approval_steps của câu hỏi.`; without act_now the block is unchanged.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement: `Grant` gains `ask_steps_block: bool = False`, set in `grant()` to `ask_only_block and inputs.switches.act_now` (`act_now_block` is always False in an ask-only run, so it cannot carry this); `build_reason_system` gains `ask_steps: bool = False`, which appends the line right after `ASK_ONLY_BLOCK`; the runner passes `ask_steps=granted.ask_steps_block`; `post_comment_tool` allows steps below the threshold only on `kind="hoi"` when `ctx.act_now`. Keep `test_ask_only_block_names_its_reason_and_promises_nothing` green — "Không hứa gì về lần chạy sau" stays true: the line says what a click does, not that a later run will have it by itself). In `last_message_actions`, a `hoi` message with steps gets `"order"` (rule 2 already covers it). **Step 4:** Run the three modules + `erp_ai.tests.test_ticket_panel` → OK. **Step 5:** Commit `feat(agent): with act_now, an ask-only question can carry the steps an instructor's click would run (CHG-019)`.
