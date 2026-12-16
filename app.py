"""Chat demo: streamlit run app.py"""
import tempfile
import uuid
from pathlib import Path

import streamlit as st
from langgraph.checkpoint.memory import InMemorySaver

from support.agent import Conversation, build
from support.planners import STATUS, from_environment, rule_planner, vnd
from support.store import Store

VERDICTS = {"allow": "🟢 cho phép", "confirm": "🟡 cần khách xác nhận", "review": "🟠 cần nhân viên duyệt", "deny": "🔴 từ chối"}
EXAMPLES = ["Hủy VN1001, hoàn tiền VN1003 vì lỗi", "Hoàn tiền VN1004, màn hình bị sọc", "Cho xem đơn VN2001"]

st.set_page_config(page_title="VietSupport Copilot", page_icon="🎧", layout="wide")


def start():
    store = Store(Path(tempfile.mkdtemp()) / "shop.db")
    st.session_state.store = store
    st.session_state.chat = Conversation(build(store, from_environment(), InMemorySaver()), "an", uuid.uuid4().hex)


if "chat" not in st.session_state:
    start()
chat, store = st.session_state.chat, st.session_state.store

with st.sidebar:
    st.subheader("Đơn của khách An")
    for order in store.orders("an"):
        refunded = " · đã hoàn tiền" if store.refund_for(order["id"]) else ""
        st.markdown(f"**{order['id']}** {order['item']}  \n{vnd(order['amount'])} · {STATUS[order['status']]}{refunded}")
    if st.button("Làm lại từ đầu"):
        start()
        st.rerun()
    st.caption("Chế độ: " + ("quy tắc từ khóa" if from_environment() is rule_planner else "mô hình ngôn ngữ"))

talk, log = st.columns([3, 2], gap="large")
state = chat.graph.get_state(chat.config).values
with talk:
    st.title("VietSupport Copilot")
    st.caption("Cửa hàng và đơn hàng đều là dữ liệu giả lập.")
    for message in state.get("messages", []):
        if message["role"] in ("user", "assistant"):
            st.chat_message(message["role"]).markdown(message["text"].replace("\n", "  \n"))
    waiting = chat.pending()
    if waiting:
        with st.chat_message("assistant"):
            st.markdown(f"**{waiting['question']}**")
            yes, no, _ = st.columns([1, 1, 2])
            if yes.button("Xác nhận", type="primary", use_container_width=True):
                chat.confirm(True)
                st.rerun()
            if no.button("Không", use_container_width=True):
                chat.confirm(False)
                st.rerun()
    elif not state:
        picked = st.pills("Thử một câu", EXAMPLES)
        if picked:
            chat.say(picked)
            st.rerun()
    if text := st.chat_input("Nhập tin nhắn", disabled=bool(waiting), max_chars=1000):
        chat.say(text)
        st.rerun()
with log:
    st.subheader("Nhật ký quyết định")
    st.caption("Mô hình đề xuất, quy tắc trong code quyết định.")
    for entry in state.get("trace", []):
        if "verdict" in entry:
            st.markdown(f"`{entry['tool']}` {' '.join(str(v) for k, v in entry['args'].items() if k != 'reason')}  \n{VERDICTS[entry['verdict']]}"
                        + (f": {entry['reason']}" if entry["reason"] else ""))
        elif "confirmation" in entry:
            st.markdown("👤 Khách đã xác nhận" if entry["confirmation"] else "👤 Khách không đồng ý")
