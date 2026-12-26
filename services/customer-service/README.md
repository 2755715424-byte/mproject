# customer-service（听书客服会话中枢）

- **来源项目**：改编自 `F:\learn\电商小二` 的 `customer-service`
- **默认端口**：`8000`
- **核心职责**：
  - 统一接收用户文字/语音伴读消息（`message_id` 幂等去重）
  - 800ms 固定窗口连发消息合并 + `snapshot_message_id` 插话作废（`SUPERSEDED`）
  - 会话模式流转：`AI → QUEUED → HUMAN → AI`（行锁 + 部分唯一索引防并发冲突）
  - 同事务写入 `realtime_events`，由 Worker 发布至 Redis Pub/Sub 并通过 WebSocket 推送前端
  - 将工单、情绪分与伴读未命中日志同步至数仓 `fact_service_feedback`
