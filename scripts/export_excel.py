"""Export a disposable Excel view. Assignment and progress are versioned in Git."""

import json
from pathlib import Path

import xlsxwriter

from .team import REVIEW, ROLES, STATES, TEAM, completed, sync


def export(path: Path):
    names = json.loads((TEAM / "members.json").read_text(encoding="utf-8"))
    board = sync(names)
    path.parent.mkdir(exist_ok=True, parents=True)
    with xlsxwriter.Workbook(path, {"strings_to_formulas": False}) as book:
        group = book.add_worksheet("Nhóm")
        tasks = book.add_worksheet("Việc")

        def style(bg, fg="#16314A", **attrs):
            return book.add_format(
                {
                    "bg_color": bg,
                    "font_color": fg,
                    "valign": "vcenter",
                    "font_name": "Calibri",
                    **attrs,
                }
            )

        title = style("#14304A", "#FFFFFF", bold=True, font_size=17, indent=1)
        subtitle = style("#E6F3F4", indent=1)
        heading = style("#056F74", "#FFFFFF", bold=True, align="center")
        entry = style("#FFF0CA", "#794507", bold=True, indent=1)
        count = style("#EDF3FB", bold=True, align="center")
        pct = style("#EDF3FB", bold=True, num_format="0%", align="center")
        categories = [
            "01 · 02 · 04  Điều phối",
            "03 · 05 · 06  Tri thức",
            "07 · 08  Công cụ",
            "09 · 10  Kiểm chứng",
        ]
        for sheet, widths, name, info, cols in [
            (
                group,
                [9, 25, 30, 25, 12, 12, 16],
                "GÕ MÂY    /    Kế hoạch triển khai",
                "Nhập tên ở B5:B8 để xem phân công. Cập nhật chính thức bằng scripts/team.py trong Git.",
                ["Mã", "Thành viên", "Module", "Review", "Đã xong", "Tổng", "Tiến độ"],
            ),
            (
                tasks,
                [9, 9, 25, 25, 49, 15, 10],
                "GÕ MÂY    /    16 đầu việc",
                "Nguồn từ docs/team/A.md đến D.md. Trạng thái thay đổi ở đây chỉ dùng để xem thử.",
                ["Mã", "Bước", "Thành viên", "Review", "Công việc", "Trạng thái", "PR"],
            ),
        ]:
            sheet.hide_gridlines(2)
            sheet.set_landscape()
            sheet.fit_to_pages(1, 1)
            sheet.freeze_panes(4, 1)
            sheet.set_row(0, 38)
            sheet.set_row(1, 27)
            sheet.set_row(3, 24)
            sheet.merge_range("A1:G1", name, title)
            sheet.merge_range("A2:G2", info, subtitle)
            for col, width in enumerate(widths):
                sheet.set_column(col, col, width)
            sheet.write_row("A4", cols, heading)

        rows = {role: i + 5 for i, role in enumerate(ROLES)}
        for i, role in enumerate(ROLES):
            r = rows[role]
            reviewer = REVIEW[role]
            bg = "#F3F7FA" if i % 2 == 0 else "#E7F1F6"
            cell = style(bg, align="center")
            label = style(bg, indent=1, text_wrap=True)
            group.set_row(r - 1, 32)
            group.write(f"A{r}", role, count)
            group.write_string(f"B{r}", names[role], entry)
            group.write(f"C{r}", categories[i], label)
            group.write_formula(f"D{r}", f"=B{rows[reviewer]}", cell, names[reviewer])
            group.write_formula(
                f"E{r}",
                f"=COUNTIFS('Việc'!$A$5:$A$20,A{r}&\"*\",'Việc'!$F$5:$F$20,\"done\")",
                cell,
                completed(board[role]),
            )
            group.write_formula(
                f"F{r}", f"=COUNTIF('Việc'!$A$5:$A$20,A{r}&\"*\")", cell, len(board[role])
            )
            group.write_formula(f"G{r}", f"=IFERROR(E{r}/F{r},0)", pct, completed(board[role]) / 4)
            for j, task in enumerate(board[role]):
                n = 5 + j * 4 + i
                tasks.set_row(n - 1, 33)
                tasks.write(f"A{n}", task.code, count)
                tasks.write_number(f"B{n}", j + 1, cell)
                tasks.write_formula(f"C{n}", f"='Nhóm'!$B${r}", cell, names[role])
                tasks.write_formula(f"D{n}", f"='Nhóm'!$B${rows[reviewer]}", cell, names[reviewer])
                tasks.write(f"E{n}", task.title, label)
                tasks.write(f"F{n}", task.state, cell)
                tasks.write(f"G{n}", f"#{task.pr}" if task.pr else "", cell)

        done = sum(map(completed, board.values()))
        group.set_row(9, 30)
        group.merge_range("A10:D10", "TỔNG CẢ NHÓM", heading)
        group.write_formula("E10", "=SUM(E5:E8)", count, done)
        group.write_formula("F10", "=SUM(F5:F8)", count, 16)
        group.write_formula("G10", "=IFERROR(E10/F10,0)", pct, done / 16)
        group.conditional_format(
            "G5:G8",
            {
                "type": "data_bar",
                "bar_color": "#63CEB5",
                "min_type": "num",
                "min_value": 0,
                "max_type": "num",
                "max_value": 1,
            },
        )
        tasks.autofilter("A4:G20")
        tasks.data_validation("F5:F20", {"validate": "list", "source": list(STATES)})
        for state, bg in zip(STATES, ["#E3ECF3", "#CAE4FE", "#FBD8D9", "#FDEBBF", "#B8F0DD"]):
            tasks.conditional_format(
                "F5:F20",
                {
                    "type": "cell",
                    "criteria": "==",
                    "value": f'"{state}"',
                    "format": book.add_format({"bg_color": bg}),
                },
            )


if __name__ == "__main__":
    output = Path("dist/GoMay-Phan-viec.xlsx")
    export(output)
    print(output)
