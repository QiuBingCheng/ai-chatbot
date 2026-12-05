"""產生機台甘特圖（單一 HTML，Plotly.js（CDN 載入），Python 端不需安裝 plotly）。

用法（在專案根目錄）：
    python tools/gantt.py LAM-FLEX-01                      # 資料最新時間往前 2 小時
    python tools/gantt.py LAM-FLEX-01 "2026-12-03 09:00" --hours 4
輸出：output/gantt_<tool_id>.html
"""

import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "mcp-server"))
import fab_data  # noqa: E402

TEMPLATE = """<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<title>__TITLE__</title>
<script src="https://cdn.plot.ly/plotly-2.35.2.min.js" charset="utf-8"></script>
<style>body{font:13px system-ui,"Microsoft JhengHei",sans-serif;margin:12px;color:#222}
.sub{color:#666;margin:2px 0 8px}</style></head><body>
<div class="sub">__SUB__　（點圖例可隱藏/顯示狀態；框選可縮放，雙擊還原；空白處 = IDLE）</div>
<div id="g" style="width:100%;height:560px"></div>
<script>
const D=__DATA__;
const COLORS={PROCESS:"#2e7d32",FOUP_IN_PROCESS:"#66bb6a",TRANSFER_ACTIVE:"#1e88e5",SETUP_MAPPING:"#8e24aa",
 IDLE:"#cfd8dc",IDLE_STARVATION:"#ffb300",WAIT_FOUP:"#ffb300",FOUP_WAIT_OP:"#fb8c00",WAC:"#00acc1",SEASONING:"#6d4c41",
 QUAL:"#5c6bc0",PM:"#9e9e9e",PM_OVERRUN:"#e65100",DOWN:"#d32f2f"};
const by={};
D.units.forEach(u=>u.events.forEach(e=>{
  const s=e[0].replace(" ","T"),ms=new Date(e[1].replace(" ","T"))-new Date(s);
  const t=by[e[2]]=by[e[2]]||{type:"bar",orientation:"h",name:e[2],y:[],x:[],base:[],hovertext:[],textposition:"none",
    marker:{color:COLORS[e[2]]||"#999",line:{width:0.5,color:"#fff"}},hoverinfo:"text",hoverlabel:{align:"left"},showlegend:true};
  t.y.push(u.id);t.x.push(ms);t.base.push(s);
  t.hovertext.push(u.id+"<br>"+e[2]+"<br>"+e[0]+" ~ "+e[1].slice(11)+"<br>"+e[3]);
}));
Plotly.newPlot("g",Object.values(by),{
  title:{text:"__TITLE__",font:{size:16}},barmode:"overlay",bargap:0.25,
  xaxis:{type:"date",range:[D.start.replace(" ","T"),D.end.replace(" ","T")],gridcolor:"#e5e5e5"},
  yaxis:{categoryorder:"array",categoryarray:D.units.map(u=>u.id),autorange:"reversed"},
  margin:{l:90,r:20,t:50,b:40},legend:{orientation:"h",y:-0.12}},{responsive:true});
</script></body></html>"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("tool_id")
    ap.add_argument("start", nargs="?", help='開始時間 "YYYY-MM-DD HH:MM"；省略則取資料結束時間往前')
    ap.add_argument("--hours", type=float, default=2)
    a = ap.parse_args()

    import sqlite3

    db = ROOT / "data" / "fab.db"
    if not db.exists():
        sys.exit("找不到 data/fab.db，請先執行：python tools/seed_fab_db.py")
    conn = sqlite3.connect(db)
    tid = a.tool_id.upper()
    if tid not in fab_data.TOOLS:
        sys.exit(f"找不到機台 {tid}，可用：{', '.join(fab_data.TOOLS)}")
    F = "%Y-%m-%d %H:%M:%S"
    data_end = datetime.strptime(conn.execute("SELECT value FROM meta WHERE key='data_end'").fetchone()[0], F)
    if a.start:
        start = datetime.strptime(a.start, "%Y-%m-%d %H:%M")
        end = start + timedelta(hours=a.hours)
    else:
        end = data_end
        start = end - timedelta(hours=a.hours)

    rows = []
    for uid in fab_data.UNITS:
        evs = [
            [max(s_, start.strftime(F)), min(e_, end.strftime(F)), st, d]
            for s_, e_, st, d in conn.execute(
                "SELECT start, end, state, detail FROM unit_events WHERE tool_id=? AND unit=? AND end > ? AND start < ? ORDER BY start",
                (tid, uid, start.strftime(F), end.strftime(F)),
            )
        ]
        rows.append({"id": uid, "events": evs})
    data = {"start": start.strftime(F), "end": end.strftime(F), "units": rows}
    title = f"{tid} 甘特圖（{fab_data.TOOLS[tid]}）"
    sub = f"{data['start']} ~ {data['end']}（台北時間，模擬資料）"
    html = TEMPLATE.replace("__DATA__", json.dumps(data, ensure_ascii=False)).replace("__TITLE__", title).replace("__SUB__", sub)
    out = ROOT / "output" / f"gantt_{tid}.html"
    out.parent.mkdir(exist_ok=True)
    out.write_text(html, encoding="utf-8")
    print(f"已輸出 {out}（{out.stat().st_size / 1024:.0f} KB，{sum(len(r['events']) for r in rows)} 筆事件）")


if __name__ == "__main__":
    main()
