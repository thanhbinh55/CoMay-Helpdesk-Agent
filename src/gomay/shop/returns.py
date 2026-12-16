from gomay.contracts.agent import Session
from gomay.contracts.shop import Approval, Proposal, ToolResult, WriteCall


def propose(session: Session, call: WriteCall, evidence: list[ToolResult]) -> Proposal | ToolResult:
    raise NotImplementedError("C2 · Đối chiếu bằng chứng và tạo phiếu bất biến.")


def record_decision(session: Session, approval: Approval) -> None:
    raise NotImplementedError("C2 · Xác thực nhân viên qua kênh tin cậy.")


def cancel(request_id: str) -> None:
    raise NotImplementedError("C3 · Vô hiệu hóa phiếu khi thay đổi yêu cầu.")
