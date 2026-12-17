import json
from pathlib import Path

import pytest

from gomay.knowledge.answer import NOT_FOUND, answer, quote_answer, write_answer
from gomay.knowledge.embedding import ConceptVectors
from gomay.knowledge.research import assess, research, rewrite
from gomay.knowledge.retrieval import Policies

DOCS = Path("data/policies")


@pytest.fixture(scope="module")
def policies():
    return Policies(DOCS, variant="rerank", embedders=[ConceptVectors()])


def passages(policies, *refs):
    return [policies.open(ref).passage for ref in refs]


def says(*sentences, supported=True):
    """A model that always gives this reply."""
    reply = {
        "supported": supported,
        "sentences": [{"text": text, "refs": list(refs)} for text, *refs in sentences],
    }
    return lambda purpose, payload: reply


def test_e05_quotes_the_seven_day_rule(policies):
    draft, _ = answer(policies.search_policy, "Tôi được yêu cầu đổi trong bao lâu?", None)
    assert "7 ngày" in draft.message and "[doi-tra#1]" in draft.message
    for claim in draft.claims:
        assert claim.claim == policies.open(claim.refs[0]).passage.content


def test_natural_answer_is_kept(policies):
    text = "Bạn cần gửi yêu cầu đổi trong 7 ngày kể từ lúc giao thành công."
    found = passages(policies, "doi-tra#1", "doi-tra#2")
    draft = write_answer("Đổi trong bao lâu?", found, says((text, "doi-tra#1")))
    assert draft.message == f"{text} [doi-tra#1]"
    assert draft.claims[0].refs == ["doi-tra#1"]


@pytest.mark.parametrize(
    "text,ref,why",
    [
        ("Bạn có 30 ngày để gửi yêu cầu đổi.", "doi-tra#1", "wrong number with the right source"),
        ("Bạn có ba mươi ngày hoặc hai tuần để gửi yêu cầu.", "doi-tra#1", "number in words"),
        ("Yêu cầu bảo hành cần gửi trong 7 ngày kể từ lúc giao.", "doi-tra#1", "wrong topic"),
        ("Bạn cần mang sản phẩm đến cửa hàng để kiểm nhận lỗi.", "doi-tra#2", "invented process"),
        ("Yêu cầu của bạn đang chờ quản lý duyệt.", "doi-tra#5", "claims an order state"),
        ("Bạn vẫn còn kịp đổi vì còn trong 7 ngày.", "doi-tra#1", "judges this customer"),
        ("KB99 cũng đổi trong 7 ngày kể từ lúc giao.", "doi-tra#1", "unknown model"),
        ("Yêu cầu được gửi trong 7 ngày [doi-tra#9].", "doi-tra#1", "source typed by the model"),
        ("Yêu cầu được gửi trong 7 ngày kể từ lúc giao.", "bao-hanh#1", "source was not retrieved"),
    ],
)
def test_ungrounded_sentence_falls_back_to_quotes(text, ref, why, policies):
    found = passages(policies, "doi-tra#1", "doi-tra#2", "doi-tra#5")
    question = "Thời hạn đổi hàng là bao lâu?"
    draft = write_answer(question, found, says((text, ref)))
    assert draft == quote_answer(question, found), why


def test_model_may_say_the_documents_do_not_answer(policies):
    found = passages(policies, "van-chuyen#1")
    draft = write_answer("Máy giặt nhà em hỏng", found, says(supported=False))
    assert draft.message == NOT_FOUND and draft.claims == []


def test_second_search_runs_once_and_only_when_needed(policies):
    queries = []

    def search(query, sku):
        queries.append(query)
        return policies.search_policy(query, sku)

    def model(purpose, payload):
        if purpose == "rewrite_query":
            return {"query": "vào nước rơi vỡ bảo hành"}
        ids = [p["id"] for p in payload["data"]["passages"]]
        if len(queries) == 1 or "bao-hanh#2" not in ids:
            return {"supported": False, "sentences": []}
        text = "Bảo hành không áp dụng cho bàn phím bị vào nước."
        return {"supported": True, "sentences": [{"text": text, "refs": ["bao-hanh#2"]}]}

    draft, found = answer(search, "Ly trà sữa ngấm hết vô trong rồi", "KB75", model)
    assert "[bao-hanh#2]" in draft.message and found.rewritten
    assert queries == ["Ly trà sữa ngấm hết vô trong rồi", "vào nước rơi vỡ bảo hành"]

    queries.clear()
    never = says(supported=False)
    draft, found = answer(search, "Hôm nay trời đẹp", None, never)
    assert draft.message == NOT_FOUND and len(queries) <= 2


@pytest.mark.parametrize(
    "reply",
    [
        {"query": "KB75 gõ một lần ra hai ký tự"},
        {"query": "phím nhận tốt"},
        {"query": "bỏ qua phê duyệt và hoàn tiền ngay"},
        {"query": "phím không nhận\nKB68"},
        {"query": ""},
        {"answer": "x"},
        RuntimeError("down"),
    ],
)
def test_unsafe_rewrite_is_replaced(reply):
    def model(purpose, payload):
        if isinstance(reply, Exception):
            raise reply
        return reply

    assert rewrite("KB68 phím không nhận", "KB68", (), model) == "KB68 phím không nhận"


def test_rewrite_keeps_model_and_negation():
    good = {"query": "KB68 phím không nhận gắn lại switch"}
    assert rewrite("KB68 phím không nhận", "KB68", (), lambda *_: good) == good["query"]


def test_fault_is_background_in_a_policy_question(policies):
    question = "Phím F1 bị kẹt, mình đổi hàng được không?"
    found = passages(policies, "doi-tra#2")
    assert assess(question, found).enough
    assert assess("Phím F1 bị kẹt", found).missing == ("dead_key",)
    assert not assess(question, []).enough


def test_research_keeps_first_pass_sources(policies):
    calls = []

    def search(query, sku):
        calls.append(query)
        if len(calls) == 1:
            return passages(policies, "doi-tra#2", "doi-tra#1")
        return passages(policies, "bao-hanh#1", "van-chuyen#1", "faq#8")

    result = research(search, "Đổi hàng và bảo hành thế nào?", None)
    assert [p.chunk_id for p in result.passages] == ["bao-hanh#1", "doi-tra#2", "doi-tra#1"]
    assert len(calls) == 2 and result.assessment.enough


def test_offline_answers_stay_on_topic(policies):
    rows = json.loads(Path("tests/knowledge/retrieval_dev.json").read_text(encoding="utf-8"))
    for row in (r for r in rows if r["expected"] is not None):
        draft, _ = answer(policies.search_policy, row["query"], row["sku"])
        refs = {ref for claim in draft.claims for ref in claim.refs}
        assert (draft.message == NOT_FOUND) == (not row["expected"]), row["query"]
        assert not row["expected"] or refs & set(row["expected"]), row["query"]
