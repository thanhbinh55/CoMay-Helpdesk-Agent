# Bằng chứng đánh giá

- [Đợt đo Qwen-27B trên `44195d0`](published/44195d0/README.md) gồm kết quả từng ca, cấu hình và nhật ký.
- [MCP và bàn giao](published/advanced/result.json) có [nhật ký riêng](published/advanced/). Các ca ngoại tuyến này được tách khỏi điểm model thật.

Chạy từ thư mục gốc. Lệnh `uv run --locked python -m evals.run --check` chỉ xác thực đầu vào.

## Đo cùng một phiên bản

Chuẩn bị khóa model theo `.env.example` và kiểm tra `git status --short` không còn thay đổi. Lệnh sau gọi API thật cho hai cấu hình, mỗi cấu hình 10 ca × 3 lượt. Chi phí phụ thuộc vào model và số lần gọi. Thư mục đầu ra phải mới hoặc rỗng.

```bash
batch="runs/$(git rev-parse --short HEAD)-$(date +%Y%m%d-%H%M%S)"
for variant in base rerank; do
  uv run --locked python -m evals.run --mode live --variant "$variant" \
    --trials 3 --jobs 3 --output-dir "$batch/$variant" || [ "$?" -eq 1 ] || break
done
uv run --locked python -m evals.run --compare "$batch/base/summary.json" "$batch/rerank/summary.json"
```

- `--jobs` nhận từ 1 đến 4. Các lượt dùng chung giới hạn gọi API, mỗi lượt có cơ sở dữ liệu riêng.
- `--case E04,E06` chỉ chạy các ca đã chọn. Dùng `--mode fixture` để thử bộ chấm ngoại tuyến.
- Khi một ca trượt, lệnh trả mã 1 và lưu lỗi trong `summary.json`. Khi model không phản hồi, đợt đo dừng và giữ tệp `.running`. Kiểm tra trace rồi chạy lại vào thư mục mới.
- Khi so sánh, công cụ kiểm tra phiên bản mã, model, prompt, tài liệu, skill, bộ câu hỏi và số lượt. Không ghép số liệu mô phỏng với số liệu thật.
- Để kiểm tra dữ liệu trước khi công bố, chạy `uv run --locked python -m evals.run --scan-dir "$batch"` và đọc lại các log.

## Tệp đầu ra

Lưu bản thô vào `runs/<batch>/` được Git bỏ qua. Chỉ đưa bản đã lọc vào `runs/published/<batch>/`.

- `manifest.json` ghi mã commit, model, prompt, phiên bản policy, cấu hình truy xuất, ngày thử và k.
- `summary.json` ghi kết quả từng lần, ca đạt 3/3, ba ca injection, Recall@3 và hồi quy.
- `<case>/<trial>/<run_id>/trace.jsonl` và `audit.jsonl` ghi sự kiện theo [hợp đồng](../docs/team/CONTRACT.md).

Trước khi commit, kiểm cả log lỗi và loại bỏ khóa, header, dữ liệu cá nhân. Chỉ dùng khách hàng giả.

## Đọc một lượt chạy

Ghép hai tệp JSONL theo `run_id` rồi sắp theo `seq`. Trong audit, `agent_tool` ghi yêu cầu gọi công cụ của agent, kể cả yêu cầu bị chặn. Sự kiện `tool` ghi kết quả tại cổng công cụ. Cùng một yêu cầu có thể xuất hiện ở cả hai bước. Dùng `call_id` để đối chiếu và kiểm tra biên nhận khi đếm giao dịch. `memory_access` chỉ ghi số lượng mục nhớ. Trong trace, `review` ghi quyết định của reviewer khi được gọi.

Chạy `uv run --locked pytest -q tests/quality/test_submission.py` để kiểm tra các log đã công bố và đối chiếu số liệu trong README với hai tệp tổng hợp. Lệnh này chạy ngoại tuyến.
