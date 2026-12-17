# Theo dõi hội thoại và bàn giao ca

Chạy từ thư mục gốc của dự án. Để thử trên dữ liệu riêng, mở một terminal mới và tạo kho tạm. Các lệnh dưới đây dùng chung kho trong terminal đó.

```bash
export GOMAY_STATE_DIR="$(mktemp -d)"
uv run --locked python -m gomay seed --profile demo
uv run --locked python -m gomay chat --offline --customer C01 --thread T1
```

## Từ phía khách

Hỏi “Đơn GM1024 của tôi đang ở đâu?” rồi gõ `/history` để xem lại câu trả lời. Khi câu trả lời trích dẫn chính sách, dùng `/source doi-tra#1` với đúng mã đã thấy. Lệnh trả về văn bản hiện hành và phiên bản nguồn.

| Lệnh trong chat | Khi nào dùng |
|---|---|
| `/requests` và `/case` | Xem phiếu đang chờ và nhân viên phụ trách ca. |
| `/memory` và `/recall bàn phím` | Kiểm tra sở thích đã lưu và mục liên quan đến câu hỏi. |
| `/forget-all CONFIRM` | Ngừng sử dụng toàn bộ sở thích của khách. Lịch sử hội thoại vẫn được giữ. |
| `/usage` và `/compact` | Xem mức sử dụng của phiên và rút gọn ngữ cảnh khi cần. |
| `/undo` | Bỏ lượt gần nhất. Lệnh bị chặn khi còn phiếu chờ hoặc lượt vừa ghi quyết định. |

Gõ `/quit` để trở về terminal. Thêm `--mark-read` vào lệnh hộp thư khi muốn đánh dấu các tin đã xem. Trace có thể chứa thông tin về đơn hàng, cần xem lại trước khi chia sẻ.

```bash
uv run --locked python -m gomay inbox --customer C01 --thread T1
uv run --locked python -m gomay sessions --customer C01 --usage
uv run --locked python -m gomay trace C01.T1 --turn 1 --steps-only
```

## Từ phía nhân viên

Cấu hình mật khẩu theo [hướng dẫn chạy](../../README.md#chạy-hội-thoại). Nhập mật khẩu khi CLI hỏi. Phiếu cần duyệt có mã R, ca bàn giao có mã H. Tra mã thực tế bằng `staff list`. Chỉ chạy ví dụ dưới đây khi đã có ca chờ và thay H1 bằng mã vừa nhận.

```bash
uv run --locked python -m gomay staff list --actor S01
uv run --locked python -m gomay staff next --actor S01
uv run --locked python -m gomay staff conversation H1 --actor S01
uv run --locked python -m gomay staff note H1 "Cần kiểm tra biên nhận trước khi trả lời." --actor S01
uv run --locked python -m gomay staff transfer H1 M01 --actor S01
uv run --locked python -m gomay staff notes H1 --actor M01
```

- `next` nhận ngay một ca. Dùng `workload` để xem tải công việc hoặc `mine` để xem ca của mình. Dùng `release H1` nếu cần trả ca về hàng chờ.
- `note` lưu ghi chú nội bộ. Dùng `reply` để gửi cho khách và `replies` để kiểm tra trạng thái đọc.
- Nếu giao dịch chưa rõ kết quả, quản lý đang giữ ca dùng `staff inspect R24 --actor M01` với mã phiếu thật, sau đó chạy `staff reconcile H1 --actor M01`. Lệnh đối soát chỉ đọc biên nhận từ cửa hàng. Nếu chưa khớp với quyết định đã duyệt, giữ ca mở và tránh gửi lại giao dịch.
- Khi đã xử lý xong, người phụ trách chạy `staff resolve H1 --actor M01` với đúng mã ca và tài khoản của mình để trợ lý tiếp tục trả lời.

## Kiểm tra trước khi đo

```bash
uv run --locked python -m gomay eval --plan --case E01,I01 --trials 3 --jobs 2
```

Lệnh trên liệt kê số lượt và kết quả dự kiến mà không gọi model. Bỏ `--plan` để chạy thật. Nếu dùng `--out`, chọn thư mục mới cho từng lần đo. Khi thấy tệp `.running`, kiểm tra tiến trình và giữ riêng dữ liệu dở dang để chẩn đoán.
