# 02 Agent Loop

Agent 的核心是「模型判斷 → 程式執行工具 → 將結果交回模型」的循環。

```text
使用者輸入
    |
    v
將 system prompt、對話歷史、tools 傳給 LLM
    |
    v
LLM 回覆
    |
    +---- 沒有 tool call ----> 回傳最終答案
    |
    +---- 有 tool call
              |
              v
        Chatbot 解析工具名稱與參數
              |
              v
        MCP Client 呼叫工具
              |
              v
        MCP Server 執行函式
              |
              v
        工具結果加入 conversation history
              |
              v
        再次呼叫 LLM
```

> 為什麼模型能「提出」工具呼叫、為什麼會有文字型備援，見 [11-Tool-Calling原理](11-Tool-Calling原理.md)。

## 關鍵觀念

- LLM **提出工具呼叫請求**，但不會直接執行 Python 程式。
- 實際執行工具的是 Chatbot / MCP Server 程式。
- 工具結果以 tool result 形式加入對話歷史。
- 模型可能連續呼叫多個工具，直到產生最終文字回答。
- 需設定最大迴圈次數（`MAX_TOOL_ROUNDS`），避免無限呼叫。

## Chatbot 程式碼的主要責任

### 啟動與初始化（`lifespan`）

- 啟動時建立 MCP Client 連線，失敗可 retry。
- 呼叫 `tools/list` 取得工具清單，保存在應用程式狀態（`State`）。

### MCP Tool Schema 轉換（`to_ollama_tool`）

將 MCP 工具的 `input_schema` 轉成 Ollama 接受的 tool 格式，讓模型知道工具名稱、用途、參數名稱與型別、必填參數。

### Agent Loop（`run_agent`）

1. 組合 system prompt、history 與 tools。
2. 呼叫 Ollama。
3. 判斷模型是否提出 tool call。
4. 呼叫 MCP Client 執行工具。
5. 將工具結果加入 history。
6. 再次呼叫模型，直到得到最終答案或達到迴圈上限。

### 工具結果轉換（`result_to_text`）

MCP 回傳的結果可能是結構化物件或多種 content block，需轉成模型能理解的文字，並保留錯誤資訊，讓模型知道工具是否失敗。

### Tool-call 文字備援（`extract_text_tool_calls`）

小模型有時會把工具呼叫當「文字」輸出（例如 `<tool_call>` 標記壞掉，Ollama 認不出來）。程式從文字中找出 JSON 還原成真正的工具呼叫，且只接受：

- 名稱是已註冊的工具
- `arguments` 是物件

避免把一般回答（例如使用者要求列出 JSON 範例）誤判為工具呼叫。

### 取樣穩定性與 Thinking

- `OLLAMA_TEMPERATURE`（預設 0）降低工具呼叫的隨機性。
- `OLLAMA_THINK`（預設 0）：Qwen3 這類模型會先「思考」再回答，會明顯變慢；預設關閉。

### System Prompt 的角色

小模型的行為很吃 system prompt：

- 沒寫「機台問題必須用工具」時，3b 會直接編造答案。
- 相對時間（最近 7 天、昨天）要明確規定「先呼叫 `get_current_time`」。
- 工具變多時，要在 prompt 與工具描述中說明「哪類問題用哪個工具」，否則模型會選錯（例如問 PM 腔體卻去呼叫機台整體的工具）。

### Session 與錯誤處理

- 以 session 管理不同對話的 history。
- 捕捉模型、MCP 或工具執行錯誤。
- `chat_lock` 避免共用資源被同時操作，但會限制並行能力。
