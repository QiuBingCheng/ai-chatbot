import os
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from mcp.server.mcpserver import MCPServer

import fab_data

mcp = MCPServer("SimpleTools")

FAB_DB = os.getenv("FAB_DB", "data/fab.db")  # 由 tools/seed_fab_db.py 產生，容器內唯讀掛載


def _q(sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    with sqlite3.connect(f"file:{FAB_DB}?mode=ro", uri=True) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(sql, params).fetchall()


_meta = {r["key"]: r["value"] for r in _q("SELECT key, value FROM meta")}
DATA_START = datetime.strptime(_meta["data_start"], "%Y-%m-%d %H:%M:%S")
DATA_END = datetime.strptime(_meta["data_end"], "%Y-%m-%d %H:%M:%S")
STD_RUN_MIN = float(_meta["std_run_min"])
TOOL_IDS = [r["tool_id"] for r in _q("SELECT tool_id FROM tools ORDER BY tool_id")]


@mcp.tool()
def get_current_time(timezone: str = "Asia/Taipei") -> str:
    """取得指定時區的目前時間（預設 Asia/Taipei）。"""
    now = datetime.now(ZoneInfo(timezone))
    return now.strftime("%Y-%m-%d %H:%M:%S %Z")


@mcp.tool()
def get_price(item: str) -> int:
    """查詢商品的原價（元）。可查詢的商品：apple、orange、banana（英文名稱）。
    只要問題涉及某個商品的價格或折扣，而使用者沒有明確給出價格，就必須先呼叫此工具。"""
    prices = {"apple": 50, "orange": 30, "banana": 10}
    key = item.strip().lower()
    if key not in prices:
        raise ValueError(f"找不到商品「{item}」。可查詢的商品：{', '.join(prices)}")
    return prices[key]


@mcp.tool()
def calc_discount(price: float, discount_rate: float) -> float:
    """計算折扣後金額，例如 discount_rate=0.8 代表八折。
    price 必須是實際的商品原價：使用者提供的價格，或 get_price 查到的價格，不可自行假設。"""
    return round(price * discount_rate, 2)


# ───────── 半導體蝕刻機台（模擬資料，存在 SQLite）─────────
# 資料是固定的歷史資料：範圍請用 list_equipment 查，「最近 N 天」以資料結束時間往前算。

DT = "%Y-%m-%d %H:%M:%S"


def _parse(text: str, name: str) -> datetime:
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text.strip(), fmt)
        except ValueError:
            continue
    raise ValueError(f"{name}「{text}」格式錯誤，請用 YYYY-MM-DD HH:MM（台北時間）")


def _check_tool(tool_id: str) -> str:
    tid = tool_id.strip().upper()
    if tid not in TOOL_IDS:
        raise ValueError(f"找不到機台「{tool_id}」。可用機台：{', '.join(TOOL_IDS)}")
    return tid


def _window(start: str, end: str) -> tuple[datetime, datetime]:
    s, e = _parse(start, "start"), _parse(end, "end")
    if e <= s:
        raise ValueError("結束時間必須晚於開始時間")
    s, e = max(s, DATA_START), min(e, DATA_END)
    if e <= s:
        raise ValueError(f"超出資料範圍。資料範圍：{fab_data._fmt(DATA_START)} ~ {fab_data._fmt(DATA_END)}")
    return s, e


def _clip(tool_id: str, s: datetime, e: datetime) -> dict[tuple[str, str], float]:
    """把機台事件裁切到 [s, e]，回傳 {(state, reason): 分鐘}（由 SQL 計算）。"""
    rows = _q(
        """SELECT state, reason,
                  SUM((julianday(MIN(end, ?)) - julianday(MAX(start, ?))) * 1440.0) AS m
           FROM tool_events WHERE tool_id = ? AND end > ? AND start < ? GROUP BY state, reason""",
        (e.strftime(DT), s.strftime(DT), tool_id, s.strftime(DT), e.strftime(DT)),
    )
    return {(r["state"], r["reason"]): r["m"] for r in rows}


@mcp.tool()
def list_equipment() -> list[dict]:
    """列出所有蝕刻機台（機台代號、型號、單元）與資料涵蓋的時間範圍。
    機台資料是固定的歷史資料；使用者說「最近 N 天、昨天」時，請以這裡的 data_to 為基準往前算，不是現在時間。"""
    return [
        {"tool_id": tid, "model": fab_data.TOOLS[tid], "units": list(fab_data.UNITS),
         "data_from": fab_data._fmt(DATA_START), "data_to": fab_data._fmt(DATA_END)}
        for tid in TOOL_IDS
    ]


