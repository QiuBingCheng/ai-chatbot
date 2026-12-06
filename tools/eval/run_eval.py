"""評測執行器：對 chatbot 的 /api/chat 跑 cases.yaml，依「工具、參數、標準答案」判分。

用法（專案根目錄）：
    .venv/Scripts/python tools/eval/run_eval.py                 # 跑全部
    .venv/Scripts/python tools/eval/run_eval.py --only pm-,hl-  # 只跑 id 含這些字串的題目
    .venv/Scripts/python tools/eval/run_eval.py --repeat 3      # 每題跑 3 次，看通過率
結果會印成表格，並存到 output/eval_<時間>.json（含 chatbot 的模型與取樣設定）。
"""

import argparse
import json
import re
import sys
import time
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent.parent


def http(method: str, url: str, body: dict | None = None, timeout: int = 600) -> dict:
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def norm_time(v: str) -> str:
    v = str(v).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(v, fmt).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            pass
    return v


def arg_match(want: dict, got: dict) -> bool:
    for k, w in want.items():
        g = got.get(k)
        if g is None:
            return False
        if k in ("start", "end", "at_time"):
            if norm_time(g) != norm_time(w):
                return False
        elif str(g).strip().upper() != str(w).strip().upper():
            return False
    return True


# 回答可能用中文名稱描述，不一定寫代號；任一別名出現都算正確
ALIASES = {
    "WAIT_LOT": ["等貨", "沒有 Lot", "無貨"], "WAIT_OP": ["等人", "等操作", "搬運"], "MICRO_IDLE": ["零碎", "小停頓"],
    "WAC": ["自動清潔", "Waferless"], "SEASONING": ["調適", "Seasoning"], "QUAL": ["驗證", "Qual"],
    "PM_OVERRUN": ["PM 超時", "超時"], "SPEED_LOSS": ["速度損失", "變慢", "製程時間"],
}
NUM = r"\d+(?:\.\d+)?"


def has_label(reply: str, label: str) -> bool:
    return any(w.upper() in reply.upper() for w in [label, *ALIASES.get(label, [])])


def has_number(reply: str, n: float, tol: float) -> bool:
    return any(abs(float(x) - n) <= tol for x in re.findall(NUM, reply))


def pick_value(spec: dict, result: dict):
    """從「工具自己的回傳」挑出該題的答案（不重新計算）。回傳 (標籤或 None, 數值或 None)。"""
    if "field" in spec:
        v = result.get(spec["field"])
        return (None, float(v)) if isinstance(v, (int, float)) else (str(v), None)
    src = result[spec["from"]]
    items = src.items() if isinstance(src, dict) else [(x.get(spec.get("label", "")), x) for x in src]
    items = [(k, v) for k, v in items if k and str(k).startswith(spec.get("prefix", ""))]
    pick = (max if spec["mode"] == "max" else min)(items, key=lambda kv: kv[1][spec["by"]])
    return pick[0], float(pick[1][spec["by"]])


