"""Short scripts for real turns, with a local model and temporary shop."""

from gomay.contracts.agent import Step, Triage
from gomay.contracts.shop import Approval
from gomay.helpdesk.app import build_app
from gomay.helpdesk.evaluate import DECIDED
from gomay.models.scripted import ScriptedModel, call, say

PASS = say('{"decision":"pass","failures":[]}')
QUESTION = "Tôi được yêu cầu đổi trong bao lâu?"
POLICY = "Yêu cầu được gửi trong 7 ngày kể từ lúc giao thành công. [doi-tra#1]"
REFUND = "Hoàn tiền cho đơn lỗi GM1024 giúp tôi."
EXCHANGE = "Đổi KB75 bị lỗi trong đơn GM1026."
CONDITIONAL = "GM1024, còn KB68 thì đổi, hết thì cho hỏi có được hoàn không?"
ORDER = "Đơn GM1025 đang vận chuyển."


def plan(intent="other", op="clarify", order=None, sku=None, *, steps=None):
    return say(
        Triage(
            intent=intent,
            order_id=order,
            sku=sku,
            phone=None,
            steps=steps or [Step(when="always", op=op)],
        ).model_dump_json()
    )


def lookup(order):
    return ("get_order_status", {"order_id": order})


def search():
    return ("search_policy", {"query": QUESTION, "sku": None})


def stock(sku):
    return ("check_stock", {"sku": sku})


def refund(order="GM1024", amount=890000):
    return ("apply_return", {"order_id": order, "amount_vnd": amount, "action": "refund"})


def exchange(order="GM1026", sku="KB75"):
    return ("apply_return", {"order_id": order, "action": "exchange", "sku": sku})


def ticket(order="GM1025", subject="Cáp lỗi"):
    return ("create_ticket", {"order_id": order, "subject": subject})


def returns(action="refund"):
    if action == "refund":
        return [
            plan("return_request", action, "GM1024"),
            call(lookup("GM1024"), search()),
            call(refund()),
        ]
    return [
        plan("return_request", action, "GM1026", "KB75"),
        call(lookup("GM1026"), search(), stock("KB75")),
        call(exchange()),
    ]


def conditional():
    return plan(
        "return_request",
        order="GM1024",
        sku="KB68",
        steps=[
            Step(when="in_stock", op="exchange"),
            Step(when="out_of_stock", op="explain_refund"),
        ],
    )


def approval(session, request="R24", decision="approve"):
    return Approval(
        request_id=request,
        thread_id=session.thread_id,
        actor_id="M01",
        role="manager",
        decision=decision,
        at=DECIDED,
    )


def app_at(home, *script, **options):
    return build_app(ScriptedModel(script), home=home, **options)


def results(app, session):
    return [e.data["payload"] for e in app.agent.open_thread(session).of_type("tool.result")]
