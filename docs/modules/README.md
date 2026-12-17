# Gõ Mây · 10 mô-đun

[Kiến trúc tổng quan](../../README.md#kiến-trúc-tổng-thể) · [PDF có mục lục](../GoMay-Modules.pdf) · [Bản vẽ Excalidraw](../GoMay-Modules.excalidraw)

Theo dõi một yêu cầu từ tin nhắn đầu tiên đến lúc có biên nhận. Mỗi hình dẫn đến bản đầy đủ. Bên dưới mỗi hình có mã xử lý và kiểm thử liên quan.

| Hội thoại | Thực thi và kiểm chứng |
| --- | --- |
| [01 · Vòng lặp](#langgraph) | [06 · Truy xuất](#agentic-rag) |
| [02 · Ý định](#planner) | [07 · Công cụ](#tools) |
| [03 · Bộ nhớ](#memory) | [08 · Giao dịch](#returns) |
| [04 · Ngữ cảnh](#context) | [09 · Kiểm chứng](#review) |
| [05 · Hỗ trợ kỹ thuật](#troubleshooting) | [10 · Đánh giá](#evaluation) |

<a id="langgraph"></a>

## 01 · Vòng lặp LangGraph

Khi `decide` chọn một công cụ, kết quả quay về `converse` để agent tiếp tục. Khi có bản nháp, `check` quyết định có cần sửa hay phải bàn giao. Một đề xuất cần duyệt sẽ kết thúc lượt hiện tại và chuyển sang [luồng phê duyệt](#returns).

[![Vòng lặp qua tools và đường sửa bản nháp qua revise](01-langgraph.png)](01-langgraph.png)

[AgentLoop.flow](../../src/gomay/harness/loop.py) · [Kiểm thử vòng lặp](../../tests/harness/test_loop.py)

<a id="planner"></a>

## 02 · Phân loại yêu cầu có điều kiện

`TriagePlugin` nhận diện mục đích, mã đơn và sản phẩm. Hàm `ground` loại những mã model đưa ra mà khách chưa nhắc tới. Quyền ghi còn phụ thuộc vào yêu cầu cụ thể của khách và kết quả tra cứu.

[![Ba nhánh khi còn hàng, hết hàng và chưa xác định được tồn kho](02-planner.png)](02-planner.png)

[Phân loại](../../src/gomay/helpdesk/triage.py) · [Quy tắc ghi](../../src/gomay/helpdesk/policy.py) · [Kiểm thử tiếng Việt](../../tests/helpdesk/test_vietnamese.py)

<a id="memory"></a>

## 03 · Bộ nhớ qua nhiều phiên

Khi khách cho phép lưu một sở thích, hệ thống ghi nguồn và ngày. Lần cập nhật sau vô hiệu hóa bản cũ. `/forget-all CONFIRM` ngừng dùng các sở thích đã lưu, lịch sử hội thoại vẫn còn.

[![C01 thay đổi sở thích qua ba phiên, dữ liệu của C02 vẫn tách riêng](03-memory.png)](03-memory.png)

[MemoryStore](../../src/gomay/knowledge/memory.py) · [Kiểm thử bộ nhớ](../../tests/knowledge/test_memory.py)

<a id="context"></a>

## 04 · Ngân sách ngữ cảnh

Ngưỡng nén là giá trị nhỏ nhất trong ba giới hạn gồm 75% cửa sổ model, phần còn lại sau khi dành chỗ cho đầu ra và dự phòng, cùng trần 14.000 token của ứng dụng. Hệ thống rút gọn kết quả công cụ cũ trước. Nếu vẫn quá dài, nó tóm tắt các lượt trước.

[![Ba bước đo, rút ngắn kết quả cũ và tóm tắt lịch sử, giữ nguyên lượt hiện tại](04-context.png)](04-context.png)

[ContextManager](../../src/gomay/harness/context.py) · [Giới hạn mặc định](../../src/gomay/helpdesk/agent.py) · [Kiểm thử phiên](../../tests/harness/test_session.py)

<a id="troubleshooting"></a>

## 05 · Hỗ trợ kỹ thuật

Khi khách cho biết đã đổi cáp, `SupportCase` cập nhật các bước đã thử. `SupportGuide` chọn câu hỏi hoặc hướng dẫn tiếp theo theo mẫu bàn phím, triệu chứng và phạm vi lỗi.

[![Khách dùng KB68 đã thử đổi cáp, agent chọn một bước khác hoặc bàn giao](05-troubleshooting.png)](05-troubleshooting.png)

[Hướng dẫn kỹ thuật](../../src/gomay/knowledge/support.py) · [Kiểm thử nhiều lượt](../../tests/helpdesk/test_support.py)

<a id="agentic-rag"></a>

## 06 · Tìm và xếp hạng chính sách

Sau khi lọc theo sản phẩm, hệ thống kết hợp hai bảng xếp hạng bằng Reciprocal Rank Fusion. `base` lấy thẳng tối đa ba đoạn. `rerank` sắp lại cùng tập ứng viên trước khi lấy kết quả. Vector khái niệm chạy tại máy. Có thể thêm mô hình câu bằng `fastembed` và `EMBEDDING_MODEL_ID`.

[![BM25 và ConceptVectors hợp nhất ở RRF rồi đi theo đường base hoặc rerank](06-agentic-rag.png)](06-agentic-rag.png)

[Truy xuất](../../src/gomay/knowledge/retrieval.py) · [Xếp hạng lại](../../src/gomay/knowledge/rerank.py) · [Kiểm thử truy xuất](../../tests/knowledge/test_retrieval.py)

<a id="tools"></a>

## 07 · Công cụ và MCP

Mặc định, ứng dụng gọi trực tiếp `ShopService`. Với `--mcp`, năm công cụ `get_order_status`, `check_stock`, `get_operation`, `create_ticket` và `apply_return` đi qua stdio. Tra cứu chính sách vẫn chạy trong tiến trình chính. Nếu mất kết nối MCP, hệ thống báo lỗi và giữ lại phiếu chờ.

[![Đường gọi cục bộ, MCP qua stdio và tìm chính sách tại host](07-tools.png)](07-tools.png)

[Công cụ](../../src/gomay/helpdesk/tools.py) · [MCP server](../../src/gomay/helpdesk/shop/mcp_server.py) · [Kiểm thử MCP](../../tests/helpdesk/shop/test_mcp.py)

<a id="returns"></a>

## 08 · Phê duyệt và đối soát

Khi nhận quyết định, hệ thống kiểm lại phiên, quyền và mã băm của đề xuất. Sau khi ghi, `get_operation` đọc biên nhận theo mã phiếu. Nếu chắc chắn chưa ghi, hệ thống có thể thử lại một lần với cùng mã. Nếu kết quả còn mâu thuẫn, ca được chuyển cho nhân viên.

[![Thứ tự lập phiếu R24, nhận phê duyệt từ M01, ghi và đọc lại biên nhận](08-returns.png)](08-returns.png)

[HelpdeskGraph](../../src/gomay/helpdesk/graph.py) · [Ghi và đối soát](../../src/gomay/helpdesk/tools.py) · [Kiểm thử khôi phục](../../tests/helpdesk/test_graph.py)

<a id="review"></a>

## 09 · Kiểm chứng và bàn giao

`AnswerCheck` kiểm dữ kiện trước. Khi có thông tin cần đối chiếu hoặc biên nhận và còn ngân sách, reviewer có thể kiểm thêm bằng model. Khi sửa một bản nháp bị bác, công cụ bị khóa. Nếu bản sửa vẫn sai, nhân viên nhận ca.

[![Luồng duyệt bản nháp, sửa một lần và chuyển người khi cần](09-review.png)](09-review.png)

[Kiểm chứng](../../src/gomay/helpdesk/checks.py) · [Reviewer](../../src/gomay/helpdesk/review.py) · [Kiểm thử bàn giao](../../tests/helpdesk/test_workflows.py)

<a id="evaluation"></a>

## 10 · Đo hai cấu hình

Mỗi cấu hình chạy 10 ca, mỗi ca 3 lượt. Lệnh `--compare` kiểm tra hai bộ kết quả có cùng đầu vào và phiên bản hay không. Bộ chấm đọc cả trace, audit và trạng thái cửa hàng để phát hiện giao dịch ngoài yêu cầu.

[![Hai cấu hình có 30 lượt mỗi bên và cùng được đối chiếu bằng compare](10-evaluation.png)](10-evaluation.png)

[Chạy phép đo](../../runs/README.md) · [Bộ chấm](../../evals/scoring.py) · [Kiểm thử báo cáo](../../tests/quality/test_batch.py)

## Cập nhật hình

Mở [sơ đồ tổng quan](../../GoMay-Harness.excalidraw) hoặc [10 khung mô-đun](../GoMay-Modules.excalidraw) trong Excalidraw. Chọn khung cần sửa, xuất PNG ở tỷ lệ 2× và giữ tên tệp để các liên kết trong tài liệu vẫn hoạt động. Khi thay đổi luồng, cập nhật cả [PDF](../GoMay-Modules.pdf) và [SVG tổng quan](../architecture.svg) nếu liên quan.
