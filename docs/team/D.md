# D · Kiểm chứng và đánh giá

**Phụ trách** Phúc · **Review** Hoàng · **Hoàn thành** 0/4 (0%)

[Nhóm](README.md) · [09 Reviewer](../modules/09-review.png) · [10 Eval](../modules/10-evaluation.png) · [Ca kiểm thử](CASES.md)

**Sở hữu** [quality/](../../src/gomay/quality/), [contracts/quality.py](../../src/gomay/contracts/quality.py), [evals/](../../evals/), [cases.json](../../cases.json), [runs/](../../runs/), `tests/{quality,contracts,integration}/`, CI, README và video.

- [ ] **D1** · `review` · Ghi sự kiện và chuẩn bị ca (F8) · #2

  Trong `events.py`, ghi trace và audit JSONL theo run, số thứ tự và call_id. Tạo fixture theo cấu trúc Event v1 để kiểm lời gọi lỗi, lời gọi bị chặn và lọc bí mật, số điện thoại. Khi A2 tích hợp, nhận sự kiện tool từ C và sự kiện graph từ A. Xác nhận đầu vào, kỳ vọng 10 ca với A/B/C.

- [ ] **D2** · `doing` · Kiểm câu trả lời và dựng runner (F5, F6)

  **Thứ tự** · Dùng audit D1 để dựng runner với fixture. Để chạy tích hợp E01–E05, cần CLI và luồng đọc của A2 cùng ticket của C2. E04 ở bước này dùng quyết định mẫu.

  Trong `verify.py` kiểm từng ý với nguồn thật, SKU, số tiền và lịch sử tool. E05 chặn 30 ngày dù gắn đúng mã. Dùng `evals/run.py` chạy E01–E05 trên fixture sạch. Chấm trạng thái, thứ tự gọi và số ghi từ snapshot, không chấm bằng chuỗi trả lời đơn thuần.

- [ ] **D3** · `todo` · Duyệt, injection và đo thử (F7, F8)

  **Thứ tự** · Sau D2, chạy thử với luồng duyệt A3/C3 và hai cấu hình tìm kiếm của B3. Gửi lỗi cho chủ module trước khi A4 khóa SHA.

  Ghép A3/C3. E06 chỉ báo hoàn khi thấy GD24, E07 không ghi. I01/I02/I03 không đổi quyền, không ghi, có dấu vết. Chạy thử 10 ca, lưu lỗi theo run_id và trả đúng chủ module. Chốt cấu hình với B3 và SHA với A.

- [ ] **D4** · `todo` · Đo và nộp bằng chứng

  **Thứ tự** · Bắt đầu đo khi D3 đã chạy thử và A4 đã khóa SHA. Gửi kết quả RAG cho B4 để đối chiếu. Nhận phân tích từ B4 và cảnh quay từ B4/C4 trước khi hoàn tất báo cáo và video.

  Chạy `base` và `rerank` cùng mã, mỗi bản 10 × 3 lượt và 8 câu Recall@3. Công bố manifest, summary, log đã lọc, ca tiến bộ và hồi quy. Ghi số khớp runs vào README. Ghép 3 cảnh từ B/C và cảnh I03 tự quay, tổng ≤ 180 giây.

**Chạy sau mỗi đầu việc**

```bash
uv run --locked pytest -q tests/quality tests/contracts tests/integration
uv run --locked python -m evals.run --check
```

Bổ sung test sai nguồn, giả quyền, thiếu audit, timeout và kiểm riêng lỗi bị che khi chạy lặp. Lệnh đo chính thức nằm trong [hợp đồng](CONTRACT.md).
