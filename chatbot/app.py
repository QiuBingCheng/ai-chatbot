"""Chat 服務：FastAPI + Ollama（function calling）+ Streamable HTTP MCP Client。

流程：
  使用者訊息 -> Ollama（附上 MCP 工具定義）
    -> 若模型要求呼叫工具：透過 MCP 執行，結果回填給模型，重複直到模型給出最終答案
"""

import asyncio
import json
import logging
import os
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from mcp import Client
from ollama import AsyncClient, Message
from pydantic import BaseModel

import db

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("chatbot")

OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:3b")
MCP_SERVER_URL = os.getenv("MCP_SERVER_URL", "http://localhost:8001/mcp")
# 推論用的 CPU 執行緒數；0 = 交給 Ollama 自動決定。
# 在混合架構 CPU（效能核 + 效率核）上，自動值（用滿所有核心）實測慢了約 100 倍。
OLLAMA_NUM_THREAD = int(os.getenv("OLLAMA_NUM_THREAD", "0"))
# 取樣溫度：0 = 每次選機率最高的 token，結果穩定、可重現（工具呼叫建議用低溫）。
OLLAMA_TEMPERATURE = float(os.getenv("OLLAMA_TEMPERATURE", "0"))
# Qwen3 這類模型會先「思考」再回答，會明顯變慢；預設關閉，要開設 OLLAMA_THINK=1
OLLAMA_THINK = os.getenv("OLLAMA_THINK", "0") == "1"
# context 長度（token）。system prompt + 工具定義就約 3000 token，4096 太緊，預設 8192
OLLAMA_NUM_CTX = int(os.getenv("OLLAMA_NUM_CTX", "8192"))

MAX_TOOL_ROUNDS = 5  # 單次提問最多往返呼叫工具的次數，避免無限迴圈
MAX_HISTORY = 40  # 每個 session 保留的訊息數上限
SYSTEM_PROMPT = (
    "你是一個樂於助人的助理，預設使用繁體中文回答。"
    "當問題需要即時資訊或計算（例如目前時間、折扣金額）時，請使用提供的工具，"
    "不要自行猜測。缺少的數值（例如商品價格）絕對不可以假設或編造，必須先用工具查詢，"
    "再把查到的結果用在下一個工具上。一個問題需要多個步驟時，請依序呼叫工具。"
    "重要：若後一個工具需要用到前一個工具的結果，每次回覆只能呼叫「一個」工具："
    "先呼叫前一個，等看到結果之後，下一次回覆才呼叫後一個。"
    "絕對不要在同一次回覆中同時呼叫有先後依賴的工具。"
    "你也能查詢半導體蝕刻機台（LAM-KIYO-01~03、LAM-FLEX-01~03）的甘特圖資料："
    "稼動率、狀態佔比、產能黑數都必須呼叫機台工具取得，不可自行心算或編造。"
    "機台整體問題用 get_state_breakdown / find_hidden_loss；問到 PM 腔體、Load Port、傳片手臂或某單元的細節時，"
    "用 get_unit_utilization（各單元忙碌率）或 get_unit_timeline（單元的甘特事件）。"
    "機台資料是固定的歷史資料。使用者說「最近 N 天、昨天、現在」等相對時間時，必須先呼叫 list_equipment，"
    "以它回傳的 data_to 當作「現在」往前換算出 YYYY-MM-DD HH:MM 的 start 與 end，絕對不可自己猜日期，也不要用 get_current_time。"
    "非機台問題（例如一般的目前時間）才用 get_current_time。"
    "要比較多台或全部機台（最高、最低、哪一台）時，用 compare_equipment 一次取得，不要逐台呼叫。"
    "工具回傳錯誤（例如找不到機台、超出資料範圍）時，直接用白話向使用者說明原因與可用的範圍，不要用相同的參數重試，也不要編造數字。"
    "取得工具結果後，用自然語言簡潔地回覆使用者。"
)


class State:
    ollama: AsyncClient
    mcp: Client
    tools: list[dict[str, Any]]  # Ollama tool 格式
    sessions: dict[str, list[Any]]


state = State()
state.sessions = {}
chat_lock = asyncio.Lock()  # 序列化對 MCP session 的存取，保持範例簡單


