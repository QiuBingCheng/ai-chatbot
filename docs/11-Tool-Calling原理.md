# 11 Tool Calling 與模板轉譯原理

> 這份補的是「模型這一層」：[03-MCP](03-MCP.md) 講 MCP 協定本身，[02-Agent-Loop](02-Agent-Loop.md) 講程式的迴圈，這裡講工具定義**如何變成模型看得懂的文字**，以及模型的輸出如何被還原成工具呼叫。

AI 模型本身並不直接支援 MCP 協定，而是透過 **API 介面層統一標準**與**推論引擎的模板轉譯**來串接外部工具：

* **架構分工**：MCP Server 提供標準化工具清單；應用程式（Host/Client，如 FastAPI）將其轉換為業界通用的 **OpenAI `tools`（JSON Schema）格式**傳給推論引擎。
* **模板轉譯（以 Ollama + Qwen3 為例）**：模型並不直接讀取 JSON 物件，而是由推論引擎透過 **Modelfile `TEMPLATE`**，將工具定義渲染成純文字（如塞進 System Prompt 的 `<tools>...</tools>` 標籤中）。
* **訓練條件反射**：模型在後訓練階段已熟習這套專屬特殊標記（Special Tokens），看到 `<tools>` 說明書後便會依約定輸出 `<tool_call>...</tool_call>` 指令。
* **反向解析與回傳**：推論引擎攔截模型輸出的 `<tool_call>` 文字，解析還原成程式可讀的 `tool_calls` 物件交由 MCP Server 執行，再將結果包裝回傳給模型完成多輪對話。

整條資料流的完整路徑可以總結為：
MCP Tool 定義 ➔ OpenAI JSON Schema（API 統一介面層） ➔ 各模型專屬 TEMPLATE（純文字 System Prompt + 特殊標記） ➔ 模型讀取並輸出呼叫指令

## 附錄：模板轉譯實際對照範例（Qwen3）

### 1. 應用程式傳給 Ollama API 的 JSON（OpenAI 格式）

```json
{
  "model": "qwen3:14b",
  "messages": [{ "role": "user", "content": "查台中天氣" }],
  "tools": [
    {
      "type": "function",
      "function": {
        "name": "get_weather",
        "description": "取得指定城市天氣",
        "parameters": {
          "type": "object",
          "properties": { "city": { "type": "string" } },
          "required": ["city"]
        }
      }
    }
  ]
}
```

### 2. 經 Modelfile `TEMPLATE` 渲染後，模型實際收到的純文字

```text
<|im_start|>system
# Tools

You may call one or more functions to assist with the user query.

You are provided with function signatures within <tools></tools> XML tags:
<tools>
{"type": "function", "function": {"name": "get_weather", "description": "取得指定城市天氣", "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}
</tools>

For each function call, return a json object with function name and arguments within <tool_call></tool_call> XML tags:
<tool_call>
{"name": <function-name>, "arguments": <args-json-object>}
</tool_call><|im_end|>
<|im_start|>user
查台中天氣<|im_end|>
<|im_start|>assistant
```

### 3. 模型輸出與推論引擎反向解析

* **模型吐出的原始純文字**：
  ```text
  <tool_call>
  {"name": "get_weather", "arguments": {"city": "台中"}}
  </tool_call>
  ```
* **Ollama 解析後回傳給程式的物件**：轉為標準 `message.tool_calls` 屬性，供應用程式呼叫 `mcp.call_tool("get_weather", {"city": "台中"})`。

## 對應到本專案

| 步驟 | 本專案的位置 |
|---|---|
| MCP Tool 定義 → OpenAI JSON Schema | `chatbot/app.py` 的 `to_ollama_tool()` |
| 傳給推論引擎 | `state.ollama.chat(..., tools=state.tools)` |
| 模板渲染成文字 | Ollama 內部（模型的 `TEMPLATE`），本專案不處理 |
| 反向解析 `tool_calls` | Ollama 解析後放在 `chunk.message.tool_calls` |
| 解析失敗時的備援 | `extract_text_tool_calls()`（見 [02](02-Agent-Loop.md)） |

## 這個原理解釋了哪些現象

- **工具定義會吃 context**：渲染後的 `<tools>` 全部塞在 system prompt 裡，所以工具越多，每次請求的固定 token 越多（本專案約 3000 token，見 [05](05-Streaming與效能.md)）。
- **工具描述寫得好不好，直接影響選工具**：`description` 就是模型讀到的說明書（見 [03](03-MCP.md) 的工具設計心得）。
- **小模型有時把工具呼叫當一般文字輸出**：模型沒有照格式輸出 `<tool_call>` 標籤（或標籤壞掉）時，推論引擎的反向解析抓不到，`tool_calls` 會是空的、JSON 變成回答文字，這就是備援函式存在的原因。
- **不同模型的模板不同**：Qwen 系列用 `<tool_call>`，其他模型（Llama、Mistral 等）的特殊標記不一樣；換模型時，MCP 與應用程式不用改，是推論引擎的模板在負責轉譯。
- **Qwen3 的 thinking**：模型可能先輸出 `<think>...</think>`，所以專案預設以 `OLLAMA_THINK=0` 關閉。

附錄的模板來自本機實際執行 `ollama show --modelfile qwen3:14b` 的 `TEMPLATE`；換模型時用同一個指令，就能看到該模型的工具渲染格式。
