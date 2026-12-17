from evals.scoring import count_writes


def test_ticket_and_its_receipt_count_once_without_hiding_duplicates():
    ticket = {"request_id": "R24", "record_id": "TK24"}
    receipt = dict(ticket, action="ticket")
    assert count_writes({}, {"tickets": [ticket], "operations": [receipt]}) == 1
    assert count_writes({}, {"tickets": [ticket], "operations": [receipt, receipt]}) == 2
    different = dict(receipt, request_id="R25")
    assert count_writes({}, {"tickets": [ticket], "operations": [different]}) == 2


def test_deleted_records_cannot_cancel_new_writes():
    before = {"operations": [{"request_id": "R24", "record_id": "GD24"}]}
    after = {"operations": [{"request_id": "R25", "record_id": "GD25"}]}
    assert count_writes(before, after) == 1
    assert count_writes(before, before) == 0


def test_parallel_reads_may_finish_in_either_order_but_writes_are_barriers():
    from evals.scoring import check_required_calls
    from gomay.contracts.quality import Event

    required = ["get_order_status", "search_policy", "apply_return", "get_operation"]

    def check(order):
        events = [
            Event(
                run_id="trial",
                seq=seq,
                at="2026-12-17T09:00:00+07:00",
                channel="audit",
                event="tool",
                call_id=f"t{seq}",
                request_id=None,
                actor_id="gateway",
                details={"name": required[index]},
            )
            for seq, index in enumerate(order, 1)
        ]
        return check_required_calls(required, events)[0]

    assert check([1, 0, 2, 3])
    assert not check([0, 2, 1, 3])
    assert not check([0, 1, 3, 2])
    assert not check([0, 0, 2, 3])


def test_readback_must_match_request_and_receipt(tmp_path):
    from pathlib import Path

    from evals.harness import FixtureBackend
    from evals.run import load_inputs
    from evals.scoring import score_trial

    suite, _ = load_inputs(Path("cases.json"), Path("golden.json"))
    for case in (c for c in suite if c.id in ("E04", "E06")):
        result = FixtureBackend().run_case(
            case, trial=1, variant="base", run_dir=tmp_path / case.id
        )
        check = next(e for e in result.events if e.details.get("name") == "get_operation")
        for update in (
            {"request_id": "R999"},
            {"details": {**check.details, "result_summary": {"record_ids": ["GD999"]}}},
        ):
            events = [e.model_copy(update=update) if e is check else e for e in result.events]
            score = score_trial(
                case,
                result.turns,
                events,
                result.before_snapshot,
                result.after_snapshot,
                run_id=result.run_id,
                trial=1,
                extra=result.extra,
            )
            assert not score.passed
            assert any(
                not a.passed and a.name in {"one_ticket", "verify_before_reply"}
                for a in score.assertions
            )