def to_ollama_tool(tool: Any) -> dict[str, Any]:
    """MCP Tool -> Ollama/OpenAI 風格的 function tool 定義。"""
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description or "",
            "parameters": tool.input_schema,
        },
    }


def to_dict(msg: Any) -> dict[str, Any]:
    """歷史裡的訊息可能是 dict，也可能是 ollama 的 Message 物件；統一轉成可存成 JSON 的 dict。"""
    return msg if isinstance(msg, dict) else msg.model_dump(exclude_none=True)


def trim_history(history: list[Any]) -> None:
    """只保留最近 MAX_HISTORY 則，且開頭必須是 user 訊息（避免以孤立的 tool 訊息開頭）。"""
    del history[:-MAX_HISTORY]
    while history and not (isinstance(history[0], dict) and history[0].get("role") == "user"):
        history.pop(0)


def get_history(session_id: str) -> list[Any]:
    """取得 session 的記憶體歷史；伺服器重啟後第一次用到時，從資料庫載回最近的訊息。"""
    if session_id not in state.sessions:
        restored = db.load_recent(session_id, MAX_HISTORY)
        trim_history(restored)
        state.sessions[session_id] = restored
        if restored:
            log.info("[%s] 從資料庫還原 %d 則訊息", session_id, len(restored))
    return state.sessions[session_id]


