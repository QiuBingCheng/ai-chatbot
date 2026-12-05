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
