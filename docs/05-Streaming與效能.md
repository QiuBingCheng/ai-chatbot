# 05 Streaming 與效能

## 為什麼需要 Streaming

非串流 API 等模型完成後才回傳整段答案；Streaming 則在生成過程中逐步傳送，改善使用者感受到的等待時間。

## 流程

```text
run_agent async generator
        |
        | yield token / tool_call / tool_result / done
        v
FastAPI StreamingResponse
        |
        | Server-Sent Events (SSE)
        v
Browser fetch + stream reader
        |
        v
逐步更新畫面
```

SSE 格式（每筆事件以空白行分隔）：

```text
data: {"type":"token","content":"Hello"}

data: {"type":"done"}
```

## 實作觀察

- `/api/chat/stream` 用 StreamingResponse 傳送事件。
- `/api/chat` 保留為非串流介面，收集相同事件後一次回傳。
- Streaming 改善「逐步看到結果」的體驗，**不代表推論本身變快**。

## 效能觀察

- 實測工具呼叫約 0.1 秒，但首次事件等待很久、Token 生成也慢；瓶頸主要在 CPU 推論。
- 改善方向：GPU、較小模型、保持模型載入（keep-alive）。
- 較小模型（如 `qwen2.5:1.5b`）可能更快，但準確度與工具呼叫品質需要測試；目前預設 `qwen2.5:3b`。
- 相關設定：`OLLAMA_NUM_THREAD`、`OLLAMA_TEMPERATURE`。
