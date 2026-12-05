"""機台甘特圖 API + 頁面（獨立服務，只讀 SQLite，與 chatbot / MCP 無關）。

資料來源：data/fab.db（由 tools/seed_fab_db.py 產生），以唯讀方式開啟。
"""

import os
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse

FAB_DB = os.getenv("FAB_DB", "data/fab.db")
FMT = "%Y-%m-%d %H:%M:%S"
MAX_HOURS = 12
UNIT_ORDER = ["LP1", "LP2", "LP3", "VTM_ROBOT", "PM1", "PM2", "PM3", "PM4"]

app = FastAPI(title="Fab Gantt API")


def q(sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    with sqlite3.connect(f"file:{FAB_DB}?mode=ro", uri=True) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(sql, params).fetchall()


def data_range() -> tuple[datetime, datetime]:
    meta = {r["key"]: r["value"] for r in q("SELECT key, value FROM meta")}
    return datetime.strptime(meta["data_start"], FMT), datetime.strptime(meta["data_end"], FMT)


@app.get("/health")
def health() -> dict:
    data_range()
    return {"ok": True}


@app.get("/api/tools")
def tools() -> dict:
    start, end = data_range()
    return {
        "tools": [dict(r) for r in q("SELECT tool_id, model FROM tools ORDER BY tool_id")],
        "data_start": start.strftime(FMT),
        "data_end": end.strftime(FMT),
        "max_hours": MAX_HOURS,
    }


@app.get("/api/gantt")
def gantt(
    tool_id: str,
    start: str | None = Query(None, description="YYYY-MM-DD HH:MM；省略則取資料結束時間往前 hours 小時"),
    hours: float = Query(2, gt=0, le=MAX_HOURS),
) -> dict:
    tid = tool_id.strip().upper()
    if not q("SELECT 1 FROM tools WHERE tool_id = ?", (tid,)):
        raise HTTPException(404, f"找不到機台 {tool_id}")
    d0, d1 = data_range()
    if start:
        try:
            s = datetime.strptime(start.strip(), "%Y-%m-%d %H:%M")
        except ValueError:
            raise HTTPException(422, "start 格式需為 YYYY-MM-DD HH:MM")
        e = s + timedelta(hours=hours)
    else:
        e = d1
        s = e - timedelta(hours=hours)
    if e <= d0 or s >= d1:
        raise HTTPException(422, f"超出資料範圍 {d0.strftime(FMT)} ~ {d1.strftime(FMT)}")
    s_txt, e_txt = s.strftime(FMT), e.strftime(FMT)
    rows = q(
        "SELECT unit, start, end, state, detail FROM unit_events "
        "WHERE tool_id = ? AND end > ? AND start < ? ORDER BY start",
        (tid, s_txt, e_txt),
    )
    units: dict[str, list] = {u: [] for u in UNIT_ORDER}
    for r in rows:
        units.setdefault(r["unit"], []).append([max(r["start"], s_txt), min(r["end"], e_txt), r["state"], r["detail"]])
    return {
        "tool_id": tid,
        "start": s_txt,
        "end": e_txt,
        "units": [{"id": u, "events": evs} for u, evs in units.items()],
    }


@app.get("/")
def index() -> FileResponse:
    return FileResponse(Path(__file__).parent / "static" / "index.html")
