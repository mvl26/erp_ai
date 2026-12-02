# Bot chỉ tạo Task sau khi người duyệt (CHG-020) — thiết kế ngắn

Ngày: 2026-12-02. Nguồn: người dùng thấy bot tạo nhiều Task rác không cần thiết, muốn "user duyệt thì bot mới tạo
task". Phần thứ hai của cùng yêu cầu (bấm "Không duyệt" thì bot gỡ việc đã làm rồi đổi hướng, người dùng chọn hướng A:
bot liệt kê việc sẽ gỡ, người bấm "Gỡ và làm lại") là thay đổi kế tiếp, thiết kế riêng.

## Vì sao

Hiện có hai đường tạo Task, không đường nào qua duyệt:

1. Phân tuyến: `runner._task_unit` gọi `route_ticket.create_routed_task` cho mọi phiếu C/D mà bot vừa gán người
   (`RouteDecision.needs_task`). Task trùng tiêu đề phiếu, không có ước lượng, giao cho người phụ trách.
2. Tool `create_task`: nhóm `task_write` được cấp ở mọi lượt có người ra lệnh, từ L1. Với phiếu C, `TASK_CATEGORY_C`
   dặn "tạo luôn" từng dòng Chia việc của BA note, ở lượt tạo phiếu và lượt `@ai`. Phiếu do người có role ERP AI
   Instructor tạo được tính là lệnh (CHG-010), nên lượt tạo phiếu đã có tool.

Trên site miyano, phiếu 43454 có 4 Task (1 Task phân tuyến 0 giờ, 3 Task Chia việc) và phiếu 43284 có 3 Task.

## Mục tiêu, không làm, thất bại

- Mục tiêu: bot không tạo Task nào trước khi người có quyền ra lệnh bấm "Duyệt hướng xử lý". Khi người đó bấm, bot
  tạo đúng các Task đã liệt kê trong hướng xử lý, mỗi Task có ước lượng giờ.
- Không làm: gỡ việc khi "Không duyệt" (thay đổi sau); CHG-019; xóa hay sửa Task đã có; đổi ai có quyền duyệt; ghi
  bản ghi khác qua `api_create_record` (DocType khác Task giữ nguyên). Nút "Duyệt hướng xử lý" chỉ hiện dưới hướng xử lý
  mới nhất, nên Task bot mới nêu trong trả lời `@ai` sau đó chưa có nút; CHG-019 lo phần này (quyết định khi rà soát
  cuối 2026-12-02).
- Thất bại dù chạy đúng code: bot không còn mời duyệt Task, nên không còn cách nào để bot tạo Task; hoặc Task vẫn ra
  bằng đường vòng (`api_create_record` với DocType Task).

## Cách đã cân nhắc

1. **Chọn.** Chặn trong code theo lượt bấm "Duyệt hướng xử lý" đang có. Nhỏ, chặn Task rác ngay. Nút chỉ hiện khi
   bot viết đúng câu mời duyệt (`APPROVE_GUIDANCE_OFFER`); CHG-019 sửa chỗ đó sau mà không đổi chốt.
2. Làm CHG-019 trước, rồi chặn theo nút "Cho bot làm" của nó. Chắc hơn nhưng plan CHG-019 khoảng 9 bước, Task rác
   còn ra đến khi xong.
3. Tạo Task ở dạng nháp, duyệt mới mở. Bỏ: vẫn sinh bản ghi, đúng điều người dùng muốn tránh.

Người dùng chọn cách 1 ngày 2026-12-02.

## Thiết kế

**Lượt duyệt.** Một lượt là lượt duyệt khi trigger là `comment_mention`, tin gọi bot (đúng tin `message_name`) có nội
dung sau `strip()` bằng `prompts.APPROVE_GUIDANCE_TEXT`, và lượt có người ra lệnh (`authority.run_instructor` đã đọc
tác giả của đúng tin đó). Runner tính một lần, ở một hàm, rồi đặt `approval_run` vào `ToolContext` và `GrantInputs`.
CHG-019 sau này chỉ thay cách nhận biết trong hàm đó.

**Chốt.**

- `registry.GRANT_TABLE`, nhóm `task_write`: thêm điều kiện `inputs.approval_run`. Các điều kiện cũ giữ nguyên.
- Handler `create_task` tự kiểm `ctx.approval_run` và từ chối khi không phải lượt duyệt, như các handler khác tự kiểm
  công tắc của mình.
