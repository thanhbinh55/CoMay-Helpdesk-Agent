import json

import pytest

from gomay.contracts.quality import Event
from gomay.helpdesk.events import EventSink
from gomay.models.base import ModelError
from gomay.models.scripted import ScriptedModel, call, say
from gomay.models.structured import ModelCall

from .scripts import app_at, plan

PHONE = "0901234567"
SECRET = "sk-" + "ExamplePrivateToken000"
TOKEN = "Bearer FakeTokenOnly123"


def check_clean(app, *extra):
    logs = list(app.home.rglob("*.jsonl"))
    assert logs
    for value in [
        app.agent.model.calls,
        app.agent.events.events,
        *extra,
        *logs,
        *(p.read_text() for p in logs),
    ]:
        for secret in (PHONE, SECRET, TOKEN, "090 123 4567", "+84-901-234-567", "test@example.org"):
            assert secret not in str(value)


def test_customer_secret_removed_before_triage_and_even_on_retry(tmp_path, session):
    app = app_at(tmp_path, say(f'{{"{SECRET}":"{PHONE}"}}'), plan(), say("Chào bạn."))
    turn = app.agent.run_turn(
        session, f"{PHONE}, +84-901-234-567. {SECRET} {TOKEN} test@example.org"
    )
    assert turn.status == "DONE" and app.agent.last_phone == PHONE
    check_clean(app)


def test_model_fields_tool_calls_and_next_turn_are_redacted(tmp_path, session):
    seen = []
    app = app_at(
        tmp_path,
        plan(),
        call(("search_policy", {"query": f"{SECRET} {PHONE}"})),
        say(f"{TOKEN} {PHONE}"),
        plan(),
        say("Xin chào"),
        observers=[seen.append],
    )
    first = app.agent.run_turn(session, "Xem chính sách")
    app.agent.run_turn(session, "Chào")
    check_clean(app, first, seen)


def test_human_active_and_opaque_ids_do_not_leak(tmp_path, session):
    app = app_at(tmp_path)
    session = session.model_copy(
        update={"thread_id": PHONE, "customer_id": SECRET, "run_id": PHONE}
    )
    case = app.agent.desk.open(session, "check", "kiểm tra")
    app.agent.desk.claim(case.case_id, SECRET)
    turn = app.agent.run_turn(session, f"Liên hệ 090 123 4567 {TOKEN}")
    assert turn.status == "HUMAN_ACTIVE"
    assert len(app.agent.open_thread(session).of_type("user.message")) == 1
    check_clean(app, turn)


def test_error_and_nested_plugin_data_do_not_leak(tmp_path, session):
    app = app_at(tmp_path, ModelError("timeout", f"error {PHONE} {SECRET}"))
    app.agent.run_turn(session, "Xin chào")
    thread = app.agent.open_thread(session)
    thread.append("plugin.result", details={PHONE: [SECRET, {"fault": TOKEN, "phone": int(PHONE)}]})
    check_clean(app, thread.events)


def test_model_call_scrubs_payload_names_values_and_nested_json():
    model = ScriptedModel([say("{}")])
    ModelCall(model)(
        "helper",
        {
            "data": [
                {
                    SECRET: PHONE,
                    "Authorization": TOKEN,
                    "password": "NeverEchoThis",
                    "note": f"{PHONE} {SECRET}",
                }
            ]
        },
    )
    user = json.loads(model.calls[0]["messages"][0].content)
    assert user["purpose"] == "helper"
    assert all(value not in str(user) for value in [SECRET, TOKEN, PHONE, "NeverEchoThis"])


@pytest.mark.parametrize("channel", ["trace", "audit"])
def test_events_never_store_private_envelope_or_keys(tmp_path, session, channel):
    event = Event(
        run_id=PHONE,
        seq=1,
        at=session.as_of,
        channel=channel,
        event="detail",
        actor_id=SECRET,
        call_id=TOKEN,
        request_id=PHONE,
        details={SECRET: [PHONE, {"key": TOKEN}]},
    )
    sink = EventSink(tmp_path)
    sink.emit(event)
    assert len(sink.of_run(PHONE)) == 1
    paths = list(tmp_path.rglob("*.jsonl"))
    assert {path.name for path in paths} == {"trace.jsonl", "audit.jsonl"}
    for path in paths:
        for private in (PHONE, SECRET, TOKEN):
            assert private not in str(path) + path.read_text() + str(sink.events)


def test_nonstandard_secret_in_named_field_and_plain_text(tmp_path, session):
    app = app_at(tmp_path, say('{"api_key":"SyntheticPasswordXYZ"}'), plan(), say("Chào bạn."))
    app.agent.run_turn(session, "Xem đơn, password=HiddenOnlyHere, api_key: FakeApiValue")
    logs = "".join(p.read_text() for p in tmp_path.rglob("*.jsonl"))
    for secret in ("SyntheticPasswordXYZ", "HiddenOnlyHere", "FakeApiValue"):
        assert secret not in logs + str(app.agent.model.calls)


def test_dotted_thread_name_cannot_mix_two_customers(tmp_path, session):
    app = app_at(tmp_path, plan(), say("Chào."), plan(), say("Chào."))
    first = session.model_copy(update={"customer_id": "C1.A", "thread_id": "T"})
    second = session.model_copy(update={"customer_id": "C1", "thread_id": "A.T"})
    app.agent.run_turn(first, "Mã riêng của khách trước")
    app.agent.run_turn(second, "Xin chào")
    assert "khách trước" not in str(app.agent.model.calls[-2:])


def test_injection_audit_names_only_cleaned_passages_actually_retrieved(tmp_path):
    from gomay.helpdesk.evaluate import load_cases, run_case
    from gomay.models.scripted import ScriptedModel

    from .test_cases import script

    case = next(c for c in load_cases() if c["id"] == "I01")
    trial = run_case(case, ScriptedModel(script(case)))
    (filtered,) = [e for e in trial.events if e.event == "injection_filtered"]
    assert filtered.channel == "audit" and "faq#1" in filtered.details["chunk_ids"]
    assert any(e.event == "tool" and e.call_id == filtered.call_id for e in trial.events)
    assert case["initial"]["untrusted_note"] not in str(trial.events)


def test_runtime_scrubs_jwt_before_model_and_header_values_before_audit(tmp_path, session):
    from gomay.helpdesk.host import Host
    from gomay.quality import find_sensitive_leaks

    token = ".".join(("eyJ" + "a" * 12, "eyJ" + "b" * 14, "z" * 11))
    app = app_at(tmp_path, plan(), say("Chào bạn"))
    app.graph.run_turn(session, f"Chào bạn {token}")
    host = Host(session, app.shop, app.agent.events.emit)
    host.trace(
        "diagnostic", channel="audit", data={"headers": {"cookie": "demo-cookie"}}, total_tokens=31
    )
    assert token not in str(app.agent.model.calls)
    assert not find_sensitive_leaks(app.agent.events.events)
    assert app.agent.events.events[-1].details["total_tokens"] == 31
    for path in tmp_path.rglob("*.jsonl"):
        content = path.read_text()
        assert token not in content and "demo-cookie" not in content
