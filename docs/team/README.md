# Gõ Mây · Kế hoạch 2 ngày

[Chạy dự án](../../README.md) · [Quy tắc Git](../../CONTRIBUTING.md) · [Hợp đồng v1](CONTRACT.md) · [Kịch bản kiểm thử](CASES.md) · [10 sơ đồ](../modules/README.md)

**Mở file A, B, C hoặc D bên dưới.** Mỗi file ghi đường dẫn mã nguồn, bốn đầu việc, lệnh test và tiêu chí nghiệm thu. Mỗi người làm song song từ bộ [dữ liệu mẫu](contracts/examples.json). Chỉ ghép qua hợp đồng v1.

| Việc | Người làm | Module | Review |
|---|---|---|---|
| [A](A.md) | Bình | 01, 02, 04 · Điều phối, LLM, ngữ cảnh và CLI | Bảo |
| [B](B.md) | Bảo | 03, 05, 06 · Bộ nhớ, hỗ trợ kỹ thuật và RAG | Bình |
| [C](C.md) | Hoàng | 07, 08 · Tool, SQLite, ticket và đổi trả | Phúc |
| [D](D.md) | Phúc | 09, 10 · Kiểm chứng, audit, eval và demo | Hoàng |

## Bốn mốc ghép code

| Mốc | Việc của A / B / C / D | Cả nhóm kiểm tra trước khi chuyển mốc |
|---|---|---|
| Ngày 1 sáng | A1 / B1 / C1 / D1 | Triage hợp lệ, tách dữ liệu khách, đọc đúng đơn, có audit. Chốt model và chạy thử E01. |
| Ngày 1 chiều | A2 / B2 / C2 / D2 | Ghép CLI, tìm nguồn, ticket với quyết định mẫu. Chạy E01–E05, ghi lỗi theo mã ca. |
| Ngày 2 sáng | A3 / B3 / C3 / D3 | Ghép phê duyệt thật trong shop giả, kiểm I01–I03 và E06–E07. Chạy đủ 10 ca một lần, sửa lỗi F1–F8 rồi khóa mã đo. |
| Ngày 2 chiều | A4 / B4 / C4 / D4 | D đo hai cấu hình, B/C quay các cảnh, A kiểm clone sạch. Gộp báo cáo và video ≤ 180 giây. |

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
