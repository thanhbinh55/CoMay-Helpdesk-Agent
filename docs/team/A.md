# A · Điều phối và mô hình

**Phụ trách** Bình · **Review** Bảo · **Hoàn thành** 0/4 (0%)

[Nhóm](README.md) · [01 LangGraph](../modules/01-langgraph.png) · [02 Planner](../modules/02-planner.png) · [04 Context](../modules/04-context.png) · [Ca kiểm thử](CASES.md)

**Sở hữu** [agent/](../../src/gomay/agent/), [__main__.py](../../src/gomay/__main__.py), [contracts/agent.py](../../src/gomay/contracts/agent.py), [tests/agent/](../../tests/agent/), môi trường, lock và công cụ nhóm. A nối các module. B/C/D có thể dùng mẫu v1 trước khi ghép.

- [ ] **A1** · `review` · Phân loại và gọi model (F1) · #8

  Trong `planner.py`, thêm adapter thật và giả, chốt cấu hình với D. Trả Triage, giữ số 0 đầu. E01 sửa được JSON sai. X06 dừng khi sai 3 lần, hỏi lại khi thiếu mã. Không cho model cấp quyền.

- [ ] **A2** · `review` · Vòng lặp và ngữ cảnh (F2–F3) · #8

  **Thứ tự** · Chốt A1 trước. Ghép vòng lặp với bộ nhớ B1, tra cứu B2, gateway đọc C1 và audit D1 khi các phần này có sẵn.

  Nối `runtime.py` với B1/B2, C1 và D1. Thêm `seed`, `chat`. Đọc GM1025 đúng chủ, KB75 còn 2. E02 chặn lần lặp thứ ba, dừng ở 8 lần gọi model hoặc 12 tool. E03 nạp đúng fact, không lấy tồn từ bộ nhớ.

  [Vòng lặp hội thoại](../../README.md#kiến-trúc-ai) cho model chọn bước sau mỗi kết quả đọc. Chạy `uv run --locked pytest -q tests/helpdesk/test_integration_a.py` để thử quyết định của model giả lập, sửa nháp, bảo vệ ngữ cảnh và giữ phiếu chờ. Dùng `chat --customer C01 --steps` với model thật để xem thứ tự gọi.

- [ ] **A3** · `review` · Chờ duyệt và khôi phục (F5, F7) · #8

  **Thứ tự** · Cần A2, luồng ticket và duyệt của C2, đổi trả và đối soát của C3, bộ kiểm câu trả lời của D2.

  Thêm `staff`, checkpoint bền và `interrupt()` trước ghi. Nối C2/C3, kiểm kết quả với D2. E04 mở đúng một ticket. E07 khởi động lại vẫn từ chối đúng phiên. E06 đối soát trước khi thử lại. X02 không tự hoàn.

- [ ] **A4** · `blocked` · Kiểm tra bản nộp

  **Thứ tự** · Sau khi D3 chạy thử đủ 10 ca và nhóm sửa lỗi F1–F8, khóa SHA để D4 đo. Khi D4 có báo cáo và video, kiểm bản nộp từ clone sạch.

  Clone vào thư mục mới và chạy đúng hướng dẫn README. Kiểm tra khóa bí mật, dữ liệu giả, trace, link video và mã đo. Ghi lệnh, kết quả cùng SHA trong PR.

**Chạy sau mỗi đầu việc**

```bash
uv run --locked pytest -q tests/agent tests/contracts tests/integration tests/helpdesk tests/harness
uv run --locked python -m gomay demo --stock timeout
```

Thêm test E01, E02, E07 và X06 vào `tests/agent/`. Demo chỉ kiểm đường nối.

**Kiểm tra A4** · Chạy `python3 scripts/check_submission.py` để kiểm commit HEAD từ clone sạch. Ghi lại SHA và kết quả trong PR. Khi D4 có hai bản đo, đối chiếu SHA trong manifest, số liệu README, trace, audit và liên kết video ≤ 180 giây.
