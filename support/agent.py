"""The LangGraph workflow: plan, check, ask for confirmation, act, repeat."""
from __future__ import annotations

import hashlib
import json
import operator
import re
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from .guard import decide
from .planners import PlannerError, describe
from .store import Store
from .tools import ORDER_ID, run

MAX_STEPS = 8
APOLOGY = "Xin lỗi, tôi chưa xử lý được yêu cầu này nên đã chuyển cho nhân viên hỗ trợ."


class State(TypedDict, total=False):
    customer: str
    messages: Annotated[list[dict], operator.add]
    trace: Annotated[list[dict], operator.add]
    steps: int
    plan: dict
    decision: dict


def known_orders(messages: list[dict]) -> set[str]:
    """Ids typed by the customer or listed from their own account. Model text never counts."""
    ids = {i.upper() for m in messages if m["role"] == "user" for i in ORDER_ID.findall(m["text"])}
    return ids | {o["id"] for m in messages if m["role"] == "result" for o in m["data"].get("orders", [])}


def unsupported_facts(reply: str, messages: list[dict]) -> set[str]:
    """Order ids and numbers in a reply that no tool result or customer message contains."""
    pattern = re.compile(r"VN\d{4}|\d+(?:[.,:]\d+)*", re.IGNORECASE)

    def facts(text):
        return {re.sub(r"[.,]", "", f.upper()) for f in pattern.findall(text)}
    source = " ".join(m["text"] if m["role"] == "user" else json.dumps(m["data"], ensure_ascii=False)
                      for m in messages if m["role"] in ("user", "result"))
    # Dates arrive as 2026-12-13 and are usually written 13/12/2026, so compare the parts.
    allowed = facts(source) | {part.lstrip("0") for part in re.findall(r"\d+", source)}
    return {f for f in facts(reply) if f not in allowed and f.lstrip("0") not in allowed}


