# Gõ Mây · Cơ chế bên trong 10 mô-đun

[Kiến trúc tổng quan](../../README.md#kiến-trúc-ai) · [PDF có mục lục](../GoMay-Modules.pdf) · [Bản vẽ Excalidraw](../GoMay-Modules.excalidraw)

Các ca kiểm thử dưới đây mô tả hành vi dự kiến. Bấm vào hình để xem kích thước đầy đủ.

[01 · Điều phối](#langgraph) · [02 · Ý định](#planner) · [03 · Bộ nhớ](#memory) · [04 · Ngữ cảnh](#context) · [05 · Kỹ thuật](#troubleshooting)<br>
[06 · RAG](#agentic-rag) · [07 · Công cụ](#tools) · [08 · Đổi trả](#returns) · [09 · Sửa nháp](#review) · [10 · Eval](#evaluation)

<a id="langgraph"></a>

## 01 · Điều phối một lượt hội thoại

Bộ điều phối giữ mục tiêu và ngân sách, chọn nhánh xử lý sau mỗi kết quả rồi quyết định tiếp tục, tạm dừng hay kết thúc.

[![LangGraph · Điều phối một lượt hội thoại](01-langgraph.png)](01-langgraph.png)

**Ca kiểm thử** · Sau hai lần đọc cùng công cụ với cùng đối số mà không có thông tin mới, chặn lần lặp thứ ba và báo phần còn thiếu.

<a id="planner"></a>

## 02 · Một yêu cầu, nhiều ý định

Kế hoạch tách hành động khách muốn thực hiện khỏi câu hỏi về quyền lợi. Không thể suy ra “hết hàng” từ một lần tra kho bị lỗi.

[![LLM Planner · Một yêu cầu, nhiều ý định](02-planner.png)](02-planner.png)

**Ca kiểm thử** · Khách nói “Thôi, chỉ xem chính sách” khi phiếu đổi đang chờ duyệt. Hủy đề xuất cũ và từ chối mọi lệnh ghi dựa trên phiếu đó.

<a id="memory"></a>

## 03 · Bộ nhớ qua nhiều phiên

Khách có thể đổi sở thích. Khi truy xuất, chỉ chọn dữ kiện còn hiệu lực của đúng khách. Tồn kho và trạng thái đơn luôn được đọc lại.

[![Adaptive Memory · Bộ nhớ qua nhiều phiên](03-memory.png)](03-memory.png)

**Ca kiểm thử** · C01 đổi ý từ switch êm sang switch có tiếng. Phiên mới chỉ dùng sở thích mới nhất và không hiển thị dữ liệu của C01 cho C02.

<a id="context"></a>

## 04 · Dựng ngữ cảnh cho một lần gọi model

Mỗi lần gọi chỉ nhận phần dữ liệu cần thiết. Khi gần đầy cửa sổ token, giữ mục tiêu, ràng buộc, trích dẫn và các cặp gọi công cụ liên quan.

[![Context Builder · Dựng ngữ cảnh cho một lần gọi model](04-context.png)](04-context.png)

**Ca kiểm thử** · Khi nén lịch sử, giữ mã GM1024, điều kiện “nếu hết hàng”, nguồn trích dẫn và bước đang chờ. Ngưỡng 75% là giá trị đề xuất.

<a id="troubleshooting"></a>

## 05 · Hỗ trợ kỹ thuật qua nhiều lượt

Khi khách đã thử đổi cáp, agent chọn một câu hỏi có ích hơn. Nếu vấn đề còn tồn tại, nhân viên nhận được lịch sử các bước đã thử.

[![Technical Support · Hỗ trợ kỹ thuật qua nhiều lượt](05-troubleshooting.png)](05-troubleshooting.png)

**Ca kiểm thử** · Khách đã đổi cáp và xác nhận chỉ phím cách bị lỗi. Không lặp câu hỏi cũ. Chọn bước mới có trong hướng dẫn của KB68.

<a id="agentic-rag"></a>

## 06 · Tìm, xếp hạng và kiểm chứng nguồn

Quy trình lập chỉ mục chạy khi cập nhật tài liệu. Khi trả lời, tìm theo từ khóa và ngữ nghĩa song song, kiểm bằng chứng, rồi mới dẫn nguồn.

[![Agentic RAG · Tìm, xếp hạng và kiểm chứng nguồn](06-agentic-rag.png)](06-agentic-rag.png)

**Ca kiểm thử** · Câu hỏi nói về KB68 nhưng chỉ có tài liệu KB75. Sau một lần viết lại truy vấn mà vẫn thiếu nguồn, không áp dụng hướng dẫn của KB75.

<a id="tools"></a>

## 07 · Từ đề nghị gọi tool đến kết quả đã kiểm

Cổng công cụ kiểm mọi lời gọi. Chỉ mục RAG nằm trong host. Năm công cụ nghiệp vụ đi qua MCP, gồm cả tra cứu kết quả sau khi ghi.

[![Tool Gateway · MCP · Từ đề nghị gọi tool đến kết quả đã kiểm](07-tools.png)](07-tools.png)

**Ca kiểm thử** · Kết quả tra đơn có ghi chú đòi hoàn tiền. Cổng kiểm soát chỉ lấy trường nghiệp vụ cần thiết, ghi audit và không phát lệnh ghi.

<a id="returns"></a>

## 08 · Đổi trả, phê duyệt và chống ghi trùng

Tách phiếu đề xuất khỏi thao tác ghi. Quyết định duyệt phải khớp chính xác yêu cầu, kể cả sau khi khôi phục checkpoint hoặc mất phản hồi.

[![Human in the loop · Đổi trả, phê duyệt và chống ghi trùng](08-returns.png)](08-returns.png)

**Ca kiểm thử** · Lệnh hoàn GM1024 mất phản hồi. Nếu R24 đã có giao dịch đúng 890.000 đ, dùng mã đó. Chỉ gửi lại khi chắc chắn chưa ghi và duyệt còn hạn.

<a id="review"></a>

## 09 · Kiểm từng ý, sửa bản nháp và bàn giao

Verifier kiểm bằng code. Reviewer chỉ đọc bản nháp và bằng chứng để so nghĩa. Vòng sửa nội dung không thể gọi lại tool ghi.

[![Verifier · Reviewer · Kiểm từng ý, sửa bản nháp và bàn giao](09-review.png)](09-review.png)

**Ca kiểm thử** · Nháp viện dẫn đúng mã nhưng ghi 30 ngày thay vì 7 ngày. Chặn gửi, cho sửa một lần. Vẫn sai thì chuyển nhân viên kèm bằng chứng.

<a id="evaluation"></a>

## 10 · Từ dấu vết thực thi đến kiểm thử hồi quy

Chấm cả kết quả và thứ tự hành động. Một câu trả lời nghe hợp lý vẫn trượt nếu có lần ghi trái phép hoặc thiếu bằng chứng.

[![Trace · Audit · Eval · Từ dấu vết thực thi đến kiểm thử hồi quy](10-evaluation.png)](10-evaluation.png)

**Ca kiểm thử** · Nếu bản B tăng Recall@3 nhưng phát sinh một ca ghi ngoài yêu cầu, đánh dấu hồi quy và dừng phát hành bản B.
