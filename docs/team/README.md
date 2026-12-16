# Gõ Mây · Kế hoạch triển khai

[Chạy dự án](../../README.md) · [Quy tắc Git](../../CONTRIBUTING.md) · [Hợp đồng v1](CONTRACT.md) · [Kịch bản kiểm thử](CASES.md) · [10 sơ đồ](../modules/README.md)

**Mở file A, B, C hoặc D bên dưới.** Mỗi file ghi đường dẫn mã nguồn, bốn đầu việc, lệnh test và tiêu chí nghiệm thu. Mỗi người làm song song từ bộ [dữ liệu mẫu](contracts/examples.json). Chỉ ghép qua hợp đồng v1.

| Việc | Người làm | Module | Review |
|---|---|---|---|
| [A](A.md) | Bình | 01, 02, 04 · Điều phối, LLM, ngữ cảnh và CLI | Bảo |
| [B](B.md) | Bảo | 03, 05, 06 · Bộ nhớ, hỗ trợ kỹ thuật và RAG | Bình |
| [C](C.md) | Hoàng | 07, 08 · Tool, SQLite, ticket và đổi trả | Phúc |
| [D](D.md) | Phúc | 09, 10 · Kiểm chứng, audit, eval và demo | Hoàng |

## Thứ tự triển khai và tích hợp

Mỗi thành viên làm theo thứ tự 1 → 4 trong file của mình. Các phần độc lập có thể chạy song song bằng dữ liệu mẫu v1. Dòng **Thứ tự** ghi rõ đầu ra cần có trước khi ghép.

1. **Dựng nền tảng.** Bắt đầu A1, B1, C1 và D1. A và D chốt model. Kiểm phân loại, tách dữ liệu khách, quyền đọc đơn và audit. Chạy thử E01 với fixture.
2. **Ghép CLI, tra cứu và ticket.** Khi có B1, B2, C1 và D1, A2 nối các phần đọc. D2 dùng A2 và ticket của C2 để chạy E01–E05. E04 dùng quyết định mẫu. Ghi lỗi theo mã ca.
3. **Ghép phê duyệt trong shop giả.** A3 cần C2, C3 và bộ kiểm của D2. Khi A3 và B3 đã sẵn sàng, D3 kiểm I01–I03, E06–E07 và chạy thử đủ 10 ca. Sửa lỗi F1–F8 trước khi A4 khóa SHA để đo.
4. **Đo và bàn giao.** D4 đo hai cấu hình trên SHA đã khóa và gửi kết quả RAG cho B4. B4 đối chiếu kết quả, B4/C4 gửi cảnh quay cho D4. D hoàn tất báo cáo và video ≤ 180 giây, rồi A4 kiểm bản nộp từ clone sạch.

**Ưu tiên** · Giữ thời gian cho F1–F8, eval và video. Nếu xong sớm trước khi khóa mã, C ghép MCP (F9) với A, D ghép reviewer và bàn giao (F10) với A. Nếu trễ, bỏ hai phần tùy chọn, giữ kiểm chứng bằng code và duyệt trước ghi.

## Theo dõi bằng Git

A nhập bốn tên **một lần** theo thứ tự A → D trước khi tách nhánh. Commit [members.json](members.json), bảng này và bốn file cá nhân. Có thể dùng tên GitHub. Ví dụ lệnh đầu bên dưới dùng tên mẫu, chỉ chạy sau khi thay đủ bốn tên.

```bash
python3 scripts/team.py names "Tên A" "Tên B" "Tên C" "Tên D"
python3 scripts/team.py
```

Mỗi người cập nhật mã việc trên nhánh của mình. Ví dụ cho A1 và PR số 12, thay số này bằng PR thật.

```bash
python3 scripts/team.py set A1 doing
python3 scripts/team.py set A1 review --pr 12
python3 scripts/team.py set A1 done --pr 12
```

- Trạng thái gồm `todo`, `doing`, `blocked`, `review`, `done`. Khi bị chặn, ghi lý do và người cần hỗ trợ trong PR. Đánh dấu `done` khi đạt tiêu chí và có bằng chứng trong PR. Reviewer kiểm trước khi merge.
- Commit file `docs/team/<mã người>.md` cùng thay đổi. GitHub Actions kiểm các dòng và hiển thị % trong **Actions → CI → Summary**. Xem nhánh `main` để biết phần đã gộp. Mỗi việc hoàn thành tính 1/16, độc lập với điểm bài tập.
- Nếu sửa tên trực tiếp trong JSON, chạy `python3 scripts/team.py sync`. Dùng `python3 scripts/team.py` để kiểm và xem tổng hợp mà không ghi file.
- **Excel tùy chọn** · `uv run --locked python -m scripts.export_excel` tạo `dist/GoMay-Phan-viec.xlsx` từ cùng dữ liệu. Có thể nhập thử tên ở B5:B8. Thay đổi trong bản Excel chỉ ảnh hưởng bản xem. Git là nơi cập nhật chính thức.
