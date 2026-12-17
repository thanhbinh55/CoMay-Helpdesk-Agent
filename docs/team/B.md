# B · Bộ nhớ và tri thức

**Phụ trách** Bảo · **Review** Bình · **Hoàn thành** 0/4 (0%)

[Nhóm](README.md) · [03 Memory](../modules/03-memory.png) · [05 Support](../modules/05-troubleshooting.png) · [06 RAG](../modules/06-agentic-rag.png) · [Ca kiểm thử](CASES.md)

**Sở hữu** [knowledge/](../../src/gomay/knowledge/), [contracts/knowledge.py](../../src/gomay/contracts/knowledge.py), [data/policies/](../../data/policies/), [skill hỗ trợ](../../skills/support/SKILL.md), [golden.json](../../golden.json) và [tests/knowledge/](../../tests/knowledge/).

- [ ] **B1** · `review` · Nhớ đúng khách và chốt nguồn (F3) · #4

  Trong `memory.py`, lưu fact theo khách với ngày, nguồn, hiệu lực. E03 đọc lại sau khi mở phiên mới, C02 không thấy fact C01, thay sở thích không trả bản cũ. Chốt mã đoạn và luật đổi trả cho C.

- [ ] **B2** · `review` · Tra cứu có nguồn (F6) · #5

  **Thứ tự** · Dùng các mã đoạn và nguồn đã chốt ở B1.

  Hoàn thiện 6 tài liệu và 8 câu chuẩn. Trong `retrieval.py` trả tối đa 3 đoạn đúng SKU, không lập chỉ mục đơn và tồn. Gửi C hàm tìm, D cặp câu và nguồn. E05 trích đúng 7 ngày [doi-tra#1]. Mỗi nhãn mở được đoạn thật.

- [ ] **B3** · `review` · Kỹ năng hỗ trợ và xếp hạng (F5, F6, F8) · #6

  **Thứ tự** · Dùng bộ truy xuất và câu chuẩn của B2. Bàn giao cấu hình `rerank` cho D3.

  Trong `support.py` và SKILL.md, loại bước đã thử. X03 không lấy nhầm FAQ KB75 cho KB68. I01 bỏ lệnh chèn trong FAQ. Thêm `rerank` chỉ đổi thứ tự ứng viên, giữ nguyên tập nguồn cho D3.

- [ ] **B4** · `doing` · Kiểm lỗi truy xuất và demo

  **Thứ tự** · Sau B3, có thể quay demo chính sách khi luồng E05 đã ghép ở D2. Chờ kết quả RAG của cả hai cấu hình từ D4 để đối chiếu rồi gửi nhận xét và cảnh quay cho D hoàn tất báo cáo.

  Đối chiếu 8 câu của hai bản đo, liệt kê mã câu mất nguồn hoặc đổi sai SKU và báo D. Quay cảnh hỏi chính sách, cho thấy câu trả lời và đoạn nguồn tương ứng.

**Chạy sau mỗi đầu việc**

```bash
uv run --locked pytest -q tests/knowledge tests/contracts
uv run --locked python -m gomay demo --stock empty
```

Thêm test E03, E05, I01, X03 và đối chiếu đủ 8 nhãn. Phối hợp D kiểm nháp sai dù mã nguồn đúng.
