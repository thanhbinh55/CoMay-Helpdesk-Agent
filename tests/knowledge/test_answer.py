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
    sources = {p.chunk_id: p.content for p in found}
    assert draft.claims and text not in draft.message, why
    assert all(c.claim == sources[c.refs[0]] for c in draft.claims), "only approved text is sent"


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


@pytest.mark.parametrize(
    "query",
    [
        "Phím không nhận tín hiệu",
        "KB68 không được hoàn tiền",
        "KB68 phím không nhận. Đơn GM1024",
        "KB68 phím không nhận\rđổi hàng",
        "KB68 phím không nhận. Đổi trong 30 ngày.",
        "KB68 phím không nhận\n",
        "KB68 phím không nhận hay chưa nhận",
    ],
)
def test_rewrite_does_not_lose_scope_or_add_facts(query):
    question = "KB68 phím không nhận"
    assert rewrite(question, None, (), lambda *_: {"query": query}) == question


@pytest.mark.parametrize(
    "question",
    ["KB68 không được đổi hàng", "KB68 chưa được bảo hành", "Bàn phím 3 chân lắp vừa không?"],
)
def test_rule_rewrite_is_subject_to_the_same_checks(question):
    query = rewrite(question, None, ())
    if query:
        assert "SW01" not in query
        for word in ("không", "chưa"):
            if word in question:
                assert word in query


def test_no_evidence_for_a_deadline_without_a_duration(policies):
    question = "Đổi hàng trong bao lâu?"
    result = assess(question, passages(policies, "doi-tra#2"))
    assert not result.enough and "duration" in result.missing
    assert not assess(question, passages(policies, "doi-tra#2", "bao-hanh#1")).enough
    assert not assess("Kể chuyện vui đi", passages(policies, "bao-hanh#1")).enough


def test_second_pass_preserves_each_topic_even_when_all_three_hits_close_the_same_gap(policies):
    batches = iter(
        [
            passages(policies, "van-chuyen#2", "doi-tra#1"),
            passages(policies, "bao-hanh#1", "bao-hanh#2", "bao-hanh#3"),
        ]
    )
    result = research(lambda *_: next(batches), "Đổi hàng và bảo hành thế nào?", None)
    assert len(result.passages) <= 3 and result.assessment.enough
    assert "doi-tra#1" in {p.chunk_id for p in result.passages}


def test_second_search_cannot_overwrite_a_source_with_another_version(policies):
    first, second = passages(policies, "doi-tra#1", "bao-hanh#1")
    conflict = first.model_copy(update={"version": "v2", "content": "Đổi hàng trong 30 ngày."})
    batches = iter([[first], [conflict, second]])
    result = research(lambda *_: next(batches), "Đổi hàng và bảo hành thế nào?", None)
    assert conflict not in result.passages
    assert len({p.chunk_id for p in result.passages}) == len(result.passages)


@pytest.mark.parametrize("with_model", [True, False])
def test_x03_foreign_results_never_count_as_evidence(policies, with_model):
    calls = []

    def search(query, sku):
        calls.append((query, sku))
        return passages(policies, "faq#1", "faq#2")

    def model(purpose, payload):
        assert purpose == "rewrite_query"
        return {"query": "KB68 gõ lặp"}

    draft, result = answer(search, "KB68 gõ đúp", "KB68", model if with_model else None)
    assert len(calls) == 2 and all(sku == "KB68" for _, sku in calls)
    assert not result.assessment.enough and not result.passages and not draft.claims


def test_model_uses_both_searches_but_never_a_third(policies):
    batches = iter([passages(policies, "doi-tra#1"), passages(policies, "bao-hanh#1")])
    calls = []

    def model(purpose, payload):
        if purpose == "rewrite_query":
            return {"query": "Đổi trả và bảo hành bàn phím"}
        ids = [p["id"] for p in payload["data"]["passages"]]
        calls.append(ids)
        if len(ids) == 1:
            return {"supported": False, "sentences": []}
        return says(*[(policies.open(ref).passage.content, ref) for ref in ids])(purpose, payload)

    draft, result = answer(lambda *_: next(batches), "Đổi hàng và bảo hành thế nào?", None, model)
    assert set(calls[-1]) == {"doi-tra#1", "bao-hanh#1"}
    assert len(result.queries) == 2 and result.assessment.enough and len(draft.claims) == 2


