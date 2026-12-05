# 06 Docker 與部署

- Docker Compose 管理各服務及其依賴。
- Healthcheck 協助判斷服務是否準備好。
- Ollama 模型資料用 volume 持久化，避免 container 重建後重新下載。
- 修改已複製進 image 的程式碼後，需要重新 build image。
- SQLite 資料庫檔若要在容器重建後保留，也需要 volume（請確認 `docker-compose.yml` 的設定）。

## 常用指令

重建 Chatbot：

```bash
docker compose up --build -d chatbot
```

MCP Server 的工具也有修改（Chatbot 啟動時會重新載入工具清單）時，一起重建：

```bash
docker compose up --build -d mcp-server chatbot
```

網路相關觀念見 [01-架構總覽](01-架構總覽.md#docker-網路注意事項)。

## Ollama 在本機、其他服務在 Docker

- `docker-compose.yml` 預設讓 chatbot 連 `http://host.docker.internal:11434`（Windows 本機 Ollama）。
- 容器版 Ollama 與 `ollama-pull` 放在 `docker-ollama` profile，預設不啟動；要用時：
  `docker compose --profile docker-ollama up -d`，並設 `OLLAMA_URL=http://ollama:11434`。
- 兩邊不能同時佔用 11434 埠，切換前先停掉另一邊。
- 相關環境變數：`OLLAMA_MODEL`、`OLLAMA_URL`、`OLLAMA_THINK`、`OLLAMA_NUM_THREAD`。
- `./data` 以唯讀方式掛載進 mcp-server（`FAB_DB=/data/fab.db`）；沒有 `data/fab.db` 時 MCP Server 會啟動失敗，先跑 `python tools/seed_fab_db.py`。
- `gantt-api` 服務（port 8002）同樣唯讀掛載 `./data`，與 mcp-server 各自獨立。
- 修改 `mcp-server/` 內任何檔案（含新增的 `fab_data.py`）後要重新 build；Dockerfile 需 COPY 新檔。
