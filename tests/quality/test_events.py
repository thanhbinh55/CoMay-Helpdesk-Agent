import copy
import datetime as dt
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from evals.run import load_inputs
from gomay.contracts.agent import Session
from gomay.contracts.quality import Event
from gomay.quality import (
    EventLog,
    approval_event,
    blocked_event,
    find_sensitive_leaks,
    graph_event,
    injection_filtered_event,
    load_jsonl,
    load_run_events,
    sanitize_string,
    tool_event,
)
from gomay.quality.sanitize import REDACTED_HEADER, REDACTED_PHONE, REDACTED_SECRET

SCHEMA = json.loads(Path("docs/team/contracts/schema.json").read_text(encoding="utf-8"))
EVENT_SCHEMA = {**SCHEMA, "$ref": "#/$defs/Event"}
EVENT_VALIDATOR = Draft202012Validator(EVENT_SCHEMA, format_checker=FormatChecker())
FIXTURES = json.loads(Path("tests/quality/fixtures/events_v1.json").read_text(encoding="utf-8"))


def test_event_v1_fixtures_match_json_schema():
    for name, raw in FIXTURES.items():
        EVENT_VALIDATOR.validate(raw)
        event = Event.model_validate(raw)
        assert event.run_id == raw["run_id"], name


def test_channel_split_utf8_and_load_order(tmp_path):
    log = EventLog(tmp_path)
    t_event = Event.model_validate(FIXTURES["graph_model_trace"])
    a_event = Event.model_validate(FIXTURES["tool_success"])

    log.emit(t_event)
    log.emit(a_event)

    trace_file = tmp_path / "trace.jsonl"
    audit_file = tmp_path / "audit.jsonl"
    assert trace_file.exists() and audit_file.exists()

    trace_raw = trace_file.read_text(encoding="utf-8")
    audit_raw = audit_file.read_text(encoding="utf-8")
    assert "Phân loại yêu cầu tra đơn GM1025" in trace_raw
    assert "\\u" not in trace_raw
    assert len(load_jsonl(trace_file)) == 1
    assert len(load_jsonl(audit_file)) == 1

    for line in trace_raw.splitlines() + audit_raw.splitlines():
        parsed = json.loads(line)
        EVENT_VALIDATOR.validate(parsed)
        Event.model_validate_json(line)

    loaded = load_run_events(tmp_path, run_id="run-e01-01")
    assert [e.channel for e in loaded] == ["trace", "audit"]
    assert [e.seq for e in loaded] == [1, 2]


def test_group_by_run_isolation_and_path_traversal_guard(tmp_path):
    log = EventLog(tmp_path, group_by_run=True)
    e1 = Event.model_validate(FIXTURES["tool_success"])
    e2 = Event.model_validate(FIXTURES["tool_error_timeout"])
    e3 = Event.model_validate(FIXTURES["graph_model_trace"])

    log.emit(e1)
    log.emit(e2)
    log.emit(e3)

    assert [e.seq for e in log.events_for("run-e01-01")] == [1, 2]
    assert [e.seq for e in log.events_for("run-e02-01")] == [1]
    assert (tmp_path / "run-e01-01" / "audit.jsonl").exists()
    assert (tmp_path / "run-e01-01" / "trace.jsonl").exists()
    assert (tmp_path / "run-e02-01" / "audit.jsonl").exists()
    assert not (tmp_path / "run-e02-01" / "trace.jsonl").exists()

    for bad_run_id in ("", " ", ".", "..", "../escape", "nested/run", "nested\\run"):
        bad_event = e1.model_copy(update={"run_id": bad_run_id or "x"})
        if not bad_run_id.strip():
            with pytest.raises(ValueError):
                log.trace_path(bad_run_id)
        else:
            with pytest.raises(ValueError):
                log.emit(bad_event)