- `site_api.api_create_record` luôn từ chối DocType Task, lý do nói dùng `create_task`. Task chỉ có một đường tạo, nên
  luôn có ước lượng, chống trùng tiêu đề và trần số Task mỗi lượt. Lượt nào có `api_create_record` thì có người ra
  lệnh và từ L1, nên lượt duyệt đó cũng có `create_task`. Sửa, xóa Task qua tool chung giữ nguyên.

**Phân tuyến.** Bỏ bước (u3): `RouteDecision.needs_task`, `runner._task_unit`, `route_ticket.create_routed_task`,
`TaskSharingDisabled`, dòng `ROUTE_TASK` và câu `TASK_REQUEST`. Mã hành động `create_routed_task` giữ trong
`daily_report` để dòng log cũ vẫn hiện. Công tắc `auto_assign_enabled` đổi nhãn "Tự gán người và tạo Task" thành
"Tự gán người", mô tả sửa theo.

**Prompt.**

- `RULE_6_ACT`: bỏ "tạo Task" khỏi việc làm luôn; thêm "Task chỉ tạo sau khi người bấm Duyệt hướng xử lý".
- `TASK_CATEGORY_C`: thay "Nếu có tool create_task, tạo luôn các Task đó…" bằng: các việc trong Chia việc là Task chờ
  duyệt; hướng xử lý kết thúc bằng câu mời duyệt nêu sẽ tạo các Task đó (tiêu đề, giờ).
- Một khối mới (ví dụ `TASK_AWAITS_APPROVAL`) ghép vào lượt không phải lượt duyệt khi một lượt duyệt cùng phiếu sẽ có
  `task_write` (cùng mức, cùng ngưỡng, có người ra lệnh). Khối nói tạo Task là bước bot làm sau khi duyệt, nên tính vào
  câu mời duyệt dù lượt này không có tool. Không có khối này thì luật "bước bot làm được bằng tool được cấp" khiến bot
  không mời duyệt Task.
- Dòng về tin `APPROVE_GUIDANCE_TEXT` trong `OWN_DECISIONS_BLOCK`: thêm "Task đã liệt kê thì tạo bằng create_task,
  đúng tiêu đề và giờ đã nêu".
- `TASK_TICKET_IS_ORDER` (CHG-010): thêm "Task vẫn chờ duyệt".

**Hệ quả cần ghi trong CHANGELOG.**

- KPI 5 (`c_task_in_3_days_pct`, phiếu C có Task trong 3 ngày) giữ công thức, nhưng nay đo cả tốc độ duyệt.
- `resolve_on_tasks_done` chỉ còn áp dụng cho phiếu có Task đã duyệt.
- Task đã có không bị đụng.
- Cần `bench migrate` để form đổi nhãn công tắc; phần còn lại chỉ cần restart.

## Kiểm thử (viết test hỏng trước)

- Grant: `task_write` không có khi `approval_run` sai; có khi đúng và đủ điều kiện cũ.
- Runner: `approval_run` đúng với tin `APPROVE_GUIDANCE_TEXT` của người ra lệnh; sai với tin khác, người không có
  quyền, trigger khác, lượt soạn bài KB.
- `create_task` từ chối ngoài lượt duyệt; `api_create_record` từ chối DocType Task.
- Phân tuyến phiếu C/D: không tạo Task, dòng phân tuyến không nhắc Task. Các test cũ của Task phân tuyến được sửa
  hoặc bỏ theo, có ghi chú `# CHG-020`.
- Prompt: `TASK_CATEGORY_C` không còn "tạo luôn"; khối chờ duyệt có đúng ở lượt cần có, không có ở lượt duyệt.

## Bot (người làm) tự quyết

- `api_create_record` từ chối Task ở mọi lượt, kể cả lượt duyệt (một đường tạo duy nhất).
- Task tạo sau duyệt không tự gán cho ai, như `create_task` hiện nay. Task phân tuyến cũ có gán người phụ trách; người
  đó vẫn có ToDo của chính phiếu.
- Bỏ hẳn code Task phân tuyến thay vì để lại không dùng.
- Câu chữ cụ thể của lý do từ chối và của khối prompt mới, tên trường `approval_run`.
