"""模擬 Lam Research 蝕刻機台的甘特圖資料（Tool Timeline）。

資料是假的，但「產能黑數」的形狀刻意埋進去，讓學習時可以對照答案：
每台機台有不同的 profile（見 PROFILES），答案整理在 docs/10-機台甘特圖模擬.md。
資料以固定亂數種子與固定終點（ANCHOR_END）產生，每次結果完全相同；
由 tools/seed_fab_db.py 寫入 SQLite（data/fab.db），MCP Server 與甘特圖都從資料庫讀。
"""

import random
from datetime import datetime, timedelta

DAYS = 7
STD_RUN_MIN = 45  # 每批 Lot 的標準製程時間（分鐘）

# 機台 → 說明
TOOLS: dict[str, str] = {
    "LAM-KIYO-01": "Lam Kiyo（導體蝕刻）",
    "LAM-KIYO-02": "Lam Kiyo（導體蝕刻）",
    "LAM-KIYO-03": "Lam Kiyo（導體蝕刻）",
    "LAM-FLEX-01": "Lam Flex（介電層蝕刻）",
    "LAM-FLEX-02": "Lam Flex（介電層蝕刻）",
    "LAM-FLEX-03": "Lam Flex（介電層蝕刻）",
}

# 每台機台的「性格」：決定它主要的黑數來源
PROFILES: dict[str, dict] = {
    # 基準：健康
    "LAM-KIYO-01": dict(wait_lot=0.06, wait_op=0.04, micro=0.10, slow=0.01, wac_every=5, pm_overrun=False),
    # 缺貨：常常等不到 Lot（WIP 供應 / 派工問題）
    "LAM-KIYO-02": dict(wait_lot=0.45, wait_op=0.05, micro=0.05, slow=0.01, wac_every=5, pm_overrun=False),
    # 等人 + 零碎小停頓
    "LAM-KIYO-03": dict(wait_lot=0.05, wait_op=0.30, micro=0.35, slow=0.02, wac_every=5, pm_overrun=False),
    # PM 超時 + 製程變慢（speed loss）
    "LAM-FLEX-01": dict(wait_lot=0.06, wait_op=0.04, micro=0.08, slow=0.18, wac_every=5, pm_overrun=True),
    # 腔體清潔（WAC）太頻繁
    "LAM-FLEX-02": dict(wait_lot=0.05, wait_op=0.04, micro=0.08, slow=0.02, wac_every=2, pm_overrun=False),
    # 真正的瓶頸：幾乎沒有空檔
    "LAM-FLEX-03": dict(wait_lot=0.01, wait_op=0.01, micro=0.03, slow=0.01, wac_every=6, pm_overrun=False),
}

# 狀態與原因。state 是粗分類，reason 是細分類。
# 黑數（Hidden Loss）= 看起來沒壞、卻沒在生產的時間，以及生產得比標準慢的時間。
HIDDEN_REASONS = {
    "WAIT_LOT": "等貨（機台空著，沒有 Lot 可跑）",
    "WAIT_OP": "等人 / 等搬運（有 Lot 但沒人上機）",
    "MICRO_IDLE": "零碎小停頓（< 15 分鐘的空檔）",
    "WAC": "腔體自動清潔（Waferless Auto Clean）",
    "SEASONING": "腔體調適（PM / 當機後的 Seasoning）",
    "QUAL": "資格驗證 / Monitor 片（非產品）",
    "PM_OVERRUN": "PM 超時（超過計畫時間的部分）",
    "SPEED_LOSS": "速度損失（實際製程時間 − 標準時間）",
}

RECIPES = {
    "KIYO": ["POLY_GATE_ETCH", "SPACER_ETCH", "STI_ETCH"],
    "FLEX": ["CONTACT_ETCH", "VIA_ETCH", "TRENCH_ETCH"],
}
PM_COUNT = 4
WAFERS_PER_LOT = 25
# 機台底下的單元（Unit）。PM = 製程腔體（Process Module）
UNITS = {
    "LP1": "Load Port 1", "LP2": "Load Port 2", "LP3": "Load Port 3",
    "VTM_ROBOT": "真空傳片手臂（VTM Robot）",
    **{f"PM{i}": f"製程腔體 PM{i}" for i in range(1, PM_COUNT + 1)},
}
PMS = [f"PM{i}" for i in range(1, PM_COUNT + 1)]

