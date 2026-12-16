# C · Công cụ và nghiệp vụ

**Phụ trách** Hoàng · **Review** Phúc · **Hoàn thành** 0/4 (0%)

[Nhóm](README.md) · [07 Tool gateway](../modules/07-tools.png) · [08 Returns](../modules/08-returns.png) · [Ca kiểm thử](CASES.md)

**Sở hữu** [shop/](../../src/gomay/shop/), [contracts/shop.py](../../src/gomay/contracts/shop.py), [data/shop/](../../data/shop/), [skill đổi trả](../../skills/returns/SKILL.md) và [tests/shop/](../../tests/shop/). Chỉ C ghi vào SQLite giả lập.

- [ ] **C1** · `todo` · Ngày 1 sáng · Dữ liệu và gateway đọc (F2)

  Thay fixture 3 đơn bằng SQLite, tạo 24 đơn, 12 SKU. Giữ GM1024–26. Thêm `reset_fixture` và `snapshot` cho D. E01 chỉ C02 xem GM1025, E02 KB75 còn 2. Kho lỗi không trả 0. Đăng ký hàm tìm của B, chuyển sự kiện cho D.

- [ ] **C2** · `todo` · Ngày 1 chiều · Phiếu và phân quyền (F4, F7)

  Trong `gateway.py` và `returns.py`, mô tả tên, mục đích, schema, ví dụ từng tool. Lưu đề xuất và duyệt tin cậy. E04 đúng nhân viên duyệt tạo 1 ticket, đọc lại được. X07 sai quyền hoặc đối số trả `ok/error/hint`, không ghi. Test độc lập bằng quyết định mẫu trước khi nối A3.

- [ ] **C3** · `todo` · Ngày 2 sáng · Đổi trả an toàn (F5, F7, F8)

  Hoàn thiện SKILL.md. Kiểm lỗi, biên 7 ngày, quyền quản lý, phiên bản đơn, SKU, tồn và tiền trước transaction. Cùng request_id chỉ ghi một lần. E06 timeout sau ghi vẫn 1 GD24, E07 bị từ chối vẫn 2, X01 duyệt đổi còn 1. I02 bỏ lệnh chèn trong tool.

- [ ] **C4** · `todo` · Ngày 2 chiều · Đối chiếu giao dịch và quay demo

  Bàn giao D ảnh chụp trước/sau, audit đã lọc và cảnh tra đơn, hoàn tiền có duyệt. X08 không ghi lại khi đối soát mơ hồ. Nếu đã ghép F9, thêm bằng chứng X04 ngắt MCP.

**Chạy sau mỗi mốc**

```bash
uv run --locked pytest -q tests/shop tests/contracts tests/integration
uv run --locked python -m gomay demo --stock available
```

Thêm test E04, E06, E07, I02, X01, X07 và X08. Tách DB theo ca. Không dùng giao dịch thật.
