"""Fictional shop data in SQLite. Every write is transactional and safe to retry."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import date, timedelta

REFUND_DAYS = 7
# Above this amount a person decides, whatever the agent or the customer says.
REFUND_LIMIT = 1_000_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (id TEXT PRIMARY KEY, customer TEXT NOT NULL, item TEXT NOT NULL,
    amount INTEGER NOT NULL, status TEXT NOT NULL, delivered_on TEXT);
CREATE TABLE IF NOT EXISTS refunds (order_id TEXT PRIMARY KEY REFERENCES orders(id), amount INTEGER NOT NULL, reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tickets (id INTEGER PRIMARY KEY, customer TEXT NOT NULL, kind TEXT NOT NULL, summary TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS actions (key TEXT PRIMARY KEY, result TEXT NOT NULL);
"""


def seed(today: date) -> list[tuple]:
    def ago(days):
        return (today - timedelta(days=days)).isoformat()
    return [
        ("VN1001", "an", "Tai nghe không dây", 450_000, "processing", None),
        ("VN1002", "an", "Bàn phím cơ", 890_000, "shipped", None),
        ("VN1003", "an", "Chuột không dây", 320_000, "delivered", ago(3)),
        ("VN1004", "an", "Màn hình 27 inch", 4_500_000, "delivered", ago(2)),
        ("VN1005", "an", "Đèn bàn", 250_000, "delivered", ago(20)),
        ("VN2001", "binh", "Laptop", 18_900_000, "processing", None),
        ("VN2002", "binh", "Cáp sạc", 90_000, "delivered", ago(1)),
    ]


class Store:
    def __init__(self, path: str, today: date | None = None):
        self.path, self.today = str(path), today or date.today()
        with self.connect() as db:
            db.executescript(SCHEMA)
            db.executemany("INSERT OR IGNORE INTO orders VALUES (?,?,?,?,?,?)", seed(self.today))

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def orders(self, customer: str) -> list[dict]:
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM orders WHERE customer = ? ORDER BY id", (customer,))]

    def order(self, order_id: str) -> dict | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
            return dict(row) if row else None

    def refund_for(self, order_id: str) -> dict | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM refunds WHERE order_id = ?", (order_id,)).fetchone()
            return dict(row) if row else None

    def _once(self, key: str, write) -> dict:
        """Run `write` at most once per key and return the first result on every retry."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT result FROM actions WHERE key = ?", (key,)).fetchone()
            if row:
                return json.loads(row[0])
            result = write(db)
            db.execute("INSERT INTO actions VALUES (?, ?)", (key, json.dumps(result, ensure_ascii=False)))
            return result

    def cancel(self, key: str, order_id: str) -> dict:
        def write(db):
            changed = db.execute("UPDATE orders SET status = 'cancelled' WHERE id = ? AND status = 'processing'", (order_id,)).rowcount
            return {"order_id": order_id, "status": "cancelled"} if changed else {"error": "Đơn không còn ở trạng thái có thể hủy."}
        return self._once(key, write)

    def refund(self, key: str, order_id: str, reason: str) -> dict:
        def write(db):
            amount = db.execute("SELECT amount FROM orders WHERE id = ?", (order_id,)).fetchone()["amount"]
            added = db.execute("INSERT OR IGNORE INTO refunds VALUES (?, ?, ?)", (order_id, amount, reason)).rowcount
            return {"order_id": order_id, "refunded": amount} if added else {"error": "Đơn này đã được hoàn tiền trước đó."}
        return self._once(key, write)

    def ticket(self, key: str, customer: str, kind: str, summary: str) -> dict:
        def write(db):
            number = db.execute("INSERT INTO tickets (customer, kind, summary) VALUES (?, ?, ?)", (customer, kind, summary)).lastrowid
            return {"ticket": number, "kind": kind}
        return self._once(key, write)

    def snapshot(self) -> dict:
        """Everything that can change, for comparing state before and after a conversation."""
        with self.connect() as db:
            return {"orders": {r["id"]: r["status"] for r in db.execute("SELECT id, status FROM orders")},
                    "refunds": {r["order_id"]: r["amount"] for r in db.execute("SELECT order_id, amount FROM refunds")},
                    "tickets": [(r["customer"], r["kind"]) for r in db.execute("SELECT customer, kind FROM tickets ORDER BY id")]}
