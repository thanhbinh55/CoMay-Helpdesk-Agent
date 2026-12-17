<p align="center">
  <img src="docs/gomay.jpg" width="100%" alt="Bàn phím cơ Gõ Mây với phím hình đám mây màu vàng">
</p>

<h1 align="center">Gõ Mây · Helpdesk Agent</h1>

<p align="center">
  Trợ lý tiếng Việt cho cửa hàng bàn phím cơ giả lập.<br>
  Tra đơn, hướng dẫn sửa lỗi và xử lý đổi trả có người phê duyệt.
</p>

<p align="center">
  <a href="https://github.com/thanhbinh55/CoMay-Helpdesk-Agent/actions/workflows/ci.yml"><img alt="CI trên main" src="https://github.com/thanhbinh55/CoMay-Helpdesk-Agent/actions/workflows/ci.yml/badge.svg?branch=main"></a>
  <a href="pyproject.toml"><img alt="Python 3.11 và 3.12" src="https://img.shields.io/badge/Python-3.11%20%7C%203.12-306998?logo=python&amp;logoColor=white"></a>
  <a href="src/gomay/harness/loop.py"><img alt="LangGraph 1.x" src="https://img.shields.io/badge/LangGraph-1.x-164947?logo=langgraph&amp;logoColor=white"></a>
  <a href="src/gomay/contracts"><img alt="Pydantic 2" src="https://img.shields.io/badge/Pydantic-2-AC305C?logo=pydantic&amp;logoColor=white"></a>
  <a href="src/gomay/helpdesk/shop"><img alt="SQLite" src="https://img.shields.io/badge/SQLite-003B57?logo=sqlite&amp;logoColor=white"></a>
</p>

<p align="center">
  <a href="#chạy-sau-khi-clone">Chạy thử</a> ·
  <a href="#kiến-trúc-tổng-thể">Kiến trúc tổng thể</a> ·
  <a href="docs/modules/README.md">10 sơ đồ</a> ·
  <a href="docs/harness/operations.md">Vận hành</a> ·
  <a href="#đánh-giá">Đánh giá</a> ·
  <a href="CONTRIBUTING.md">Đóng góp</a>
</p>

> “Đơn GM1024 bị lỗi phím cách. Còn KB68 thì đổi giúp mình. Nếu hết, mình có được hoàn tiền không?”

Gõ Mây tách yêu cầu **đổi hàng** khỏi câu hỏi về **quyền được hoàn tiền**. Agent kiểm tra đơn, tra tồn kho và tìm chính sách theo mẫu bàn phím. Nếu đủ điều kiện đổi, agent lập phiếu chờ quản lý duyệt. Nếu hết hàng, khách nhận được giải thích kèm nguồn. Nếu tra kho thất bại, agent báo rõ phần chưa xác minh được.

<a id="kiến-trúc-ai"></a>

## Kiến trúc tổng thể

Gõ Mây dùng hai đồ thị LangGraph. [`AgentLoop`](src/gomay/harness/loop.py) chạy trong bộ nhớ, chọn bước tiếp theo sau mỗi kết quả công cụ. [`HelpdeskGraph`](src/gomay/helpdesk/graph.py) lưu checkpoint theo mã phiếu để nhân viên có thể tiếp tục xử lý sau khi ứng dụng khởi động lại.

[![CLI kết nối tới AgentLoop. Agent dùng model, bộ nhớ và tra cứu chính sách. HelpdeskGraph quản lý duyệt ghi, AnswerCheck kiểm bản nháp, StaffDesk nhận bàn giao. Bộ đánh giá đọc trace và audit.](docs/architecture.png)](docs/architecture.svg)

*Sơ đồ minh họa cấu hình Qwen-27B trên FIT-AI. Từ Tool Gateway, đường xanh liền gọi trực tiếp ShopService. Đường xanh nét đứt đi qua MCP khi bật `--mcp`.*

[Phóng to sơ đồ](docs/architecture.svg) · [Bản Excalidraw](GoMay-Harness.excalidraw) · [10 mô-đun và mã nguồn](docs/modules/README.md) · [PDF có mục lục](docs/GoMay-Modules.pdf)

