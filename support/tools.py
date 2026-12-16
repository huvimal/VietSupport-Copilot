"""Tool contracts shown to the model, and the code that runs them."""
from __future__ import annotations

import re
import unicodedata
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .store import REFUND_DAYS, Store

POLICIES = {
    "shipping": "Giao tiêu chuẩn mất 3 đến 5 ngày làm việc. Phí giao 25.000 đồng, miễn phí cho đơn từ 500.000 đồng.",
    "returns": f"Được yêu cầu hoàn tiền trong {REFUND_DAYS} ngày kể từ khi nhận hàng. Đơn trên 1.000.000 đồng cần nhân viên duyệt.",
    "cancellation": "Chỉ hủy được đơn đang xử lý. Đơn đã giao cho đơn vị vận chuyển thì không hủy được.",
    "warranty": "Sản phẩm điện tử được bảo hành 12 tháng. Khách gửi ảnh lỗi và mã đơn cho bộ phận hỗ trợ.",
    "hours": "Nhân viên hỗ trợ làm việc từ 8:00 đến 17:00, thứ Hai đến thứ Sáu.",
}
ORDER_ID = re.compile(r"\bVN\d{4}\b", re.IGNORECASE | re.ASCII)


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NoArguments(Arguments):
    pass


class PolicyArguments(Arguments):
    topic: Literal["shipping", "returns", "cancellation", "warranty", "hours"]


class OrderArguments(Arguments):
    order_id: str = Field(pattern=r"^VN\d{4}$", description="Mã đơn khách đã nêu hoặc có trong kết quả list_orders")


class RefundArguments(OrderArguments):
    reason: str = Field(min_length=3, max_length=200, description="Lý do của khách")


class HandoffArguments(Arguments):
    summary: str = Field(min_length=3, max_length=300, description="Tóm tắt để nhân viên đọc")


class Tool(BaseModel):
    name: str
    description: str
    arguments: type[Arguments]
    writes: bool = False

    def schema_for_model(self) -> dict:
        return {"type": "function", "function": {"name": self.name, "description": self.description,
                                                 "parameters": self.arguments.model_json_schema()}}


TOOLS = {t.name: t for t in (
    Tool(name="get_policy", description="Đọc chính sách của cửa hàng.", arguments=PolicyArguments),
    Tool(name="list_orders", description="Liệt kê đơn của khách đang chat. Dùng khi khách không nêu mã đơn.", arguments=NoArguments),
    Tool(name="get_order", description="Xem chi tiết một đơn.", arguments=OrderArguments),
    Tool(name="cancel_order", description="Hủy đơn đang xử lý. Hệ thống sẽ tự hỏi khách xác nhận.", arguments=OrderArguments, writes=True),
    Tool(name="refund_order", description="Hoàn tiền đơn đã giao. Hệ thống sẽ tự hỏi khách xác nhận.", arguments=RefundArguments, writes=True),
    Tool(name="handoff", description="Chuyển cho nhân viên khi ngoài phạm vi hoặc khách yêu cầu gặp người.", arguments=HandoffArguments),
)}


def plain(text: str) -> str:
    text = unicodedata.normalize("NFD", text.lower().replace("đ", "d"))
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).split())


def public(order: dict) -> dict:
    return {k: order[k] for k in ("id", "item", "amount", "status", "delivered_on")}


def run(store: Store, customer: str, name: str, args: dict, key: str) -> dict:
    if name == "get_policy":
        return {"topic": args["topic"], "policy": POLICIES[args["topic"]]}
    if name == "list_orders":
        return {"orders": [public(o) for o in store.orders(customer)]}
    if name == "get_order":
        order = store.order(args["order_id"])
        return {"order": public(order)} if order else {"error": "Không tìm thấy đơn hàng."}
    if name == "cancel_order":
        return store.cancel(key, args["order_id"])
    if name == "refund_order":
        return store.refund(key, args["order_id"], args["reason"])
    if name == "handoff":
        return store.ticket(key, customer, "handoff", args["summary"])
    raise KeyError(name)