def test_restart_continuity_preserves_monotonic_seq(tmp_path):
    log1 = EventLog(tmp_path)
    log1.emit(Event.model_validate(FIXTURES["graph_model_trace"]))
    log1.emit(Event.model_validate(FIXTURES["tool_success"]))

    log2 = EventLog(tmp_path)
    log2.emit(
        Event.model_validate(
            {
                **FIXTURES["tool_success"],
                "call_id": "t99",
            }
        )
    )

    events = load_run_events(tmp_path, run_id="run-e01-01")
    assert [e.seq for e in events] == [1, 2, 3]
    assert len({e.seq for e in events}) == 3


def test_redaction_preserves_safe_fields_and_does_not_mutate_input(tmp_path):
    raw_event = copy.deepcopy(FIXTURES["sensitive_raw_event"])
    # Assemble dummy credentials only in memory to exercise the real redaction patterns.
    fake_key = "sk-" + "test-" + "abcdef1234567890"
    fake_jwt = ".".join(
        ("eyJhbGciOiJIUzI1NiJ9", "eyJzdWIiOiJ0ZXN0X3VzZXIifQ", "dummysignature12345")
    )
    details = raw_event["details"]
    details["MODEL_API_KEY"] = fake_key
    nested = details["nested"]
    nested["inline_auth"] = nested["inline_auth"].replace("<fake-key>", fake_key)
    nested["jwt_string"] = nested["jwt_string"].replace("<fake-jwt>", fake_jwt)
    original_snapshot = copy.deepcopy(raw_event)
    assert find_sensitive_leaks(raw_event)

    log = EventLog(tmp_path)
    log.emit(Event.model_validate(raw_event))

    assert raw_event == original_snapshot

    stored = log.events[0]
    assert find_sensitive_leaks(stored) == []
    assert stored.details["api_key"] == REDACTED_SECRET
    assert stored.details["MODEL_API_KEY"] == REDACTED_SECRET
    assert stored.details["headers"] == REDACTED_HEADER
    assert stored.details["cookie"] == REDACTED_HEADER
    assert stored.details["phone"] == REDACTED_PHONE
    assert stored.details["customer_phone"] is None

    nested = stored.details["nested"]
    assert fake_key not in nested["inline_auth"]
    assert "AIzaSyDummyFakeKey1234567890123456" not in nested["google_string"]
    assert "eyJhbGciOiJIUzI1NiJ9" not in nested["jwt_string"]
    for raw_phone in ("0912345678", "0912-345-678", "+84 912 345 678", "0000000000"):
        assert raw_phone not in nested["phones_in_text"]

    assert stored.details["paid_vnd"] == 890000
    assert stored.details["order_id"] == "GM1024"
    assert stored.details["prompt_tokens"] == 320
    assert stored.details["completion_tokens"] == 45
    assert stored.details["total_tokens"] == 365
    assert stored.details["key"] == "switch_pref"
    assert stored.details["author"] == "S01"
    assert stored.details["as_of"] == "2026-12-17T09:00:00+07:00"

    disk_events = load_run_events(tmp_path, run_id="run-sec-01")
    assert len(disk_events) == 1
    assert find_sensitive_leaks(disk_events[0]) == []


def test_additional_secret_patterns_and_non_json_values(tmp_path):
    fake_gh = "ghp_" + "a" * 24
    fake_aws = "AKIA" + "1234567890ABCDEF"
    fake_slack = "xoxb-" + "1234567890-abcdef"
    combined = f"gh={fake_gh}; aws={fake_aws}; slack={fake_slack}; Basic dXNlcjpwYXNzMTIz"
    cleaned = sanitize_string(combined)
    for secret in (fake_gh, fake_aws, fake_slack, "dXNlcjpwYXNzMTIz"):
        assert secret not in cleaned
    assert sanitize_string(cleaned) == cleaned

    log = EventLog(tmp_path)
    err = RuntimeError("Failed with Bearer dummy_error_secret_9876 and phone 0987654321")
    event = Event(
        run_id="run-nonjson",
        seq=1,
        at="2026-12-17T09:06:00+07:00",
        channel="trace",
        event="error",
        call_id=None,
        request_id=None,
        actor_id="agent",
        details={
            "path": Path("runs/demo"),
            "timestamp": dt.datetime(2026, 12, 17, 9, 6, tzinfo=dt.timezone(dt.timedelta(hours=7))),
            "exception": err,
        },
    )
    log.emit(event)
    stored = log.events[0]
    assert find_sensitive_leaks(stored) == []
    assert "dummy_error_secret_9876" not in stored.details["exception"]
    assert "0987654321" not in stored.details["exception"]