def build(store: Store, planner, checkpointer=None, guarded: bool = True):
    """guarded=False exists only so the benchmark can show what the rules prevent."""

    def plan(state: State):
        steps = state.get("steps", 0) + 1
        if steps > MAX_STEPS:
            return {"plan": {"give_up": "quá số bước cho phép"}, "steps": steps}
        try:
            step = planner(state["messages"])
        except PlannerError as error:
            return {"plan": {"give_up": str(error)}, "steps": steps}
        if "tool" in step:
            turn = len(state["messages"])
            raw = json.dumps([step["tool"], step["args"], turn], sort_keys=True, ensure_ascii=False)
            step = {**step, "id": f"call_{hashlib.sha256(raw.encode()).hexdigest()[:12]}"}
        return {"plan": step, "steps": steps}

    def check(state: State):
        step = state["plan"]
        decision = decide(store, state["customer"], known_orders(state["messages"]), step["tool"], step["args"])
        if not guarded and decision.verdict != "allow":
            decision = type(decision)("allow", "bỏ qua kiểm tra")
        return {"decision": {"verdict": decision.verdict, "reason": decision.reason},
                "trace": [{"tool": step["tool"], "args": step["args"], "verdict": decision.verdict, "reason": decision.reason}]}

    def confirm(state: State):
        """Pauses here until the customer answers; the checkpoint survives a restart."""
        approved = interrupt({"question": state["decision"]["reason"], "tool": state["plan"]["tool"], "args": state["plan"]["args"]})
        if approved is True:
            return Command(goto="act", update={"trace": [{"confirmation": True}]})
        return Command(goto="plan", update=_record(state["plan"], {"error": "Khách không xác nhận nên thao tác đã dừng."})
                       | {"trace": [{"confirmation": False}]})

    def act(state: State, config):
        step = state["plan"]
        key = f"{config['configurable']['thread_id']}:{step['id']}"
        if state["decision"]["verdict"] == "review":
            data = store.ticket(key, state["customer"], "refund_review", f"{state['decision']['reason']} Lý do: {step['args']['reason']}")
        else:
            # Rules are checked again: the order may have changed while the customer was deciding.
            again = decide(store, state["customer"], known_orders(state["messages"]), step["tool"], step["args"]) if guarded else None
            if again and again.verdict not in ("allow", "confirm"):
                data = {"error": again.reason}
            else:
                try:
                    data = run(store, state["customer"], step["tool"], step["args"], key)
                except (KeyError, TypeError):
                    data = {"error": "Không thực hiện được thao tác."}
        return _record(step, data)

    def refuse(state: State):
        return _record(state["plan"], {"error": state["decision"]["reason"]})

    def answer(state: State):
        reply, turn = state["plan"].get("reply", ""), _turn(state["messages"])
        results = [describe(m["data"]) for m in turn if m["role"] == "result"]
        invented = unsupported_facts(reply, state["messages"])
        if not reply or invented:
            reply = "\n".join(dict.fromkeys(results)) or "Bạn vui lòng cho biết mã đơn hàng và điều bạn cần hỗ trợ."
        return {"messages": [{"role": "assistant", "text": reply}], "steps": 0,
                "trace": [{"reply": "replaced" if invented else "ok", "invented": sorted(invented)}]}

    def give_up(state: State, config):
        key = f"{config['configurable']['thread_id']}:handoff:{len(state['messages'])}"
        store.ticket(key, state["customer"], "handoff", f"Agent dừng: {state['plan']['give_up']}")
        return {"messages": [{"role": "assistant", "text": APOLOGY}], "steps": 0, "trace": [{"gave_up": state["plan"]["give_up"]}]}

    def after_plan(state: State):
        return "give_up" if "give_up" in state["plan"] else "check" if "tool" in state["plan"] else "answer"

    def after_check(state: State):
        return {"allow": "act", "review": "act", "confirm": "confirm", "deny": "refuse"}[state["decision"]["verdict"]]

    graph = StateGraph(State)
    for node in (plan, check, confirm, act, refuse, answer, give_up):
        graph.add_node(node.__name__, node)
    graph.add_edge(START, "plan")
    graph.add_conditional_edges("plan", after_plan, ["check", "answer", "give_up"])
    graph.add_conditional_edges("check", after_check, ["act", "confirm", "refuse"])
    graph.add_edge("act", "plan")
    graph.add_edge("refuse", "plan")
    graph.add_edge("answer", END)
    graph.add_edge("give_up", END)
    return graph.compile(checkpointer=checkpointer)


def _record(step: dict, data: dict) -> dict:
    return {"messages": [{"role": "call", "id": step["id"], "tool": step["tool"], "args": step["args"]},
                         {"role": "result", "id": step["id"], "data": data}]}


def _turn(messages: list[dict]) -> list[dict]:
    start = max((i for i, m in enumerate(messages) if m["role"] == "user"), default=0)
    return messages[start:]


class Conversation:
    """One customer thread. The customer id comes from the login, never from message text."""

    def __init__(self, graph, customer: str, thread: str):
        self.graph, self.customer = graph, customer
        self.config = {"configurable": {"thread_id": f"{customer}:{thread}"}}

    def pending(self) -> dict | None:
        waiting = self.graph.get_state(self.config).interrupts
        return waiting[0].value if waiting else None

    def say(self, text: str) -> dict:
        if self.pending():
            raise ValueError("Cần trả lời yêu cầu xác nhận trước.")
        self.graph.invoke({"customer": self.customer, "steps": 0, "messages": [{"role": "user", "text": text}]}, self.config)
        return self.view()

    def confirm(self, approved: bool) -> dict:
        if not self.pending():
            raise ValueError("Không có thao tác nào đang chờ xác nhận.")
        self.graph.invoke(Command(resume=approved), self.config)
        return self.view()

    def view(self) -> dict:
        values, waiting = self.graph.get_state(self.config).values, self.pending()
        reply = None
        if not waiting:
            reply = next((m["text"] for m in reversed(values.get("messages", [])) if m["role"] == "assistant"), None)
        return {"reply": reply, "confirmation": waiting, "trace": values.get("trace", [])}