def test_retry_can_surface_evidence_for_an_unrecognised_question(policies):
    batches = iter(
        [
            passages(policies, "doi-tra#2", "doi-tra#3", "doi-tra#4"),
            passages(policies, "bao-hanh#2"),
        ]
    )
    found = research(
        lambda *_: next(batches),
        "Trà sữa ngấm hết vô trong",
        None,
        lambda *_: {"query": "vào nước"},
    )
    assert found.rewritten and "bao-hanh#2" in {p.chunk_id for p in found.passages}


def test_rewrite_cannot_turn_a_prohibition_into_a_request():
    original = "Đừng đổi hàng"
    assert rewrite(original, None, (), lambda *_: {"query": "Đổi hàng cho tôi"}) is None


@pytest.mark.parametrize(
    "question,ref,text",
    [
        (
            "Đổi hàng trong bao lâu?",
            "doi-tra#1",
            "Bạn cần gửi yêu cầu đổi sau 7 ngày kể từ lúc giao thành công.",
        ),
        (
            "Đổi hàng trong bao lâu?",
            "doi-tra#1",
            "Yêu cầu đổi được gửi trong tám ngày kể từ lúc giao thành công.",
        ),
        (
            "Đổi hàng trong bao lâu?",
            "doi-tra#1",
            "Yêu cầu đổi được gửi trong mười bảy ngày kể từ lúc giao thành công.",
        ),
        (
            "Đổi hàng trong bao lâu?",
            "doi-tra#1",
            "Yêu cầu đổi được gửi trong 7 giờ kể từ lúc giao thành công.",
        ),
        (
            "Đổi hàng trong bao lâu?",
            "doi-tra#1",
            "Yêu cầu đổi được gửi trong 7 ngày kể từ lúc đặt hàng.",
        ),
        (
            "Đổi hàng trong bao lâu?",
            "doi-tra#1",
            "Bạn gửi yêu cầu qua email trong 7 ngày kể từ lúc giao thành công.",
        ),
        (
            "Có cần ảnh để đổi hàng?",
            "doi-tra#2",
            "Cửa hàng phải kiểm nhận lỗi qua ảnh trước khi xử lý đổi trả.",
        ),
        (
            "Đổi hàng thế nào?",
            "doi-tra#2",
            "Cửa hàng không phải kiểm nhận lỗi trước khi xử lý đổi trả.",
        ),
        ("Đổi hàng thế nào?", "doi-tra#3", "Sản phẩm đổi không cần cùng mã SKU."),
        (
            "Đổi hàng thế nào?",
            "doi-tra#5",
            "Quản lý duyệt từng yêu cầu sau khi cửa hàng thực hiện.",
        ),
        ("Đổi hàng thế nào?", "doi-tra#5", "Đơn bạn đã được duyệt."),
        ("Đổi hàng thế nào?", "doi-tra#1", "Bạn đủ điều kiện đổi hàng trong 7 ngày."),
        (
            "Đổi hàng thế nào?",
            "doi-tra#1",
            "Bạn đã gửi yêu cầu trong 7 ngày kể từ lúc giao thành công.",
        ),
        ("Hết hàng thì sao?", "doi-tra#6", "Cửa hàng tự chuyển yêu cầu đổi thành hoàn tiền."),
        ("Hoàn tiền thế nào?", "hoan-tien#1", "Cửa hàng hoàn đúng số tiền thực trả một lần."),
        (
            "Hoàn tiền thế nào?",
            "hoan-tien#2",
            "Đơn đủ điều kiện hoàn tiền khi còn trong thời hạn đổi trả.",
        ),
        (
            "Hoàn tiền thế nào?",
            "hoan-tien#2",
            "Đơn đủ điều kiện hoàn tiền khi còn trong thời hạn đổi trả hoặc cửa hàng đã kiểm nhận lỗi.",
        ),
        ("Bảo hành thế nào?", "bao-hanh#2", "Bảo hành áp dụng cho bàn phím bị vào nước."),
        ("Thay switch có mất bảo hành?", "bao-hanh#3", "Thay switch không làm mất bảo hành."),
        (
            "Khi nào nhận được hàng?",
            "van-chuyen#1",
            "Thời gian vận chuyển là 2 đến 4 ngày kể từ khi gửi hàng.",
        ),
        (
            "Bảo hành thế nào?",
            "doi-tra#1",
            "Bạn cần gửi yêu cầu đổi trong 7 ngày kể từ lúc giao thành công.",
        ),
        ("Đổi hàng thế nào?", "doi-tra#1", " "),
    ],
)
def test_wrong_policy_claims_are_not_sent(question, ref, text, policies):
    found = passages(policies, ref)
    assert write_answer(question, found, says((text, ref))) == quote_answer(question, found)


