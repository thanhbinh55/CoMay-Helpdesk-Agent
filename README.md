# Gõ Mây · Helpdesk Agent

Trợ lý AI cho cửa hàng bàn phím cơ giả lập. Agent hỗ trợ xử lý lỗi bàn phím, tra đơn và tồn kho, giải thích chính sách, mở phiếu hỗ trợ và xử lý đổi trả có phê duyệt.

**[Bảng phân công](docs/team/README.md)** · [Quy tắc Git và PR](CONTRIBUTING.md) · [Hợp đồng v1](docs/team/CONTRACT.md) · [Ca kiểm thử](docs/team/CASES.md)

| [A · Điều phối & LLM](docs/team/A.md) | [B · Bộ nhớ & RAG](docs/team/B.md) | [C · Tool & đổi trả](docs/team/C.md) | [D · Kiểm chứng & eval](docs/team/D.md) |
|---|---|---|---|
| `src/gomay/agent` | `src/gomay/knowledge` | `src/gomay/shop` | `src/gomay/quality` |

## Chạy sau khi clone

Dùng Python 3.11 và [uv](https://docs.astral.sh/uv/). Chạy từ thư mục gốc. Bản demo dùng dữ liệu giả, không cần API key.

```bash
uv sync --locked
python3 scripts/team.py
uv run --locked pytest -q
uv run --locked python -m gomay demo --stock available
uv run --locked python -m gomay demo --stock empty
uv run --locked python -m gomay demo --stock timeout
uv run --locked python -m evals.run --check
```

Lệnh `demo` chỉ đọc 3 đơn và 3 SKU mẫu, trả `LIMITED`. Để thử hội thoại và phê duyệt, chạy từ thư mục gốc.

```bash
uv run --locked python -m gomay seed --profile demo
uv run --locked python -m gomay chat --offline --customer C02 --message "Tra đơn GM1025"
uv run --locked python -m gomay chat --offline --customer C01 --thread T1
```

**Dùng FIT-AI.** Tạo `.env` từ [.env.example](.env.example) khi chưa có file, điền `MODEL_API_KEY` và chạy `uv run --locked python -m gomay chat --customer C01`. CLI đọc `.env` trong thư mục hiện tại. Model mặc định trong file mẫu là `Qwen-27B`. Cờ `--offline` chọn bộ phân loại theo quy tắc. Gõ `/quit` để thoát.

Để theo dõi từng lần gọi model, tra cứu và kiểm chứng trên stderr, dùng một thread riêng.

```bash
uv run --locked python -m gomay chat --customer C01 --thread thu-nghiem --steps
```

Thử hỏi “Đơn GM1024 tới đâu rồi?”, rồi nói “Nhưng đơn này bị lỗi” và “Mình được đổi trong bao lâu?”. Agent tìm lại mã đơn từ lời khách trong cùng thread và đọc lại dữ liệu trước khi tư vấn.

**Thử duyệt.** Đặt mật khẩu cục bộ riêng cho `GOMAY_STAFF_TOKEN` (S01) và `GOMAY_MANAGER_TOKEN` (M01) trong `.env`. Trong chat C01, nhập “Đổi KB75 bị lỗi trong đơn GM1026.” rồi mở terminal khác. Thay R24 trong ví dụ bằng mã phiếu nhận được.

```bash
uv run --locked python -m gomay staff list --actor M01
uv run --locked python -m gomay staff reject R24 --actor M01
```

`approve` duyệt, `reject` từ chối, `revise` yêu cầu lập lại phiếu và `resume` tiếp tục quyết định đã ghi nếu tiến trình bị ngắt. S01 duyệt ticket, M01 duyệt được cả đổi và hoàn. CLI dùng [cửa hàng mẫu](src/gomay/agent/sample_shop.py) với mốc thời gian trong hợp đồng v1. Dữ liệu, lịch sử và checkpoint nằm ở `.local/gomay`. Đặt `GOMAY_STATE_DIR` sang thư mục mới rồi chạy `seed` để thử từ đầu.

## Một câu hỏi, hai ý định

> “Đơn GM1024 bị lỗi phím cách. Còn KB68 thì đổi giúp mình. Nếu hết, mình có được hoàn tiền không?”

Agent xác minh đơn, đối chiếu chính sách và tra tồn kho KB68. Kết quả tra cứu quyết định bước tiếp theo.

| Tình huống | Cách xử lý |
|---|---|
| Còn hàng và đủ điều kiện đổi | Lập đề xuất đổi, chờ nhân viên duyệt rồi kiểm tra lại tồn trước khi ghi. |
| Hết hàng | Giải thích điều kiện hoàn tiền kèm nguồn. Khách mới hỏi về quyền lợi nên agent không lập lệnh hoàn. |
| Chưa xác minh được tồn | Báo phần chưa kiểm tra được. Giữ cả hai nhánh chờ xác minh. |

## Kiến trúc AI

[![LangGraph điều phối mô hình, bộ nhớ, kỹ năng, công cụ và bước kiểm chứng của Gõ Mây](docs/architecture.png)](docs/architecture.svg)

[Sơ đồ vector](docs/architecture.svg) · [Excalidraw](GoMay-Harness.excalidraw) · [Thiết kế và tiêu chí nghiệm thu](GoMay-Helpdesk-Agent.pdf)

Với model thật, [LangGraph](src/gomay/agent/runtime.py) chạy một vòng lặp trong mỗi lượt chat. Sau khi phân loại, [model chọn từng hành động](src/gomay/agent/dialogue.py) dựa trên kết quả vừa nhận. Ở chế độ `--offline` và `demo`, ứng dụng chạy danh sách bước mẫu. Cả hai dùng chung gateway, giới hạn và kiểm tra phê duyệt.

```mermaid
flowchart LR
    C[Phân loại] --> D[Chọn bước tiếp theo]
    D --> R[Đọc đơn, tồn kho hoặc tài liệu]
    R --> D
    D --> V[Kiểm chứng câu trả lời]
    V -->|Cần sửa| S[Sửa lời đáp một lần]
    S --> V
    V -->|Đạt| E[Trả lời khách]
    V -->|Vẫn sai| H[Chờ nhân viên]
    D -->|Khách yêu cầu thao tác| P[Lập đề xuất]
    P --> W[Chờ duyệt]
    W -->|Đúng phiên và quyền| X[Ghi và đối soát]
```

- Mỗi lượt có tối đa 8 lần gọi model và 12 lần gọi tool, tính cả lần thử lại. Model gửi JSON theo tập hành động được phép. Ứng dụng xác định khách, mã đơn, SKU và quyền từ phiên cùng dữ kiện đã kiểm tra.
- [Bước soạn lời đáp](src/gomay/agent/replies.py) ghép câu chữ của model với dữ liệu vừa tra và trích dẫn nguyên văn. Nhánh sửa lời đáp chỉ được quay lại bước kiểm chứng.
- [Đồ thị phê duyệt](src/gomay/agent/approval.py) lưu đề xuất và bộ đếm theo mã yêu cầu trong SQLite. Khách có thể hỏi tiếp khi chờ duyệt. Ví dụ, hỏi về quyền hoàn tiền vẫn giữ nguyên phiếu đổi hàng. Lệnh ghi chỉ chạy sau khi nhân viên xác thực và duyệt đúng yêu cầu.

### Sơ đồ chi tiết

[10 sơ đồ theo mô-đun](docs/modules/README.md) · [PDF có mục lục](docs/GoMay-Modules.pdf) · [Bản vẽ Excalidraw](docs/GoMay-Modules.excalidraw)

| Xử lý hội thoại | Thực thi và kiểm chứng |
|---|---|
| [01 · Vòng lặp LangGraph](docs/modules/README.md#langgraph) | [06 · Truy xuất và kiểm chứng nguồn](docs/modules/README.md#agentic-rag) |
| [02 · Lập kế hoạch theo ý định](docs/modules/README.md#planner) | [07 · Cổng công cụ và MCP](docs/modules/README.md#tools) |
| [03 · Bộ nhớ qua nhiều phiên](docs/modules/README.md#memory) | [08 · Đổi trả và phê duyệt](docs/modules/README.md#returns) |
| [04 · Dựng ngữ cảnh](docs/modules/README.md#context) | [09 · Sửa nháp và bàn giao](docs/modules/README.md#review) |
| [05 · Hỗ trợ kỹ thuật](docs/modules/README.md#troubleshooting) | [10 · Trace, audit và eval](docs/modules/README.md#evaluation) |

## Năng lực AI ưu tiên mở rộng

| Năng lực | Thiết kế | Ca kiểm thử |
|---|---|---|
| Hiểu yêu cầu có điều kiện | Tách từng ý thành mục tiêu, điều kiện và hành động được khách yêu cầu. Cập nhật kế hoạch khi khách đổi ý. | “Thôi, chỉ xem chính sách” hủy đề xuất đang chờ. Quyết định duyệt cũ mất hiệu lực. |
| Bộ nhớ qua nhiều phiên | Lưu sở thích kèm nguồn và ngày. Khi khách đổi ý, bỏ bản cũ khỏi ngữ cảnh. | Cùng một khách đổi từ switch êm sang switch có tiếng. Phiên sau dùng sở thích mới, khách khác không thấy dữ kiện này. |
| Hỗ trợ kỹ thuật nhiều lượt | Ghi nhớ mẫu bàn phím, triệu chứng và bước đã thử. Chọn câu hỏi tiếp theo từ FAQ của đúng mẫu. | Khách báo gõ một lần ra hai ký tự và đã đổi cáp. Agent bỏ qua bước đổi cáp, hỏi lỗi xảy ra với một hay nhiều phím. |
| Tìm và kiểm chứng bằng chứng | Kết hợp BM25 và vector, xếp hạng lại theo sản phẩm và câu hỏi. Nếu chưa đủ căn cứ, viết lại truy vấn một lần. | Có hướng dẫn KB75 nhưng khách dùng KB68. Agent không áp dụng chéo khi chưa có nguồn xác nhận. |
| Kiểm tra và bàn giao | Reviewer đối chiếu từng ý với điều khoản và kết quả công cụ. Cho sửa nháp một lần, sau đó chuyển nhân viên kèm tóm tắt. | Phát hiện nháp ghi sai thời hạn dù mã trích dẫn đúng. Nhân viên nhận được triệu chứng, các bước đã thử và phần còn thiếu. |

## Phân quyền công cụ

| Mức | Công cụ | Điều kiện |
|---|---|---|
| 0 · Đọc cục bộ | `get_order_status`, `check_stock`, `search_policy`, `get_operation` | Kiểm chủ đơn và phiên cho dữ liệu riêng |
| 1 · Đọc qua mạng | Chưa sử dụng | Dự phòng cho HTTP |
| 2 · Ghi có thể hoàn tác | `create_ticket` | Nhân viên duyệt |
| 3 · Đổi trả | `apply_return` | Quản lý duyệt, kiểm lại đơn, tiền, tồn và giao dịch |

## Đánh giá

**Chưa có số liệu thực nghiệm.** Lệnh `--check` chỉ kiểm [10 ca](cases.json) và [8 câu chuẩn](golden.json). D sẽ công bố kết quả đối chiếu với [runs/](runs/README.md).

Chạy 10 ca bắt buộc ít nhất 3 lần mỗi ca, gồm 3 ca prompt injection. Đo Recall@3 trên 8 câu chính sách. Chạy riêng các ca mở rộng để đo tỷ lệ chọn đúng nhánh, hỏi lặp, trích sai và ghi ngoài yêu cầu.

**Thử nghiệm đầu tiên** · Giữ cố định model, prompt và dữ liệu. So sánh truy xuất kết hợp trước và sau khi thêm bước xếp hạng lại. Báo cáo Recall@3 và số câu trả lời dùng sai tài liệu theo mẫu bàn phím.
