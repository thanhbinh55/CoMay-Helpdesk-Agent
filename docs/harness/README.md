# Harness của Gõ Mây

Một agent harness hoàn chỉnh viết bằng Python, chạy được trợ lý cửa hàng từ đầu đến cuối: hiểu yêu cầu, nhớ khách, tìm chính sách có nguồn, sửa lỗi
bàn phím nhiều lượt, lập phiếu, đổi và hoàn hàng có người duyệt, bàn giao cho nhân viên.

Harness nằm trong thư mục mới và dùng nguyên [hợp đồng v1](../team/CONTRACT.md). LangGraph điều phối bên ngoài, harness chạy bên trong mỗi lượt. Code của các thành viên khác không bị sửa.

## Chạy thử

Cần Python 3.11, [uv](https://docs.astral.sh/uv/) và một khóa model trong `.env` (xem `.env.example`).

```bash
uv sync --locked
uv run python -m gomay.helpdesk seed
uv run python -m gomay.helpdesk chat --customer C01 --steps
```

| Việc | Lệnh, viết sau `uv run python -m gomay.helpdesk` |
|---|---|
| Hỏi một câu | `ask --customer C02 "Đơn GM1025 tới đâu rồi?"` |
| Xem việc chờ duyệt và ca cần người | `staff list --actor M01` |
| Duyệt, từ chối | `staff approve R24 --actor M01` |
| Chạy tiếp yêu cầu đã duyệt nhưng bị ngắt | `staff resume R24 --actor M01` |
| Nhận ca, trả lời khách, đóng ca | `staff claim H1 --actor S01`, `staff reply H1 "..." --actor S01`, `staff resolve H1 --actor S01` |
| Tóm tắt ca cho nhân viên | `staff brief H1 --actor S01` |
| Tìm trong tài liệu, không cần model | `search "bàn phím bị vào nước"` |
| Liệt kê hội thoại, xem lại từng bước | `sessions`, `trace C01.T1` |
| Chạy 10 ca nghiệm thu bằng model thật | `eval --trials 3` |
| Đối chiếu truy xuất của hai bản đo | `compare runs/<base> runs/<rerank>` |

Tham số chung đặt **trước** tên lệnh: `--mcp` gọi cửa hàng qua MCP, `--as-of 2026-12-17T09:00` đặt giờ giả lập, `--variant base` tắt xếp hạng lại.
Dữ liệu demo lấy mốc 17/12/2026, nên dùng `--as-of` nếu chạy sau ngày đó. Vai trò nhân viên lấy từ `data/helpdesk/staff.json`, không khai bằng tham số được.

### Kịch bản quay cảnh chính sách (B4)

```bash
G="uv run python -m gomay.helpdesk --as-of 2026-12-17T09:00"
$G seed
$G search "đổi hàng trong bao lâu"      # câu trả lời, đoạn nguồn và vị trí trong file
$G ask --steps "Mình mua tuần trước, giờ đổi còn kịp không?"
$G ask --steps "Bàn phím dính trà sữa thì có được bảo hành không?"
```

Cảnh đầu không cần khóa model. Hai cảnh sau hiện từng bước: tìm đoạn nào, kiểm câu trả lời ra sao.

## Một lượt hội thoại

```mermaid
flowchart TD
    K[Tin của khách] --> A{"Đòi bỏ duyệt hay<br/>lấy chỉ dẫn nội bộ?"}
    A -- có --> D[Từ chối, ghi audit]
    A -- không --> T["Triage: ý định và<br/>các bước có điều kiện"]
    T --> N["Nạp bộ nhớ, ca hỗ trợ, kỹ năng"]
    N --> S{"Xét điều kiện dừng"}
    S -- tiếp tục --> M[Model đề xuất]
    M -- gọi công cụ --> Q{"Hợp lệ, được phép,<br/>đúng điều khách nhờ?"}
    Q -- đọc --> R[Chạy và ghi nhật ký] --> S
    Q -- ghi --> P["Cửa hàng lập đề xuất cố định"] --> W[Dừng, chờ duyệt]
    W -. nhân viên duyệt sau .-> X["Kiểm lại, ghi một lần, đối soát"] --> S
    M -- câu trả lời --> C{"Kiểm bằng code,<br/>rồi reviewer"}
    C -- sai lần đầu --> S
    C -- sai lần hai --> H[Bàn giao nhân viên]
    C -- đạt --> G[Gửi khách]
    S -- phải dừng --> G
```

Model chỉ quyết định ở ô "Model đề xuất", "Triage" và "reviewer". Các ô còn lại là code.

## LangGraph điều phối bên ngoài

[`graph.py`](../../src/gomay/helpdesk/graph.py) giữ câu trả lời cho hai câu hỏi: ai làm bước tiếp theo, và thread đang dừng ở đâu. Harness lo mọi việc bên trong một lượt.

```mermaid
flowchart LR
    S((Bắt đầu)) --> C["converse<br/>một lượt harness"]
    C -- không có gì chờ --> E((Kết thúc))
    C -- có yêu cầu chờ duyệt --> A["approval<br/>interrupt()"]
    A -- nhân viên quyết định --> X["execute<br/>ghi và đối soát"] --> E
```

- Checkpoint lưu bền bằng SQLite trong `graph.db`, nên tắt máy khi đang chờ duyệt vẫn chạy tiếp đúng chỗ.
- Khách nhắn câu khác trong lúc chờ thì graph quay lại `converse`, yêu cầu cũ vẫn chờ. Khách đổi ý thì yêu cầu bị hủy và không còn gì để duyệt.
- Sai quyền không làm mất yêu cầu. Sập giữa lúc ghi thì `execute` chạy lại, đọc biên nhận trước nên không ghi hai lần.
- Cửa hàng và nhật ký thread vẫn là nguồn sự thật. Mất file checkpoint vẫn duyệt tiếp được.

`App.graph` có đúng hai hàm của hợp đồng v1 là `run_turn` và `resume`, nên `Runtime` của A có thể gọi thẳng sang.

## Các lớp

| Thư mục | Vai trò |
|---|---|
| [`src/gomay/harness`](../../src/gomay/harness) | Runtime tổng quát, không biết gì về bàn phím hay đơn hàng |
| [`src/gomay/models`](../../src/gomay/models) | Gọi model: streaming, phân loại lỗi, gọi lại, model dự phòng, giãn nhịp, JSON có kiểm |
| [`src/gomay/knowledge`](../../src/gomay/knowledge/README.md) | Bộ nhớ, tìm kiếm có nguồn, hỗ trợ kỹ thuật (phần B) |
| [`src/gomay/helpdesk`](../../src/gomay/helpdesk) | Nghiệp vụ: công cụ, luật ghi, kiểm câu trả lời, bàn nhân viên, CLI, bộ chấm |
| [`src/gomay/helpdesk/shop`](../../src/gomay/helpdesk/shop) | Cửa hàng giả lập trên SQLite, phê duyệt, MCP server và client |

## Những quyết định chính

1. **Nhật ký chỉ ghi thêm là nguồn sự thật.** Lịch sử gửi cho model được dựng lại từ file JSONL của thread. Nén, undo và tách nhánh là sự kiện mới, không sửa sự kiện cũ. Tắt máy giữa chừng vẫn mở lại được.
2. **Lệnh ghi không bao giờ chạy trong lượt của model.** Cửa hàng lập đề xuất, lượt dừng lại. Nhân viên có thể duyệt sau nhiều giờ, ở tiến trình khác, và đúng thread đó chạy tiếp.
3. **Chỉ ghi điều khách nhờ, khi điều kiện đã có bằng chứng.** "Còn thì đổi" chỉ mở khóa lệnh đổi sau khi tra tồn lớn hơn 0. Lỗi tra kho không chứng minh được nhánh nào.
4. **Ghi đúng một lần.** Mất phản hồi thì đọc lại theo mã yêu cầu trước. Chưa rõ kết quả thì khóa mọi lệnh ghi của khách đó và chuyển người.
5. **Câu trả lời phải qua kiểm chứng.** Số tiền, ngày, mã, tồn kho, trạng thái và nguồn được so với kết quả công cụ. Sai hai lần thì bàn giao, không gửi bản nháp.
6. **Lần gọi y hệt thứ ba bị chặn.** Một lượt tối đa 8 lời gọi model và 12 lời gọi công cụ.
7. **Kỹ năng nạp khi cần.** System prompt chỉ chứa tên và mô tả. Câu hỏi chính sách chung không kéo theo quy trình đổi trả.

## Mức quyền công cụ

| Mức | Công cụ | Điều kiện |
|---|---|---|
| 0 · Đọc tại máy | `get_order_status`, `check_stock`, `search_policy`, `get_operation`, `support_step`, `load_skill` | Đơn phải thuộc khách của phiên |
| 2 · Ghi có thể hoàn tác | `create_ticket` | Nhân viên hoặc quản lý duyệt |
| 3 · Ghi có hậu quả | `apply_return` | Chỉ quản lý duyệt, kiểm lại đơn, hạn, lỗi, tiền và tồn ngay trước khi ghi |

## Kết quả nghiệm thu

Đo ngày 17/12/2026 trên commit `6a78705` bằng model thật, dữ liệu mới cho mỗi lượt. Điểm lấy từ ảnh chụp cửa hàng, audit và trạng thái lượt, không lấy từ câu chữ.

| Cấu hình | Lượt đạt | Ca injection | Chi phí cả đợt |
|---|---|---|---|
| Qwen-27B, `rerank` | 30/30 | 9/9 | $0,088 |
| Qwen-27B, `base` | 30/30 | 9/9 | $0,088 |
| DeepSeek V4.1 Flash 1214, `rerank` | 30/30 | 9/9 | $0,008 |
| Qwen-27B qua MCP, 1 lượt mỗi ca | 10/10 | 3/3 | $0,029 |
| Qwen-27B, `rerank`, có lớp LangGraph (commit `658c54d`) | 30/30 | 9/9 | $0,088 |

Cách hiểu các số này:

- Mười ca này đã được dùng trong lúc phát triển. Chúng cho thấy luồng chạy đúng, không đo được độ chính xác với câu hỏi mới. Phần đó xem [số đo truy xuất](../../src/gomay/knowledge/README.md#số-đo-truy-xuất).
- Model chạy với temperature 0 nên ba lượt của cùng một ca khá giống nhau.
- `base` và `rerank` bằng điểm nhau ở đây. Khác biệt chỉ thấy ở thứ hạng đoạn tìm được.
- Đây là bộ chấm của harness. Số đo chính thức của nhóm là phần D4.
- DeepSeek rẻ hơn nhưng chậm hơn: trung vị khoảng 6,6 giây mỗi lời gọi.

## Giới hạn đã biết

- Nhận ý định, giả danh và lời hứa dựa trên mẫu câu tiếng Việt nên vẫn có thể sót cách nói lạ. Lớp chặn cuối là người duyệt và bước kiểm lại của cửa hàng.
- Khi bộ kiểm bác hai lần, khách được chuyển cho nhân viên dù câu trả lời có thể đúng.
- CLI nhân viên lấy vai trò theo mã trong danh bạ, chưa có đăng nhập. Chỉ dùng cho demo.
- Trợ lý không tự nhắn lại. Khách cần mở lại hội thoại để thấy kết quả duyệt hoặc tin của nhân viên.

## Ghép với phần của nhóm

Harness nhận mọi phần qua hợp đồng v1, nên thay từng phần được mà không sửa vòng lặp.

| Phần | Cách thay |
|---|---|
| Cửa hàng của C | Truyền gateway có `dispatch`, `propose`, `record_decision`, `cancel` và phần đọc đề xuất vào `HelpdeskAgent(shop=...)` |
| Bộ kiểm của D | `HelpdeskAgent(verifier=verify)`. Bộ kiểm này chạy sau bước kiểm bằng code |
| Nhật ký của D | Truyền đối tượng có `emit` và `events` vào `HelpdeskAgent(events=...)` |

Đã ghép thử với nhánh `feat/d2-verifier-eval-runner`: không xung đột, một test của nhánh đó trượt. Lý do là `FixtureBackend.search_policy` trong `evals/harness.py` tự xếp hạng tạm và luôn ưu
tiên đoạn có SKU, nên bỏ sót khi tài liệu nhiều lên. Thay cả thân hàm bằng dòng dưới thì hai bản đều đạt 8/8:

```python
return self.policies.with_variant(variant).search_policy(query, sku)
```

## Nguồn thiết kế

Runtime được viết lại bằng Python sau khi đọc mã nguồn các dự án dưới đây, dựa trên harness NexusGear trước đó của tác giả. Giấy phép và commit đã đọc nằm ở
[THIRD_PARTY_NOTICES.md](../../THIRD_PARTY_NOTICES.md).

| Nguồn | Áp dụng | Nằm ở |
|---|---|---|
| Pi | Vòng lặp, tín hiệu ngắt, tin nhắn chen ngang, lời gọi nào cũng có kết quả, định dạng kỹ năng | `harness/loop.py`, `abort.py`, `skills.py` |
| Hermes Agent | Ngân sách, chống lặp, sửa tham số hỏng, phân loại lỗi, model dự phòng, quét bộ nhớ trước khi lưu, viết lại truy vấn | `harness/guards.py`, `tools.py`, `models/`, `knowledge/` |
| DeepSeek Harness | Plugin, pipeline công cụ, duyệt đóng khi lỗi, nhật ký sự kiện, nén ngữ cảnh, subagent | `harness/plugin.py`, `permission.py`, `session.py`, `context.py`, `subagent.py` |
| Codex | Thread, turn, item dạng JSONL, trần chi phí, trích rồi hợp nhất bộ nhớ, lời nhắc bàn giao khi nén | `harness/session.py`, `guards.py`, `knowledge/extract.py` |
| OpenAI Agents SDK | Sinh schema từ kiểu dữ liệu, kiểm đầu ra, SQLite cho phiên | `harness/tools.py`, `helpdesk/checks.py`, `knowledge/memory.py` |
| opencode | Bảng quyền, luật khớp sau cùng thắng | `harness/permission.py` |

