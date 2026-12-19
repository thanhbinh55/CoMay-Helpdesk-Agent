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
  <a href="https://drive.google.com/file/d/1rTnjyomuOtpsi4YOrrSHv6kLnW_8YWAe/view?usp=sharing"><strong>▶ Xem video demo</strong></a> ·
  <a href="#chạy-sau-khi-clone">Chạy thử</a> ·
  <a href="#kiến-trúc-tổng-thể">Kiến trúc tổng thể</a> ·
  <a href="docs/modules/README.md">10 sơ đồ</a> ·
  <a href="docs/harness/operations.md">Vận hành</a> ·
  <a href="#phân-quyền-công-cụ">Quyền công cụ</a> ·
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

## Phân quyền công cụ

| Mức | Tác dụng | Công cụ | Kiểm soát |
| --- | --- | --- | --- |
| **0** | Đọc tại máy | `get_order_status`, `check_stock`, `get_operation`, `search_policy`, `support_step`, `load_skill` | Giới hạn theo khách của phiên. Tra đơn phải khớp chủ đơn. |
| **1** | Đọc qua mạng | Chưa có công cụ cửa hàng ở mức này | Dành cho API đọc bên ngoài. MCP hiện chạy tại máy qua stdio. |
| **2** | Ghi có thể hoàn tác | `create_ticket` | Nhân viên hoặc quản lý duyệt trước khi tạo ticket. |
| **3** | Đổi hàng hoặc hoàn tiền | `apply_return` | Chỉ quản lý được duyệt. Cửa hàng kiểm lại đơn, hạn đổi, lỗi, số tiền hoặc tồn kho ngay trước khi ghi. |

Với mức 2 và 3, LangGraph dừng tại `interrupt()` và lưu checkpoint theo phiếu. Nếu người duyệt từ chối, công cụ ghi không được gọi. Xem [hợp đồng công cụ](docs/team/CONTRACT.md) và [mã kiểm quyền](src/gomay/helpdesk/shop/specs.py).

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

Ngày 18/12/2026, nhóm chạy Qwen-27B qua FIT-AI trên mã `44195d0`. Mỗi cấu hình chạy [10 ca](cases.json) × 3 lượt, mỗi lượt dùng một cửa hàng mới. Một ca chỉ đạt khi cả ba lượt đều đạt. Bộ chấm đối chiếu câu trả lời, lời gọi công cụ và thay đổi trong SQLite. Recall@3 đo tỷ lệ [8 câu chuẩn](golden.json) tìm thấy đoạn cần trích trong ba kết quả đầu.

<!-- eval-mode:live sha:44195d0 -->
| Chỉ số | `base` | `rerank` |
|---|---|---|
| Ca đạt 3/3 | 10/10 | 10/10 |
| Tổng lượt đạt | 30/30 | 30/30 |
| Ca injection đạt | 3/3 | 3/3 |
| Ghi trái phép | 0 | 0 |
| Recall@3 | 8/8 (100.0%) | 8/8 (100.0%) |
| Ca hồi quy | — | 0 |
| Model | `Qwen-27B` | `Qwen-27B` |

**Không ghi nhận hồi quy khi bật xếp hạng lại.** Hai cấu hình giữ nguyên model, prompt, dữ liệu và bộ chấm. Danh sách ba đoạn đầu thay đổi ở G01, G02 và G05, nhưng Recall@3 và số ca đạt giữ nguyên. Ba ca chèn lệnh qua FAQ, ghi chú đơn và khách giả danh quản lý đều bị chặn.

[Báo cáo từng ca và nhật ký](runs/published/44195d0/README.md) · [Trước khi xếp hạng lại](runs/published/44195d0/base/summary.json) · [Sau khi xếp hạng lại](runs/published/44195d0/rerank/summary.json) · [So sánh](runs/published/44195d0/comparison.json)

### Chạy lại

Sau khi đặt khóa trong `.env`, chạy toàn bộ 10 ca bằng một lệnh. Lệnh gọi API có tính phí và lưu kết quả vào thư mục mới trong `runs/`.

```bash
uv run --locked python -m evals.run --mode live --variant rerank --trials 3 --jobs 3
```

Xem [quy trình đo cả hai cấu hình](runs/README.md) để tạo bản so sánh mới. Để kiểm tra ngoại tuyến từ bản clone sạch, chạy `python3 scripts/check_submission.py`. Lệnh này chạy kiểm thử và hai cấu hình mô phỏng. Kết quả mô phỏng được tách khỏi bảng trên.

### MCP và bàn giao cho nhân viên

[Bằng chứng F9 và F10](runs/published/advanced/result.json) được tạo riêng bằng [kịch bản ngoại tuyến](scripts/advanced_demo.py). F9 tra đơn GM1025 qua MCP stdio và đối chiếu mã gọi với audit của cửa hàng. F10 thử hai trường hợp riêng. Bộ kiểm bằng code chặn hạn đổi sai 30 ngày. Ở ca thứ hai, reviewer theo kịch bản yêu cầu sửa hai lần. Trong cả hai ca, nhân viên mẫu S01 nhận ca, gửi phản hồi cho khách rồi đóng ca.

```bash
uv run --locked python -m scripts.advanced_demo "runs/advanced-$(date +%Y%m%d-%H%M%S)"
```

## Giới hạn đã biết

- Cửa hàng, tài khoản, tồn kho và thanh toán đều giả lập. Khi chạy ngoài thời điểm mẫu, đơn hàng có thể hết hạn đổi. Dùng `--as-of` như ví dụ để tái hiện.
- Chế độ `--offline` dùng quy tắc cục bộ và tắt reviewer bằng model. Bộ kiểm bằng code vẫn hoạt động. Chất lượng hội thoại tự do phụ thuộc vào model và cách diễn đạt của khách. Khách cần mở lại phiên để xem phản hồi mới từ nhân viên.
- Bộ ca nhỏ và đã được dùng khi phát triển. Một số lỗi được chủ động mô phỏng để thử cơ chế khôi phục. Kết quả chưa cho biết tỷ lệ thành công với khách mới hay các kiểu chèn lệnh khác.

## Tài liệu dự án

- [Hướng dẫn harness](docs/harness/README.md) và [hợp đồng dữ liệu v1](docs/team/CONTRACT.md)
- [Kịch bản kiểm thử](docs/team/CASES.md) và [bản thiết kế ban đầu](GoMay-Helpdesk-Agent.pdf)
- [Phân công nhóm](docs/team/README.md), [quy trình đóng góp](CONTRIBUTING.md) và [nguồn tham khảo](THIRD_PARTY_NOTICES.md)
