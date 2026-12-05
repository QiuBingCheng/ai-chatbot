# 03 MCP

MCP（Model Context Protocol）標準化模型應用程式與外部工具/資料來源之間的整合方式。

## 常見概念

- **MCP Client**：由 Chatbot 端使用，負責連線與發出請求。
- **MCP Server**：提供工具或其他 context 能力。
- **Tools**：可被呼叫執行的函式。
- **Resources**：可供讀取的資料或 context。
- **Prompts**：可重用的提示模板。

## Tool 呼叫流程

```text
Chatbot / MCP Client
        |
        | tools/list
        v
    MCP Server
        |
        | 回傳工具名稱、描述、input schema
        v
Chatbot 將 tools 提供給 LLM
        |
        | 模型產生 tool call
        v
Chatbot / MCP Client
        |
        | tools/call + arguments
        v
    MCP Server
        |
        | 執行對應函式
        v
    Tool Result
        |
        v
Chatbot 將結果交回 LLM
```

## 重點

- MCP **不是取代 API**，而是提供一致的工具描述與呼叫協定。
- 底層工具仍可呼叫資料庫、HTTP API 或 Python 函式。
- `tools/list` 用來「發現有哪些工具」；`tools/call` 用來「實際執行」。
