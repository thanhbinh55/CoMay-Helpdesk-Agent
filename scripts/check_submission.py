"""A4 · Run the documented offline checks from an isolated clone of HEAD."""

import json
import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
SECRET = re.compile(rb"\bsk-[A-Za-z0-9_-]{16,}|-----BEGIN (?:RSA |OPENSSH )?PRIVATE KEY-----")


def check_files(root: Path):
    files = subprocess.check_output(["git", "ls-files", "-z"], cwd=root)
    for entry in files.decode().split("\0"):
        if not entry:
            continue
        file = root / entry
        if (file.name.startswith(".env") and file.name != ".env.example") or file.suffix in {
            ".db",
            ".sqlite",
            ".sqlite3",
        }:
            raise SystemExit(f"Kiểm tra lại file cục bộ trong Git · {entry}")
        if SECRET.search(file.read_bytes()):
            raise SystemExit(f"Phát hiện chuỗi giống khóa bí mật · {entry}")


def main():
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    print(f"Kiểm tra commit {sha}", flush=True)
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(
            ("MODEL_", "FITAI_", "GOMAY_", "EMBEDDING_", "UV_PROJECT_ENVIRONMENT", "PYTHONPATH")
        )
    }
    with TemporaryDirectory(prefix="gomay-a4-") as temp:
        root = Path(temp) / "checkout"
        subprocess.run(["git", "clone", "-q", "--no-checkout", str(ROOT), str(root)], check=True)
        subprocess.run(["git", "checkout", "-q", "--detach", sha], cwd=root, check=True)
        check_files(root)

        def run(*args: str):
            print(" ".join(args), flush=True)
            subprocess.run(args, cwd=root, check=True, env=env)

        run("uv", "sync", "--locked")
        run("python3", "scripts/team.py")
        uv = ["uv", "run", "--locked"]
        run(*uv, "ruff", "format", "--check", ".")
        run(*uv, "ruff", "check", ".")
        run(*uv, "pytest", "-q")
        run(*uv, "python", "-m", "evals.run", "--check")
        # Verify the whole report pipeline without a provider key or paid model calls.
        evaluate = [*uv, "python", "-m", "evals.run"]
        summaries = []
        for variant in ("base", "rerank"):
            batch = Path(temp) / variant
            run(
                *evaluate,
                "--mode",
                "fixture",
                "--variant",
                variant,
                "--jobs",
                "2",
                "--output-dir",
                str(batch),
            )
            run(*evaluate, "--scan-dir", str(batch))
            summaries.append(str(batch / "summary.json"))
        run(*evaluate, "--compare", *summaries)
        advanced = str(Path(temp) / "advanced")
        run(*uv, "python", "-m", "scripts.advanced_demo", advanced)
        run(*evaluate, "--scan-dir", advanced)
        cli = [*uv, "python", "-m", "gomay"]
        for stock in ("available", "empty", "timeout"):
            run(*cli, "demo", "--stock", stock)
        run(*cli, "seed", "--profile", "demo")
        run(*cli, "chat", "--offline", "--customer", "C02", "--message", "Tra đơn GM1025")
        print(f"Đạt kiểm tra ngoại tuyến · {sha}")
        for manifest in sorted((root / "runs/published").rglob("manifest.json")):
            info = json.loads(manifest.read_text(encoding="utf-8"))
            print(info.get("variant"), info.get("git_sha"), manifest.relative_to(root))
        print("Đã kiểm tra số liệu và nhật ký công bố. Video được kiểm tra riêng.")


if __name__ == "__main__":
    main()
