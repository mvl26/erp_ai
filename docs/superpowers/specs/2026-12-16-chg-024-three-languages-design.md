# CHG-024: erp_ai bằng tiếng Việt, tiếng Anh và tiếng Nhật; tiếng Nhật cho nhãn hay dùng của phần lõi

- Ngày: 2026-12-16
- Yêu cầu: "tôi cần dịch phần mềm thành 3 ngôn ngữ tiếng anh, tiếng việt và tiếng nhật", rồi "làm thử erp_ai trước,
  phần lõi chọn dịch qua Translation", "làm luôn đi" (không hỏi thêm).

## Hiện trạng (develop 48fc49a)

- Frappe 16 dịch bằng gettext: chuỗi trong `_()` (Python), `__()` (JS) và nhãn trong JSON của DocType/Report được
  trích ra `locale/main.pot`; bản dịch nằm trong `locale/<lang>.po`, `bench build` biên dịch ra
  `sites/assets/locale/<lang>/LC_MESSAGES/<app>.mo`. Bản ghi DocType `Translation` của site đè lên file.
- Frappe không coi `en` là ngôn ngữ gốc ở đâu cả (trừ việc dịch giá trị nhóm ở sidebar danh sách), nên app viết gốc
  tiếng Việt vẫn có `en.po` được.
- Frappe, ERPNext, HRMS, Helpdesk có `vi.po`, không app nào có `ja.po`. Ngôn ngữ `ja` đã bật trên site.
- erp_ai viết gốc tiếng Việt. Đã trích được 675 chuỗi (phần lớn nhãn và mô tả DocType); bảng "Trao đổi với bot" và
  Miyano bot (`public/js/agent_status_indicator.js`) viết cứng ~66 hằng chữ; một phần thông báo server đã có `_()`.
- Helpdesk SPA có `window.__` và tải bản dịch sau khi app chạy (`helpdesk.api.general.get_translations`), nên chữ
  dịch lúc script khởi động có thể ra tiếng Việt.
- Test của Frappe chạy với `frappe.local.lang = "en"`; job nền chạy theo ngôn ngữ của user của job.

## Quyết định

1. **Gốc tiếng Việt.** Thêm `erp_ai/locale/en.po`, `ja.po` và `vi.po` (`vi.po` chỉ cho các chuỗi gốc tiếng Anh, như
   tên cột báo cáo `Category`). Không đổi chuỗi gốc sang tiếng Anh.
2. **Chỉ dịch chữ hiện theo người xem**: nhãn, mô tả, lựa chọn của DocType và Report; bảng bot và Miyano bot; câu
   trạng thái, lý do từ chối, danh sách gỡ mà server trả cho bảng bot; thông báo lỗi trên đường người bấm (ticket
   panel, support chat, bài học, đề xuất).
3. **Không dịch nội dung**: câu bot viết (trả lời, đề xuất, báo cáo, email), prompt và kết quả công cụ gửi model, lỗi
   chặn tài khoản agent. Những chỗ này chạy trong job theo ngôn ngữ của tài khoản bot, dịch ở đó sẽ đổi chữ model đọc
   hoặc chữ lưu vào phiếu. Tiêu đề email báo bot trả lời (`reply_notice`) bỏ `_()` để giữ tiếng Việt như nội dung.
4. **JS dịch lúc hiện**: mỗi hằng chữ thành hàm `() => __("…")`, gọi khi dựng phần tử. `__` cục bộ gọi `window.__`
   nếu có, không có thì trả nguyên chữ.
5. **Python dịch lúc trả lời**: hằng ở mức module đánh dấu bằng `N_()` (chỉ để trích), dịch bằng `_()` ở chỗ dùng;
   câu có biến dùng `{0}`/`{name}` và `.format()`, không f-string trong `_()`.
6. **Phần lõi tiếng Nhật qua `Translation`**: một file dữ liệu trong erp_ai (nguồn → tiếng Nhật) được nạp một lần
   (patch cho site đã có, `seed_once` cho cài mới, theo CHG-013): chỉ thêm bản ghi `ja` chưa có, không sửa bản ghi
   người đã tạo hay sửa. Không dùng fixtures vì fixtures xóa và ghi lại mỗi lần migrate.
7. **Chọn chuỗi phần lõi** (không có số liệu dùng thật; miyano là site dev): chuỗi ngắn (≤ 60 ký tự, không HTML,
   không ngữ cảnh, không số nhiều) xuất hiện ≥ 5 chỗ trong Frappe, ≥ 8 chỗ trong ERPNext, và chuỗi của các màn hình
   phiếu phía agent trong Helpdesk cùng chuỗi Helpdesk xuất hiện ≥ 3 chỗ. Khoảng 900 chuỗi.
8. Bản dịch do Claude soạn; cần người biết tiếng Nhật duyệt trước khi dùng thật.

## Ngoài phạm vi đợt này

- Thông báo kiểm tra khi lưu `ERP AI Setting` (chỉ quản trị viên thấy), lỗi trên đường bot, dòng "Đang làm: …" phát
  từ job (`run_status`).
- Các dòng trong ô "Gỡ" (`undo_work.plan`): cùng danh sách đó vào tin của người gửi cho bot, dịch ở đây thì bot đọc
  tiếng của người bấm; cần tách chữ hiện khỏi chữ lưu trước.
- Nhãn dòng/cột tiếng Việt trong ba báo cáo (`ERP AI KPI Weekly`, `ERP AI Accuracy`, `ERP AI Cost`): một số là giá
  trị dữ liệu (dòng "Tổng", kết luận "Đạt"), cần xem từng chỗ.
- Nút hành động "Trao đổi với bot" trên header phiếu: Helpdesk đọc nhãn một lần khi script chạy, nên lần tải trang
  đầu khi Helpdesk chưa có bản dịch có thể còn tiếng Việt.
- Bot trả lời theo ngôn ngữ người hỏi.
- miyano_erp, assetcore, miyano_hrm.

## Kiểm thử

- Mọi chuỗi trích được từ code erp_ai có bản dịch `en` (không còn chữ tiếng Việt) và `ja`; chuỗi gốc tiếng Anh có
  `vi`; giữ nguyên biến `{…}`.
- Người dùng `ja`/`en`/`vi` nhận thông báo của bảng bot và câu trạng thái bot đúng ngôn ngữ.
- Mọi chữ tiếng Việt trong script bảng bot nằm trong `__()` và được dịch lúc hiện, không lúc khởi động.
- Nạp bản dịch phần lõi: `ja` thấy `保存` cho `Save`; chạy hai lần không trùng; bản ghi người đã sửa giữ nguyên.
- Tiêu đề email báo bot trả lời giữ tiếng Việt khi job chạy bằng `en`.

## Triển khai

`bench build --app erp_ai` (biên dịch `.mo`), `bench migrate` (patch nạp bản dịch phần lõi), cài lại script của bảng
(`bench --site <site> execute erp_ai.install._ensure_agent_status_script`), `bench --site <site> clear-cache`, khởi
động lại web và worker. Trên prod: kiểm ngôn ngữ của người dùng trước (người đang để `en` sẽ thấy erp_ai bằng tiếng
Anh) và cần người duyệt.
