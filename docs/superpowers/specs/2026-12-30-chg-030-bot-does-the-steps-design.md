# CHG-030: bước chờ duyệt là việc bot tự làm, không phải tạo Task

- Ngày: 2026-12-30
- Yêu cầu: phiếu "danh sách việc tự động, dashboard theo dõi đơn hàng" có 6 bước chờ duyệt đều là "Tạo Task: …". Người
  dùng: "bot không nên tạo task mà nên tự làm luôn, chứ tạo task thì bot không làm được gì". Đã duyệt đề xuất, chọn A
  (bỏ quy ước Task trong 3 ngày).
- Thay phần "Chia việc là Task" của CHG-010 và CHG-020. Giữ của CHG-020: Task chỉ tạo trong lượt bấm "Cho bot làm".

## Vì sao

Prompt phiếu đầu mục C coi mọi dòng "Chia việc" là Task chờ duyệt. Lượt sau khi bấm chỉ làm đúng các bước đã liệt kê,
nên bot có tool tạo Custom Field, Report, Workspace mà vẫn chỉ tạo Task.

## Mục tiêu, không làm, thất bại

- Mục tiêu: mỗi bước chờ duyệt là một thay đổi thật; bấm một lần thì bot làm, không đủ lượt thì báo phần đã làm và đưa
  các bước còn lại dưới nút mới.
- Không làm: bỏ lần bấm (cấu hình site vẫn chờ bấm, CHG-028); tự chạy đợt kế; tự bật script; xóa Task đã có.
- Thất bại: bot vẫn tạo Task khi không ai nhờ; hoặc hết lượt gọi giữa chừng mà không báo gì.

## Cách đã cân nhắc

1. **Chọn.** Đổi lời dặn để bước là việc thật, chia đợt theo giới hạn sẵn có của lượt chạy.
2. Giữ Task, cho bot tự làm từng Task. Bỏ: vẫn sinh Task rác, thêm trạng thái phải theo dõi.

## Thiết kế

- **Prompt.** `OWN_DECISIONS_BLOCK`: bước là thay đổi thật, bot không tạo Task để chia việc; độ phức tạp 3 thì chia thành
  bước bot tự làm. `TASK_CATEGORY_C`: Chia việc ghi rõ bot hay người làm; việc bot vào `approval_steps`, việc người vào
  Hướng xử lý. `TASK_APPROVAL_BLOCK` và `RULE_6_ACT`: Task chỉ khi có người nhờ rõ.
- **Chia đợt.** Lượt do nút "Cho bot làm" mở có thêm dòng nêu số lượt gọi (`max_turns_per_run`) và thời gian
  (`JOB_TIMEOUT_S`): làm trọn từng bước, dành lượt cuối để báo và ghi các bước còn lại vào `approval_steps`.
- **Report có code lưu ở trạng thái tắt**, như Server Script: Query Report, Script Report, hoặc có `query`,
  `report_script`, `javascript`. Report đang chạy loại này không sửa được, chỉ tắt được. Report Builder không đổi.
- **Bỏ quy ước 3 ngày**: dòng quy ước trong prompt, nhắc mốc `task_missing`, mục "Đầu mục C/D chưa có Task" của báo cáo
  08:00, ô `task_due_days`, KPI 5 (hai trường, dòng báo cáo, mục tiêu). Số KPI 6 giữ nguyên tên. Cột cũ trong cơ sở dữ
  liệu còn nguyên. Patch gỡ khóa `c_task_in_3_days_pct` khỏi `kpi_targets` đã lưu, nếu không form từ chối lưu.

## Người làm tự quyết

- Không chặn `create_task` bằng code trong lượt duyệt: người có thể nhờ tạo Task thật; prompt lo phần còn lại.
- Chia đợt do bot tự ước lượng theo số lượt, không đếm bước cứng.
