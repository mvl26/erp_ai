# CHG-021: bot không ghi comment lên phiếu nữa, mọi điều bot nói nằm trong khung "Trao đổi với bot"

- Ngày: 2026-12-08
- Yêu cầu: "tôi không muốn bot ghi vào comment nữa, kiểm tra xem bot có ghi nữa không và bỏ tính năng viết vào comment
  đi (chỉ viết và trao đổi trong khung chat với bot)". Người dùng duyệt hướng dưới đây: "đồng ý, làm luôn".
- Sửa ADR-050 (Amendment 2): ADR-050 giữ BA note, thông báo đóng phiếu tự động, nhắc hạn và comment Info của đề xuất
  là comment; nay tất cả vào khung chat.

## Hiện trạng (develop f70ca77)

Site dev `miyano`: comment cuối của tài khoản bot là 2026-11-19 (BA note, phiếu 43454). Code develop còn 5 chỗ ghi
comment lên HD Ticket:

| # | Chỗ ghi | Đứng tên |
|---|---------|----------|
| 1 | `propose_change._comment`: "Đề xuất … đang chờ duyệt" kèm link Duyệt / Từ chối | bot |
| 2 | `write_ticket._post`: BA note (`post_comment kind=ba_note`) | bot |
| 3 | `lifecycle`: phiếu tự Resolved khi mọi Task xong; tự Closed khi người tạo im lặng | bot |
| 4 | `due_checks._remind_on_ticket`: nhắc hạn, nhắc mốc, có @mention | bot |
| 5 | `result_comment.post_result`: kết quả áp dụng/hoàn tác đề xuất (`Info`); `post_restart_notice` (không ai gọi) | người duyệt |

## Mục tiêu

- Bot (và hệ thống thay bot) không tạo comment loại `Comment` hay `Info` nào trên phiếu.
- Mọi điều đó, nếu còn cần, là tin của bot trong khung chat (ERP AI Message, owner = tài khoản agent).
- Server chặn tài khoản agent tạo `Comment` loại `Comment` trên HD Ticket, kể cả qua API chung ở chế độ toàn quyền.

## Không làm

- Không đổi việc người gõ `@ai` trong comment gọi bot (comment đó được chép vào chat, bot trả lời trong chat).
- Không đổi dòng tự động của Frappe (Assigned, Shared, Attachment…).
- Không đổi tên tool `post_comment` (đã ghi tin từ ADR-050) hay chữ "comment" trong lời nhắc model, trừ các câu nói sai chỗ.
- Không xóa comment cũ; không bỏ endpoint của link duyệt ký (`change_decision`): comment cũ trên prod vẫn có link.
- Không deploy prod.

## Thiết kế

1. **Đề xuất (#1):** bỏ comment. Thẻ đề xuất trong khung chat đã có trạng thái và nút Duyệt / Từ chối; trong lần chạy
   viết hướng xử lý, dòng "Chờ duyệt" vẫn vào tin hướng xử lý. Bỏ điều kiện quyền tạo Comment của tool đề xuất; kết quả
   tool không còn khóa `comment`.
2. **BA note (#2):** một tin của bot (không `reply_kind`, không bước), nội dung như cũ: `**BA note**` ở dòng 1. Chống
   trùng (`locked_count`) và `ops_data.tickets_with_ba_note` (báo cáo 08:00, nhắc mốc) đếm cả tin trong chat lẫn BA note
   cũ ở comment, để phiếu cũ không bị viết lại hay bị nhắc oan.
3. **Đóng phiếu tự động (#3):** hai câu thông báo thành tin của bot; dòng `actions` ghi `ERP AI Message` (tên tool
   `lifecycle_comment` giữ nguyên cho báo cáo).
4. **Nhắc hạn (#4):** tin của bot; người phụ trách ghi bằng tên (chữ thường), không còn thẻ mention. Thông báo chuông
   đi theo đường mọi tin của bot (`reply_notice`: người được giao và người đã nói trong chat). Đánh đổi: không còn email
   mention. Khóa chu kỳ ghi `ERP AI Message`.
5. **Kết quả đề xuất (#5):** `post_result` ghi tin của bot. Job áp dụng chạy dưới tên người duyệt; ngay trước dòng kết
   quả (việc cuối của job) job vào phiên agent bằng `authority.enter_agent_session` (ADR-033 QĐ 1), nên tin không gọi bot
   chạy lại. Nội dung chữ thường, không escape HTML. Bỏ `post_restart_notice` (không có người gọi, là chỗ ghi comment).
6. **Chặn ở server:** `Comment.before_insert` từ chối (PermissionError) khi người ghi là tài khoản agent, `comment_type`
   là `Comment` và tham chiếu HD Ticket.
7. **Nút trong khung chat (hệ quả, quyết định của Claude):** nút chỉ nằm dưới tin mới nhất (CHG-019). Tin thông báo của
   hệ thống (tin của bot không có `reply_kind` và không phải hướng xử lý: câu định tuyến, thông báo, nhắc hạn, BA note,
   dòng kết quả) không lấy mất nút: nút nằm dưới tin mới nhất sau khi bỏ các tin thông báo cuối luồng. `approve_steps` và
   `decide_result` dùng cùng quy tắc; ngăn vẽ nút theo `actions` của tin, không theo "tin cuối".
   Lý do: dòng kết quả đề xuất vào chat sẽ là tin mới nhất và làm mất nút "Xác nhận xong" ngay lúc cần nó; nhắc hạn làm
   mất nút "Cho bot làm".
8. **Lời nhắc model:** các câu nói nút Duyệt nằm "trong comment" đổi thành "trên thẻ đề xuất trong khung Trao đổi với
   bot"; mô tả tool `post_comment` bỏ "BA note là comment của phiếu".

## Cách làm đã cân nhắc

- **Chuyển vào chat (chọn):** giữ thông tin, người dùng thấy và nhận chuông như mọi tin bot.
- **Bỏ hẳn #2–#5:** ít code hơn, nhưng mất BA note và kết quả đề xuất trên phiếu (thẻ đề xuất chỉ có trạng thái).
- **Ghi #5 dưới tên người duyệt:** tin của người gọi bot chạy lại và trông như người duyệt tự nói; loại.

## Để lại cho người làm

- Thứ tự commit, tên hàm phụ, cách sửa test cũ đang khẳng định có comment.
- Mỗi mục có test viết trước (CLAUDE.md quy tắc 2).
- Cập nhật ADR-050 (Amendment 2), CHANGELOG, README nếu README nói bot ghi comment.