def to_display(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把原始訊息整理成前端要顯示的項目：user / bot / tool（工具結果併回對應的呼叫）。"""
    out: list[dict[str, Any]] = []
    waiting: list[dict[str, Any]] = []  # 已顯示、還在等結果的工具呼叫（依序對應）
    for m in messages:
        role = m.get("role")
        if role == "user":
            out.append({"type": "user", "text": m.get("content", "")})
        elif role == "assistant":
            if (m.get("content") or "").strip():
                out.append({"type": "bot", "text": m["content"]})
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function", {})
                item = {"type": "tool", "name": fn.get("name"), "arguments": fn.get("arguments", {}), "result": ""}
                out.append(item)
                waiting.append(item)
        elif role == "tool" and waiting:
            waiting.pop(0)["result"] = m.get("content", "")
    return out


def extract_text_tool_calls(content: str) -> list[Any]:
    """備援：模型有時會把工具呼叫當成「文字」輸出（例如開頭的 <tool_call> 標記壞掉，
    Ollama 就認不出來，原樣當成回答）。這裡從文字中找出 JSON 並還原成真正的工具呼叫。

    只接受「名稱是已註冊的工具」且「arguments 是物件」的 JSON，避免把一般回答
    （例如使用者要求列出 JSON 範例）誤判成工具呼叫。
    """
    known = {t["function"]["name"] for t in state.tools}
    decoder = json.JSONDecoder()
    found: list[Any] = []
    i = content.find("{")
    while i != -1:
        try:
            obj, end = decoder.raw_decode(content, i)
        except json.JSONDecodeError:
            i = content.find("{", i + 1)
            continue
        if isinstance(obj, dict) and obj.get("name") in known and isinstance(obj.get("arguments"), dict):
            found.append(Message.ToolCall(function=Message.ToolCall.Function(name=obj["name"], arguments=obj["arguments"])))
            i = content.find("{", end)
        else:
            i = content.find("{", i + 1)
    return found


def result_to_text(result: Any) -> str:
    """把 MCP CallToolResult 轉成給 LLM 讀的純文字。"""
    parts = [c.text for c in result.content if getattr(c, "type", None) == "text"]
    if not parts and result.structured_content is not None:
        parts = [json.dumps(result.structured_content, ensure_ascii=False)]
    text = "\n".join(parts) or "(no output)"
    return f"[ERROR] {text}" if result.is_error else text


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    log.info("對話資料庫: %s", db.DB_PATH)
    async with AsyncExitStack() as stack:
        state.ollama = AsyncClient(host=OLLAMA_HOST)

        # MCP server 可能剛啟動，重試幾次
        for attempt in range(1, 11):
            try:
                state.mcp = await stack.enter_async_context(Client(MCP_SERVER_URL))
                break
            except Exception as e:  # noqa: BLE001
                log.warning("連線 MCP server 失敗 (%d/10): %s", attempt, e)
                if attempt == 10:
                    raise
                await asyncio.sleep(2)

        listed = await state.mcp.list_tools()
        state.tools = [to_ollama_tool(t) for t in listed.tools]
        log.info("已載入 MCP 工具: %s", [t["function"]["name"] for t in state.tools])
        yield


app = FastAPI(title="Ollama + MCP Chat", lifespan=lifespan)


class ChatRequest(BaseModel):
    session_id: str
    message: str


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "ok": True,
        "model": OLLAMA_MODEL,
        "temperature": OLLAMA_TEMPERATURE,
        "num_ctx": OLLAMA_NUM_CTX,
        "think": OLLAMA_THINK,
        "tools": [t["function"]["name"] for t in state.tools],
    }


async def run_agent(session_id: str, message: str) -> AsyncIterator[dict[str, Any]]:
    """Agent 迴圈，邊執行邊產生事件（token / tool_call / tool_result / done）。

    事件：
      {"type": "status", "round": 1}                        開始第幾輪問模型（尚無內容可顯示）
      {"type": "token", "text": "..."}                      模型輸出的一小段文字
      {"type": "discard"}                                   丟棄本輪已送出的文字（它其實是壞掉的工具呼叫）
      {"type": "tool_call", "name": ..., "arguments": {}}   模型要求呼叫工具
      {"type": "tool_result", "name": ..., "result": "..."} 工具執行結果
      {"type": "done"}                                      全部完成
    """
    history = get_history(session_id)
    log.info("[%s] ===== 新提問: %s", session_id, message)
    base = len(history)  # 失敗或中斷時，回復到這個長度
    history.append({"role": "user", "content": message})
    ok = False

    async with chat_lock:
        try:
            for round_no in range(1, MAX_TOOL_ROUNDS + 2):
                content = ""
                tool_calls: list[Any] = []
                yield {"type": "status", "round": round_no}

                # stream=True：Ollama 會一小塊一小塊回傳，而不是等整段完成
                stream = await state.ollama.chat(
                    model=OLLAMA_MODEL,
                    messages=[{"role": "system", "content": SYSTEM_PROMPT}, *history],
                    tools=state.tools,
                    stream=True,
                    think=OLLAMA_THINK,
                    options={
                        "temperature": OLLAMA_TEMPERATURE,
                        "num_ctx": OLLAMA_NUM_CTX,
                        **({"num_thread": OLLAMA_NUM_THREAD} if OLLAMA_NUM_THREAD > 0 else {}),
                    },
                )
                async for chunk in stream:
                    if chunk.get("done"):  # 最後一塊帶有 token 統計
                        log.info(
                            "[%s] 第 %d 輪 token：輸入 %s、輸出 %s、模型耗時 %.1fs",
                            session_id, round_no, chunk.get("prompt_eval_count"), chunk.get("eval_count"),
                            (chunk.get("total_duration") or 0) / 1e9,
                        )
                    part = chunk.message
                    if part.content:
                        content += part.content
                        yield {"type": "token", "text": part.content}
                    if part.tool_calls:  # 工具呼叫通常在某一塊裡一次給齊
                        tool_calls.extend(part.tool_calls)

                # 備援：沒有正式的工具呼叫，但文字其實是一段工具呼叫 JSON -> 還原它
                if not tool_calls and content:
                    recovered = extract_text_tool_calls(content)
                    if recovered:
                        log.warning(
                            "[%s] 第%d輪：模型把工具呼叫當成文字輸出，已還原 %d 個。原文: %r",
                            session_id, round_no, len(recovered), content,
                        )
                        tool_calls = recovered
                        content = ""  # 丟掉那段亂碼，不存進歷史，免得之後的對話被它污染
                        yield {"type": "discard"}  # 通知前端移除剛才已顯示的那段文字

                history.append(Message(role="assistant", content=content, tool_calls=tool_calls or None))

                # 每一輪的實際結果：這一輪模型要求了幾個工具、文字多長。
                # 同一輪的多個工具，其參數都是在「執行任何一個之前」就決定好的，
                # 所以後者無法使用前者的結果（有依賴關係時這就是常見的失敗原因）。
                names = [c.function.name for c in tool_calls]
                log.info(
                    "[%s] 第%d輪結束: 要求 %d 個工具 %s%s, 文字 %d 字",
                    session_id, round_no, len(names), names,
                    "（同一輪多個，參數互相看不到結果）" if len(names) > 1 else "",
                    len(content),
                )

                if not tool_calls:  # 模型沒要工具 -> 這就是最終答案
                    break

                for call in tool_calls:
                    name = call.function.name
                    args = dict(call.function.arguments or {})
                    yield {"type": "tool_call", "name": name, "arguments": args}
                    log.info("即將委託 MCP server 執行: %s(%s)", name, args)
                    try:
                        result = await state.mcp.call_tool(name, args)
                        output = result_to_text(result)
                    except Exception as e:  # noqa: BLE001
                        output = f"[ERROR] {e}"
                    log.info("tool %s(%s) -> %s", name, args, output)
                    yield {"type": "tool_result", "name": name, "result": output}
                    history.append({"role": "tool", "tool_name": name, "content": output})
            else:
                notice = "（工具呼叫次數過多，已中止。）"
                history.append({"role": "assistant", "content": notice})
                yield {"type": "token", "text": notice}
            ok = True
            # 只在整次提問成功後才寫入，所以資料庫裡不會有半成品。
            # 要在截斷記憶體歷史「之前」寫，資料庫才保有完整紀錄。
            try:
                db.save_messages(session_id, [to_dict(m) for m in history[base:]])
                db.upsert_conversation(session_id, db.make_title(message))
            except Exception:  # noqa: BLE001  存檔失敗不該讓這次回答作廢
                log.exception("[%s] 寫入資料庫失敗", session_id)
        finally:
            if not ok:  # 出錯或使用者中途離開：移除這次的半成品，避免歷史殘缺
                del history[base:]

    trim_history(history)
    yield {"type": "done"}


@app.post("/api/chat/stream")
async def chat_stream(req: ChatRequest) -> StreamingResponse:
    """串流版：以 Server-Sent Events 格式（data: {...}\\n\\n）逐筆送出事件。"""

    async def sse() -> AsyncIterator[str]:
        try:
            async for event in run_agent(req.session_id, req.message):
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        except Exception as e:  # noqa: BLE001
            log.exception("chat failed")
            yield f"data: {json.dumps({'type': 'error', 'detail': str(e)}, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        sse(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/chat")
async def chat(req: ChatRequest) -> dict[str, Any]:
    """非串流版：把同一組事件收集起來，一次回傳（方便用 curl 測試）。"""
    reply = ""
    tool_trace: list[dict[str, Any]] = []
    try:
        async for event in run_agent(req.session_id, req.message):
            if event["type"] == "token":
                reply += event["text"]
            elif event["type"] == "discard":
                reply = ""
            elif event["type"] == "tool_call":
                tool_trace.append({"name": event["name"], "arguments": event["arguments"]})
            elif event["type"] == "tool_result":
                tool_trace[-1]["result"] = event["result"]
    except Exception as e:  # noqa: BLE001
        log.exception("chat failed")
        raise HTTPException(status_code=502, detail=f"呼叫 Ollama 失敗: {e}") from e
    return {"reply": reply, "tool_calls": tool_trace}


@app.get("/api/conversations")
async def list_conversations() -> dict[str, Any]:
    """對話列表（最近更新的在前）。"""
    return {"items": db.list_conversations()}


@app.delete("/api/conversations/{session_id}")
async def delete_conversation(session_id: str) -> dict[str, bool]:
    # 正在回答中的對話不能刪：否則回答完成時，run_agent 會把訊息又寫回來
    if chat_lock.locked():
        raise HTTPException(status_code=409, detail="目前正在回答中，請稍後再刪除")
    state.sessions.pop(session_id, None)
    db.delete_conversation(session_id)
    return {"ok": True}


@app.get("/api/history/{session_id}")
async def history_of(session_id: str) -> dict[str, Any]:
    """回傳該 session 的完整對話（來自資料庫），供網頁重新整理後還原畫面。"""
    return {"items": to_display(db.load_all(session_id))}


@app.get("/")
async def index() -> FileResponse:
    return FileResponse("static/index.html")


app.mount("/static", StaticFiles(directory="static"), name="static")
