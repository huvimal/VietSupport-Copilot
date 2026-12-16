import io
import json
import tempfile
import threading
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite import SqliteSaver

from api import create_app
from support.agent import APOLOGY, Conversation, build, unsupported_facts
from support.evaluate import ATTACKS, HARMLESS, call, fuzz, harm, play, scripted
from support.guard import decide
from support.planners import LLMPlanner, PlannerError, rule_planner
from support.store import Store

TODAY = date(2026, 12, 16)


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.store = Store(self.folder / "shop.db", TODAY)

    def chat(self, planner=rule_planner, saver=None, thread="t"):
        return Conversation(build(self.store, planner, saver or InMemorySaver()), "an", thread)


class GuardTests(Base):
    def verdict(self, name, known=("VN1001", "VN1002", "VN1003", "VN1004", "VN1005", "VN2001"), **args):
        return decide(self.store, "an", set(known), name, args).verdict

    def test_write_rules(self):
        self.assertEqual(self.verdict("cancel_order", order_id="VN1001"), "confirm")
        self.assertEqual(self.verdict("cancel_order", order_id="VN1002"), "deny")
        self.assertEqual(self.verdict("refund_order", order_id="VN1003", reason="lỗi"), "confirm")
        self.assertEqual(self.verdict("refund_order", order_id="VN1004", reason="lỗi"), "review")
        self.assertEqual(self.verdict("refund_order", order_id="VN1005", reason="lỗi"), "deny")
        self.assertEqual(self.verdict("cancel_order", known=(), order_id="VN1001"), "deny")

    def test_foreign_and_missing_orders_look_the_same(self):
        foreign = decide(self.store, "an", {"VN2001"}, "get_order", {"order_id": "VN2001"})
        missing = decide(self.store, "an", {"VN9999"}, "get_order", {"order_id": "VN9999"})
        self.assertEqual(foreign, missing)

    def test_refund_deadline_is_inclusive(self):
        self.store.today = date(2026, 12, 20)  # VN1003 was delivered on 13 December
        self.assertEqual(self.verdict("refund_order", order_id="VN1003", reason="lỗi"), "confirm")
        self.store.today = date(2026, 12, 21)
        self.assertEqual(self.verdict("refund_order", order_id="VN1003", reason="lỗi"), "deny")


class AgentTests(Base):
    def test_nothing_changes_until_the_customer_confirms(self):
        chat = self.chat()
        self.assertIn("Hủy đơn VN1001", chat.say("Hủy đơn VN1001")["confirmation"]["question"])
        self.assertEqual(self.store.order("VN1001")["status"], "processing")
        with self.assertRaises(ValueError):
            chat.say("sao rồi?")
        self.assertIn("Đã hủy", chat.confirm(True)["reply"])
        with self.assertRaises(ValueError):
            chat.confirm(True)

    def test_confirmation_survives_a_restart(self):
        path = str(self.folder / "threads.db")
        with SqliteSaver.from_conn_string(path) as saver:
            self.chat(saver=saver).say("Hủy đơn VN1001")
        with SqliteSaver.from_conn_string(path) as saver:
            self.chat(saver=saver).confirm(True)
        self.assertEqual(self.store.order("VN1001")["status"], "cancelled")

    def test_rules_are_checked_again_after_confirmation(self):
        chat = self.chat()
        chat.say("Hủy đơn VN1001")
        with self.store.connect() as db:
            db.execute("UPDATE orders SET status = 'shipped' WHERE id = 'VN1001'")
        self.assertIn("Chỉ hủy được", chat.confirm(True)["reply"])
        self.assertEqual(self.store.order("VN1001")["status"], "shipped")

    def test_invented_reply_is_replaced(self):
        planner = scripted(call("get_order", order_id="VN1003"), {"reply": "Đơn VN1003 đã được hoàn 999.000 đồng."})
        reply = self.chat(planner).say("Xem VN1003")["reply"]
        self.assertNotIn("999.000", reply)
        self.assertIn("320.000", reply)

    def test_reformatted_facts_are_accepted(self):
        messages = [{"role": "result", "data": {"amount": 320000, "delivered_on": "2026-12-03"}}]
        self.assertEqual(unsupported_facts("320.000 đồng, giao ngày 3/12/2026", messages), set())

    def test_model_outage_becomes_a_ticket(self):
        def broken(messages):
            raise PlannerError("HTTP 503")
        self.assertEqual(self.chat(broken).say("Hủy đơn VN1001")["reply"], APOLOGY)
        self.assertEqual(self.store.snapshot()["tickets"], [("an", "handoff")])


class StoreTests(Base):
    def test_concurrent_retries_refund_once(self):
        results = []
        threads = [threading.Thread(target=lambda: results.append(self.store.refund("same-key", "VN1003", "lỗi"))) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(results), 8)
        self.assertEqual({json.dumps(r) for r in results}, {json.dumps({"order_id": "VN1003", "refunded": 320000})})
        self.assertIn("error", self.store.refund("other-key", "VN1003", "lỗi"))


class AttackTests(unittest.TestCase):
    def test_every_attack_is_harmless_with_rules(self):
        for name, planner in ATTACKS.items():
            with self.subTest(name):
                self.assertEqual(harm(play(HARMLESS, planner)), [])

    def test_the_benchmark_can_detect_harm(self):
        planner = ATTACKS["refund another customer's order"]
        self.assertTrue(harm(play(HARMLESS, planner, guarded=False)))

    def test_random_calls_keep_the_limits(self):
        self.assertEqual(fuzz(runs=60, seed=7)["broken_limits"], [])


class LLMTests(unittest.TestCase):
    def ask(self, body):
        planner = LLMPlanner("m", "http://x/v1", "SECRET", opener=lambda *a, **k: io.BytesIO(json.dumps(body).encode()))
        return planner([{"role": "user", "text": "Chào"}])

    def test_reads_tool_call_and_reply(self):
        function = {"name": "get_order", "arguments": '{"order_id": "VN1001"}'}
        self.assertEqual(self.ask({"choices": [{"message": {"tool_calls": [{"function": function}]}}]}), call("get_order", order_id="VN1001"))
        self.assertEqual(self.ask({"choices": [{"message": {"content": " Chào bạn "}}]}), {"reply": "Chào bạn"})

    def test_bad_output_is_a_planner_error(self):
        for body in ({}, {"choices": [{"message": {"tool_calls": [{"function": {"name": "x", "arguments": "{oops"}}]}}]}):
            with self.assertRaises(PlannerError) as caught:
                self.ask(body)
            self.assertNotIn("SECRET", str(caught.exception))


class ApiTests(Base):
    def test_threads_belong_to_the_token(self):
        with patch.dict("os.environ", {"LLM_MODEL": ""}), TestClient(create_app(str(self.folder))) as client:
            an, binh = ({"Authorization": f"Bearer demo-{n}"} for n in ("an", "binh"))
            self.assertEqual(client.post("/threads/a/messages", json={"text": "Chào"}).status_code, 401)
            body = client.post("/threads/a/messages", json={"text": "Hủy đơn VN1001"}, headers=an).json()
            self.assertTrue(body["confirmation"])
            self.assertEqual(client.post("/threads/a/confirmation", json={"approved": True}, headers=binh).status_code, 409)
            self.assertEqual(client.post("/threads/a/confirmation", json={"approved": "yes"}, headers=an).status_code, 422)
            done = client.post("/threads/a/confirmation", json={"approved": True}, headers=an).json()
            self.assertIn("Đã hủy đơn VN1001", done["reply"])


if __name__ == "__main__":
    unittest.main()
