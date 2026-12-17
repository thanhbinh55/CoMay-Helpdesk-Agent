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
