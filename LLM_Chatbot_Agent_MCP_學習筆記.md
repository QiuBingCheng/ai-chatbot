# LLM 技術學習筆記：從 Chatbot 到 Agent

> 學習方式：先理解系統架構，再追蹤一次 Agent 的工具呼叫流程，最後透過實作驗證。
> 本筆記整理自與 Claude Code 的實作討論，保留當時專案中的主要架構與觀察。

## 目錄

1. [專案概觀](#1-專案概觀)
2. [系統架構](#2-系統架構)
3. [Agent Loop：工具呼叫如何運作](#3-agent-loop工具呼叫如何運作)
4. [Chatbot 程式碼的主要責任](#4-chatbot-程式碼的主要責任)
5. [MCP 的角色與流程](#5-mcp-的角色與流程)
6. [Conversation History 與 Memory](#6-conversation-history-與-memory)
7. [Streaming 與 SSE](#7-streaming-與-sse)
8. [Docker 與部署觀念](#8-docker-與部署觀念)
9. [目前實作的限制與改善方向](#9-目前實作的限制與改善方向)
10. [建議實作練習](#10-建議實作練習)
11. [學習檢核](#11-學習檢核)

---

## 1. 專案概觀

這次實作的目標，是建立一個可在本機運作的 Chatbot，並讓 LLM 能透過 MCP 呼叫外部工具。

主要元件：

- **Ollama**：在本機執行 LLM。
- **FastAPI Chatbot（`app.py`）**：接收使用者訊息、呼叫模型、管理 Agent Loop。
- **MCP Server**：提供可被模型使用的工具函式。
- **Browser UI**：使用者輸入問題並查看回覆。
- **Docker Compose**：管理各服務的啟動與網路。

這個專案不只是「呼叫一次 LLM API」，而是包含模型、工具、對話狀態與控制流程的簡易 Agent Runtime。

## 2. 系統架構

```text
                 使用者
                   |
                   v
             Browser UI
                   |
                   v
          FastAPI Chatbot
              app.py
             /       \
            v         v
       Ollama      MCP Client
       LLM              |
                        v
                   MCP Server
                        |
                        v
                   Tool Functions
```

### 元件分工

| 元件 | 責任 |
|---|---|
| Browser UI | 輸入問題、顯示回答與串流內容 |
| FastAPI Chatbot | 管理對話、呼叫模型、控制工具呼叫迴圈 |
| Ollama | 根據訊息與工具定義產生回答或工具呼叫請求 |
| MCP Client | 向 MCP Server 發出工具呼叫 |
| MCP Server | 接收工具請求並執行對應函式 |
| Tool Function | 實際完成計算、查詢或其他操作 |

### Docker 網路注意事項

- Container 彼此連線時，通常使用 Compose service name，例如 `http://ollama:11434`。
- MCP Server 的連線位址使用容器內可解析的 service name，例如 `http://mcp-server:8001/mcp`。
- 容器內的 `localhost` 指向該容器本身，不是其他服務。
- `0.0.0.0` 是服務綁定用的位址，不是一般瀏覽器應輸入的網址。
- 從本機瀏覽器連線，使用映射出的位址，例如 `http://localhost:8000`。

## 3. Agent Loop：工具呼叫如何運作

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

### 關鍵觀念

- LLM **提出工具呼叫請求**，但不會直接執行 Python 程式。
- 實際執行工具的是 Chatbot/MCP Server 程式。
- 工具執行結果會以 tool result 的形式加入對話歷史。
- 模型可能連續呼叫多個工具，直到產生最終文字回答。
- Agent Loop 通常需要設定最大迴圈次數，避免無限呼叫。

## 4. Chatbot 程式碼的主要責任

### 4.1 啟動與初始化（lifespan）

- 啟動時建立 MCP Client 連線。
- 連線失敗時可進行 retry。
- 呼叫 `tools/list` 取得工具清單。
- 將工具資訊載入並保存在應用程式狀態中，供後續模型呼叫使用。

### 4.2 MCP Tool Schema 轉換

Chatbot 需要將 MCP 工具的 `input_schema` 轉換成 Ollama 所接受的 tool 格式，讓模型知道：

- 工具名稱
- 工具用途描述
- 參數名稱與型別
- 必填參數

### 4.3 Agent Loop（例如 `run_agent`）

主要負責：

1. 組合 system prompt、history 與 tools。
2. 呼叫 Ollama。
3. 判斷模型是否提出 tool call。
4. 呼叫 MCP Client 執行工具。
5. 將工具結果加入 history。
6. 再次呼叫模型，直到得到最終答案或達到迴圈上限。

### 4.4 工具結果轉換（例如 `result_to_text`）

MCP 回傳的結果可能是結構化物件或多種 content block。Chatbot 需要將結果轉成模型能理解的文字，並保留錯誤資訊，讓模型知道工具是否執行失敗。

### 4.5 Session 與錯誤處理

- 以 session 管理不同對話的 history。
- 捕捉模型、MCP 或工具執行錯誤。
- `chat_lock` 可避免共用資源在同一時間被多個請求操作；但也會限制並行處理能力。

## 5. MCP 的角色與流程

MCP（Model Context Protocol）是用來標準化模型應用程式與外部工具/資料來源之間的整合方式。

### MCP 常見概念

- **MCP Client**：由 Chatbot 端使用，負責連線與發出請求。
- **MCP Server**：提供工具或其他 context 能力。
- **Tools**：可被呼叫執行的函式。
- **Resources**：可供讀取的資料或 context。
- **Prompts**：可重用的提示模板。

### Tool 呼叫流程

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

MCP 並不是取代 API，而是提供一致的工具描述與呼叫協定。底層工具仍然可以呼叫資料庫、HTTP API 或 Python 函式。

## 6. Conversation History 與 Memory

### Conversation History

LLM 本身不會自動保留每次呼叫的完整對話。應用程式通常需要在每次請求時，將相關 history 再送給模型。

本次實作中的 session history 存放在程式記憶體中：

- Chatbot 重啟後，記憶體中的對話會消失。
- 對話越長，送給模型的 token 越多，可能增加成本與延遲。
- 需要設定 history 長度或 token 上限。

### Tool Call History 的注意事項

對話歷史必須保留正確的訊息結構，例如：

- assistant 的 tool call
- 對應的 tool result
- 後續 assistant 回答

若只用簡單方式截斷歷史，可能把 tool call 與其 result 拆開，造成對話結構不完整。

### 長期保存

若需要重啟後仍能讀取對話，可考慮將 session/history 儲存到 SQLite 或其他資料庫。

## 7. Streaming 與 SSE

### 為什麼需要 Streaming？

一般非串流 API 會等模型完成後才回傳整段答案。Streaming 則能在模型生成過程中逐步傳送內容，改善使用者感受到的等待時間。

### 本次實作流程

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

SSE 訊息通常使用以下格式：

```text
data: {"type":"token","content":"Hello"}

data: {"type":"done"}
```

每筆事件以空白行分隔。

### 實作觀察

- `/api/chat/stream` 使用 StreamingResponse 傳送事件。
- `/api/chat` 可以保留為非串流介面，收集相同事件後一次回傳。
- Streaming 改善的是「逐步看到結果」的體驗，不代表模型推論本身變快。
- 實測中，工具呼叫時間約 0.1 秒，但首次事件等待很久，Token 生成也較慢；瓶頸主要在 CPU 推論。
- 可評估 GPU、較小模型、保持模型載入等方式改善速度。
- 較小模型（例如 qwen2.5:1.5b）可能更快，但準確度與工具呼叫品質也需要測試。

## 8. Docker 與部署觀念

- Docker Compose 管理各服務及其依賴。
- Healthcheck 可協助判斷服務是否已準備好。
- Ollama 模型下載資料使用 volume 持久化，避免 container 重建後重新下載。
- 修改已複製進 image 的程式碼後，需要重新 build image。

常見重建方式：

```bash
docker compose up --build -d chatbot
```

若 MCP Server 的工具程式也有修改，且 Chatbot 啟動時會重新載入工具清單，可一起重建/啟動：

```bash
docker compose up --build -d mcp-server chatbot
```

## 9. 目前實作的限制與改善方向

| 目前限制 | 可能影響 | 改善方向 |
|---|---|---|
| Session 放在 RAM | 重啟後對話消失 | SQLite/資料庫持久化 |
| 共用 MCP connection 或 lock | 請求可能序列化 | 設計連線管理與併發策略 |
| History 簡單截斷 | Tool call/result 可能不成對 | 依完整訊息組合裁切 |
| Agent Loop 次數有限 | 避免無限循環，但可能提早停止 | 設定 max rounds 與清楚的終止條件 |
| 工具權限較簡單 | 可能誤執行不適當操作 | Tool allowlist、權限與使用者確認 |
| 缺少完整觀測 | 難以定位慢在哪一段 | 記錄模型時間、工具時間、錯誤與 trace |
| CPU 推論慢 | 首 Token 與生成延遲高 | GPU、模型選型、載入策略與效能測試 |

正式使用前，也應考慮 timeout、retry、使用者隔離、請求併發、token/cost budget 與敏感工具的安全控管。

## 10. 建議實作練習

建議一次只做一項，並記錄「預期、實際結果、學到什麼」。

### 練習 1：新增一個簡單工具

新增 `get_price(item)`，讓模型查詢商品價格。

觀察：

- 模型是否選對工具？
- 參數是否正確？
- 工具結果如何回到模型？

### 練習 2：串接兩個工具

先呼叫 `get_price(item)`，再將結果交給 `calc_discount(price, rate)`。

觀察模型能否根據第一個工具的結果，決定第二個工具的參數。

### 練習 3：讓工具故意失敗

例如查詢不存在的商品。

觀察：

- MCP Server 如何回報錯誤？
- Chatbot 是否將錯誤放回 history？
- LLM 能否向使用者解釋，或嘗試合理恢復？

### 練習 4：保存對話

將 session history 儲存到 SQLite，重啟 Chatbot 後確認是否能繼續對話。

### 練習 5：加入高風險工具確認

工具執行前，先讓使用者確認，例如刪除資料或修改設定。

### 練習 6：進一步學習 RAG

理解 embedding、向量資料庫、檢索與將檢索結果放入 prompt 的流程。

## 11. 學習檢核

完成這份筆記後，試著不看內容回答：

- [ ] LLM、Chatbot、Agent 三者有什麼差別？
- [ ] 為什麼 Tool Calling 不等於模型直接執行程式？
- [ ] Agent Loop 中，工具結果為什麼要再交回 LLM？
- [ ] MCP Client 與 MCP Server 各自負責什麼？
- [ ] `tools/list` 和 `tools/call` 的用途是什麼？
- [ ] 為什麼 LLM 每次呼叫都需要提供對話歷史？
- [ ] Streaming 是否能讓模型推論本身變快？
- [ ] Docker container 內為什麼不能用 `localhost` 連另一個 container？
- [ ] 目前實作中，哪些部分是 demo 簡化，正式環境需要補強？

---

## 一句話總結

**LLM 是推理與生成引擎；Agent 是由應用程式控制的模型與工具循環；MCP 則標準化工具與 context 的整合方式。**

真正的 Agent 系統除了模型之外，還需要應用程式負責工具執行、歷史管理、流程控制、效能、權限與可靠性。
