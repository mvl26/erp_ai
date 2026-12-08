# CHG-021 No Bot Comments Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The bot never writes a ticket Comment again; everything it used to say there is a bot message in the "Trao đổi với bot" panel.

**Architecture:** Each of the five comment writers is changed to `messages.add_message` under the agent session, or dropped (the proposal comment). The server refuses an agent `Comment` on HD Ticket. The panel keeps its buttons under the newest bot reply when only system notices follow it.

**Tech Stack:** Frappe (Python), Helpdesk, the panel's HD Form Script (`erp_ai/public/js/agent_status_indicator.js`).

**Spec:** `docs/superpowers/specs/2026-12-08-no-bot-comments-design.md`

## Global Constraints

- Every new or changed behaviour gets a failing test first (CLAUDE.md rule 2); no skip or xfail (rule 3).
- Tests: from the bench root, `flock apps/erp_ai/.team/miyano-site.lock bench --site miyano run-tests --module <dotted module>`. Judge by the output: an `OK` line and no `FAILED` line (run-tests exits 0 on failures).
- A bot message is owned by `AGENT_USER` (`ai.agent@miyano.com.vn`); it never starts a run (`handlers.message_after_insert`).
- Message content is plain text (`ERP AI Message.content` is a Code field; the panel uses `textContent`): no `escape_html`, no HTML tags.
- Commit after each task, message ending `(CHG-021)` and the Co-Authored-By line. No push, no prod.

## Review Focus

- An old ticket whose BA note is a comment from before CHG-021 must not get a second BA note, nor a "chưa có BA note" reminder (Task 2 tests both).
- A system notice that arrives after the bot's reply with steps must not take away "Cho bot làm", and the click must still be accepted (Task 6).
- The result line of an applied proposal must leave "Xác nhận xong" under the bot's reply (Task 6).
- The change job's result line is owned by the agent even though the job runs as the approver; no run is queued for it (Task 5).
- Frappe's automatic agent comments (`Info`, `Assigned`, `Shared`) on a ticket, and agent comments on other doctypes, must still save (Task 7).

---

### Task 1: Drop the proposal comment

**Files:**
- Modify: `erp_ai/agent/tools/propose_change.py` (remove `_comment`, `CONSOLE_COMMENT_LINE`, `OPEN_PROPOSAL_LABEL` if unused, the Comment-permission check in `_entry_refusal`, `NO_COMMENT_PERMISSION`, `COMMENT_DOCTYPE`; `_insert` returns `{"ok", "proposal", "status"}`)
- Modify: `erp_ai/agent/prompts.py` (lines about "nút Duyệt trong comment": in the code-change rules, the console rules and `ACT_NOW_BLOCK`; the buttons are "trên thẻ đề xuất trong khung Trao đổi với bot")
- Modify: `erp_ai/tests/test_architecture.py` (remove `check_comment_signs_only_when_one_click`, `check_propose_change_builds_no_target_itself` and their tests: the function they check is gone)
- Test: `erp_ai/agent/tools/test_propose_change.py`

- [ ] **Step 1: Failing test** `test_proposal_writes_no_ticket_comment`: a successful `propose_file_change` (and a bench-command proposal) leaves zero `Comment` rows `{reference_doctype: "HD Ticket", reference_name: ticket, comment_type: "Comment"}` and its result has no `"comment"` key. Replace the existing assertions that read the comment's HTML.
- [ ] **Step 2: Run** `--module erp_ai.agent.tools.test_propose_change`; expect FAIL on the new test.
- [ ] **Step 3: Implement**, update the prompts, and remove the two architecture checks.
- [ ] **Step 4: Run** `test_propose_change`, `erp_ai.tests.test_architecture`, `erp_ai.agent.test_prompts` (if present); expect OK.
- [ ] **Step 5: Commit** `fix(proposals): a new proposal writes no ticket comment; its card in the panel carries the buttons (CHG-021)`

### Task 2: BA note as a bot message

**Files:**
- Modify: `erp_ai/agent/tools/write_ticket.py` (ba_note branch of `post_comment_tool`; remove `_post`; `_ba_note_filters`; tool description: drop "BA note là comment của phiếu")
- Modify: `erp_ai/agent/ops_data.py` (`tickets_with_ba_note`)
- Modify: `erp_ai/test_utils.py` (new helper)
- Test: `erp_ai/agent/tools/test_write_ticket.py`, `erp_ai/agent/test_ops_data.py`

**Interfaces:**
- Produces: `test_utils.insert_legacy_agent_comment(ticket: str, content: str) -> str`: a core `Comment` (type `Comment`, owner and modified_by `AGENT_USER`) inserted with `db_insert()` so no hook runs; returns its name. Tasks 2 and 7 use it for pre-CHG-021 data.
- Produces: `write_ticket.ba_note_count(ticket_name: str) -> int`: locked count of the bot's BA note messages (`{"ticket", "owner": AGENT_USER, "content": ["like", "**BA note**%"]}` on `MESSAGE_DOCTYPE`) plus legacy agent comments starting with the marker.

