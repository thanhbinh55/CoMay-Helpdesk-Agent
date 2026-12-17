"""Skills with progressive disclosure, after Pi `core/skills.ts`, Hermes and the Agent Skills format.

Only names and descriptions sit in the system prompt. The body of a SKILL.md enters the conversation when
the model asks for it, so instructions for returns never crowd a question about a cable.
"""

import re
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, Field

from .tools import Tool, ToolContext, ToolError

MAX_NAME, MAX_DESCRIPTION = 64, 1024
_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n(.*)\Z", re.S)
_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


class SkillError(ValueError):
    pass


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    body: str
    path: Path


def load_skill(path: Path) -> Skill:
    match = _FRONTMATTER.match(path.read_text(encoding="utf-8"))
    if not match:
        raise SkillError(f"{path}: thiếu phần đầu `---`.")
    fields = dict(
        (key.strip(), value.strip())
        for line in match[1].splitlines()
        if ":" in line
        for key, _, value in [line.partition(":")]
    )
    name, description = fields.get("name", ""), fields.get("description", "")
    if not _NAME.fullmatch(name) or len(name) > MAX_NAME:
        raise SkillError(f"{path}: tên kỹ năng không hợp lệ.")
    if name != path.parent.name:
        raise SkillError(f"{path}: tên kỹ năng phải trùng tên thư mục.")
    if not description or len(description) > MAX_DESCRIPTION:
        raise SkillError(f"{path}: cần mô tả từ 1 đến {MAX_DESCRIPTION} ký tự.")
    return Skill(name, description, match[2].strip(), path)


class _LoadArgs(BaseModel):
    name: str = Field(description="Tên kỹ năng trong danh sách")


class SkillLibrary:
    def __init__(self, directory: Path) -> None:
        skills = [load_skill(p) for p in sorted(directory.glob("*/SKILL.md"))]
        self.skills = {skill.name: skill for skill in skills}

    def catalog(self) -> str:
        """The part that always sits in the system prompt."""
        return "\n".join(f"- {s.name}: {s.description}" for s in self.skills.values())

    def tool(self) -> Tool:
        def run(args: _LoadArgs, context: ToolContext) -> dict:
            skill = self.skills.get(args.name)
            if skill is None:
                raise ToolError("unknown_skill", f"Các kỹ năng hiện có: {', '.join(self.skills)}.")
            return {"name": skill.name, "instructions": skill.body}

        return Tool(
            name="load_skill",
            description="Nạp quy trình chi tiết của một kỹ năng trước khi làm việc thuộc kỹ năng đó.",
            args_model=_LoadArgs,
            run=run,
            max_result_chars=12_000,
            max_calls_per_turn=3,
        )
