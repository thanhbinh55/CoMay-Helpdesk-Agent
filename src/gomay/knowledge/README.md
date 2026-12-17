# Bộ nhớ và tri thức

Phần B của Gõ Mây: bộ nhớ khách hàng (module 03), hỗ trợ kỹ thuật (05) và tìm kiếm có nguồn (06). Gói này không gọi mạng. Hàm nào cần
model thì nhận `model_call` từ bên ngoài.

[Hợp đồng v1](../../../docs/team/CONTRACT.md) · [Tài liệu chính sách](../../../data/policies) · [Kỹ năng hỗ trợ](../../../skills/support/SKILL.md)

## Cho người ghép module

| Ai dùng | Hàm | Ghi chú |
|---|---|---|
| A | `recall(session, query)`, `remember(session, fact)` | Đúng chữ ký hợp đồng. Kho mặc định `.local/memory.db`, đổi bằng `GOMAY_MEMORY_DB`. |
| A | `observe(session, message, message_id, model_call)` | Trích dữ kiện từ tin nhắn, kiểm quyền lưu rồi ghi. `message_id` là số thứ tự tin trong thread. |
| A | `next_support_step(session, triage, tried, passages)` | Đúng chữ ký hợp đồng. Người gọi điền `call_ids`. |
| A | `note`, `SupportGuide.query`, `SupportGuide.decide` | Bản đầy đủ cho hội thoại nhiều lượt. Lưu `tried` trong checkpoint. |
| C | `Policies(...).search_policy(query, sku)` | Truyền hàm này vào gateway. Tối đa 3 đoạn, đúng SKU. |
| C | `rules.RETURN_RULES` | Luật đổi trả đã chốt, kèm mã nguồn cho đổi và hoàn. |
| D | `Policies(...).with_variant("rerank")` | Cùng chỉ mục, chỉ đổi thứ tự. `embedding_model_id` ghi vào manifest. |
| D | `Policies.filtered(passages)` | Câu ra lệnh đã bị loại khỏi tài liệu, dùng để ghi audit I01. |

## Mã đoạn đã chốt

| Tài liệu | Đoạn | Nội dung |
|---|---|---|
| Đổi trả | `doi-tra#1` đến `#6` | Hạn 7 ngày, kiểm nhận lỗi, cùng SKU, cách tính 7 × 24 giờ, quản lý duyệt, hết hàng |
| Hoàn tiền | `hoan-tien#1` đến `#3` | Đúng số tiền thực trả, điều kiện, xác nhận bằng mã giao dịch |
| Bảo hành | `bao-hanh#1` đến `#3` | 12 tháng, trường hợp loại trừ, tự thay switch |
| Vận chuyển | `van-chuyen#1` đến `#3` | 2 đến 4 ngày làm việc, đơn trễ, đổi địa chỉ |
| Tương thích | `tuong-thich#1` đến `#4` | Cổng USB-C, hot-swap, switch SW01 |
| Khắc phục lỗi | `faq#1` đến `#9` | Bước sửa, có nhãn mẫu, triệu chứng, phạm vi và bước trước đó |

Sửa một đoạn thì chạy lại `uv run python -m gomay.helpdesk expand` để sinh lại các cách hỏi của đoạn đó. Nếu đụng tới luật đổi trả thì sửa cả
`rules.py`. Test sẽ báo khi hai nơi lệch nhau.

## Cách hoạt động

**Bộ nhớ.** Chỉ lưu khi khách cho phép, theo danh sách thuộc tính cố định, có nguồn và ngày. Bản mới thay bản cũ nhưng lịch sử vẫn còn. Tồn kho,
trạng thái đơn, giá và quyền không bao giờ là dữ kiện được nhớ.

**Tìm kiếm.** Lọc theo SKU, tìm song song bằng BM25 và vector, hợp nhất theo thứ hạng (RRF), giữ 3 đoạn. Chỉ mục chứa thêm 655 cách hỏi của khách do
model soạn sẵn khi dựng chỉ mục, nên lúc tìm không tốn lời gọi model.

**Đủ căn cứ.** Model đọc các đoạn và được phép nói tài liệu không trả lời câu này. Khi đó truy vấn được viết lại đúng một lần. Câu diễn đạt lại mà
không xác minh được thì thay bằng nguyên văn đoạn nguồn.

**Hỗ trợ kỹ thuật.** Mỗi lượt đưa một câu hỏi hoặc một bước. Không lặp bước đã thử, không dùng hướng dẫn của mẫu khác, hết bước thì bàn giao kèm tóm tắt.

## Số đo truy xuất

Đo ngày 17/12/2026, không dùng model. Số trong bảng là số câu có nguồn đúng trong 3 đoạn đầu, kèm MRR.

| Bộ câu hỏi | Bản ban đầu của repo | `base` | `rerank` |
|---|---|---|---|
| `golden.json`, 8 câu | 7/8 · 0,73 | 8/8 · 1,00 | 8/8 · 1,00 |
| `retrieval_dev`, 29 câu | 15/29 · 0,36 | 29/29 · 0,87 | 29/29 · 1,00 |
| `retrieval_qwen`, 80 câu | 55/80 · 0,52 | 79/80 · 0,93 | 80/80 · 0,95 |
| `retrieval_blind`, 60 câu | 25/60 · 0,33 | 50/60 · 0,74 | 49/60 · 0,72 |

Đọc bảng này cần lưu ý:

- `dev` và `qwen` đã được dùng để chỉnh từ vựng. Bộ `blind` do Codex soạn khi chưa xem mã nguồn, nhưng sau đó được dùng để chọn ngưỡng, nên cũng không còn mù hoàn toàn.
- `rerank` tốt hơn rõ trên câu đã biết, gần như ngang `base` trên `blind`. Bộ 8 câu chuẩn đã đạt trần ở cả hai bản nên không phân biệt được chúng.
- Thêm `intfloat/multilingual-e5-large` (2,2 GB) nâng `base` trên `blind` lên 53/60. Tính năng này tùy chọn, bật bằng `EMBEDDING_MODEL_ID` và gói `fastembed`.

Trả lời trọn vẹn trên bộ `blind`, gồm 60 câu có đáp án và 15 câu ngoài phạm vi:

| Cách trả lời | Dẫn đúng nguồn | Dẫn nguồn khác | Báo chưa có | Từ chối câu ngoài phạm vi |
|---|---|---|---|---|
| Không dùng model | 20 | 9 | 31 | 10/15 |
| Qwen-27B | 44 | 2 | 14 | 15/15 |
| DeepSeek V4.1 Flash 1214 | 51 | 4 | 5 | 15/15 |

## Giới hạn

- Không có model thì chỉ trả lời được câu nằm trong từ vựng đã biết. Câu nói quá đời thường sẽ được báo là chưa có thông tin.
- Bộ lọc câu ra lệnh dựa trên mẫu câu nên có thể bị lách. Ranh giới an toàn thật nằm ở chỗ tài liệu không bao giờ chọn được công cụ và lệnh ghi luôn cần duyệt.
- KB68 chưa có hướng dẫn cho lỗi gõ đúp. Đây là chủ ý cho ca X03.