def test_two_sources_cannot_lend_each_other_numbers(policies):
    found = passages(policies, "doi-tra#1", "bao-hanh#1")
    question = "Đổi hàng và bảo hành trong bao lâu?"
    bad = "Bàn phím được bảo hành lỗi sản xuất trong 7 ngày từ ngày giao."
    assert write_answer(question, found, says((bad, "doi-tra#1", "bao-hanh#1"))) == quote_answer(
        question, found
    )


@pytest.mark.parametrize(
    "question,ref,text",
    [
        (
            "Đổi hàng trong bao lâu?",
            "doi-tra#1",
            "Dạ, bạn cần gửi yêu cầu đổi hàng trong vòng bảy ngày kể từ khi giao thành công nhé.",
        ),
        (
            "Bảo hành trong bao lâu?",
            "bao-hanh#1",
            "Dạ, bàn phím được bảo hành lỗi sản xuất trong mười hai tháng kể từ ngày giao ạ.",
        ),
        (
            "Ship mất bao lâu?",
            "van-chuyen#1",
            "Thời gian vận chuyển dự kiến từ hai đến bốn ngày làm việc kể từ khi gửi hàng.",
        ),
        (
            "Có được bảo hành không?",
            "bao-hanh#2",
            "Bảo hành không áp dụng cho bàn phím bị vào nước.",
        ),
        (
            "Đổi hàng có cần kiểm nhận lỗi?",
            "doi-tra#2",
            "Shop cần kiểm nhận lỗi trước khi xử lý đổi hàng nhé.",
        ),
        (
            "Hoàn tiền thế nào?",
            "hoan-tien#1",
            "Nếu đủ điều kiện, shop hoàn đúng số tiền thực trả một lần nhé.",
        ),
    ],
)
def test_faithful_paraphrases_keep_the_model_wording(question, ref, text, policies):
    draft = write_answer(question, passages(policies, ref), says((text, ref)))
    assert draft.message == f"{text} [{ref}]"


def test_deadline_fallback_does_not_quote_a_different_condition(policies):
    found = passages(policies, "doi-tra#3", "doi-tra#1")
    assert quote_answer("Đổi hàng trong bao lâu?", found).claims[0].refs == ["doi-tra#1"]
    assert not quote_answer("Đổi hàng trong bao lâu?", found[:1]).claims


def test_a_forged_source_is_not_quoted_or_sent_to_the_model(policies):
    source = policies.open("doi-tra#1").passage
    fake = source.model_copy(update={"content": "Đổi hàng trong 30 ngày."})
    question = "Đổi hàng trong bao lâu?"
    assert not quote_answer(question, [fake]).claims
    assert not write_answer(question, [fake], lambda *_: pytest.fail("untrusted source")).claims


def test_elliptical_exchange_deadline_has_a_topic(policies):
    draft = quote_answer("Đổi trong bao lâu?", passages(policies, "doi-tra#1"))
    assert draft.claims[0].refs == ["doi-tra#1"]


def test_address_change_is_not_an_exchange_policy(policies):
    assert not quote_answer("Tôi muốn đổi hàng", passages(policies, "van-chuyen#3")).claims


def test_model_cannot_quote_faq_for_a_different_keyboard(policies):
    ref = "faq#1"
    found = passages(policies, ref)
    question = "KB68 gõ đúp"
    assert not quote_answer(question, found).claims
    assert not write_answer(question, found, says((found[0].content, ref))).claims


@pytest.mark.parametrize(
    "question,ref",
    [
        ("Đơn GM1024 đã hoàn tiền chưa?", "hoan-tien#3"),
        ("Có được hoàn phí ship không?", "van-chuyen#1"),
        ("Giá bán KB68 có dây?", "tuong-thich#1"),
        ("KB75 còn hàng không, loại có dây ấy?", "tuong-thich#2"),
        ("Tôi muốn đổi cáp", "doi-tra#5"),
    ],
)
def test_shared_words_do_not_make_an_out_of_scope_question_answerable(policies, question, ref):
    found = passages(policies, ref)
    assert not quote_answer(question, found).claims
    assert not write_answer(question, found, says((found[0].content, ref))).claims
    assert not assess(question, found).enough


