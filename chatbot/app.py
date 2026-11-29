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

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("chatbot")

OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:3b")
MCP_SERVER_URL = os.getenv("MCP_SERVER_URL", "http://localhost:8001/mcp")
# 推論用的 CPU 執行緒數；0 = 交給 Ollama 自動決定。
# 在混合架構 CPU（效能核 + 效率核）上，自動值（用滿所有核心）實測慢了約 100 倍。
OLLAMA_NUM_THREAD = int(os.getenv("OLLAMA_NUM_THREAD", "0"))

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


def result_to_text(result: Any) -> str:
    """把 MCP CallToolResult 轉成給 LLM 讀的純文字。"""
    parts = [c.text for c in result.content if getattr(c, "type", None) == "text"]
    if not parts and result.structured_content is not None:
        parts = [json.dumps(result.structured_content, ensure_ascii=False)]
    text = "\n".join(parts) or "(no output)"
    return f"[ERROR] {text}" if result.is_error else text


@asynccontextmanager
async def lifespan(app: FastAPI):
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
    return {"ok": True, "model": OLLAMA_MODEL, "tools": [t["function"]["name"] for t in state.tools]}


async def run_agent(session_id: str, message: str) -> AsyncIterator[dict[str, Any]]:
    """Agent 迴圈，邊執行邊產生事件（token / tool_call / tool_result / done）。

    事件：
      {"type": "status", "round": 1}                        開始第幾輪問模型（尚無內容可顯示）
      {"type": "token", "text": "..."}                      模型輸出的一小段文字
      {"type": "tool_call", "name": ..., "arguments": {}}   模型要求呼叫工具
      {"type": "tool_result", "name": ..., "result": "..."} 工具執行結果
      {"type": "done"}                                      全部完成
    """
    history = state.sessions.setdefault(session_id, [])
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
                    options={"num_thread": OLLAMA_NUM_THREAD} if OLLAMA_NUM_THREAD > 0 else None,
                )
                async for chunk in stream:
                    part = chunk.message
                    if part.content:
                        content += part.content
                        yield {"type": "token", "text": part.content}
                    if part.tool_calls:  # 工具呼叫通常在某一塊裡一次給齊
                        tool_calls.extend(part.tool_calls)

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
        finally:
            if not ok:  # 出錯或使用者中途離開：移除這次的半成品，避免歷史殘缺
                del history[base:]

    del history[:-MAX_HISTORY]
    # 避免截斷後以 tool 訊息開頭
    while history and not (isinstance(history[0], dict) and history[0].get("role") == "user"):
        history.pop(0)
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
            elif event["type"] == "tool_call":
                tool_trace.append({"name": event["name"], "arguments": event["arguments"]})
            elif event["type"] == "tool_result":
                tool_trace[-1]["result"] = event["result"]
    except Exception as e:  # noqa: BLE001
        log.exception("chat failed")
        raise HTTPException(status_code=502, detail=f"呼叫 Ollama 失敗: {e}") from e
    return {"reply": reply, "tool_calls": tool_trace}


@app.post("/api/reset/{session_id}")
async def reset(session_id: str) -> dict[str, bool]:
    state.sessions.pop(session_id, None)
    return {"ok": True}


@app.get("/")
async def index() -> FileResponse:
    return FileResponse("static/index.html")


app.mount("/static", StaticFiles(directory="static"), name="static")
