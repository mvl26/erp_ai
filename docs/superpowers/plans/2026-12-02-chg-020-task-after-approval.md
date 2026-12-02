# Task only after approval (CHG-020) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The bot creates no Task before a person with the right to order clicks "Duyệt hướng xử lý"; after the click it creates the Tasks its plan listed, each with an hour estimate; routing no longer creates a Task.

**Architecture:** A run knows it is an approval run (`ToolContext.approval_run` / `GrantInputs.approval_run`), computed once by the runner from the message that started it. The one grant table gives `task_write` only to such a run; `create_task` checks it again; `api_create_record` never creates a Task. A new prompt block tells the bot in other runs that Task creation is a step it offers for approval. The routed Task (u3) is removed.

**Tech Stack:** Frappe 15 (Python 3, tabs), Frappe test runner on the shared dev site `miyano`.

**Spec:** `docs/superpowers/specs/2026-12-02-task-after-approval-design.md` (approved by the user 2026-12-02, approach 1).

## Global Constraints

- Work on `develop` in the main checkout `/home/miyano/frappe-bench/apps/erp_ai`. No worktree, no new branch. Other sessions may edit this checkout: before each commit run `git status --short` and stage only this task's files by name, never `git add -A`. Leave `docs/superpowers/plans/2026-11-30-chg-019-panel-buttons.md` (untracked, not ours) alone.
- Tests from `/home/miyano/frappe-bench`: `flock apps/erp_ai/.team/miyano-site.lock bench --site miyano run-tests --module <dotted.module>`. Bash timeout ≥ 900000 ms. `run-tests` exits 0 on failures: a module passes only with an `OK` line and no `FAILED`/`ERROR` line. Never `bench migrate`, never the whole app, never restart.
- Pre-existing failures, not regressions: `test_install.test_instructor_role_has_desk_access_and_makes_system_user`, `test_agent_runner.TestRunnerRecordSnapshots.test_create_user_snapshot_lists_both_roles`, `test_tasks` admin_role / bot_created_user alarm (all from Raven's `Raven User` role).
- TDD per `CLAUDE.md`: failing test first, seen failing for the right reason. No skip/xfail. An existing assertion changes only where a task says so, with a `# CHG-020: <why>` comment on the changed line(s). A test of removed code (Task 5) is deleted, not skipped.
- Python indented with tabs, style of the surrounding file. Vietnamese strings exactly as written in this plan.
- Commits small, conventional, ending `(CHG-020)` and `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. `pre-commit run --files <changed files>` before each commit. Never push.
- New names: `approval_run` (field), `messages.is_plan_approval`, `runner._approval_run`, `registry.TASK_GROUP`, `Grant.task_approval_block`, `write_ticket.REASON_TASK_NOT_APPROVED`, `site_api.TASK_CREATE_REASON`, `prompts.TASK_APPROVAL_BLOCK`, `build_reason_system(..., task_approval=False)`.

## Review Focus

1. A person without the right to order clicks "Duyệt hướng xử lý" (or types its text) → no `create_task`; the BUG-010 line names `create_task` as a tool an instructor's message would open (Task 2 `test_approval_text_from_a_person_without_the_right_names_create_task`).
2. The approval text with surrounding spaces/newline still approves; the text plus extra words does not (Task 1 `test_is_plan_approval_exact_text_after_strip`).
3. A `message_name` of another ticket's approval message never makes this ticket's run an approval run (Task 1 `test_is_plan_approval_reads_only_this_tickets_message`).
4. `api_create_record` with `doctype` spelled `task` (lower case), in an unrestricted context too, is refused (Task 3 `test_create_task_record_refused_in_any_spelling_and_power`).
5. A run whose main-path level is L0 (category cap), below the threshold, or a KB-draft run gets no `TASK_APPROVAL_BLOCK`: the bot never offers a Task it could not create after the click (Task 4 `test_task_approval_block_only_where_an_approval_would_open_create_task`).

---

### Task 1: The run knows it is an approval run

**Files:**
- Modify: `erp_ai/agent/tools/registry.py` (`GrantInputs`, `ToolContext`, `ToolContext.grant_inputs`)
- Modify: `erp_ai/agent/messages.py` (new `is_plan_approval`; import `APPROVE_GUIDANCE_TEXT` from prompts)
- Modify: `erp_ai/agent/runner.py` (new `_approval_run`; `ToolContext(...)` in `_run`, around line 389)
- Test: `erp_ai/agent/tools/test_registry.py`, `erp_ai/agent/test_messages.py`, Create `erp_ai/agent/test_runner_task_approval.py`

**Interfaces:**
- Produces: `GrantInputs.approval_run: bool = False` (last field); `ToolContext.approval_run: bool = False` (last field, after `server_script_read`); `grant_inputs()` copies it. `messages.is_plan_approval(ticket: str, message_name: str | None) -> bool`. `runner._approval_run(ticket_name: str, trigger: str, message_name: str | None) -> bool`.
- No grant changes in this task: every existing test stays green.

- [ ] **Step 1: Write the failing tests**

In `test_registry.py`:
- `TestRegistry.test_tool_context_appends_change_fields_after_routing_config` (existing): append `("approval_run", False),  # CHG-020` to the `fields[10:]` list and change the count to 22 (`# CHG-020: + approval_run`).
- `TestGrantInputs.test_grant_inputs_maps_context_fields` (existing): add
  ```python
  for approval_run in (False, True):  # CHG-020
  	context = dataclasses.replace(base, approval_run=approval_run)
  	self.assertIs(context.grant_inputs().approval_run, approval_run)
  ```

In `test_messages.py` (class `TestMessages`; `self.ticket` is a ticket name, `make_ticket` comes from `helpdesk.test_utils`; add a helper `_person_message(self, text, ticket=None) -> str` that calls `add_message(ticket or self.ticket, text, trusted=True)` inside `patch.object(frappe, "enqueue")`):
```python
def test_is_plan_approval_exact_text_after_strip(self):
	for text, expected in (
		(APPROVE_GUIDANCE_TEXT, True),
		(f"  {APPROVE_GUIDANCE_TEXT}\n", True),
		(f"{APPROVE_GUIDANCE_TEXT} và tạo thêm Task", False),
		("ok duyệt", False),
	):
		with self.subTest(text=text):
			self.assertIs(is_plan_approval(self.ticket, self._person_message(text)), expected)

def test_is_plan_approval_reads_only_this_tickets_message(self):
	other = make_ticket().name
	name = self._person_message(APPROVE_GUIDANCE_TEXT, ticket=other)
	self.assertFalse(is_plan_approval(self.ticket, name))
	self.assertFalse(is_plan_approval(self.ticket, None))
	self.assertFalse(is_plan_approval(self.ticket, "no-such-message"))
```

Create `erp_ai/agent/test_runner_task_approval.py`, class `TestApprovalRun(GuidanceTestBase)` (import as `test_runner_no_instructor.py` does), with a helper `_message(text, owner)` that adds a conversation message like `test_agent_runner._chat` (patch `frappe.enqueue`, `trusted=True`, then set `owner`):
```python
def test_only_a_comment_run_started_by_the_approval_text_is_an_approval_run(self):
	approval = self._message(APPROVE_GUIDANCE_TEXT, INSTRUCTOR)
	plain = self._message("Bot làm giúp", INSTRUCTOR)
	self.assertTrue(runner._approval_run(self.ticket.name, "comment_mention", approval))
	self.assertFalse(runner._approval_run(self.ticket.name, "comment_mention", plain))
	for trigger in ("ticket_insert", "requester_reply", "kb_draft"):
		with self.subTest(trigger=trigger):
			self.assertFalse(runner._approval_run(self.ticket.name, trigger, approval))

def test_the_run_context_carries_approval_run(self):
	# settings and gateway as in test_runner_no_instructor.TestNoInstructorLine.setUp (L3, record tools, ("A", 90))
	approval = self._message(APPROVE_GUIDANCE_TEXT, INSTRUCTOR)
	with patch.object(runner, "grant", wraps=runner.grant) as granted, \
		patch.object(authority, "run_instructor", return_value=INSTRUCTOR):
		self.gateway.results = [make_model_result()]
		runner.run_for_ticket(self.ticket.name, "comment_mention", message_name=approval)
	self.assertTrue(granted.call_args_list[0].args[0].approval_run)
```

- [ ] **Step 2: Run the three modules, see them fail** (`erp_ai.agent.tools.test_registry`, `erp_ai.agent.test_messages`, `erp_ai.agent.test_runner_task_approval`). Expected: `AttributeError`/`TypeError` on `approval_run`, `ImportError` on `is_plan_approval`/`_approval_run`.

- [ ] **Step 3: Implement**
- `registry.py`: the two fields and the copy in `grant_inputs()`.
- `messages.is_plan_approval`: one `frappe.db.get_value(MESSAGE_DOCTYPE, {"name": message_name, "ticket": ticket}, "content")`; `False` for no name or no row; else `(content or "").strip() == APPROVE_GUIDANCE_TEXT`. Docstring: CHG-020, the one place that says what an approval is; CHG-019 replaces only this test.
- `runner._approval_run`: `trigger == TRIGGER_COMMENT_MENTION and is_plan_approval(ticket_name, message_name)` (import `is_plan_approval` from `erp_ai.agent.messages` next to `history`). In `_run`, `ToolContext(..., approval_run=not kb_run and _approval_run(ticket_name, trigger, message_name))`.

- [ ] **Step 4: Run the three modules plus `erp_ai.agent.test_agent_runner` and `erp_ai.tests.test_architecture`.** Expected: OK (only the pre-existing failures).

- [ ] **Step 5: Commit** — `feat(agent): a run knows it was started by the "Duyệt hướng xử lý" click (CHG-020)`.

### Task 2: Only the approval run may create a Task

**Files:**
- Modify: `erp_ai/agent/tools/registry.py` (`GRANT_TABLE` row `task_write`; new `TASK_GROUP = "task_write"` constant used by that row)
- Modify: `erp_ai/agent/tools/write_ticket.py` (`create_task`, new `REASON_TASK_NOT_APPROVED`)
- Test: `erp_ai/agent/tools/test_registry.py`, `erp_ai/agent/tools/test_write_ticket.py`, `erp_ai/agent/test_agent_runner.py`, `erp_ai/agent/test_runner_no_instructor.py`, `erp_ai/agent/test_runner_task_approval.py`

**Interfaces:**
- Consumes: `approval_run` (Task 1), `runner._approval_run`.
- Produces: `write_ticket.REASON_TASK_NOT_APPROVED = "Task chỉ tạo sau khi người ra lệnh bấm Duyệt hướng xử lý"`; `registry.TASK_GROUP`.

- [ ] **Step 1: Write the failing tests**

`test_registry.py`:
```python
def test_task_write_needs_the_approval_run(self):  # in TestGrantTable
	for level in ("L1", "L2", "L3"):
		for approval_run in (False, True):
			with self.subTest(level=level, approval_run=approval_run):
				names = _granted_names(dataclasses.replace(_inputs(level), approval_run=approval_run))
				self.assertIs("create_task" in names, approval_run)
	no_instructor = dataclasses.replace(_inputs("L3", has_instructor=False), approval_run=True)
	self.assertNotIn("create_task", _granted_names(no_instructor))
```
`test_write_ticket.py`, next to `test_create_task_requires_instructor`:
```python
def test_create_task_refused_outside_the_approval_run(self):
	ctx = dataclasses.replace(self._ctx(), approval_run=False)
	result = create_task({"subject": "S", "description": "D", "expected_hours": 1}, ctx)
	self.assertEqual(result, {"ok": False, "reason": REASON_TASK_NOT_APPROVED})
	self.assertEqual(frappe.db.count("Task", {"ai_ticket": ctx.ticket_name}), 0)
```
`test_runner_task_approval.py`:
```python
def test_approval_message_opens_create_task_and_a_plain_one_does_not(self):
	for text, expected in ((APPROVE_GUIDANCE_TEXT, True), ("Bot tạo Task giúp", False)):
		with self.subTest(text=text):
			call = self._comment_run(self._message(text, INSTRUCTOR), INSTRUCTOR)
			self.assertIs("create_task" in {tool["name"] for tool in call["tools"]}, expected)

def test_approval_text_from_a_person_without_the_right_names_create_task(self):
	call = self._comment_run(self._message(APPROVE_GUIDANCE_TEXT, "someone@example.com"), None)
	self.assertNotIn("create_task", {tool["name"] for tool in call["tools"]})
	self.assertIn("create_task", self.build.call_args.kwargs["instructor_tools"])
```
(`_comment_run(message_name, instructor)` as in `test_runner_no_instructor`, passing `message_name` to `run_for_ticket` and wrapping `runner.build_initial_message` as `self.build`.)

- [ ] **Step 2: Run `test_registry`, `test_write_ticket`, `test_runner_task_approval`; see the new tests fail** (create_task granted / created outside the approval run).

- [ ] **Step 3: Implement** — the row becomes `(TASK_GROUP, lambda inputs: inputs.approval_run and inputs.has_instructor and inputs.main_path_level in LEVELS[1:] and not inputs.below_threshold and not inputs.kb_draft_run)`. `create_task`: right after the instructor check, `if not ctx.approval_run: return _fail(REASON_TASK_NOT_APPROVED)`. Docstring of `create_task` names CHG-020.

- [ ] **Step 4: Fix the existing tests that assumed `create_task` without approval.** Run `test_registry`, `test_write_ticket`, `test_agent_runner`, `test_runner_no_instructor`. For each failure:
  - A test whose subject is the grant matrix or "an instructor adds create_task" (`test_instructor_adds_task_write`, `test_instructor_context_may_run_task_write`, the level tables near lines 530/549/626, `test_grant_matrix_matches_snapshot`, the `create_task only with an instructor` test near line 1277): build its inputs/context with `approval_run=True` (`# CHG-020: Task tools only in the approval run`). Add to `TestGrantTable` `test_grant_matrix_without_approval_drops_only_create_task`: every `GRANT_SNAPSHOT` row with `approval_run=False` equals the row minus `"create_task"`.
  - `test_write_ticket.py` context helpers that create Tasks (`_ctx` near lines 281, 550, 588, 1020 when used by create_task tests): add `approval_run=True` (`# CHG-020`).
  - `test_agent_runner.py` runs whose model calls `create_task` and expect it to work (e.g. `test_chain_7_ai_after_guidance_creates_task_no_new_guidance`, `test_each_task_one_action_entry`, `test_comment_and_task_actions_name_the_created_record`, `test_each_write_tool_has_one_entry_with_values_and_instructor`, `test_create_task_offered_only_with_instructor`): wrap the run in `patch.object(runner, "_approval_run", return_value=True)` (`# CHG-020`). Keep each test's own assertions.
  - `test_runner_no_instructor.test_without_authority_the_message_names_the_locked_tools`: `self.assertIn("create_task", locked)` → `self.assertNotIn("create_task", locked)  # CHG-020: a plain @ai message opens no Task tool, even an instructor's`.
  
  Re-run until every listed module is OK apart from the pre-existing failures.

- [ ] **Step 5: Commit** — `feat(agent): create_task only in the run of the "Duyệt hướng xử lý" click (CHG-020)`.

### Task 3: `api_create_record` never creates a Task

**Files:**
- Modify: `erp_ai/agent/tools/site_api.py` (`create_record`, new `TASK_CREATE_REASON`)
- Test: `erp_ai/agent/tools/test_site_api.py`

**Interfaces:**
- Produces: `site_api.TASK_CREATE_REASON = "Task chỉ tạo bằng create_task, sau khi người ra lệnh bấm Duyệt hướng xử lý"`.

- [ ] **Step 1: Write the failing test** (class `TestSiteApi`; the unrestricted context of `TestSiteApiUnrestricted` is `_context(level="L1", change_enabled=False, unrestricted=True)`):
```python
def test_create_task_record_refused_in_any_spelling_and_power(self):
	for doctype in ("Task", "task"):
		for context in (_context(), _context(level="L1", change_enabled=False, unrestricted=True)):
			with self.subTest(doctype=doctype, unrestricted=context.unrestricted):
				result = self.create(doctype, {"subject": "CHG-020 probe"}, context)
				self.assertEqual(result, {"ok": False, "reason": TASK_CREATE_REASON, "doctype": "Task"})
	self.assertFalse(frappe.db.exists("Task", {"subject": "CHG-020 probe"}))
```
- [ ] **Step 2: Run `erp_ai.agent.tools.test_site_api`; see it fail** (a Task is created).
- [ ] **Step 3: Implement** — in `create_record`, after `_stored_name`, first in the refusal chain: `_fail(TASK_CREATE_REASON, doctype)` when `doctype == TASK_DOCTYPE` (import `TASK_DOCTYPE` from `write_ticket`). Update / delete of a Task stay as they are.
- [ ] **Step 4: Run `test_site_api` and `erp_ai.tests.test_architecture`.** Expected: OK.
- [ ] **Step 5: Commit** — `feat(site-api): the record tool never creates a Task; create_task is the one way (CHG-020)`.

### Task 4: The prompt offers Tasks for approval

**Files:**
- Modify: `erp_ai/agent/tools/registry.py` (`Grant.task_approval_block: bool = False`, last field; set in `grant()`)
- Modify: `erp_ai/agent/prompts.py` (`RULE_6_ACT`, `TASK_CATEGORY_C`, the approval line of `OWN_DECISIONS_BLOCK`, `TASK_TICKET_IS_ORDER`, new `TASK_APPROVAL_BLOCK`, `build_reason_system`)
- Modify: `erp_ai/agent/runner.py` (`build_reason_system(..., task_approval=granted.task_approval_block)`)
- Test: `erp_ai/agent/test_prompts.py`, `erp_ai/agent/tools/test_registry.py`, `erp_ai/agent/test_runner_task_approval.py`

**Interfaces:**
- Consumes: `TASK_GROUP`, `approval_run`.
- Produces: `Grant.task_approval_block` = `not inputs.approval_run` and `TASK_GROUP` would be granted to `replace(inputs, approval_run=True, has_instructor=True)`; `build_reason_system(..., task_approval: bool = False)` joins `TASK_APPROVAL_BLOCK` right after `OWN_DECISIONS_BLOCK`, never when `ask_only`.

Exact texts:
```python
RULE_6_ACT = (
	"6. Việc ghi trên phiếu (điền trường phân loại còn trống, gán người) mà bạn có tool thì làm luôn, không hỏi."
	' Task chỉ tạo sau khi người ra lệnh bấm "Duyệt hướng xử lý".'
	" Việc ghi ngoài phiếu chỉ làm qua tool được cấp; tool nào tạo đề xuất thì việc đó chờ"
	' người bấm "Duyệt ngay" trong ngăn "Trao đổi với bot" của phiếu.'
)
TASK_CATEGORY_C = (  # only the last sentence changes
	"... và Chia việc (mỗi việc có ước lượng giờ). Các việc trong Chia việc là Task chờ duyệt: chỉ tạo bằng "
	"create_task khi lượt này có tool đó; không có thì chỉ liệt kê, không viết thêm câu nhờ người tạo tay."
)
TASK_APPROVAL_BLOCK = f"""TASK CHỜ DUYỆT

- Lượt này không có tool create_task: Task chỉ được tạo sau khi người ra lệnh bấm "Duyệt hướng xử lý".
- Việc cần chia Task (Chia việc của BA note, việc độ phức tạp 3) là bước bot làm sau khi duyệt: nêu từng Task (tiêu đề, giờ ước lượng) trong các bước sau câu {APPROVE_GUIDANCE_OFFER}, dù lượt này chưa có tool đó.
- Không viết là đã tạo Task; không nhờ người tạo Task tay."""
```
- `OWN_DECISIONS_BLOCK`, the `APPROVE_GUIDANCE_TEXT` line: after "bằng tool được cấp;" insert " Task đã liệt kê trong các bước thì tạo bằng create_task, đúng tiêu đề và giờ đã nêu;".
- `TASK_TICKET_IS_ORDER`: append " Tạo Task vẫn chờ người bấm Duyệt hướng xử lý."

- [ ] **Step 1: Write the failing tests**
  - `test_prompts.py`: `test_hint_only_for_c` expected text → the new `TASK_CATEGORY_C` (`# CHG-020`). New `test_rule_6_creates_no_task_before_approval` (`"tạo Task" not in RULE_6_ACT.split("Task chỉ tạo")[0]`; `'Task chỉ tạo sau khi người ra lệnh bấm "Duyệt hướng xử lý"' in RULE_6_ACT`; `"\n" not in RULE_6_ACT`). New `test_task_approval_block_joins_after_own_decisions_only_when_asked` (`build_reason_system("", task_approval=True)` text holds `OWN_DECISIONS_BLOCK + "\n\n" + TASK_APPROVAL_BLOCK`; absent with `task_approval=False`; absent with `ask_only=True, task_approval=True`). `test_block_says_the_bot_chooses_and_how_to_approve`: add the phrase "Task đã liệt kê trong các bước thì tạo bằng create_task". `test_ticket_of_an_instructor_is_the_order_on_the_creation_run_only`: add the phrase "Tạo Task vẫn chờ người bấm Duyệt hướng xử lý".
  - `test_registry.py` (`TestGrantTable`):
    ```python
    def test_task_approval_block_only_where_an_approval_would_open_create_task(self):
    	cases = (
    		(_inputs("L3"), True),
    		(_inputs("L1", has_instructor=False), True),
    		(dataclasses.replace(_inputs("L3"), approval_run=True), False),
    		(_inputs("L3", main_path_level="L0"), False),
    		(dataclasses.replace(_inputs("L3"), below_threshold=True), False),
    		(dataclasses.replace(_inputs("L3"), kb_draft_run=True), False),
    		(_inputs("L0"), False),
    	)
    	for inputs, expected in cases:
    		with self.subTest(inputs=inputs):
    			self.assertIs(registry.grant(inputs).task_approval_block, expected)
    ```
  - `test_runner_task_approval.py`: `test_plain_message_run_carries_the_waiting_block_approval_run_does_not` — the reason call's `system[0]["text"]` contains `prompts.TASK_APPROVAL_BLOCK` for a plain instructor message, not for the approval message.
- [ ] **Step 2: Run `test_prompts`, `test_registry`, `test_runner_task_approval`; see the new ones fail.**
- [ ] **Step 3: Implement** the texts, the `Grant` field and its computation in `grant()`, the `build_reason_system` parameter and the runner argument.
- [ ] **Step 4: Run `test_prompts`, `test_registry`, `test_runner_task_approval`, `test_agent_runner`, `test_runner_console`, `test_runner_propose_now`, `test_runner_guidance_hint`, `erp_ai.tests.test_architecture`.** Fix only assertions that compare the whole system text or `RULE_6_ACT`, each with `# CHG-020`. Expected: OK.
- [ ] **Step 5: Commit** — `feat(prompts): Tasks are offered in the approval sentence and created only after the click (CHG-020)`.

### Task 5: Routing creates no Task

**Files:**
- Modify: `erp_ai/agent/routing.py` (drop `RouteDecision.needs_task` and its value in `decide_route`)
- Modify: `erp_ai/agent/runner.py` (drop `_task_unit`, `REASON_TASK_EXISTS`, `ROUTE_TASK`, the route-ticket imports of Task names, the `task` variable and parameter of `_route`, `_route_lines`, `_record_route`, `_log_route_summary`, and `task=%d` of its logger line)
- Modify: `erp_ai/agent/tools/route_ticket.py` (drop `create_routed_task`, `TaskSharingDisabled`, `TASK_REQUEST`, `REASON_TASK_NOT_ASSIGNED`, `REASON_TASK_FAILED`, `SCORE_LINE`, `TASK_SUBJECT_MAX` and imports left unused)
- Modify: `erp_ai/agent/site_facts.py` (drop `has_linked_task`)
- Modify: `erp_ai/erp_ai_agent/doctype/erp_ai_setting/erp_ai_setting.json` (`auto_assign_enabled` label "Tự gán người"; its description and the `default_assignee` description without Task C/D)
- Modify: `docs/HuongDan_QuanTri_DinhTuyen.md` (lines 3, 47, 53, 62, 64: no Task C/D, the switch's new name)
- Test: `erp_ai/agent/test_routing.py`, `erp_ai/agent/test_runner_routing.py`, `erp_ai/agent/tools/test_route_ticket.py`, `erp_ai/agent/test_site_facts.py`, `erp_ai/agent/tools/test_registry.py`, `erp_ai/agent/test_agent_runner.py`, `erp_ai/tests/test_architecture.py`

**Interfaces:** Keep `daily_report`'s `"create_routed_task": "Task"` entry: old log rows still show.

New descriptions (exact):
- `auto_assign_enabled`: "Cho bot tự gán người. Bật thì từ L1, bot gán người theo Quy tắc định tuyến nếu sau lần lưu định tuyến phiếu chưa có ai được gán (Assignment Rule của nhóm đã gán thì bot không gán). Tắt thì không gán. Bot không tạo Task khi định tuyến: Task chỉ tạo sau khi người ra lệnh bấm Duyệt hướng xử lý. Trước khi bật: gỡ role thừa của tài khoản agent, tạo HD Agent cho người trong bảng."
- `default_assignee`: same text as now with "; nhận luôn Task C/D" removed and "Cần bật Tự gán người và tạo Task." → "Cần bật Tự gán người."

- [ ] **Step 1: Write the failing test** — in `test_runner_routing.py` replace class `TestRoutingTask` by `TestRoutingNoTask(AssignTestBase)` (same `setUp` with `_configure_c` and `CLASSIFY_C`):
```python
def test_c_ticket_gets_an_owner_and_no_task(self):
	logger = MagicMock()
	with patch.object(frappe, "logger", return_value=logger):
		self._run()
	self.assertEqual(self._task_count(), 0)
	self.assertEqual(self._assigned_to(), [self.person])
	self.assertEqual([a["tool"] for a in json.loads(self._single_entry().actions)], ["apply_route", "assign_owner"])
	self.assertNotIn("task", json.loads(self._single_entry().value_after))
	self.assertNotIn("Task", self._comment_text())
	(info,) = [c.args for c in logger.info.call_args_list if c.args[0].startswith("erp_ai route")]
	self.assertNotIn("task=", info[0])
```
All readers (`_task_count`, `_assigned_to`, `_single_entry`, `_comment_text`) already exist in `AssignTestBase`/`RoutingTestBase`. Class docstring: "CHG-020: routing gives a C/D ticket its owner and never a Task (the plan's Tasks wait for approval)".
- [ ] **Step 2: Run `erp_ai.agent.test_runner_routing`; see it fail** (a Task exists).
- [ ] **Step 3: Implement** the removals listed under Files.
- [ ] **Step 4: Remove or adjust the tests of removed code**, each edit with `# CHG-020`: `test_routing` (`needs_task` assertions and `test_needs_task_only_c_d_with_assignee` deleted), `test_runner_routing` (`needs_task=False` in `TestRouteOnce._route_args`; Task assertions in `test_route_success_one_comment_lists_fields_assignee_task`, `test_every_write_in_actions_with_before_after`, `test_refusals_have_ok_false_reason`, `test_l0_no_todo_no_task` and the others the run lists), `test_route_ticket` (create_routed_task tests and imports deleted; `needs_task` key at line 91), `test_site_facts` (`test_has_linked_task_sees_other_owners_task` deleted; the line in the pinned-roles test deleted), `test_registry` (`create_routed_task` out of `ROUTE_FUNCTION_NAMES` and the patch list), `test_agent_runner` (the two `runner.ROUTE_TASK` uses near lines 4534 and 5592: assert no Task line instead), `test_architecture` (`create_routed_task` out of `ROUTE_WRITE_FUNCTIONS` and the handler list near line 8666). `grep -rn "needs_task\|create_routed_task\|TaskSharingDisabled\|has_linked_task\|ROUTE_TASK\|TASK_REQUEST" erp_ai` then finds only `daily_report.py` and `test_daily_report.py`.
- [ ] **Step 5: Run** `test_routing`, `test_runner_routing`, `tools.test_route_ticket`, `test_site_facts`, `tools.test_registry`, `test_agent_runner`, `test_daily_report`, `erp_ai.tests.test_architecture`, `erp_ai.tests.test_doctype_descriptions`. Expected: OK.
- [ ] **Step 6: Commit** — `feat(routing): routing gives a C/D ticket its owner and no Task (CHG-020)`.

### Task 6: Changelog and the whole check

**Files:**
- Modify: `CHANGELOG.md` (`## [Unreleased]`, a `### Changed` entry)

- [ ] **Step 1: Write the entry** (Vietnamese, one bullet): bot chỉ tạo Task trong lượt do người có quyền ra lệnh bấm "Duyệt hướng xử lý"; lượt tạo phiếu, `@ai` thường, trả lời của người tạo phiếu chỉ liệt kê Task trong câu mời duyệt; `api_create_record` không tạo Task; định tuyến C/D không còn tạo Task, công tắc đổi tên "Tự gán người"; KPI "phiếu C có Task trong 3 ngày" nay đo cả tốc độ duyệt; `resolve_on_tasks_done` chỉ áp dụng phiếu có Task đã duyệt; Task cũ giữ nguyên; cần `bench migrate` để form đổi nhãn (CHG-020).
- [ ] **Step 2: Run every module touched in Tasks 1-5 once more, plus `erp_ai.agent.test_kpi`, `erp_ai.agent.test_lifecycle`, `erp_ai.agent.test_messages`.** Expected: each OK apart from the pre-existing failures.
- [ ] **Step 3: `pre-commit run --files` on every file changed in Tasks 1-6.** Expected: all hooks pass.
- [ ] **Step 4: Commit** — `docs(changelog): CHG-020 Tasks only after approval (CHG-020)`.
