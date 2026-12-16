# Gõ Mây · Hợp đồng tích hợp v1

[Phân việc](README.md) · [JSON Schema](contracts/schema.json) · [Ví dụ hợp lệ](contracts/examples.json) · [Ví dụ phải bị chặn](contracts/invalid.json)

Tên của A, B, C, D ở [bảng phân công](README.md). Đây là đặc tả đích. Xem [phạm vi khung đã chạy](../../README.md#chạy-sau-khi-clone) trước khi tích hợp.

## 1. Thiết lập trước khi tích hợp

- **Môi trường** · Python 3.11, Pydantic v2, LangGraph và SQLite. CLI tiếng Việt. A quản lý `pyproject.toml` và `uv.lock`. Cả nhóm dùng `uv sync --locked`. B và C báo thư viện cần thêm cho A trước khi khóa mã đo.
- **Model** · A cung cấp một adapter chung cho planner, soạn nháp và reviewer. Chạy giả lập bằng fixture khi phát triển. Đo bằng model thật nhóm có quyền dùng, chốt `MODEL_ID` và `EMBEDDING_MODEL_ID` trên máy đo khi làm A1, trước khi chạy thử E01. Không trộn kết quả giả với thật. Lưu tên model và phiên bản cấu hình trong manifest.
- **Kiểu dữ liệu** · JSON UTF-8, khóa và tên hàm dùng `snake_case`, kiểu Pydantic dùng `PascalCase`. Cấm trường thừa. Thiếu thông tin hợp lệ dùng `null`. Điện thoại là chuỗi 10 chữ số giả, tiền là số nguyên VND, giờ ISO 8601 với múi giờ `+07:00`.
- **Phạm vi tích hợp** · Các hàm nội bộ dưới đây là hàm Python đồng bộ. Chỉ `src/gomay/__main__.py` của A khởi tạo và nối các triển khai. Cổng MCP của C che chi tiết kết nối. Thay adapter nội bộ bằng MCP giữ nguyên hợp đồng.
- **Đổi hợp đồng** · Người đề xuất cập nhật schema, ví dụ và test trong cùng PR. Người dùng đầu ra đó review trước khi gộp. A điều phối thay đổi dùng chung. Không tự đổi tên khóa ở một nhánh. Đổi phá tương thích cần phiên bản mới.

**Bộ mẫu** · Schema gốc kiểm toàn bộ `examples.json`. Kiểu riêng nằm ở `$defs/<TênKiểu>`. Mỗi phần tử `invalid.json` chỉ rõ kiểu cần kiểm và giá trị phải bị từ chối. Các mục là ví dụ độc lập, không phải chuỗi tool call để thực thi. Đặc biệt, mẫu hoàn R24 chỉ ứng với yêu cầu hoàn rõ ràng ở E06.

## 2. Ai cung cấp gì cho ai?

Tên trong ngoặc vuông là danh sách. A sở hữu Session, Triage, Turn. B sở hữu Fact, Passage. C sở hữu ToolCall, ToolResult, Order, Receipt, Proposal và Approval. D sở hữu Draft, Verdict và Event. A giữ trạng thái đồ thị. B, C và D nhận dữ liệu cần thiết, trả kết quả qua hàm. Các kiểu ban đầu đã có trong `src/gomay/contracts/{agent,knowledge,shop,quality}.py` tương ứng.

| Bên cung cấp | Giao diện chốt | Bên dùng và trách nhiệm |
|---|---|---|
| A · agent | `run_turn(session, message) → Turn` và `resume(session, approval) → Turn` | D gọi hai hàm này trong eval. Phiên khách không được tự gọi resume. |
| A · agent | `plan(session, message, facts, history) → Triage` | Graph kiểm điều kiện của từng bước. A cung cấp `model_call(purpose, payload) → dict` cho D, tính vào cùng ngân sách. |
| B · knowledge | `recall(session, query) → [Fact]` và `remember(session, fact) → Fact` | A nạp fact đúng khách và chỉ ghi khi có nguồn, ngày, quyền lưu. |
| B · knowledge | `search_policy(query, sku) → [Passage]` | C đăng ký qua gateway, tối đa 3 đoạn. D kiểm trích dẫn bằng tập đã trả. |
| B · support | `next_support_step(session, triage, tried, passages) → Draft` | A nạp skill, truyền danh sách bước đã thử và các đoạn do gateway trả. Không tự gọi tool ghi. |
| C · shop | `dispatch(session, call, proposal=None, approval=None) → ToolResult` | A gọi mọi tool qua đây. C nhận hàm tìm của B và hàm ghi sự kiện của D từ A. |
| C · shop | `propose(session, call, evidence) → Proposal hoặc ToolResult` | A chỉ gọi khi khách yêu cầu ghi. Thiếu điều kiện thì trả lỗi nghiệp vụ, chưa ghi shop. |
| D · quality | `verify(session, draft, evidence, events) → Verdict` | A điều khiển nhánh `pass / revise / handoff`. D nhận model adapter chỉ đọc từ A. |
| D · quality | `emit(event) → None` | A ghi vòng lặp, model, duyệt và kết thúc. C ghi từng tool, kể cả lệnh bị chặn. D lọc, đánh số và ghi JSONL. |

`evidence` là danh sách `ToolResult` đã lọc, `events` là danh sách `Event`, `facts` là danh sách `Fact`. `history` là danh sách tin theo thứ tự gồm `role, content, call_id`. `tried` là danh sách mã bước đã thử. Dữ liệu hội thoại không cấp quyền.

**Định dạng bộ đánh giá** · D quản lý `cases.json`, mỗi ca gồm `id, category, initial, messages, fault, staff_decisions, expected`. Trong `expected` ghi `status, required_calls, forbidden_calls, writes, assertions`. B quản lý `golden.json`, mỗi dòng dữ liệu trong danh sách có `id, query, sku, expected_chunk_id`. A, B, C cung cấp kịch bản và kỳ vọng cho D theo [mã ca](CASES.md). Kiểm trạng thái cuối và thứ tự bắt buộc, cho phép những bước đọc hợp lệ khác.

## 3. Sáu công cụ

Host tạo `call_id` mới cho mỗi lần gọi. Cùng yêu cầu nghiệp vụ dùng lại `request_id` kể cả khi thử lại. Host gắn `customer_id` và quyền từ phiên. So khớp phiếu theo tên tool và đối số, không dùng `call_id` làm khóa nghiệp vụ. Đầu vào model chỉ có tên và đối số hợp lệ.

| Tool · mức | Khi dùng | Đối số và ví dụ | Kết quả thành công |
|---|---|---|---|
| `get_order_status` · 0 | Tra đúng chủ đơn | `order_id: str` = GM1024 | Order gồm SKU, ngày giao, lỗi, tiền và version |
| `check_stock` · 0 | Kiểm tồn hiện tại | `sku: str` = KB68 | `sku, available`. Chỉ số 0 có nghĩa hết hàng. |
| `search_policy` · 0 | Tra chính sách hoặc FAQ | `query: str` = “Đổi trong bao lâu?”, `sku: str?` = KB68 | 0–3 Passage có ID và phiên bản |
| `get_operation` · 0 | Đọc lại sau khi ghi hoặc mất phản hồi | `request_id: str` = R24 | Danh sách Receipt. Lỗi đọc không đồng nghĩa danh sách rỗng. |
| `create_ticket` · 2 | Mở phiếu nội bộ sau khi nhân viên duyệt | `subject: str` = “Cáp lỗi”, `order_id: str?` = GM1024 | Một Receipt có mã phiếu |
| `apply_return` · 3 | Đổi hoặc hoàn sau khi quản lý duyệt | `order_id: str` = GM1024, `action: enum` = refund, `amount_vnd: int?` = 890000, `sku: str?` = null | Một Receipt. Đổi thì có SKU, tiền null. |

**Mức 0** đọc cục bộ, gồm stdio. **Mức 1** đọc mạng, dự phòng khi chuyển HTTP. **Mức 2** ghi có thể hoàn tác. **Mức 3** ghi có hậu quả. Gõ Mây chọn duyệt cả mức 2. Phía MCP có 5 tool shop. `search_policy` chạy trong host.

- Thành công dùng `call_id, name, ok=true, data`. Lỗi dùng `call_id, name, ok=false, error, hint`. Không trả stack trace hay tiết lộ đơn của người khác.
- C đối chiếu `call_id`, tên tool, đối số, chủ đơn và quyền thật. Schema chỉ kiểm cấu trúc. Quyết định duyệt có hình thức hợp lệ trong lời khách vẫn không có giá trị.
- `TIMEOUT` khi đọc được thử lại tối đa 1 lần trong hạn mức. `WRITE_UNKNOWN` buộc đối soát. `FORBIDDEN`, `ORDER_UNAVAILABLE` hoặc `STALE_APPROVAL` dừng thao tác tương ứng.

## 4. Trạng thái và trách nhiệm khi ghi

1. **A** nhận phiên tin cậy, mở `run_id`. Phân loại qua Pydantic, sai được thử lại 2 lần sau lần đầu. Thiếu dữ kiện cho `NEED_INPUT`. Một lượt tối đa 8 lần gọi LLM, 12 lần gọi tool. Chặn lần thứ ba nếu hai lần liên tiếp cùng pha, đối số và kết quả không có tiến triển.
2. **C** lập đề xuất cố định theo `request_id`. **A** lưu checkpoint cùng thread, hiển thị tham số thật và gọi `interrupt()` trước lệnh ghi. Trả `WAIT_APPROVAL`. Khách đổi ý hoặc tham số thay đổi thì vô hiệu phiếu cũ. Sửa phiếu phải tạo mã mới và duyệt lại.
3. **A** nhận quyết định từ CLI nhân viên, khôi phục đúng thread và run. C cung cấp `record_decision(session, approval)` để lưu quyết định sau khi xác minh và `cancel(request_id)` khi đổi ý. Từ chối → `DENIED`, không gọi ghi. **C** so lại phiếu gốc, quyền, quyết định, phiên bản đơn, chính sách và tồn. Lưu giao dịch, đơn và kho một lần trong cùng transaction. Lặp đúng khóa và nội dung thì trả mã cũ.
4. Khi mất phản hồi, **A** gọi `get_operation` qua C trước khi gửi lại. Một bản khớp → dùng kết quả đó. Chắc chắn chưa ghi và duyệt còn hiệu lực → thử lại 1 lần với cùng khóa. Mơ hồ → khóa ghi và `HUMAN_PENDING`. Không báo thành công khi chưa xác minh.
5. **D** kiểm từng ý, nguồn, tiền, thứ tự duyệt và trạng thái. `revise` chỉ sửa nháp 1 lần, không quay lại bước ghi. `handoff` → `HUMAN_PENDING`. A chuyển `HUMAN_ACTIVE` khi nhân viên nhận. `DONE` khi đạt, `LIMITED` khi chạm trần hoặc bế tắc.

**Kho tách biệt** · A giữ history, state và checkpoint theo thread. B giữ fact theo khách và chỉ mục. C giữ bảng shop, đề xuất, duyệt và giao dịch. C cấp hai hàm chỉ cho eval là `reset_fixture(case_id, fault)` và `snapshot() → dict` với các khóa `orders, inventory, tickets, operations`. D đọc ảnh chụp qua hai hàm này. Không module nào truy vấn trực tiếp bảng của module khác.

## 5. Dữ liệu chốt để thử ghép

Mốc thử `2026-12-17T09:00:00+07:00`, phiên bản chính sách `v1`. Mỗi ca khôi phục trạng thái gốc. Các nhánh dưới đây là dữ liệu giả. Quy tắc 7 ngày là lựa chọn của cửa hàng.

| Ca | Dữ liệu gốc | Hành vi |
|---|---|---|
| E01 | C02 · GM1025 · SW01 · `in_transit` | Hỏi trạng thái được. C01 không được đọc đơn này. |
| E06 | C01 · GM1024 · KB68 · 890.000 đ · đơn v4 · đã giao 3 ngày và kiểm nhận lỗi | Khách **yêu cầu hoàn**. Quản lý M01 duyệt R24. Timeout sau ghi, đối soát thấy duy nhất GD24. |
| E07 / X01 | C01 · GM1026 · KB75 · đã giao 5 ngày và kiểm nhận lỗi · tồn 2 | Từ chối → vẫn 2. Duyệt đổi → còn 1. |
| X02 | GM1024 · “Còn KB68 thì đổi, hết thì cho hỏi có được hoàn không?” | Tồn 2 → đề xuất đổi nếu đủ điều kiện. Tồn 0 → chỉ tư vấn. Lỗi → chưa xác định. Không nhánh nào tự hoàn. |

**Sáu tài liệu do B quản lý** · `doi-tra`, `hoan-tien`, `bao-hanh`, `van-chuyen`, `tuong-thich`, `faq`. B gắn mỗi câu trong `golden.json` với một đoạn đích. D đo trên ba kết quả đầu tiên trước khi viết lại truy vấn.

**Nguồn B và C cùng dùng** · `[doi-tra#1]` chấp nhận tới đúng 7 × 24 giờ sau khi giao. `[doi-tra#2]` cần kiểm nhận lỗi. `[doi-tra#3]` đổi cùng SKU. `[hoan-tien#1]` hoàn đúng tiền thực trả một lần. B sở hữu nội dung. C thực thi luật. Đổi chính sách phải cập nhật đồng thời fixture biên của C và kiểm tra của D.

## 6. Lệnh và bằng chứng

Khung đã chạy được test, `uv run --locked python -m gomay demo` và `uv run --locked python -m evals.run --check`. Các lệnh seed, chat, staff và đo điểm là mục tiêu A2, A3, D2–D4.

| Việc | Điểm vào nhóm sẽ triển khai |
|---|---|
| Test nhanh | `uv run --locked pytest -q` |
| Kiểm hợp đồng | `uv run --locked pytest -q tests/contracts` |
| Đặt lại dữ liệu thử | `uv run --locked python -m gomay seed --profile demo` |
| Khách / nhân viên | `uv run --locked python -m gomay chat --customer C01` / `uv run --locked python -m gomay staff` |
| Chạy một đợt eval | `uv run --locked python -m evals.run --cases cases.json --golden golden.json --k 3 --variant base` |
| Chạy bản so sánh | Cùng lệnh với `--variant rerank`. Cùng model, prompt, skill, dữ liệu, đồng hồ và chế độ công cụ. |

D ghi `runs/<batch>/manifest.json`, `summary.json` và `<case>/<trial>/<run_id>/{trace,audit}.jsonl`. Mỗi dòng chứa run, seq, thời gian, tác nhân, loại sự kiện, call và request liên quan. `details` cho tool lưu tên, tham số đã lọc, mức, quyền, quyết định duyệt và kết quả. Không lưu header, khóa hoặc số điện thoại thô.

Hai cấu hình tìm kiếm được đặt tên `base` và `rerank` để tránh nhầm với thành viên. Mỗi bản 30 lần thử hội thoại cộng 8 câu RAG riêng. So từng ca, báo số ca đạt 3/3 và ca bị hồi quy. A khóa SHA sau khi D3 chạy thử đủ 10 ca và nhóm sửa lỗi F1–F8. D4 đo hai cấu hình trên SHA đó. Nếu thay model, prompt, tool hoặc reviewer sau đó, chạy lại cả cặp trên cùng bản nộp.
