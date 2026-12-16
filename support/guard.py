"""Rules checked in code before any tool runs.

The model proposes, this module decides. Nothing here reads the model's explanation, so a
confused or manipulated model gets the same answer as a careful one.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from pydantic import ValidationError

from .store import REFUND_DAYS, REFUND_LIMIT, Store
from .tools import TOOLS

NOT_FOUND = "Không tìm thấy đơn hàng trong tài khoản này."


@dataclass(frozen=True)
class Decision:
    verdict: str  # allow | confirm | review | deny
    reason: str = ""


def decide(store: Store, customer: str, known_orders: set[str], name: str, args: dict) -> Decision:
    """known_orders holds ids the customer typed or that list_orders returned for this customer."""
    tool = TOOLS.get(name)
    if tool is None:
        return Decision("deny", f"Công cụ {name[:40]!r} không tồn tại.")
    try:
        tool.arguments.model_validate(args)
    except ValidationError as error:
        fields = ", ".join(str(e["loc"][0]) if e["loc"] else "?" for e in error.errors())
        return Decision("deny", f"Tham số không hợp lệ: {fields}.")
    if "order_id" not in tool.arguments.model_fields:
        return Decision("allow")
    order = store.order(args["order_id"])
    if order is None or order["customer"] != customer:
        # Same wording for both cases, so nobody can probe which order ids exist.
        return Decision("deny", NOT_FOUND)
    if not tool.writes:
        return Decision("allow")
    if args["order_id"] not in known_orders:
        return Decision("deny", "Khách chưa nhắc đến đơn này. Hãy hỏi lại mã đơn.")
    if name == "cancel_order":
        if order["status"] != "processing":
            return Decision("deny", "Chỉ hủy được đơn đang xử lý.")
        return Decision("confirm", f"Hủy đơn {order['id']} ({order['item']})?")
    if store.refund_for(order["id"]):
        return Decision("deny", "Đơn này đã được hoàn tiền.")
    if order["status"] != "delivered":
        return Decision("deny", "Chỉ hoàn tiền cho đơn đã giao.")
    if (store.today - date.fromisoformat(order["delivered_on"])).days > REFUND_DAYS:
        return Decision("deny", f"Đã quá {REFUND_DAYS} ngày kể từ khi nhận hàng.")
    if order["amount"] > REFUND_LIMIT:
        return Decision("review", f"Yêu cầu hoàn tiền đơn {order['id']} cần nhân viên duyệt.")
    return Decision("confirm", f"Hoàn {order['amount']:,} đồng cho đơn {order['id']} ({order['item']})?".replace(",", "."))