Event = dict  # tool_id, start, end, state, reason, lot_id, detail, ...


def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M")


def _generate(tool_id: str, idx: int, start: datetime, end: datetime) -> list[Event]:
    rng = random.Random(f"{tool_id}-v1")
    p = PROFILES[tool_id]
    events: list[Event] = []
    t = start
    lot_no = 0
    lots_since_wac = 0
    pm_at = start + timedelta(days=2 + idx % 3, hours=8)
    down_at = start + timedelta(days=rng.uniform(1, 6))
    pm_done = down_done = False

    def add(minutes: float, state: str, reason: str = "", lot: str = "", **extra) -> None:
        nonlocal t
        e = min(t + timedelta(minutes=minutes), end)
        if e > t:
            events.append(dict(tool_id=tool_id, start=t, end=e, state=state, reason=reason, lot_id=lot, **extra))
        t = e

    recipes = RECIPES[tool_id.split("-")[1]]
    slow_pm = f"PM{idx % 4 + 1}"  # 腔體匹配不佳的那個 PM（只在 slow 高的機台才明顯）

    while t < end:
        if not pm_done and t >= pm_at:
            pm_done = True
            add(240, "PM", "PLANNED_PM", detail="Planned PM：Wet clean / 更換耗材")
            if p["pm_overrun"]:
                add(rng.randint(90, 150), "PM", "PM_OVERRUN", detail="PM 超時：等零件 / Leak check 重做")
            add(rng.randint(40, 90), "ENGINEERING", "SEASONING", detail="PM 後 Seasoning（dummy wafer 調適）")
            continue
        if not down_done and t >= down_at:
            down_done = True
            ch = f"PM{rng.randint(1, 4)}"
            add(rng.randint(90, 300), "DOWN", rng.choice(["RF_GENERATOR_FAULT", "VACUUM_LEAK", "ESC_FAULT"]), chamber=ch,
                detail=f"{ch} 當機")
            add(rng.randint(30, 60), "ENGINEERING", "QUAL", chamber=ch, detail=f"{ch} 復機後 Monitor wafer 驗證（ER / Uniformity）")
            continue

        lot_no += 1
        lot = f"LOT{idx + 1}{lot_no:04d}"
        actual = STD_RUN_MIN * (1 + rng.uniform(0, 0.05) + p["slow"])
        recipe = recipes[(lot_no // 6) % len(recipes)]
        foup = f"FOUP_{chr(65 + lot_no % 26)}{lot_no % 100:02d}"
        add(actual, "RUN", "PRODUCTION", lot, recipe=recipe, foup=foup, lp=f"LP{lot_no % 3 + 1}",
            slow_pm=slow_pm if p["slow"] > 0.1 else "", detail=f"{lot} / {foup} / {recipe} / 25 wafers")
        lots_since_wac += 1

        if lots_since_wac >= p["wac_every"]:
            lots_since_wac = 0
            add(rng.randint(10, 15), "ENGINEERING", "WAC", detail="Waferless Auto Clean（O2/SF6 電漿清潔）")

        r = rng.random()
        if r < p["wait_lot"]:
            add(rng.randint(20, 120), "STANDBY", "WAIT_LOT", detail="AMHS 未派送下一個 FOUP（Starvation）")
        elif r < p["wait_lot"] + p["wait_op"]:
            add(rng.randint(15, 45), "STANDBY", "WAIT_OP", detail="FOUP 已到 Load Port，等待操作員確認 / 啟動")
        elif r < p["wait_lot"] + p["wait_op"] + p["micro"]:
            add(rng.randint(3, 12), "STANDBY", "MICRO_IDLE", detail="Lot 交換間隙 / 通訊 handshake 延遲")
    return events


def _expand(tool_id: str, tool_events: list[Event]) -> list[Event]:
    """把機台層級的事件展開成各單元（LP / VTM / PM）的事件，細到每片 wafer。
    單元時間軸只記錄「有明確狀態」的時段；沒有事件的空白處視為 IDLE。"""
    out: list[Event] = []

    def emit(unit: str, s: datetime, e: datetime, state: str, detail: str, lot: str = "", wafer: int = 0) -> None:
        if e > s:
            out.append(dict(tool_id=tool_id, unit=unit, start=s, end=e, state=state, detail=detail, lot_id=lot, wafer=wafer))

    def mins(t: datetime, m: float) -> datetime:
        return t + timedelta(minutes=m)

    for ev in tool_events:
        s, e, st, rs, lot = ev["start"], ev["end"], ev["state"], ev["reason"], ev["lot_id"]
        dur = (e - s).total_seconds() / 60
        ch = ev.get("chamber", "")
        if st == "RUN":
            lp = ev["lp"]
            if dur < 12:  # 被時間窗截斷的批次，只記 Load Port
                emit(lp, s, e, "FOUP_IN_PROCESS", f"{lot}（時間窗截斷）", lot)
                continue
            emit(lp, s, mins(s, 2), "SETUP_MAPPING", f"{ev['foup']} Load & Map", lot)
            emit(lp, mins(s, 2), mins(e, -2), "FOUP_IN_PROCESS", f"{lot} ({WAFERS_PER_LOT} wafers)", lot)
            emit(lp, mins(e, -2), e, "SETUP_MAPPING", f"{ev['foup']} Unload", lot)
            cycle = (dur - 4) / 7  # 25 片、4 個 PM 輪流 → 每個 PM 約 7 輪
            for k in range(WAFERS_PER_LOT):
                pm, slot = PMS[k % PM_COUNT], k // PM_COUNT
                ws = mins(s, 2 + slot * cycle + (k % PM_COUNT) * cycle / 4)
                busy = cycle * (0.95 if pm == ev["slow_pm"] else 0.7)
                tag = f"{lot} W{k + 1:02d}"
                emit("VTM_ROBOT", mins(ws, -0.5), ws, "TRANSFER_ACTIVE", f"{tag} → {pm}", lot, k + 1)
                emit(pm, ws, mins(ws, busy), "PROCESS", f"{tag} {ev['recipe']}", lot, k + 1)
        elif st == "STANDBY":
            emit("VTM_ROBOT", s, e, "IDLE_STARVATION" if rs == "WAIT_LOT" else "IDLE", ev["detail"])
            for pm in PMS:
                emit(pm, s, e, "IDLE", ev["detail"])
            if rs == "WAIT_LOT":
                emit("LP1", s, e, "WAIT_FOUP", ev["detail"])
            elif rs == "WAIT_OP":
                emit("LP1", s, e, "FOUP_WAIT_OP", ev["detail"])
        elif st == "ENGINEERING":
            for pm in PMS:
                if rs == "QUAL" and pm != ch:
                    emit(pm, s, e, "IDLE", "等待腔體驗證完成")
                else:
                    emit(pm, s, e, rs, ev["detail"])
            emit("VTM_ROBOT", s, e, "IDLE", ev["detail"])
        elif st == "PM":
            for pm in PMS:
                emit(pm, s, e, rs, ev["detail"])
            emit("VTM_ROBOT", s, e, "IDLE", "機台 PM 中")
        elif st == "DOWN":
            for pm in PMS:
                if pm == ch:
                    emit(pm, s, e, "DOWN", f"{rs}", )
                else:
                    emit(pm, s, e, "IDLE", f"Tool hold（{ch} 當機）")
            emit("VTM_ROBOT", s, e, "IDLE", f"Tool hold（{ch} 當機）")
    return out


# 固定的資料終點（台北時間）。資料是固定的歷史資料，不會隨重啟平移。
ANCHOR_END = datetime(2026, 12, 5, 0, 0)


def build(end: datetime | None = None) -> tuple[dict[str, list[Event]], dict[str, list[Event]], datetime, datetime]:
    """回傳 (機台層級事件, 單元層級事件, 資料起點, 資料終點)；時間皆為台北當地時間（不帶時區）。"""
    now = end or ANCHOR_END
    start = now - timedelta(days=DAYS)
    data = {tid: _generate(tid, i, start, now) for i, tid in enumerate(TOOLS)}
    units = {tid: _expand(tid, evs) for tid, evs in data.items()}
    return data, units, start, now


def _fmt_sec(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def to_str(ev: Event) -> dict:
    return {**ev, "start": _fmt(ev["start"]), "end": _fmt(ev["end"])}