- [ ] **Step 1: Failing tests** in `test_write_ticket`: `test_ba_note_is_a_bot_message` (result has `"message"`; an ERP AI Message owned by the agent starts with `**BA note**\n`; `reply_kind` and `approval_steps` empty; no ticket Comment), `test_second_ba_note_refused_after_message` (REASON_BA_NOTE_EXISTS), `test_ba_note_refused_after_legacy_comment` (legacy comment via the helper → REASON_BA_NOTE_EXISTS). In `test_ops_data`: `tickets_with_ba_note` returns a ticket with a BA note message and one with a legacy comment, not one with a person's message starting with the marker.
- [ ] **Step 2: Run** both modules; expect the new tests to FAIL.
- [ ] **Step 3: Implement**: the ba_note branch posts with `_post_message(_ba_note_content(content), ctx)`; dedup via `ba_note_count`; `tickets_with_ba_note` unions messages (owner agent) and legacy comments.
- [ ] **Step 4: Run** `test_write_ticket`, `test_ops_data`, `test_due_checks`, `test_daily_report`; expect OK.
- [ ] **Step 5: Commit** `feat(agent): the BA note is a bot message in the panel; an old BA note comment still counts (CHG-021)`

### Task 3: Automatic close notices as bot messages

**Files:**
- Modify: `erp_ai/agent/lifecycle.py` (`_resolve_if_tasks_done`, `_close_if_silent`; import `add_message` inside the function: `messages` imports `lifecycle`)
- Test: `erp_ai/agent/test_lifecycle.py`

- [ ] **Step 1: Failing tests**: after `run_task_lifecycle` resolves a ticket, one ERP AI Message owned by the agent has `COMMENT_RESOLVED` text, no agent ticket Comment exists, and the `lifecycle_comment` action entry names `ERP AI Message` and that message. Same for `scan_silent_f_tickets` with `COMMENT_SILENT_CLOSED`. Update the tests that read the old comment.
- [ ] **Step 2: Run** `erp_ai.agent.test_lifecycle`; expect FAIL.
- [ ] **Step 3: Implement**: `add_message(ticket_name, content)` in place of `doc.new_comment(content)`; entry doctype `MESSAGE_DOCTYPE`.
- [ ] **Step 4: Run** `test_lifecycle`, `test_daily_report`; expect OK.
- [ ] **Step 5: Commit** `feat(lifecycle): the automatic Resolved and Closed notices are bot messages (CHG-021)`

### Task 4: Due reminders as bot messages

**Files:**
- Modify: `erp_ai/agent/due_checks.py` (`_remind_on_ticket`, `_people_text`; remove `MENTION`, `COMMENT_DOCTYPE`)
- Test: `erp_ai/agent/test_due_checks.py`

- [ ] **Step 1: Failing tests**: a due-soon reminder on a sendable ticket writes one agent ERP AI Message whose text ends `Người phụ trách: <full name>.`, with no `<span` and no ticket Comment; its key entry names `ERP AI Message`; a second run writes nothing. No assignee → `chưa có người phụ trách`.
- [ ] **Step 2: Run** `erp_ai.agent.test_due_checks`; expect FAIL.
- [ ] **Step 3: Implement**: `_people_text(users) -> str` joins `get_fullname(user)` with ", "; `_remind_on_ticket` calls `add_message(reminder.ticket, text)`.
- [ ] **Step 4: Run** `test_due_checks`; expect OK.
- [ ] **Step 5: Commit** `feat(due): reminders are bot messages naming the people in charge; reminder notices go out through the bot's chat notification (CHG-021)`

### Task 5: Proposal result line as a bot message

**Files:**
- Modify: `erp_ai/agent/changes/result_comment.py` (`post_result` writes `add_message(ticket, text)` with the plain joined lines, returns the message name; remove `post_restart_notice`, `COMMENT_TYPE_INFO`)
- Modify: `erp_ai/agent/changes/apply_job.py` (`_post_result` calls `authority.enter_agent_session()` first; False → return `"-"` and write nothing)
- Test: `erp_ai/agent/changes/test_result_comment.py`, `erp_ai/agent/changes/test_apply_job.py`