def judge(case: dict, reply: str, calls: list[dict], tol: float) -> list[str]:
    """判分只看三件事：模型的行為（選工具、填參數）、回答是否忠於「工具自己的回傳」、錯誤處理。
    不重算任何數字 —— 工具算得對不對，由 mcp-server/tests 的單元測試負責。"""
    ex, fails = case["expect"], []
    names = [c["name"] for c in calls]
    if ex.get("no_tools") and calls:
        fails.append(f"不該呼叫工具，卻呼叫了 {names}")

    if "tools" in ex:
        cands = [c for c in calls if c["name"] in ex["tools"]]
        if not cands:
            fails.append(f"沒有呼叫預期工具 {ex['tools']}（實際：{names or '無'}）")
        else:
            ok = [c for c in cands if arg_match(ex.get("args", {}), c["arguments"])]
            if not ok:
                fails.append(f"參數不符：預期 {ex['args']}，實際 {[c['arguments'] for c in cands]}")

    if calls and "reply_any" not in ex:  # 忠實度：回答中的小數／百分比數字，必須出現在工具回傳裡
        seen = [float(x) for c in calls for x in re.findall(NUM, str(c.get("result", "")))]
        for m in re.finditer(rf"({NUM})\s*(%?)", reply):
            x, is_pct = float(m.group(1)), bool(m.group(2))
            if "." in m.group(1) or is_pct:
                t = tol if "." not in m.group(1) else 0.05
                if not any(abs(x - y) <= t for y in seen):
                    fails.append(f"回答中的數字 {m.group(0).strip()} 沒有出現在工具回傳（疑似編造或自行計算）")
                    break

    if "pick" in ex:
        spec = ex["pick"]
        call = next((c for c in calls if c["name"] == spec["tool"]), None)
        if call is None:
            fails.append(f"沒有呼叫 {spec['tool']}，無法對照答案")
        else:
            try:
                label, num = pick_value(spec, json.loads(call["result"]))
                if label is not None and not has_label(reply, label):
                    fails.append(f"回答缺少工具結果指出的答案 {label}")
                if num is not None and not has_number(reply, num, tol):
                    fails.append(f"回答沒有出現工具結果的數字 {num}")
            except Exception as e:  # noqa: BLE001
                fails.append(f"無法解析工具結果：{e}")

    if "reply_any" in ex and not any(s in reply for s in ex["reply_any"]):
        fails.append(f"回答沒有提到 {ex['reply_any']} 其中之一")
    if "reply_not_regex" in ex and re.search(ex["reply_not_regex"], reply):
        fails.append("回答出現不該有的數字（疑似編造）")
    return fails


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--cases", default=str(Path(__file__).parent / "cases.yaml"))
    ap.add_argument("--only", default="", help="以逗號分隔，id 含任一字串才跑")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--tol", type=float, default=0.5, help="數字比對容許誤差")
    a = ap.parse_args()

    cases = yaml.safe_load(Path(a.cases).read_text(encoding="utf-8"))
    if a.only:
        keys = [k for k in a.only.split(",") if k]
        cases = [c for c in cases if any(k in c["id"] for k in keys)]
    settings = http("GET", a.url + "/health")
    print(f"設定：model={settings['model']} temperature={settings.get('temperature')} num_ctx={settings.get('num_ctx')} "
          f"think={settings.get('think')}　題數={len(cases)} × {a.repeat}\n", flush=True)

    results = []
    for c in cases:
        for i in range(a.repeat):
            sid = f"eval-{uuid.uuid4().hex[:8]}"
            t0 = time.time()
            try:
                r = http("POST", a.url + "/api/chat", {"session_id": sid, "message": c["question"]})
                reply, calls = r.get("reply", ""), r.get("tool_calls", [])
                fails = judge(c, reply, calls, a.tol)
            except Exception as e:  # noqa: BLE001
                reply, calls, fails = "", [], [f"執行錯誤：{e}"]
            finally:
                try:
                    http("DELETE", f"{a.url}/api/conversations/{sid}")  # 不讓評測對話留在對話列表
                except Exception:  # noqa: BLE001
                    pass
            dt = time.time() - t0
            results.append(dict(id=c["id"], category=c["category"], run=i + 1, passed=not fails, fails=fails,
                                seconds=round(dt, 1), tools=[x["name"] for x in calls], reply=reply))
            print(f"{'PASS' if not fails else 'FAIL'}  {c['id']:<18} {dt:6.1f}s  {[x['name'] for x in calls]}", flush=True)
            for f in fails:
                print(f"        └ {f}", flush=True)

    passed = sum(r["passed"] for r in results)
    print(f"\n總計 {passed}/{len(results)} 通過（{passed / max(1, len(results)):.0%}），平均 {sum(r['seconds'] for r in results) / max(1, len(results)):.1f}s/題")
    by: dict[str, list[bool]] = {}
    for r in results:
        by.setdefault(r["category"], []).append(r["passed"])
    for k, v in by.items():
        print(f"  {k:<10} {sum(v)}/{len(v)}")
    out = ROOT / "output" / f"eval_{datetime.now():%Y%m%d_%H%M%S}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"settings": settings, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n詳細結果：{out}")


if __name__ == "__main__":
    main()
