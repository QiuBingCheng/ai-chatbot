"""標準答案（oracle）：直接用 SQL 讀 data/fab.db 獨立計算。

刻意不 import mcp-server 的任何程式 —— 工具若有 bug，標準答案才不會跟著錯。
每個函式回傳要檢查的內容：{"contain": [字串...], "numbers": [數字...]}
"""

import sqlite3
from datetime import datetime
from pathlib import Path

DB = Path(__file__).resolve().parent.parent.parent / "data" / "fab.db"
F = "%Y-%m-%d %H:%M:%S"
HIDDEN = {"WAIT_LOT", "WAIT_OP", "MICRO_IDLE", "WAC", "SEASONING", "QUAL", "PM_OVERRUN"}
STD_RUN_MIN = 45


# 回答可能用中文名稱描述，不一定寫代號；任一別名出現都算正確
ALIASES = {
    "WAIT_LOT": ["等貨", "沒有 Lot", "無貨"], "WAIT_OP": ["等人", "等操作", "搬運"], "MICRO_IDLE": ["零碎", "小停頓"],
    "WAC": ["自動清潔", "Waferless"], "SEASONING": ["調適", "Seasoning"], "QUAL": ["驗證", "Qual"],
    "PM_OVERRUN": ["PM 超時", "超時"], "SPEED_LOSS": ["速度損失", "變慢", "製程時間"],
}


def _conn() -> sqlite3.Connection:
    return sqlite3.connect(f"file:{DB}?mode=ro", uri=True)


def _t(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%d %H:%M")


def _minutes_by(table: str, key: str, tool_id: str, start: str, end: str, extra: str = "") -> dict[str, float]:
    s, e = _t(start), _t(end)
    out: dict[str, float] = {}
    with _conn() as c:
        for k, a, b in c.execute(
            f"SELECT {key}, start, end FROM {table} WHERE tool_id=? AND end>? AND start<? {extra}",
            (tool_id, s.strftime(F), e.strftime(F)),
        ):
            a, b = max(datetime.strptime(a, F), s), min(datetime.strptime(b, F), e)
            out[k] = out.get(k, 0) + (b - a).total_seconds() / 60
    return out


def utilization(tool_id: str, start: str, end: str) -> dict:
    m = _minutes_by("tool_events", "state", tool_id, start, end)
    pct = round(m.get("RUN", 0) / sum(m.values()) * 100, 1)
    return {"numbers": [pct]}


def top_hidden_loss(tool_id: str, start: str, end: str) -> dict:
    m = _minutes_by("tool_events", "reason", tool_id, start, end)
    loss = {r: v for r, v in m.items() if r in HIDDEN}
    # 速度損失：完整落在區間內的 RUN 批次，實際時間超過標準的部分
    with _conn() as c:
        rows = c.execute("SELECT start, end FROM tool_events WHERE tool_id=? AND state='RUN' AND start>=? AND end<=?",
                         (tool_id, _t(start).strftime(F), _t(end).strftime(F))).fetchall()
    extra = sum((datetime.strptime(b, F) - datetime.strptime(a, F)).total_seconds() / 60 for a, b in rows) - len(rows) * STD_RUN_MIN
    if extra > 0:
        loss["SPEED_LOSS"] = extra
    total = sum(m.values())
    reason, v = max(loss.items(), key=lambda kv: kv[1])
    return {"contain": [reason], "numbers": [round(v / total * 100, 1)]}


def busiest_pm(tool_id: str, start: str, end: str) -> dict:
    m = _minutes_by("unit_events", "unit", tool_id, start, end, "AND state='PROCESS'")
    pm = max((u for u in m if u.startswith("PM")), key=lambda u: m[u])
    total = (_t(end) - _t(start)).total_seconds() / 60
    return {"contain": [pm], "numbers": [round(m[pm] / total * 100, 1)]}


def lowest_utilization_tool(start: str, end: str) -> dict:
    with _conn() as c:
        tools = [r[0] for r in c.execute("SELECT tool_id FROM tools")]
    best = min(tools, key=lambda t: utilization(t, start, end)["numbers"][0])
    return {"contain": [best], "numbers": utilization(best, start, end)["numbers"]}


def highest_hidden_pct_tool(start: str, end: str) -> dict:
    with _conn() as c:
        tools = [r[0] for r in c.execute("SELECT tool_id FROM tools")]
    best = max(tools, key=lambda t: _hidden_pct(t, start, end))
    return {"contain": [best], "numbers": [_hidden_pct(best, start, end)]}


def _hidden_pct(tool_id: str, start: str, end: str) -> float:
    m = _minutes_by("tool_events", "reason", tool_id, start, end)
    with _conn() as c:
        rows = c.execute("SELECT start, end FROM tool_events WHERE tool_id=? AND state='RUN' AND start>=? AND end<=?",
                         (tool_id, _t(start).strftime(F), _t(end).strftime(F))).fetchall()
    extra = sum((datetime.strptime(b, F) - datetime.strptime(a, F)).total_seconds() / 60 for a, b in rows) - len(rows) * STD_RUN_MIN
    loss = sum(v for r, v in m.items() if r in HIDDEN) + max(extra, 0)
    return round(loss / sum(m.values()) * 100, 1)


def state_at(tool_id: str, at: str) -> dict:
    a = _t(at).strftime(F)
    with _conn() as c:
        state, reason = c.execute("SELECT state, reason FROM tool_events WHERE tool_id=? AND start<=? AND end>?", (tool_id, a, a)).fetchone()
    return {"contain": [state]}


ORACLES = {f.__name__: f for f in (utilization, top_hidden_loss, busiest_pm, lowest_utilization_tool, highest_hidden_pct_tool, state_at)}
