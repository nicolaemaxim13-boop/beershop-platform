"""SQLite journal for events, orders and closed trades."""
from __future__ import annotations

import json
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, ts REAL, level TEXT, symbol TEXT, message TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY, ts REAL, symbol TEXT, side TEXT, qty REAL, price REAL,
    stop_loss REAL, take_profit REAL, ok INTEGER, broker_id TEXT, message TEXT, reason TEXT);
CREATE TABLE IF NOT EXISTS equity (ts REAL PRIMARY KEY, equity REAL);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
"""


class Journal:
    def __init__(self, path: str = ":memory:"):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            self.db.executescript(SCHEMA)

    def event(self, message: str, level: str = "info", symbol: str = "", data: dict | None = None) -> None:
        with self.lock:
            self.db.execute("INSERT INTO events(ts, level, symbol, message, data) VALUES (?,?,?,?,?)",
                            (time.time(), level, symbol, message, json.dumps(data or {}, default=str)))
            self.db.commit()

    def order(self, symbol, side, qty, price, sl, tp, ok, broker_id, message, reason) -> None:
        with self.lock:
            self.db.execute(
                "INSERT INTO orders(ts, symbol, side, qty, price, stop_loss, take_profit, ok, broker_id, message, reason)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (time.time(), symbol, side, qty, price, sl, tp, int(ok), broker_id, message, reason))
            self.db.commit()

    def equity(self, value: float) -> None:
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO equity(ts, equity) VALUES (?,?)", (time.time(), value))
            self.db.commit()

    def set(self, key: str, value) -> None:
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO kv(key, value) VALUES (?,?)", (key, json.dumps(value)))
            self.db.commit()

    def get(self, key: str, default=None):
        with self.lock:
            row = self.db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def _rows(self, sql: str, args=()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def events(self, limit: int = 100) -> list[dict]:
        return self._rows("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))

    def orders(self, limit: int = 100) -> list[dict]:
        return self._rows("SELECT * FROM orders ORDER BY id DESC LIMIT ?", (limit,))

    def equity_curve(self, limit: int = 2000) -> list[dict]:
        return list(reversed(self._rows("SELECT * FROM equity ORDER BY ts DESC LIMIT ?", (limit,))))