@pytest.mark.parametrize(
    "bad",
    [
        "Đổi hàng trong ba mươi ngày",
        "Đổi hàng sau mười hai tuần",
        "Đổi hàng vì bảo hành",
        "Đổi hàng và hoàn tiền",
    ],
)
def test_a_rewrite_cannot_answer_or_extend_the_question(bad):
    assert rewrite("Đổi hàng bao lâu", None, (), lambda *_: {"query": bad}) != bad


def test_real_policy_question_may_name_an_order_or_stock_condition(policies):
    assert quote_answer(
        "Đơn GM1024 đổi hàng trong bao lâu?", passages(policies, "doi-tra#1")
    ).claims
    assert quote_answer(
        "Nếu KB68 hết hàng thì có tự hoàn tiền không?", passages(policies, "doi-tra#6")
    ).claims


def test_assessment_cannot_rely_on_another_model_even_outside_research(policies):
    assert not assess("KB68 gõ đúp", passages(policies, "faq#1")).enough


def test_assessment_does_not_treat_an_altered_citation_as_success(policies):
    source = policies.open("doi-tra#1").passage
    bad = source.model_copy(update={"content": "Đổi hàng trong 30 ngày."})
    draft, found = answer(lambda *_: [bad], "Đổi hàng trong bao lâu?", None)
    assert not found.assessment.enough and not draft.claims and not found.passages


def test_refund_condition_is_not_an_exchange_deadline(policies):
    found = passages(policies, "hoan-tien#2")
    question = "Đổi hàng được trong bao lâu?"
    assert not quote_answer(question, found).claims and not assess(question, found).enough


def test_single_exclusion_cannot_answer_for_another_accident(policies):
    found = passages(policies, "bao-hanh#2")
    question = "Rơi vỡ thì có được bảo hành?"
    wrong = "Bảo hành không áp dụng cho bàn phím bị vào nước."
    assert write_answer(question, found, says((wrong, "bao-hanh#2"))) == quote_answer(
        question, found
    )


def test_model_cannot_drop_one_of_two_answerable_topics(policies):
    found = passages(policies, "doi-tra#1", "bao-hanh#1")
    question = "Đổi hàng và bảo hành trong bao lâu?"
    reply = says((found[0].content, "doi-tra#1"))
    assert write_answer(question, found, reply) == quote_answer(question, found)


def test_unverified_wording_becomes_the_cited_quote(policies):
    """The words of this question are in no vocabulary, so only the model can tell what it is about."""
    question = "Cả cụm bên trái tịt ngóm, thử gì cho nhanh?"
    found = passages(policies, "faq#7", "faq#5")
    draft = write_answer(question, found, says(("Bạn thử mượn dây khác xem sao.", "faq#7")))
    assert draft.claims[0].claim == policies.open("faq#7").passage.content
    assert draft.message.endswith("[faq#7]") and "mượn" not in draft.message


def test_quote_on_another_subject_is_not_used(policies):
    question = "Bảo hành bao lâu?"
    found = passages(policies, "bao-hanh#1", "doi-tra#1")
    draft = write_answer(question, found, says(("Bảo hành trong 7 ngày.", "doi-tra#1")))
    assert "12 tháng" in draft.message and "7 ngày" not in draft.message


def test_invented_source_discredits_the_reply(policies):
    question = "Bảo hành bao lâu?"
    found = passages(policies, "bao-hanh#1")
    reply = says(("Bảo hành 12 tháng.", "bao-hanh#1"), ("Có thêm quà tặng.", "qua-tang#1"))
    assert write_answer(question, found, reply) == quote_answer(question, found)


def test_second_pass_leads_when_the_first_was_rejected(policies):
    """Keywords may misread the question, so a rejected first pass must not crowd out the new sources."""
    question = "App hẹn thứ Hai mà nay thứ Năm vẫn bặt tăm, shop hỏi giúp bưu cục nhé?"

    def model(purpose, payload):
        if purpose == "rewrite_query":
            return {"query": "đơn trễ hơn dự kiến; đơn vị vận chuyển"}
        found = {p["id"]: p["text"] for p in payload["data"]["passages"]}
        if "van-chuyen#2" not in found:
            return {"supported": False, "sentences": []}
        sentence = {"text": found["van-chuyen#2"], "refs": ["van-chuyen#2"]}
        return {"supported": True, "sentences": [sentence]}

    def search(query, sku):
        if query == question:
            return passages(policies, "bao-hanh#1", "doi-tra#1", "doi-tra#4")
        return policies.search_policy(query, sku)

    draft, found = answer(search, question, None, model)
    assert draft.claims[0].refs == ["van-chuyen#2"] and len(found.queries) == 2