@mcp.tool()
def get_tool_status(tool_id: str, at_time: str = "") -> dict:
    """查詢某機台在某個時間點的狀態（RUN/STANDBY/ENGINEERING/PM/DOWN）、原因與正在跑的 Lot。
    at_time 格式 YYYY-MM-DD HH:MM（台北時間）；不填代表資料中最新的時間點。"""
    tid = _check_tool(tool_id)
    at = _parse(at_time, "at_time") if at_time.strip() else DATA_END - timedelta(minutes=1)
    rows = _q("SELECT * FROM tool_events WHERE tool_id = ? AND start <= ? AND end > ?", (tid, at.strftime(DT), at.strftime(DT)))
    if not rows:
        raise ValueError(f"{at_time} 沒有資料。資料範圍：{fab_data._fmt(DATA_START)} ~ {fab_data._fmt(DATA_END)}")
    r = dict(rows[0])
    r.pop("tool_id")
    return {"tool_id": tid, "at": fab_data._fmt(at), **{k: v for k, v in r.items() if v}}


@mcp.tool()
def get_state_breakdown(tool_id: str, start: str, end: str) -> dict:
    """【機台整體】計算某機台在時間區間內各狀態的時間佔比，以及稼動率。注意：這不是各腔體（PM）或 Load Port 的資料，問到 PM/腔體/LP/手臂請改用 get_unit_utilization 或 get_unit_timeline。
    稼動率（utilization = RUN 時間 / 總時間）。start、end 格式 YYYY-MM-DD HH:MM（台北時間）。稼動率與佔比都由此工具計算，不可自行心算。"""
    tid = _check_tool(tool_id)
    s, e = _window(start, end)
    minutes = _clip(tid, s, e)
    total = sum(minutes.values())
    by_state: dict[str, float] = defaultdict(float)
    for (state, _), m in minutes.items():
        by_state[state] += m
    return {
        "tool_id": tid,
        "window": f"{fab_data._fmt(s)} ~ {fab_data._fmt(e)}",
        "total_minutes": round(total),
        "utilization_pct": round(by_state.get("RUN", 0) / total * 100, 1),
        "by_state": {k: {"minutes": round(v), "pct": round(v / total * 100, 1)} for k, v in sorted(by_state.items())},
    }


def _hidden_loss(tid: str, s: datetime, e: datetime, minutes: dict[tuple[str, str], float]) -> dict[str, float]:
    """各黑數類別的分鐘數（含速度損失）。"""
    loss: dict[str, float] = {r: m for (_, r), m in minutes.items() if r in fab_data.HIDDEN_REASONS}
    # 速度損失：完整落在區間內的 RUN 批次，實際時間超過標準（STD_RUN_MIN）的部分
    row = _q(
        """SELECT COUNT(*) AS n, SUM((julianday(end) - julianday(start)) * 1440.0) AS actual
           FROM tool_events WHERE tool_id = ? AND state = 'RUN' AND start >= ? AND end <= ?""",
        (tid, s.strftime(DT), e.strftime(DT)),
    )[0]
    if row["n"] and row["actual"] > row["n"] * STD_RUN_MIN:
        loss["SPEED_LOSS"] = row["actual"] - row["n"] * STD_RUN_MIN
    return loss


@mcp.tool()
def find_hidden_loss(tool_id: str, start: str, end: str) -> dict:
    """找出某機台在時間區間內的「產能黑數」（Hidden Capacity Loss）：
    看起來沒當機、卻沒在生產的時間（等貨 WAIT_LOT、等人 WAIT_OP、零碎小停頓 MICRO_IDLE、
    腔體清潔 WAC、Seasoning、Qual、PM 超時 PM_OVERRUN），加上速度損失 SPEED_LOSS（實際製程時間比標準慢）。
    回傳各類別的分鐘數與佔總時間百分比，並由大到小排序。數字由工具計算，不可自行心算。"""
    tid = _check_tool(tool_id)
    s, e = _window(start, end)
    minutes = _clip(tid, s, e)
    total = sum(minutes.values())
    loss = _hidden_loss(tid, s, e, minutes)
    ranked = sorted(loss.items(), key=lambda kv: -kv[1])
    hidden_total = sum(loss.values())
    return {
        "tool_id": tid,
        "window": f"{fab_data._fmt(s)} ~ {fab_data._fmt(e)}",
        "total_minutes": round(total),
        "hidden_loss_minutes": round(hidden_total),
        "hidden_loss_pct": round(hidden_total / total * 100, 1),
        "items": [
            {"reason": r, "meaning": fab_data.HIDDEN_REASONS[r], "minutes": round(m), "pct": round(m / total * 100, 1)}
            for r, m in ranked
        ],
        "run_minutes": round(minutes.get(("RUN", "PRODUCTION"), 0)),
    }


