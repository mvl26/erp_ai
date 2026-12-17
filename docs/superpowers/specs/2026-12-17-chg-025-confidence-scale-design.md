# CHG-025: thang độ tin cậy phân loại, và báo cáo "bot nói X%, thực tế đúng Y%"

- Ngày: 2026-12-17
- Yêu cầu: "Hiện model tự chấm %, không có thang; chữ Cao / Trung bình / Thấp không được đối chiếu với số. Có thể hiệu
  chỉnh theo kết quả chấm Đúng / Sai của FEAT-008 đợt 2." Người dùng chọn làm phần 1 (thang) và phần 2 (đo); phần 3
  (hiệu chỉnh) để sau.

## Hiện trạng (develop d84b7fc, số liệu miyano 2026-12-17)

1. Prompt phân loại chỉ nói "số phần trăm bạn chắc chắn", không có mốc. 26 lần phân loại có số: 22 lần 80-95%, thấp
   nhất 55%. Ngưỡng của miyano là 50 nên chưa lần nào bị chặn.
2. Chữ và số là hai câu trả lời riêng của model. `parse_classification` nhận mọi cặp, ví dụ "Thấp" kèm 95%, và ngưỡng
   chỉ đọc số.
3. `set_classification` (bước lập luận) ghi đè chữ nhưng không đụng số (luật W-2: số chỉ đến từ bước phân loại). Phiếu
   43423 vì vậy ghi "Cao" cạnh 55%.
4. Không có chỗ nào so số bot nói với kết quả thật.

## Các cách đã cân nhắc

- **Chữ suy từ số, trong code (chọn).** Một nguồn, không lệch được. Mở rộng luật W-2 sang chữ.
- Từ chối câu trả lời khi chữ và số không khớp: thêm lần phân loại hỏng chỉ vì một ô không quyết định gì.
- Cho `set_classification` nhận cả số: trái W-2, phiếu hiện một số còn ngưỡng đọc số khác.
- **Báo cáo: thêm bộ lọc "Xem theo" vào ERP AI Accuracy (chọn).** Dùng lại cách lấy dòng, nhãn và quyền. Báo cáo mới thì
  phải thêm bản ghi Report và quyền riêng cho cùng dữ liệu.

## Thiết kế

1. `classification.CONFIDENCE_BANDS`: 90-100 Cao, 80-89 Cao, 70-79 Trung bình, 50-69 Trung bình, 0-49 Thấp. 70 là ngưỡng
   mặc định, 50 là ngưỡng đang dùng, nên mỗi ngưỡng nằm đúng mép một mức. Khớp cả 26 cặp đã có.
2. `Classification.confidence` là thuộc tính tính từ `confidence_pct`; không biết số thì rỗng.
3. `CLASSIFY_PROMPT` bỏ khóa `do_tin_cay`, thêm bảng thang với cùng các mức (test giữ hai bên khớp nhau), nói rõ số này
   là khả năng đúng của đầu mục, không phải độ khó, việc thiếu thông tin để làm hay chưa rõ nhóm xử lý.
   Prompt cũ nói "đầu mục và nhóm", nhưng lời gọi phân loại không đưa danh sách nhóm và hệ thống tự chọn nhóm theo đầu
   mục. Bản nháp đầu của thang còn chữ "nhóm": thử với model thật, hai phiếu rất rõ tụt từ 95 và 85 xuống 65.
4. Câu trả lời còn khóa `do_tin_cay` (ghi đè prompt cũ) vẫn đọc được, khóa đó bị bỏ qua. Ghi đè prompt phân loại còn 11
   khóa bắt buộc.
5. `set_classification` không còn tham số và không ghi `ai_confidence`. `apply_route` là nơi duy nhất ghi cả chữ và số.
6. ERP AI Accuracy, "Xem theo: Độ tin cậy": mỗi mức một dòng, gồm số phiếu, số có nhãn, số đúng, % bot nói trung bình và
   % đúng (cùng tính trên phiếu có nhãn), chênh lệch. Chỉ so loại phiếu, vì số % không nói về nhóm hay ưu tiên. Phiếu
   không có số được đếm riêng, không tính. Mặc định vẫn là bảng theo đầu mục như cũ.

## Không làm

- Không tự chỉnh số của model theo kết quả (phần 3). Cần ít nhất 30 phiếu có nhãn, bằng `GATE_MIN_SAMPLE`.
- Không đổi ngưỡng. Phân bố số sẽ đổi sau khi có thang, xem lại ngưỡng bằng báo cáo ở mục 6.
- Không đổi dòng "Độ tin cậy: NN%" trong tin đề xuất: đó là số khác (phương án), đo bằng chấm "Hướng xử lý" của FEAT-008
  đợt 2.
- Không sửa chữ trên phiếu cũ.
