# CHG-022: nút "Gỡ" — gỡ việc bot đã làm rồi cho bot làm lại theo hướng khác

- Ngày: 2026-12-08. Phần 2 của yêu cầu CHG-020 ("bấm không duyệt thì bot gỡ việc đã làm rồi đổi hướng"; người dùng chọn
  hướng A: bot liệt kê việc sẽ gỡ, người bấm "Gỡ và làm lại").
- Người dùng chốt 2026-12-08: nút "Gỡ" nằm cạnh "Chưa đạt"; gỡ **mọi** bản ghi bot đã tạo hay sửa trên phiếu mà còn gỡ
  được (phương án b); "làm luôn theo đề xuất".
- Dựa trên CHG-021 (đang làm cùng ngày): nút gắn vào `messages.button_message(shaped)`, không còn "tin cuối". Code của
  CHG-022 bắt đầu sau khi CHG-021 xong trên develop.

## Vì sao

Bot làm sai (Task rác, sửa nhầm bản ghi) thì người dùng hiện phải tự dọn trong Desk theo nhật ký trước/sau
(README "Hoàn tác bằng tay": bot không có công cụ hoàn tác). Nút "Chưa đạt" chỉ hỏi lại, không gỡ gì, và không hiện khi
phiếu còn Task mở, tức đúng lúc bot vừa tạo Task.

## Mục tiêu, không làm, thất bại

- Mục tiêu: một người có quyền ra lệnh bấm "Gỡ", thấy danh sách việc sẽ gỡ và việc giữ lại, bấm "Gỡ và làm lại": bản ghi
  bot tạo bị xóa, bản ghi bot sửa được trả giá trị cũ, rồi bot đề xuất một hướng khác chờ "Cho bot làm".
- Không làm: gỡ phân loại, nhãn, người phụ trách, gợi ý xử lý trên chính phiếu (bot làm khi phân tuyến; người sửa tay và
  bot học từ đó); gỡ tin trong khung chat; gỡ đề xuất code (thẻ đề xuất đã có Từ chối / Hoàn tác); khôi phục bản ghi
  bot đã xóa; đổi ai được duyệt kết quả; prod.
- Thất bại dù chạy đúng code: gỡ mất việc người đã sửa sau bot; danh sách người thấy khác việc thật sự bị gỡ; sau khi gỡ
  bot ghi lại y như cũ mà không ai duyệt; nút không hiện khi phiếu còn Task mở.

## Cách đã cân nhắc

1. **Chọn: code tự tính và tự gỡ theo nhật ký.** `ERP AI Log` đã có từng lời gọi ghi của bot (`actions`) và giá trị
   trước/sau đầy đủ (`value_before`/`value_after`, khóa `<tool>#<n>`). Danh sách chắc chắn, giống nhau giữa lúc xem và
   lúc gỡ; không tốn lượt model.
2. Bot (model) liệt kê và tự gỡ bằng tool. Bỏ: bot cần `api_delete_record` (chỉ có khi "Toàn quyền" bật), dễ sót hay gỡ
   nhầm, và danh sách bot viết có thể khác việc nó làm.
3. Chỉ hiện danh sách để người gỡ tay. Bỏ: đó là hiện trạng (README), không phải điều người dùng muốn.

## Thiết kế

### Ai, ở đâu

