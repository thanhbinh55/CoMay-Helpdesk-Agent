# Bằng chứng đánh giá

D chạy từ thư mục gốc. Lệnh `uv run --locked python -m evals.run --check` chỉ xác thực đầu vào. Chưa có số liệu đo.

Lưu bản thô vào `runs/<batch>/` được Git bỏ qua. Chỉ đưa bản đã lọc vào `runs/published/<batch>/`.

- `manifest.json` ghi mã commit, model, prompt, phiên bản policy, cấu hình truy xuất, ngày thử và k.
- `summary.json` ghi kết quả từng lần, ca đạt 3/3, ba ca injection, Recall@3 và hồi quy.
- `<case>/<trial>/<run_id>/trace.jsonl` và `audit.jsonl` ghi sự kiện theo [hợp đồng](../docs/team/CONTRACT.md).

Trước khi commit, kiểm cả log lỗi và loại bỏ khóa, header, dữ liệu cá nhân. Chỉ dùng khách hàng giả.
