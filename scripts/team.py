"""Read the four Markdown checklists. Only the selected file changes on a status update."""

from __future__ import annotations

import argparse
import json
import re
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path

TEAM = Path(__file__).resolve().parents[1] / "docs/team"
ROLES = "ABCD"
REVIEW = dict(zip(ROLES, "BADC"))
STATES = ("todo", "doing", "blocked", "review", "done")
ROW = re.compile(
    r"^- \[([ x])\] \*\*([A-D][1-4])\*\* · `(\w+)` · ([^·\n]+) · ([^·\n]+?)(?: · #([0-9]+))?$", re.M
)
HEADER = re.compile(r"^\*\*Phụ trách\*\* .*", re.M)


@dataclass(frozen=True)
class Task:
    code: str
    state: str
    slot: str
    title: str
    pr: int | None

    def line(self):
        tick = "x" if self.state == "done" else " "
        link = f" · #{self.pr}" if self.pr else ""
        return f"- [{tick}] **{self.code}** · `{self.state}` · {self.slot} · {self.title}{link}"


def validate_names(names):
    if not isinstance(names, dict) or set(names) != set(ROLES):
        raise ValueError("Cần đủ bốn mã A, B, C, D.")
    for name in names.values():
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[\w@][\w@. -]{0,59}", name)
            or name.strip() != name
        ):
            raise ValueError("Tên phải dài 1–60 ký tự, chỉ dùng chữ, số, khoảng trắng và @ . _ -")
    if len({s.casefold() for s in names.values()}) != 4:
        raise ValueError("Nhập bốn tên khác nhau.")


def parse(role, text):
    tasks = []
    for tick, code, state, slot, title, pr in ROW.findall(text):
        task = Task(code, state, slot, title, int(pr) if pr else None)
        if state not in STATES or (tick == "x") != (state == "done"):
            raise ValueError(f"{code} · Trạng thái hoặc ô đánh dấu không hợp lệ.")
        if state in ("review", "done") and not task.pr:
            raise ValueError(f"{code} · Thiếu mã PR.")
        tasks.append(task)
    if [t.code for t in tasks] != [f"{role}{i}" for i in range(1, 5)] or text.count("- [") != 4:
        raise ValueError(f"{role}.md cần đúng 4 nhiệm vụ theo thứ tự 1–4.")
    return tasks


def completed(tasks):
    return sum(t.state == "done" for t in tasks)


def sync(names, change=None, write=False):
    validate_names(names)
    board = {}
    pending = {}
    for role in ROLES:
        file = TEAM / f"{role}.md"
        text = file.read_text(encoding="utf-8")
        tasks = parse(role, text)
        if change and change.code.startswith(role):
            idx = int(change.code[1]) - 1
            old = tasks[idx]
            pr = change.pr if change.pr is not None else old.pr
            if change.state == "todo":
                pr = None
            new = replace(old, state=change.state, pr=pr)
            if old.line() not in text:
                raise ValueError(f"Kiểm tra dòng {old.code}.")
            text = text.replace(old.line(), new.line(), 1)
            tasks = parse(role, text)
        board[role] = tasks
        done = completed(tasks)
        header = f"**Phụ trách** {names[role]} · **Review** {names[REVIEW[role]]} · **Hoàn thành** {done}/4 ({done / 4:.0%})"
        if len(HEADER.findall(text)) != 1:
            raise ValueError(f"{role}.md thiếu dòng phụ trách.")
        pending[file] = HEADER.sub(header, text)

    index = TEAM / "README.md"
    text = index.read_text(encoding="utf-8")
    for role in ROLES:
        pattern = rf"^\| \[{role}\]\({role}\.md\) \| [^|]+ \| ([^|]+) \| [^|]+ \|$"
        text, n = re.subn(
            pattern,
            rf"| [{role}]({role}.md) | {names[role]} | \1 | {names[REVIEW[role]]} |",
            text,
            flags=re.M,
        )
        if n != 1:
            raise ValueError(f"Bảng phân công thiếu dòng {role}.")
    pending[index] = text
    if write:
        pending[TEAM / "members.json"] = json.dumps(names, ensure_ascii=False, indent=2) + "\n"
    for file, content in pending.items():
        if file.read_text(encoding="utf-8") != content:
            if not write:
                raise ValueError(f"{file.name} chưa cập nhật. Chạy python3 scripts/team.py sync")
            file.write_text(content, encoding="utf-8")
    return board


def report(names, board):
    total = sum(map(completed, board.values()))
    print(f"## Gõ Mây · {total}/16 nhiệm vụ hoàn thành ({total / 16:.1%})\n")
    print("| Nhóm | Thành viên | Ngày 1 sáng | Ngày 1 chiều | Ngày 2 sáng | Ngày 2 chiều | Đạt |")
    print("|---|---|---|---|---|---|---|")
    for role, tasks in board.items():
        cells = " | ".join(f"{t.code} {t.state}" + (f" #{t.pr}" if t.pr else "") for t in tasks)
        print(f"| {role} | {names[role]} | {cells} | {completed(tasks) / 4:.0%} |")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("sync", help="Cập nhật tên và tiến độ trên Markdown")
    commands.add_parser("names", help="Đặt tên theo thứ tự A B C D").add_argument("names", nargs=4)
    change = commands.add_parser("set", help="Cập nhật một nhiệm vụ")
    change.add_argument("code", choices=[f"{r}{n}" for r in ROLES for n in range(1, 5)])
    change.add_argument("state", choices=STATES)
    change.add_argument("--pr", type=int)
    args = parser.parse_args()
    try:
        if args.command == "names":
            names = {
                r: unicodedata.normalize("NFC", name.strip()) for r, name in zip(ROLES, args.names)
            }
        else:
            names = json.loads((TEAM / "members.json").read_text(encoding="utf-8"))
        if args.command == "set" and args.pr is not None and args.pr < 1:
            raise ValueError("Mã PR phải là số dương.")
        board = sync(names, args if args.command == "set" else None, write=bool(args.command))
        report(names, board)
    except (OSError, ValueError) as err:
        parser.error(str(err))


if __name__ == "__main__":
    main()
