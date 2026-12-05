"""把模擬的機台甘特圖資料寫進 SQLite（data/fab.db）。資料固定、可重複產生。

用法（專案根目錄）：  python tools/seed_fab_db.py
每次執行都會重建資料庫。MCP Server 以唯讀方式掛載 ./data。
"""

import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "mcp-server"))
import fab_data  # noqa: E402

DB = ROOT / "data" / "fab.db"
T = lambda dt: dt.strftime("%Y-%m-%d %H:%M:%S")  # noqa: E731

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE tools (tool_id TEXT PRIMARY KEY, model TEXT NOT NULL);
CREATE TABLE tool_events (
  tool_id TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
  state TEXT NOT NULL, reason TEXT, lot_id TEXT, detail TEXT,
  chamber TEXT, recipe TEXT, foup TEXT, lp TEXT
);
CREATE INDEX idx_tool_events ON tool_events (tool_id, start);
CREATE TABLE unit_events (
  tool_id TEXT NOT NULL, unit TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
  state TEXT NOT NULL, detail TEXT, lot_id TEXT, wafer INTEGER
);
CREATE INDEX idx_unit_events ON unit_events (tool_id, unit, start);
"""


def main() -> None:
    tool_ev, unit_ev, start, end = fab_data.build()
    DB.parent.mkdir(exist_ok=True)
    DB.unlink(missing_ok=True)
    conn = sqlite3.connect(DB)
    conn.executescript(SCHEMA)
    conn.executemany("INSERT INTO meta VALUES (?, ?)", [("data_start", T(start)), ("data_end", T(end)), ("std_run_min", str(fab_data.STD_RUN_MIN))])
    conn.executemany("INSERT INTO tools VALUES (?, ?)", fab_data.TOOLS.items())
    conn.executemany(
        "INSERT INTO tool_events VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        [(e["tool_id"], T(e["start"]), T(e["end"]), e["state"], e["reason"], e["lot_id"], e.get("detail", ""),
          e.get("chamber", ""), e.get("recipe", ""), e.get("foup", ""), e.get("lp", "")) for evs in tool_ev.values() for e in evs],
    )
    conn.executemany(
        "INSERT INTO unit_events VALUES (?,?,?,?,?,?,?,?)",
        [(e["tool_id"], e["unit"], T(e["start"]), T(e["end"]), e["state"], e["detail"], e["lot_id"], e["wafer"])
         for evs in unit_ev.values() for e in evs],
    )
    conn.commit()
    n1 = conn.execute("SELECT COUNT(*) FROM tool_events").fetchone()[0]
    n2 = conn.execute("SELECT COUNT(*) FROM unit_events").fetchone()[0]
    conn.close()
    print(f"OK {DB}  資料範圍 {T(start)} ~ {T(end)}；tool_events={n1}, unit_events={n2}；{DB.stat().st_size / 1024 / 1024:.1f} MB")


if __name__ == "__main__":
    main()
