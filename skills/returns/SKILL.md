---
name: returns
description: Xử lý yêu cầu đổi hoặc hoàn hàng của cửa hàng Gõ Mây.
---

1. Phân biệt câu hỏi chính sách và yêu cầu thực hiện. Xác nhận chủ đơn bằng tool.
2. Kiểm thời hạn, xác nhận lỗi, SKU, tiền đã trả và tồn nếu đổi. Thiếu bằng chứng thì dừng.
3. Lập đề xuất cố định. Chờ quản lý duyệt qua kênh nhân viên. Từ chối hoặc sửa thì hủy phiếu cũ.
4. Kiểm lại quyền và trạng thái trước khi ghi vào shop giả. Dùng cùng request_id khi đối soát.
5. Kiểm chứng qua get_operation. Chỉ thông báo thành công khi có đúng một biên nhận khớp.

**C3** · Gắn từng bước với gateway và kiểm thử E06, E07, X01. Không suy ra yêu cầu hoàn từ câu hỏi.
