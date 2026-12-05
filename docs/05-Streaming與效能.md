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

## 使用 Intel Arc 內顯加速（Windows 本機 Ollama）

**問題**：Docker（WSL2）內的 Ollama 用不到 Intel 內顯，只能純 CPU 推論。

**做法**：把 Ollama 移到 Windows 本機執行，Chatbot 容器連過去。

1. 安裝 Windows 版 Ollama。
2. 設使用者環境變數：`OLLAMA_VULKAN=1`、`OLLAMA_IGPU_ENABLE=1`，**完全重啟** Ollama（沒設 `OLLAMA_IGPU_ENABLE` 時 log 會寫 `dropping integrated GPU`）。
3. 用 `ollama ps` 確認 PROCESSOR 欄為 `100% GPU`。
4. Docker 內的連線位址用 `http://host.docker.internal:11434`（**不是** `docker.internal`）。

**實測**（Arc 130T）：`qwen2.5:7b` 生成約 11 tokens/秒；改用 `qwen3:14b` 後工具呼叫更穩，但一次提問約 1 分鐘。

**注意**：
- `OLLAMA_HOST=0.0.0.0` 會讓區網也連得到 Ollama（沒有認證）；只在 Docker Desktop 連不上時才需要。
- 原生 Ollama 的模型與 Docker volume 內的模型是分開的，要另外 `ollama pull`。
- Qwen3 會輸出思考內容，已用 `OLLAMA_THINK=0` 關閉。

## Context 長度（num_ctx）

- context = 一次請求模型能看到的 token 總數上限，包含 system prompt、工具定義、歷史、工具結果與回答。
- 本專案 system prompt + 11 個工具定義就約 3000 token；實測一次含歷史的請求輸入達 4514 token，超過 Ollama 預設的 4096（超過會悄悄截掉最前面的內容）。
- 已設 `OLLAMA_NUM_CTX`（預設 8192），`ollama ps` 的 CONTEXT 欄可確認；14b 載入大小由 9.7 GB 增為約 10 GB。
- chatbot 每輪會記錄 token 數：`docker compose logs -f chatbot | grep "token："`。
- context 越大，提示處理越慢；不夠再加到 16384。