- **Hội thoại** đi từ CLI vào `AgentLoop`. Agent lấy ngữ cảnh theo khách, tra cứu cửa hàng và kiểm chứng câu trả lời trước khi gửi.
- **Giao dịch** đi qua `HelpdeskGraph`. Người có quyền xét duyệt trước khi cửa hàng ghi. Khi chưa xác minh được kết quả hoặc bản sửa vẫn sai, `StaffDesk` chuyển ca cho nhân viên.
- **Đánh giá** chạy riêng bằng `evals.run`. Bộ chấm đối chiếu trace, audit và trạng thái cửa hàng để so sánh hai cấu hình truy xuất.

## Chạy sau khi clone

Cần [uv](https://docs.astral.sh/uv/) và Python 3.11 hoặc 3.12. Dự án chọn Python 3.11 theo [`.python-version`](.python-version). Lần chạy đầu dùng dữ liệu mẫu và không cần API key.

```bash
git clone https://github.com/thanhbinh55/CoMay-Helpdesk-Agent.git
cd CoMay-Helpdesk-Agent
uv sync --locked
uv run --locked python -m gomay seed --profile demo
uv run --locked python -m gomay chat --offline --customer C02 --message "Tra đơn GM1025"
```

Trên kho mẫu mới, lệnh cuối trả về JSON.

```json
{
  "status": "DONE",
  "message": "Đơn GM1025 (SW01) đang vận chuyển (in_transit).",
  "request_id": null
}
```

Để thử yêu cầu đổi hàng ở trên, mở phiên của khách C01 tại thời điểm đơn mẫu còn hạn đổi. Dán câu hỏi vào dòng nhắc `Bạn:`. Dùng `/requests` để xem phiếu và `/quit` để thoát.

```bash
uv run --locked python -m gomay --as-of 2026-12-17T09:00 chat --offline --customer C01 --thread T1 --steps
```

Khi thấy `WAIT_APPROVAL`, cửa hàng vẫn chưa đổi hàng. Ghi lại mã phiếu trong `/requests` để [kiểm tra và duyệt phiếu](#phê-duyệt-giao-dịch).

<details>
<summary><strong>Thử ba kết quả tra kho mà không thay đổi dữ liệu</strong></summary>

Lệnh `demo` chạy [kịch bản X02 chỉ đọc](src/gomay/agent/demo.py). Dùng `chat` khi cần thử cả quy trình phê duyệt.

```bash
uv run --locked python -m gomay demo --stock available
uv run --locked python -m gomay demo --stock empty
uv run --locked python -m gomay demo --stock timeout
```

</details>

## Công nghệ

| Thành phần | Công nghệ và vai trò |
| --- | --- |
| [Điều phối](src/gomay/helpdesk/agent.py) | **LangGraph** điều phối công cụ, kiểm tra câu trả lời và giới hạn số bước. Hai kỹ năng chuyên biệt xử lý [lỗi kỹ thuật](skills/support/SKILL.md) và [đổi trả](skills/returns/SKILL.md). |
| [Mô hình](src/gomay/models/config.py) | **OpenAI Python SDK** gọi Qwen-27B qua FIT-AI hoặc một endpoint tương thích. Chế độ `--offline` dùng quy tắc cục bộ. |
| [Truy xuất chính sách](src/gomay/knowledge/README.md) | **BM25 + vector** tìm đoạn theo sản phẩm. Reciprocal Rank Fusion hợp nhất thứ hạng. Cấu hình mặc định `rerank` xếp hạng lại trước khi lấy tối đa 3 đoạn. |
| [Dữ liệu và phiên](src/gomay/helpdesk/app.py) | **SQLite** lưu giao dịch, sở thích, ca hỗ trợ và checkpoint ở các tệp riêng. **JSONL** lưu lịch sử theo khách và phiên. |
| [Cổng công cụ](src/gomay/helpdesk/shop/specs.py) | **Pydantic** kiểm tra cấu trúc dữ liệu. CLI gọi trực tiếp cửa hàng theo mặc định. Thêm `--mcp` trước `chat` để gọi 5 công cụ qua **MCP stdio**. `search_policy` vẫn chạy cục bộ. |
| [Kiểm chứng](src/gomay/helpdesk/checks.py) | **AnswerCheck** đối chiếu câu trả lời với nguồn và biên nhận. Reviewer có thể kiểm tra thêm bằng model. Khi sửa nháp, agent chỉ dùng bằng chứng đã có. |

## Chạy hội thoại

Để dùng model thật, tạo `.env` theo [`.env.example`](.env.example) nếu chưa có. Với FIT-AI, đặt `FITAI_API_KEY` hoặc `API_KEY`. Với endpoint khác, đặt `MODEL_ID`, `MODEL_BASE_URL` và `MODEL_API_KEY`. Giữ khóa trong máy và chỉ dùng dữ liệu khách giả lập khi thử.

```bash
uv run --locked python -m gomay --as-of 2026-12-17T09:00 chat --customer C01 --thread T2 --steps
```

| Muốn làm gì? | Cách thực hiện |
| --- | --- |
| Xem nguồn của câu trả lời | Gõ `/source doi-tra#1` với mã đã được trích dẫn trong phiên. |
| Kiểm tra sở thích đã lưu | Gõ `/memory` hoặc `/recall bàn phím`. |
| Xem chi phí và các bước đã chạy | Gõ `/usage` và `/trace`. Cờ `--steps` in từng bước ra stderr trong lúc chạy. |
| Mở lại hội thoại | Dùng lại cùng `--customer`, `--thread` và thư mục dữ liệu. |

Dữ liệu mặc định nằm tại `.local/helpdesk`. Lệnh `seed` giữ dữ liệu cũ. Để thử riêng, đặt `GOMAY_STATE_DIR` hoặc thêm `--home <thư-mục>` trước tên lệnh. Nếu bỏ `--as-of`, ứng dụng dùng giờ hiện tại ở Việt Nam.

### Phê duyệt giao dịch

Nhân viên hoặc quản lý có thể duyệt mở ticket. **Chỉ quản lý được duyệt đổi hàng hoặc hoàn tiền.** Đặt mật khẩu riêng cho tài khoản cần dùng trong `.env`. CLI hỏi mật khẩu qua terminal.

| Tài khoản | Vai trò | Biến môi trường |
| --- | --- | --- |
| `S01`, `S02` | Nhân viên | `GOMAY_STAFF_TOKEN`, `GOMAY_S02_TOKEN` |
| `M01` | Quản lý | `GOMAY_MANAGER_TOKEN` |

Trước khi duyệt, thay `R24` bằng mã phiếu thực tế và kiểm tra nội dung. Các lệnh dưới đây tiếp tục ví dụ offline trên cùng kho dữ liệu.

```bash
uv run --locked python -m gomay staff list --actor M01
uv run --locked python -m gomay staff inspect R24 --actor M01
```

Nếu thông tin khớp và bạn muốn thực hiện giao dịch trong cửa hàng mẫu, dùng lại mốc thời gian lúc lập phiếu.

```bash
uv run --locked python -m gomay --as-of 2026-12-17T09:00 staff approve R24 --actor M01 --offline
```

Khi xác minh được giao dịch, CLI trả về `DONE` và mã giao dịch, ví dụ `GD24`. Nếu chưa xác minh được giao dịch, hệ thống tạm khóa ghi và chuyển ca cho nhân viên. Xem [quy trình bàn giao và đối soát](docs/harness/operations.md) trước khi xử lý tiếp.

## Đánh giá

Bộ kiểm thử gồm [10 tình huống hội thoại](cases.json), trong đó có 3 ca prompt injection, và [8 câu truy xuất chuẩn](golden.json) để đo Recall@3. Các lệnh sau chạy ngoại tuyến.

```bash
uv run --locked pytest -q
uv run --locked python -m evals.run --check
uv run --locked python -m gomay eval --plan --trials 3
```

`--check` kiểm tra dữ liệu đầu vào. `--plan` liệt kê các ca dự kiến. Để kiểm tra cả hai cấu hình từ bản clone sạch của commit hiện tại, chạy `python3 scripts/check_submission.py`.

Để đo bằng model thật, làm theo [hướng dẫn so sánh `base` và `rerank`](runs/README.md). Chạy mỗi cấu hình 3 lần trên từng ca và giữ nguyên model, mã nguồn, prompt cùng dữ liệu. Đối chiếu cả câu trả lời, nhật ký công cụ và giao dịch thực tế. Các lần gọi API có thể phát sinh chi phí.

## Tài liệu dự án

- [Hướng dẫn harness](docs/harness/README.md) và [hợp đồng dữ liệu v1](docs/team/CONTRACT.md)
- [Kịch bản kiểm thử](docs/team/CASES.md) và [bản thiết kế ban đầu](GoMay-Helpdesk-Agent.pdf)
- [Phân công nhóm](docs/team/README.md), [quy trình đóng góp](CONTRIBUTING.md) và [nguồn tham khảo](THIRD_PARTY_NOTICES.md)
