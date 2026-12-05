"""對話紀錄的 SQLite 儲存。

兩張表：
  conversations：一個對話一列（id 就是 session_id，加上標題與時間），用來做「對話列表」。
  messages：一則訊息一列（JSON，含角色、內容、工具呼叫），這樣 user / assistant / tool
            訊息都能原樣還原給模型。

注意：sqlite3 是同步的。這個專案的資料量很小，直接呼叫不會有感；
若要服務大量使用者，應改用 aiosqlite 或放到執行緒池。
"""

import json
import os
import sqlite3
from contextlib import contextmanager
from typing import Any, Iterator

DB_PATH = os.getenv("CHAT_DB", "chat.db")
TITLE_MAX = 30


def make_title(text: str) -> str:
    """用第一則使用者訊息當對話標題：壓縮空白、超過長度就截斷。"""
    t = " ".join(text.split())
    return t[:TITLE_MAX] + ("…" if len(t) > TITLE_MAX else "") or "（空白對話）"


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
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                id         TEXT PRIMARY KEY,
                title      TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        _backfill_conversations(conn)


def _backfill_conversations(conn: sqlite3.Connection) -> None:
    """遷移：為「已有訊息、但還沒有 conversations 列」的舊對話補上一列（標題取第一則 user 訊息）。"""
    orphans = conn.execute(
        """
        SELECT session_id, MIN(created_at), MAX(created_at) FROM messages
        WHERE session_id NOT IN (SELECT id FROM conversations)
        GROUP BY session_id
        """
    ).fetchall()
    for session_id, first_at, last_at in orphans:
        title = "（舊對話）"
        for (data,) in conn.execute("SELECT data FROM messages WHERE session_id = ? ORDER BY id", (session_id,)):
            m = json.loads(data)
            if m.get("role") == "user":
                title = make_title(m.get("content", ""))
                break
        conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (session_id, title, first_at, last_at),
        )


def save_messages(session_id: str, messages: list[dict[str, Any]]) -> None:
    if not messages:
        return
    rows = [(session_id, json.dumps(m, ensure_ascii=False, default=str)) for m in messages]
    with _db() as conn:
        conn.executemany("INSERT INTO messages (session_id, data) VALUES (?, ?)", rows)


def upsert_conversation(session_id: str, title: str) -> None:
    """第一次出現就建立（標題用第一則訊息）；之後只更新「最後更新時間」，標題不變。"""
    with _db() as conn:
        conn.execute(
            """
            INSERT INTO conversations (id, title) VALUES (?, ?)
            ON CONFLICT(id) DO UPDATE SET updated_at = CURRENT_TIMESTAMP
            """,
            (session_id, title),
        )


def list_conversations() -> list[dict[str, Any]]:
    with _db() as conn:
        cur = conn.execute("SELECT id, title, updated_at FROM conversations ORDER BY updated_at DESC, rowid DESC")
        return [{"id": r[0], "title": r[1], "updated_at": r[2]} for r in cur.fetchall()]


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


def delete_conversation(session_id: str) -> None:
    """刪除一個對話：訊息與對話列一起刪（同一個交易，要嘛都刪、要嘛都不刪）。"""
    with _db() as conn:
        conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM conversations WHERE id = ?", (session_id,))
