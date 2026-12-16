import re
import shutil
import subprocess
import sys
from zipfile import ZipFile

import pytest


@pytest.fixture
def workspace(tmp_path):
    for directory in ("scripts", "docs/team"):
        shutil.copytree(
            directory, tmp_path / directory, ignore=shutil.ignore_patterns("__pycache__")
        )
    # Tests must not assume the real team is still at 0/16.
    for role in "ABCD":
        file = tmp_path / f"docs/team/{role}.md"
        text = re.sub(
            r"^- \[[ x]\] (\*\*[A-D][1-4]\*\*) · `\w+` · (.+?)(?: · #\d+)?$",
            r"- [ ] \1 · `todo` · \2",
            file.read_text(),
            flags=re.M,
        )
        file.write_text(text)
    run_cli(tmp_path, "sync")
    return tmp_path


def run_cli(root, *args, ok=True):
    result = subprocess.run(
        [sys.executable, "scripts/team.py", *args], cwd=root, text=True, capture_output=True
    )
    assert (result.returncode == 0) == ok, result.stderr
    return result.stdout


def test_names_and_progress(workspace):
    root = workspace / "docs/team"
    run_cli(workspace, "names", "An", "Bình", "Chi", "Duy")
    assert "| An |" in (root / "README.md").read_text()
    assert "**Review** Bình" in (root / "A.md").read_text()
    assert "**Phụ trách** Bình" in (root / "B.md").read_text()
    shared = {p: p.read_bytes() for p in root.glob("*.md") if p.name != "A.md"}
    for state in ("todo", "doing", "blocked", "review", "done"):
        args = ["--pr", "27"] if state == "review" else []
        run_cli(workspace, "set", "A1", state, *args)
    text = (root / "A.md").read_text()
    assert "1/4 (25%)" in text and "[x] **A1**" in text and " · #27" in text
    assert all(path.read_bytes() == content for path, content in shared.items())
    assert "1/16" in run_cli(workspace)
    run_cli(workspace, "set", "A1", "todo")
    assert "#27" not in (root / "A.md").read_text()


def test_guardrails(workspace):
    run_cli(workspace, "names", "An", "An", "Chi", "Duy", ok=False)
    run_cli(workspace, "set", "B1", "done", ok=False)
    run_cli(workspace, "set", "C1", "review", "--pr", "0", ok=False)
    file = workspace / "docs/team/A.md"
    file.write_text(file.read_text().replace("**A1**", "**A2**"))
    run_cli(workspace, ok=False)


def test_excel_projection(workspace):
    run_cli(workspace, "set", "D2", "done", "--pr", "28")
    subprocess.run([sys.executable, "-m", "scripts.export_excel"], cwd=workspace, check=True)
    with ZipFile(workspace / "dist/GoMay-Phan-viec.xlsx") as book:
        summary = book.read("xl/worksheets/sheet1.xml").decode()
        jobs = book.read("xl/worksheets/sheet2.xml").decode()
    assert "COUNTIFS" in summary and "<v>0.0625</v>" in summary
    assert jobs.count("<f>") == 32
    assert all(f"'Nhóm'!$B${n}" in jobs for n in range(5, 9))
