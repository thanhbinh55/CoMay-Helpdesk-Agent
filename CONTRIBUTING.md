# Làm việc với Git trong 2 ngày

[Chọn nhiệm vụ](docs/team/README.md) · [Hợp đồng dữ liệu](docs/team/CONTRACT.md) · [Kịch bản kiểm thử](docs/team/CASES.md)

## Nhánh và commit

- `main` là bản ghép chạy được. Làm trên nhánh riêng, mở PR về `main`. Mỗi PR giải quyết một mã việc. Nếu cần chia nhỏ, dùng nhiều PR cùng mã và chỉ đánh dấu xong ở PR cuối.
- Đặt nhánh `<loại>/<mã>-<mô-tả>` bằng chữ thường ASCII, dùng dấu gạch ngang. Ví dụ `feat/a1-triage`, `fix/c3-refund-retry`, `test/d3-injection`, `docs/b4-rag-demo`, `chore/team-roster`.
- Commit và tiêu đề PR theo `<loại>(<module>): <động từ và kết quả> [MÃ]`. Loại gồm `feat`, `fix`, `test`, `docs`, `refactor`, `chore`. Module gồm `agent`, `knowledge`, `shop`, `quality`, `contracts`, `team`, `ci`. Dùng `[TEAM]` cho thay đổi chung.

## Ví dụ từ lúc nhận A1

Chạy tại thư mục gốc sau khi clone. A cập nhật tên cả nhóm trước khi tách nhánh. Mỗi người chỉ chỉnh file phân việc của mình.

```bash
git switch main
git pull --ff-only origin main
git switch -c feat/a1-triage
python3 scripts/team.py set A1 doing
git add docs/team/A.md
git commit -m "chore(team): nhận phần phân loại [A1]"
git push -u origin feat/a1-triage
```

Mở Draft PR để người khác xem tiến độ. Triển khai trong phạm vi được giao, thêm test đạt và test lỗi. Trước khi nhờ review, chạy các lệnh bên dưới. Thay `12` bằng số PR của mình.

```bash
uv run --locked ruff format --check .
uv run --locked ruff check .
uv run --locked pytest -q
uv run --locked python -m evals.run --check
python3 scripts/team.py set A1 review --pr 12
git add src/gomay/agent tests/agent docs/team/A.md
git diff --cached
git commit -m "feat(agent): kiểm tra đầu ra phân loại [A1]"
git push
```

## Điều kiện gộp

1. Cập nhật nhánh khi `main` thay đổi bằng `git fetch origin` và `git merge origin/main`, xử lý xung đột rồi chạy lại test. Không force-push lên nhánh chung.
2. Ghi mã ca, lệnh đã chạy, kết quả mong đợi/thực tế và log đã lọc vào PR. Bị chặn thì chuyển `blocked`, nêu rõ phụ thuộc. Không commit `.env`, khóa, DB hay log thô.
3. Khi đạt tiêu chí, chạy `python3 scripts/team.py set A1 done --pr 12`, commit `docs/team/A.md` và push. Reviewer đối chiếu test, bằng chứng, mã PR và tiêu chí trước khi duyệt. Chỉ tính đã xong trên `main` sau khi **CI xanh, có một review chấp thuận và squash merge**.
4. Các cặp review là A ↔ B và C ↔ D. Đổi API phải cập nhật kiểu Python, JSON Schema, dữ liệu mẫu và test trong cùng PR. Mời người dùng API review. A gộp thay đổi phụ thuộc và commit cả `pyproject.toml` lẫn `uv.lock`.

Các quy tắc nhánh và review là thỏa thuận của nhóm. Workflow trong repo kiểm bảng việc, định dạng, test và dữ liệu. Cấu hình bảo vệ `main` thuộc phần cài đặt GitHub.