- Nút "Gỡ" (màu `danger`) hiện dưới tin mang nút (`button_message`) khi `actions` là `confirm` (cạnh "Xác nhận xong,
  đóng phiếu" và "Chưa đạt") **hoặc** `blocked` (dưới dòng "còn N Task đang mở"), và khi còn ít nhất một việc gỡ được.
- Chỉ người bấm được "Cho bot làm" (`lifecycle.order_giver`, `viewer.can_order`) thấy và bấm được "Gỡ". Người tạo phiếu
  không có quyền ra lệnh vẫn chỉ có hai nút cũ.
- `last_message_actions` thêm khóa `undo_count` (số việc gỡ được, 0 khi không tính) cho `confirm`/`blocked`.

### Việc gỡ được (module mới `erp_ai/agent/undo_work.py`)

Nguồn: các dòng `ERP AI Log` `entry_type = reason` của phiếu, cũ trước mới sau; mỗi mục `actions` có `ok = true` của
`api_create_record`, `create_task`, `api_update_record`, `api_delete_record`, `api_submit_record`, `api_call_method`.
Snapshot của lời gọi ghi chung lấy từ `value_before`/`value_after` cùng dòng: khóa `<tool>#<n>`, khớp với mục `actions`
cùng tool và cùng `name` (khóa `n` có thể lệch vị trí vì thông báo được chèn đầu danh sách sau khi đánh số; không khớp
được đúng một mục thì việc đó vào "giữ lại", lý do "không rõ bản ghi").

Bỏ qua lời gọi cũ hơn lần gỡ gần nhất của cùng bản ghi (đọc từ các dòng gỡ, xem "Nhật ký"). Gom theo bản ghi
`(doctype, name)`:

| Bot đã | Gỡ là | Giữ lại (kèm lý do) khi |
|---|---|---|
| tạo (`api_create_record`, `create_task`) | xóa bản ghi (`frappe.delete_doc`, vào Deleted Document) | không còn bản ghi (bỏ hẳn, không liệt kê); `docstatus != 0` ("đã submit"); `modified_by != AGENT_USER` ("người đã sửa sau bot"); DocType là `DocType` ("gỡ tay") |
| chỉ sửa (`api_update_record`) | trả mỗi trường về giá trị trước lần sửa đầu tiên của bot (bảng con thay cả bảng), `save` | không còn bản ghi; `docstatus != 0`; giá trị hiện tại của các trường đó khác giá trị sau lần sửa cuối của bot ("người đã sửa sau bot"); thiếu snapshot ("thiếu giá trị cũ") |
| xóa, submit, gọi hàm | — | luôn: "bot đã xóa, khôi phục tay từ Deleted Document" / "đã submit" / "gọi hàm, không biết đã đổi gì" |

Bản ghi bot tạo rồi sửa: chỉ một việc "xóa". Thứ tự gỡ: bản ghi có lời gọi mới nhất gỡ trước (Task bot tạo sau Project
thì xóa Task trước). Đề xuất của phiếu chưa xong hoặc đã áp dụng thì thêm vào "giữ lại" với lý do "dùng nút trên thẻ đề
xuất" (lệnh bench, console: "không hoàn tác được").

Hàm:

- `plan(ticket) -> {"undo": [item], "keep": [item], "token": str}`; `item = {doctype, name, kind, label, reason?}`,
  `kind` là `delete` hoặc `restore`; `label` tiếng Việt, ví dụ `Xóa Task TASK-2026-00012`, `Trả lại Employee
  HR-EMP-0003: Chức danh, Bộ phận` (nhãn trường từ meta). `token`: băm của danh sách `undo` (doctype, name, kind, tên
  dòng log của lời gọi mới nhất).
- `run(ticket, person) -> {"done": [item], "failed": [item]}`: gỡ từng việc trong savepoint riêng, như người bấm,
  `ignore_permissions` chỉ trên đúng bản ghi đó (đã kiểm ở `plan`: bot tạo hoặc bot sửa). Lỗi lúc gỡ (ví dụ
  `LinkExistsError`) trả savepoint và vào `failed` với lý do ngắn. Một commit giữa chừng (DDL của Custom Field) giữ phần
  đã gỡ, như `site_api._write`.

### Endpoint (`erp_ai/ticket_panel.py`)

- `undo_preview(ticket)` (GET): kiểm cửa panel, `order_giver`, tin mang nút có `actions` `confirm`/`blocked`; trả
  `plan(ticket)`. Không ghi gì.
- `undo_work(ticket, token)` (POST): cùng các kiểm trên, thêm `lifecycle.order_refusal` (bot tắt) và bot đang chạy trên
  phiếu (`ORDER_BUSY`), như `approve_steps`; `plan(ticket)["token"] != token` thì từ chối "Việc của bot đã đổi, bấm Gỡ
  để xem lại". Rồi `undo_work.run`, ghi nhật ký, và nếu có ít nhất một việc đã gỡ thì ghi tin của người bấm (xem dưới)
  để gọi bot; không gỡ được việc nào thì báo lỗi kèm lý do, không ghi tin.

### Nhật ký

Một dòng `bot_action` (`run_log.write_bot_action`, `trigger = scheduled_job` như `resolve_by_person`), `instructor` là
người bấm; mỗi việc một mục tool `undo_bot_work`, `doctype`, `name`, `ok`, `value_before` (giá trị lúc trước khi gỡ),
`value_after` (giá trị đã trả, hoặc rỗng khi xóa), `reason` khi lỗi. `plan` đọc các mục `ok` của tool này để biết bản ghi
nào đã gỡ và từ lúc nào. Cảnh báo phân quyền hằng ngày chỉ đọc dòng `reason`, nên lần gỡ không bị báo là bot đổi role.

### Bot làm lại

- Tin của người bấm: dòng đầu `prompts.UNDO_REDO_TEXT` ("Gỡ và làm lại: tôi đã gỡ việc bot làm, bot đề xuất hướng
  khác."), rồi mỗi việc một dòng `- Đã gỡ: <label>` / `- Giữ lại: <label> (<lý do>)` / `- Gỡ lỗi: <label> (<lý do>)`.
- `messages.is_redo_order(ticket, message_name)`: dòng đầu đúng `UNDO_REDO_TEXT`, các dòng sau bắt đầu bằng `- `.
  Runner đặt `redo_run` vào `ToolContext`/`GrantInputs` như `approval_run`.
- Lượt làm lại không có tool ghi: `GRANT_TABLE` thêm `not inputs.redo_run` cho `task_write`, `change_propose`,
  `console_propose`, `site_admin`, `site_unrestricted`. Còn `read`, `ticket_write` (post_comment). Dòng
  `steps_tools_text` nêu các tool mà "Cho bot làm" sẽ mở (tính như `_instructor_tools`, với `redo_run` tắt), để bot ghi
  bước vào `approval_steps`. Không thêm `no_instructor_text`.
- Khối việc `TASK_REDO` thay `TASK_COMMENT` khi tin gọi bot là tin làm lại: hướng cũ không đạt, không lặp lại; đăng
  `post_comment kind=de_xuat` một hướng khác, nói ngắn khác hướng cũ ở đâu, bước bot làm ghi vào `approval_steps`;
  không rõ vì sao hướng cũ sai thì hỏi một câu (`kind=hoi`).

### Panel (`erp_ai/public/js/agent_status_indicator.js`)

```
[Xác nhận xong, đóng phiếu] [Chưa đạt] [Gỡ]          (hoặc dưới "Chưa đóng phiếu được: còn 2 Task…": [Gỡ])

bấm Gỡ →  Bot sẽ gỡ:
          - Xóa Task TASK-2026-00012
          - Trả lại Employee HR-EMP-0003: Chức danh
          Giữ lại:
          - Server Script Đồng bộ kho (người đã sửa sau bot)
          Bản ghi bị xóa vẫn còn trong Deleted Document.
          [Gỡ và làm lại] [Thôi]
```

Một lời gọi mỗi lúc (`panel.deciding`), lỗi hiện ở `errorEl` (`refusalText`), xong thì đọc lại luồng. Chữ hiển thị bằng
`textContent`.

## Kiểm thử (viết test hỏng trước)

- `undo_work.plan`: tạo → xóa; sửa → trả giá trị trước lần sửa đầu; tạo rồi sửa → một việc xóa; người sửa sau bot →
  giữ lại; đã submit → giữ lại; xóa/submit/gọi hàm → giữ lại; bản ghi đã mất → không liệt kê; lời gọi trước lần gỡ → bỏ
  qua; thứ tự mới trước; khóa `<tool>#<n>` lệch vị trí vẫn khớp đúng bản ghi; token đổi khi danh sách đổi.
- `undo_work.run`: xóa thật, trả giá trị thật (cả bảng con); một việc lỗi không làm hỏng việc khác.
- Endpoint: người không có quyền ra lệnh bị từ chối; token cũ bị từ chối; bot tắt / đang chạy bị từ chối và không gỡ gì;
  gỡ xong có dòng `bot_action` và tin `UNDO_REDO_TEXT`; không gỡ được gì thì không có tin.
- `last_message_actions`: `undo_count` ở `confirm` và `blocked`; 0 khi không còn gì gỡ.
- Runner/registry: lượt làm lại không có tool ghi, có dòng `steps_tools_text`, có `TASK_REDO`; tin gõ tay khác không phải
  lượt làm lại.

## Bot (người làm) tự quyết

- Nút chỉ cho người có quyền ra lệnh; gỡ chạy như người bấm, không qua tài khoản agent.
- Lượt làm lại không có tool ghi, hướng mới phải qua "Cho bot làm" (người vừa từ chối việc của bot, để bot ghi lại ngay
  là lặp lại đúng vấn đề).
- Không gỡ thay đổi trên chính phiếu và không đụng đề xuất code; DocType do bot tạo không tự xóa.
- Không ghi bài học (FEAT-008) từ lần gỡ; có thể thêm sau.
- Tên hàm, câu chữ cụ thể, thứ tự commit, cập nhật README ("Hoàn tác bằng tay"), CHANGELOG, ADR-050.
