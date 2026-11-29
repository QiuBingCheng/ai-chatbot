"""對話紀錄的 SQLite 儲存。

每則訊息存成一列：訊息本身是 JSON（含角色、內容、工具呼叫），
這樣不論是 user / assistant / tool 訊息，都能原樣還原給模型。

注意：sqlite3 是同步的。這個專案的資料量很小，直接呼叫不會有感；
若要服務大量使用者，應改用 aiosqlite 或放到執行緒池。
"""

import json
import os
import sqlite3
from contextlib import contextmanager
from typing import Any, Iterator

DB_PATH = os.getenv("CHAT_DB", "chat.db")


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(DB_PATH)
    try:
        yield conn
        conn.commit()  # 沒出錯才提交；出錯會直接跳到 finally，變更不會寫入
    finally:
        conn.close()


def init() -> None:
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    with _db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                data       TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_session ON messages (session_id, id)")


def save_messages(session_id: str, messages: list[dict[str, Any]]) -> None:
    if not messages:
        return
    rows = [(session_id, json.dumps(m, ensure_ascii=False, default=str)) for m in messages]
    with _db() as conn:
        conn.executemany("INSERT INTO messages (session_id, data) VALUES (?, ?)", rows)


def load_all(session_id: str) -> list[dict[str, Any]]:
    with _db() as conn:
        cur = conn.execute("SELECT data FROM messages WHERE session_id = ? ORDER BY id", (session_id,))
        return [json.loads(r[0]) for r in cur.fetchall()]


def load_recent(session_id: str, limit: int) -> list[dict[str, Any]]:
    with _db() as conn:
        cur = conn.execute(
            "SELECT data FROM messages WHERE session_id = ? ORDER BY id DESC LIMIT ?",
            (session_id, limit),
        )
        return [json.loads(r[0]) for r in reversed(cur.fetchall())]


def clear(session_id: str) -> None:
    with _db() as conn:
        conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