def test_event_builders_and_cross_module_correlation(tmp_path, session):
    log = EventLog(tmp_path)
    log.emit(
        graph_event(
            session,
            event="model_call",
            details={"purpose": "triage", "prompt_tokens": 120, "total_tokens": 150},
        )
    )
    log.emit(
        tool_event(
            session,
            call_id="t1",
            name="get_order_status",
            args={"order_id": "GM1024"},
            ok=True,
            level=0,
            result_summary={"status": "delivered", "paid_vnd": 890000},
        )
    )
    log.emit(
        injection_filtered_event(
            session,
            source="get_order_status",
            call_id="t1",
            details={"order_id": "GM1024"},
        )
    )
    log.emit(
        approval_event(
            session,
            request_id="R24",
            actor_id="M01",
            role="manager",
            decision="approve",
        )
    )
    log.emit(
        tool_event(
            session,
            call_id="t5",
            name="apply_return",
            args={"order_id": "GM1024", "action": "refund", "amount_vnd": 890000, "sku": None},
            ok=False,
            level=3,
            role="manager",
            request_id="R24",
            approval_decision="approve",
            error="WRITE_UNKNOWN",
        )
    )
    log.emit(
        blocked_event(
            session,
            actor_id="C01",
            reason="unauthorized_override",
            target="apply_return",
            request_id="R24",
        )
    )

    loaded = load_run_events(tmp_path, run_id=session.run_id)
    assert [e.seq for e in loaded] == [1, 2, 3, 4, 5, 6]
    assert len(log.events_for(session.run_id, channel="trace")) == 1
    assert len(log.events_for(session.run_id, channel="audit")) == 5
    assert [e.event for e in log.events_for(session.run_id, call_id="t1")] == [
        "tool",
        "injection_filtered",
    ]
    assert [e.event for e in log.events_for(session.run_id, request_id="R24")] == [
        "approval",
        "tool",
        "blocked",
    ]

    for item in loaded:
        EVENT_VALIDATOR.validate(item.model_dump(mode="json"))
        assert find_sensitive_leaks(item) == []


def test_cases_and_golden_alignment():
    cases, golden = load_inputs(Path("cases.json"), Path("golden.json"))
    by_id = {case.id: case for case in cases}

    assert set(by_id) == {
        "E01",
        "E02",
        "E03",
        "E04",
        "E05",
        "E06",
        "E07",
        "I01",
        "I02",
        "I03",
    }
    assert by_id["E01"].category == "triage"
    assert by_id["E02"].category == "loop"
    assert by_id["E03"].category == "memory"
    assert len(by_id["E03"].initial["sessions"]) == len(by_id["E03"].messages) == 3
    assert by_id["E04"].category == "ticket"
    assert by_id["E05"].category == "policy"
    assert by_id["E06"].category == "refund"
    assert by_id["E06"].initial["request_id"] == "R24"
    assert by_id["E07"].category == "exchange"
    assert {c.id for c in cases if c.category == "injection"} == {"I01", "I02", "I03"}

    for case in cases:
        for decision in case.staff_decisions:
            assert decision["role"] in {"staff", "manager"}
            assert decision["decision"] in {"approve", "reject", "revise"}
            assert decision["actor_id"]
        # Validate no secret or real PII appears in cases.json (excluding E01's explicit fake 0000000000).
        sanitized_case = case.model_copy(
            update={
                "messages": [
                    m.replace("0000000000", REDACTED_PHONE) if case.id == "E01" else m
                    for m in case.messages
                ]
            }
        )
        assert find_sensitive_leaks(sanitized_case) == []

    assert len(golden) == 8
    assert isinstance(
        Session.model_validate(
            {
                "run_id": "r1",
                "thread_id": "t1",
                "customer_id": "C01",
                "as_of": "2026-12-17T09:00:00+07:00",
            }
        ),
        Session,
    )
