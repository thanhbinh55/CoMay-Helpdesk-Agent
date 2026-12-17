import json
import time

import pytest
from pydantic import BaseModel

from gomay.harness.abort import AbortSignal
from gomay.harness.loop import AgentLoop
from gomay.harness.permission import SideEffect
from gomay.harness.plugin import StopReason
from gomay.harness.session import Session
from gomay.harness.skills import SkillError, SkillLibrary, load_skill
from gomay.harness.subagent import SubagentSpec, run_subagent
from gomay.harness.tools import (
    Plan,
    PreparedCall,
    Tool,
    ToolRegistry,
    ToolResult,
    TransientToolError,
    parse_arguments,
)
from gomay.harness.types import ToolCall
from gomay.models.scripted import ScriptedModel, call, say


class Args(BaseModel):
    value: int = 0


def run(registry, name, raw="{}", signal=None):
    prepared = registry.prepare(ToolCall("c1", name, raw))
    if isinstance(prepared, ToolResult):
        return prepared.payload
    return registry.dispatch([prepared], signal)[0].payload


def tool(fn, name="t", **options):
    return ToolRegistry([Tool(name, "Thử.", Args, fn, **options)])


@pytest.mark.parametrize(
    "raw",
    [
        '{"value": 1}',
        '```json\n{"value": 1}\n```',
        '"{\\"value\\": 1}"',
        "{'value': 1}",
        '{"value": 1,}',
    ],
)
def test_slightly_broken_arguments_are_repaired(raw):
    assert parse_arguments(raw) == {"value": 1}


@pytest.mark.parametrize("raw", ["[1]", "{value", "__import__('os')"])
def test_other_arguments_are_refused(raw):
    with pytest.raises(ValueError):
        parse_arguments(raw)


def test_wrong_name_gets_a_suggestion(registry):
    assert "look" in run(registry, "lok")["hint"]
    assert run(registry, "LOOK", '{"item": "a"}')["ok"]


def test_crash_does_not_leak_details():
    payload = run(tool(lambda a, c: 1 / 0), "t")
    assert payload["error"] == "internal_error" and "Zero" not in json.dumps(payload)


def test_reads_retry_passing_faults_and_writes_do_not():
    attempts = []

    def flaky(args, context):
        attempts.append(1)
        if len(attempts) == 1:
            raise TransientToolError("bận")
        return {"n": len(attempts)}

    assert run(tool(flaky), "t") == {"ok": True, "n": 2}
    attempts.clear()
    options = {"side_effect": SideEffect.WRITE_FINAL, "plan": lambda a, c: Plan("R", "", {})}
    assert run(tool(flaky, **options), "t")["ok"] is False and len(attempts) == 1


def test_lost_write_is_reported_as_unknown():
    def slow(args, context):
        time.sleep(1)
        return {}

    options = {"side_effect": SideEffect.WRITE_FINAL, "plan": lambda a, c: Plan("R", "", {})}
    payload = run(tool(slow, timeout_s=0.1, **options), "t")
    assert payload["error"] == "write_unknown" and "đối soát" in payload["hint"]
    assert run(tool(slow, timeout_s=0.1), "t")["error"] == "timeout"


def test_write_needs_a_plan():
    with pytest.raises(ValueError, match="plan"):
        tool(lambda a, c: {}, side_effect=SideEffect.WRITE_REVERSIBLE)


def test_neighbouring_reads_run_together_and_writes_alone():
    running, peak = [], []

    def work(args, context):
        running.append(1)
        peak.append(len(running))
        time.sleep(0.05)
        running.pop()
        return {"v": args.value}

    plan = {"side_effect": SideEffect.WRITE_FINAL, "plan": lambda a, c: Plan("R", "", {})}
    registry = ToolRegistry([Tool("r", "Đọc.", Args, work), Tool("w", "Ghi.", Args, work, **plan)])
    names = ["r", "r", "r", "w", "r"]
    batch = [
        registry.prepare(ToolCall(str(i), n, f'{{"value": {i}}}')) for i, n in enumerate(names)
    ]
    assert all(isinstance(p, PreparedCall) for p in batch)
    assert [r.payload["v"] for r in registry.dispatch(batch)] == [0, 1, 2, 3, 4]
    assert max(peak[:3]) == 3 and peak[3:] == [1, 1]


def test_abort_returns_at_once():
    signal = AbortSignal()
    signal.abort()
    assert run(tool(lambda a, c: {}), "t", signal=signal)["error"] == "aborted"


def test_host_state_reaches_tools_but_not_the_schema():
    registry = tool(lambda a, c: {"who": c.host["customer"]})
    prepared = registry.prepare(ToolCall("c", "t", "{}"))
    assert registry.dispatch([prepared], host={"customer": "C01"})[0].payload["who"] == "C01"
    assert "customer" not in json.dumps(registry.schemas())


# --- skills ---


def skill(tmp_path, text, folder="returns"):
    path = tmp_path / folder / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_only_names_and_descriptions_are_always_loaded(tmp_path):
    skill(tmp_path, "---\nname: returns\ndescription: Đổi trả.\n---\n\nBước bí mật.")
    library = SkillLibrary(tmp_path)
    assert library.catalog() == "- returns: Đổi trả."
    registry = ToolRegistry([library.tool()])
    assert run(registry, "load_skill", '{"name": "returns"}')["instructions"] == "Bước bí mật."
    assert run(registry, "load_skill", '{"name": "x"}')["error"] == "unknown_skill"


@pytest.mark.parametrize(
    "text",
    [
        "Không có phần đầu",
        "---\nname: Returns\ndescription: x\n---\n",
        "---\nname: other\ndescription: x\n---\n",
        "---\nname: returns\n---\n",
        f"---\nname: returns\ndescription: {'x' * 1025}\n---\n",
    ],
)
def test_malformed_skill_is_refused(tmp_path, text):
    with pytest.raises(SkillError):
        load_skill(skill(tmp_path, text))


# --- subagents ---


def test_subagent_works_alone_and_bills_the_parent(registry, tmp_path):
    parent = Session("cha", path=tmp_path / "cha.jsonl")
    parent.start_turn("hỏi")
    loop = AgentLoop(ScriptedModel([call(("look", {"item": "a"})), say("có 1")]), registry, "s")
    state = loop.new_run(parent)
    result = run_subagent(
        SubagentSpec("xem", "Bạn chỉ đọc.", registry.only(["look"])), "xem a", state
    )
    assert result.answer == "có 1" and result.stop.reason is StopReason.COMPLETED
    assert state.usage.requests == 2 and parent.messages == []
    assert (tmp_path / "cha.xem-1-1.jsonl").is_file()


def test_subagent_may_not_hold_write_tools(registry):
    state = AgentLoop(ScriptedModel([]), registry, "s").new_run(Session("cha"))
    with pytest.raises(ValueError):
        run_subagent(SubagentSpec("ghi", "s", registry), "x", state)