- [ ] **Step 1: Failing tests**: `post_result` under the agent session writes one ERP AI Message with the result text (no HTML escaping: a `<` in a reason stays `<`) and no `Info` Comment; `run_change` started as an instructor ends with the result message owned by `AGENT_USER` and no queued agent run for it. Remove the `post_restart_notice` tests; update tests that read the `Info` comment.
- [ ] **Step 2: Run** both modules; expect FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `test_result_comment`, `test_apply_job`, `test_apply_block`, `erp_ai.erp_ai_agent.doctype.erp_ai_change_proposal.test_erp_ai_change_proposal`; expect OK.
- [ ] **Step 5: Commit** `feat(proposals): the result of applying or undoing a proposal is a bot message in the panel (CHG-021)`

### Task 6: Buttons stay under the bot's reply when notices follow

**Files:**
- Modify: `erp_ai/agent/messages.py` (`thread`, `last_message_actions`)
- Modify: `erp_ai/ticket_panel.py` (`approve_steps`)
- Modify: `erp_ai/public/js/agent_status_indicator.js` (`messageRow` gets buttons from `message.actions`, not from being last)
- Test: `erp_ai/agent/test_messages.py`, `erp_ai/tests/test_ticket_panel.py`

**Interfaces:**
- Produces: `messages.is_notice(message: dict) -> bool`: a shaped bot message with `reply_kind == ""` and `kind != KIND_GUIDANCE`.
- Produces: `messages.button_message(shaped: list[dict]) -> dict | None`: the newest message once trailing notices are dropped; None when nothing is left.
- `last_message_actions(ticket, shaped)` decides on `button_message(shaped)`; `thread()` puts the result on that message; `approve_steps` compares `message` with `button_message(thread)`.

- [ ] **Step 1: Failing tests**: (a) a de_xuat reply with steps then a bot notice (`add_message` as agent, no kind): `thread()` gives the reply `actions == "order"` and the notice `""`; `approve_steps(ticket, reply)` succeeds. (b) The same, then a person's message: no message has actions. (c) A de_xuat reply on a ticket with an applied proposal, then a notice: the reply has `"confirm"`, and `decide_result(ticket, "reject")` is accepted.
- [ ] **Step 2: Run** `erp_ai.agent.test_messages`, `erp_ai.tests.test_ticket_panel`; expect FAIL.
- [ ] **Step 3: Implement**; in the JS, pass `Boolean(message?.actions)` where `index === messages.length - 1` was passed, and update the comments.
- [ ] **Step 4: Run** both modules and `erp_ai.tests.test_architecture`; expect OK.
- [ ] **Step 5: Commit** `fix(panel): a system notice after the bot's reply leaves its buttons in place (CHG-021)`

### Task 7: The server refuses an agent comment on a ticket

**Files:**
- Modify: `erp_ai/handlers.py` (`comment_before_insert(doc, method=None)`), `erp_ai/hooks.py` (`doc_events["Comment"]["before_insert"]`)
- Modify: test fixtures that insert a Comment as the agent (use `insert_legacy_agent_comment`)
- Test: `erp_ai/tests/test_handlers.py`

- [ ] **Step 1: Failing tests**: as `AGENT_USER`, `add_comment("Comment", "x")` on an HD Ticket raises `frappe.PermissionError`; as the agent, `add_comment("Info", …)` on the ticket and `add_comment("Comment", …)` on a Task still save; a person's ticket comment still saves.
- [ ] **Step 2: Run** `erp_ai.tests.test_handlers`; expect FAIL.
- [ ] **Step 3: Implement**: refuse when `frappe.session.user == AGENT_USER`, `doc.comment_type == "Comment"` and `doc.reference_doctype == "HD Ticket"`; message "Bot không ghi comment lên phiếu; bot nói trong khung Trao đổi với bot." Restart web and workers after the hook change (kill -TERM gunicorn master and workers; supervisor relaunches).
- [ ] **Step 4: Run the whole app** in one lock hold: `flock apps/erp_ai/.team/miyano-site.lock bench --site miyano run-tests --app erp_ai`. Fix each fixture that writes an agent ticket comment, then re-run until `OK`. Known: 4 Raven tests and one `test_install` test fail before this change; compare with develop before blaming this work.
- [ ] **Step 5: Commit** `feat(handlers): the agent account cannot write a ticket comment (CHG-021)`

### Task 8: Docs and the dev site

**Files:**
- Modify: `docs/team/adr/ADR-050.md` (Amendment 2), `CHANGELOG.md` (Unreleased: Changed), `README.md` (only lines saying the bot writes a comment)

- [ ] **Step 1:** Amendment 2 names the five writers, what each became, the guard and the notice rule for buttons; CHANGELOG states the user-visible change and the lost @mention email.
- [ ] **Step 2:** Reinstall the panel script on `miyano` (`bench --site miyano execute erp_ai.install._ensure_agent_status_script` under the lock, then commit) and restart.
- [ ] **Step 3: Commit** `docs: CHG-021 in ADR-050, CHANGELOG, README (CHG-021)`
