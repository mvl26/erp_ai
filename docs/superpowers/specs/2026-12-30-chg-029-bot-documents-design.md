# CHG-029: bot tạo tài liệu từ phiếu

**Mục đích.** Người xử lý phiếu nhờ bot soạn một file (hướng dẫn, biên bản, báo cáo, bảng số liệu) và tải về ngay
trong ngăn "Trao đổi với bot".

## Phạm vi

- Có: `.docx`, `.md` (nội dung markdown) và `.xlsx` (các sheet có cột và dòng).
- Không: `.pptx`, `.pdf`, sửa file đã tạo, đọc file người dùng tải lên, tự gửi file cho người tạo phiếu.

## Các cách đã xét

1. Đính file thẳng vào HD Ticket. Ít code nhất, nhưng quyền đọc file đi theo quyền đọc phiếu nên người tạo phiếu mở
   được file, trong khi ngăn của bot chỉ dành cho HD Agent.
2. **Chọn:** bản ghi `ERP AI Document` giữ file riêng tư, tải qua một method kiểm đúng cổng quyền của ngăn.
3. Script console sinh file. Cần `L3` và người duyệt từng lần; quá nặng cho việc soạn tài liệu.

## Thiết kế

- Công tắc `document_enabled` trên `ERP AI Setting`, mặc định tắt.
- Tool `create_document` (nhóm `document_write`): từ `L1`, không chạy dưới ngưỡng tin cậy, không trong lượt soạn bài
  CSKT, không trong lượt "Gỡ và làm lại". Không cần người có quyền ra lệnh: file không đổi dữ liệu ERP nào. Tối đa 3
  file mỗi lượt chạy.
- `agent/document_files.py` dựng file từ dữ liệu có cấu trúc, không chạm site. Ô trong `.xlsx` không bao giờ là công thức.
- `agent/documents.py` là nơi ghi duy nhất: một tin của bot trong luồng, một `ERP AI Document`, một `File` riêng tư.
  Khóa và mật khẩu được che trước khi dựng file.
- `ticket_documents.download` (GET, không cho Guest) kiểm cổng của ngăn trên phiếu của tài liệu rồi mới trả file.
- Xóa phiếu thì xóa tài liệu và file. "Gỡ" không xóa tài liệu.
- Thư viện: `python-docx` (khai trong `pyproject.toml`) và `openpyxl` (frappe ghim) chỉ được import ở
  `agent/document_files.py`; đây là ngoại lệ có tên của ADR-001, ghi ở `NAMED_LIBRARY_IMPORTS`.
