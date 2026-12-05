# 03 MCP

MCP（Model Context Protocol）標準化模型應用程式與外部工具/資料來源之間的整合方式。

> 模型這一層（工具定義如何被渲染成提示、輸出如何被解析）見 [11-Tool-Calling原理](11-Tool-Calling原理.md)。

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

## 工具設計心得（機台資料實作）

- **工具描述就是給模型看的說明書**：描述寫得越明確（什麼情況用、什麼情況不要用），選錯工具的機率越低。
- **數字、日期運算放進工具**，不要讓模型心算。實測 7b/14b 對「最近 7 天」仍可能算成 6 天。
- 工具用 `raise ValueError(...)` 回報錯誤，訊息要寫清楚可用的值（例如列出可用機台），模型才能自我修正。
- 目前的工具：時間、價格/折扣（教學用），以及機台工具（見 [10-機台甘特圖模擬](10-機台甘特圖模擬.md)）。
- **批次/彙總工具**：「比較全部機台」若只有單台工具，模型要呼叫 6 次，還會撞到 Agent Loop 的輪數上限。針對常見的比較問題，直接提供彙總工具（`compare_equipment`）比期待模型自己並行更可靠。
- **錯誤處理要在 prompt 明講**：模型遇到工具錯誤時傾向「換個參數重試」；需明確要求「向使用者說明原因，不要用相同參數重試、不要編造數字」。（見 [12-評測集](12-評測集.md)）