@mcp.tool()
def compare_equipment(start: str, end: str) -> dict:
    """【問到「所有機台 / 全廠 / 哪一台最高、最低、最差」的比較題時用這個，一次回傳全部機台，不要逐台查】
    比較全部機台在時間區間內的稼動率、黑數佔比與最大黑數項目，並依稼動率由低到高排序。
    start、end 格式 YYYY-MM-DD HH:MM。數字由工具計算，不可自行心算。"""
    s, e = _window(start, end)
    rows = []
    for tid in TOOL_IDS:
        minutes = _clip(tid, s, e)
        total = sum(minutes.values())
        loss = _hidden_loss(tid, s, e, minutes)
        top = max(loss.items(), key=lambda kv: kv[1]) if loss else ("", 0.0)
        rows.append({
            "tool_id": tid,
            "utilization_pct": round(minutes.get(("RUN", "PRODUCTION"), 0) / total * 100, 1),
            "hidden_loss_pct": round(sum(loss.values()) / total * 100, 1),
            "top_hidden_loss": {"reason": top[0], "pct": round(top[1] / total * 100, 1)},
        })
    rows.sort(key=lambda r: r["utilization_pct"])
    return {"window": f"{fab_data._fmt(s)} ~ {fab_data._fmt(e)}", "sorted_by": "utilization_pct 由低到高", "tools": rows}


def _check_unit(unit: str) -> str:
    u = unit.strip().upper().replace(" ", "_")
    if u in ("VTM", "VTM_ROBOT", "ROBOT"):
        u = "VTM_ROBOT"
    if u not in fab_data.UNITS:
        raise ValueError(f"找不到單元「{unit}」。可用單元：{', '.join(fab_data.UNITS)}")
    return u


@mcp.tool()
def get_unit_timeline(tool_id: str, unit: str, start: str, end: str, max_events: int = 30) -> dict:
    """查詢機台底下某個單元（LP1~LP3 Load Port、VTM_ROBOT 傳片手臂、PM1~PM4 製程腔體）的甘特圖事件，
    每筆含起訖時間、狀態、細節（Lot / Wafer / Recipe）。沒有事件的空白時段代表該單元閒置（IDLE）。
    start、end 格式 YYYY-MM-DD HH:MM。區間內事件很多時只回傳前 max_events 筆，請用較短的區間。"""
    tid, u = _check_tool(tool_id), _check_unit(unit)
    s, e = _window(start, end)
    args = (tid, u, s.strftime(DT), e.strftime(DT))
    total = _q("SELECT COUNT(*) AS n FROM unit_events WHERE tool_id=? AND unit=? AND end > ? AND start < ?", (tid, u, args[2], args[3]))[0]["n"]
    rows = _q(
        "SELECT start, end, state, detail FROM unit_events WHERE tool_id=? AND unit=? AND end > ? AND start < ? ORDER BY start LIMIT ?",
        (tid, u, args[2], args[3], max(1, min(max_events, 100))),
    )
    return {"tool_id": tid, "unit": u, "total_events": total, "shown": len(rows), "events": [dict(r) for r in rows]}


@mcp.tool()
def get_unit_utilization(tool_id: str, start: str, end: str) -> dict:
    """【問到 PM1~PM4 腔體、Load Port、VTM 手臂、哪個腔體比較忙或偏慢時用這個】計算機台底下各單元在區間內的「忙碌率」：
    PM 為 PROCESS 時間佔比、LP 為 FOUP_IN_PROCESS 佔比、VTM 為 TRANSFER_ACTIVE 佔比，並列出各單元的非忙碌狀態時間。
    可用來比較 PM1~PM4 是否負載不均或有某個腔體偏慢。數字由工具計算，不可自行心算。"""
    tid = _check_tool(tool_id)
    s, e = _window(start, end)
    total = (e - s).total_seconds() / 60
    rows = _q(
        """SELECT unit, state, SUM((julianday(MIN(end, ?)) - julianday(MAX(start, ?))) * 1440.0) AS m
           FROM unit_events WHERE tool_id = ? AND end > ? AND start < ? GROUP BY unit, state""",
        (e.strftime(DT), s.strftime(DT), tid, s.strftime(DT), e.strftime(DT)),
    )
    busy_state = {"PROCESS", "FOUP_IN_PROCESS", "TRANSFER_ACTIVE"}
    acc: dict[str, dict[str, float]] = {u: {} for u in fab_data.UNITS}
    for r in rows:
        acc[r["unit"]][r["state"]] = r["m"]
    out = {}
    for u, states in acc.items():
        busy = sum(m for st, m in states.items() if st in busy_state)
        out[u] = {
            "busy_pct": round(busy / total * 100, 1),
            "other_states_min": {st: round(m) for st, m in sorted(states.items()) if st not in busy_state},
        }
    return {"tool_id": tid, "window": f"{fab_data._fmt(s)} ~ {fab_data._fmt(e)}", "units": out}


if __name__ == "__main__":
    # 監聽 0.0.0.0:8001，路徑為 /mcp
    mcp.run(transport="streamable-http", host="0.0.0.0", port=8001)
