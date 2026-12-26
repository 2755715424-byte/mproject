# ai-service（听书 Agent Harness 与输出护栏）

- **来源项目**：改编自 `F:\learn\电商小二` 的 `ai-service`
- **默认端口**：`8002`
- **核心职责**：
  - 保留 `SkillScopeMiddleware` 按需工具裁剪、`ToolExecutor` 统一留痕、结构化 `AgentOutput` 校验与纠错重试、主备模型切换
  - 定义 **6 大听书技能** 与 **4 个白名单页面动作**（见 `app/catalog.py`）
  - `book_companion` / `device_playback` 调用 `kb-service`（音文 RAG）并强制核验集数与时间戳引用
  - `personal_stats` 调用 `data-agent`（路由至微调后的 `audiobook-sql`，强制 PG 方言与 `listener_id = jwt.uid` 行级隔离）
