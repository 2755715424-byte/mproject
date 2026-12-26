# 01 · 听书三合一 AI 平台总体架构设计

## 1. 背景与融合动机

本平台整合以下三个原型项目的核心工程资产，重构为面向有声书/播客平台的综合智能系统 **「声阅智脑（ShengYue AI）」**：

| 原项目 | 核心工程资产 | 融合后承担角色 |
| :--- | :--- | :--- |
| **电商小二** | 高并发会话中枢（800ms 连发合并、`snapshot_message_id` 插话作废、行锁+部分唯一索引、`AI→QUEUED→HUMAN→AI` 接管）+ 可控 Agent Harness（`load_skill` 工具裁剪、统一执行器留痕、结构化输出校验） | C 端听众客服与伴读统一入口 (`customer-service` + `ai-service` + `audiobook-service`) |
| **掌柜智库** | LangGraph 导入/查询双图、MinerU 多格式解析、BGE-M3 稠密+稀疏混合检索、实体消歧、HyDE + MCP 多路召回、RRF + Rerank 断崖截断 | 音文多模态知识库 (`kb-service`)，接管小二原本薄弱的知识库工具 |
| **掌柜问数 & 智数归因** | 元数据知识库（表/列/指标/别名/ES 维度值召回）、NL2SQL 校验纠错、Multi-Agent（Planner → Explorer → Analyst 沙箱绘图 → Reviewer）+ RBAC | B 端经营问数与联合归因 + C 端个人听书统计 (`data-agent`) + **3.2 微调核心** |

### 核心业务数据飞轮

1. **听众伴读与客服（C 端）**：听众在通勤、睡前等场景通过文字/语音向 AI 询问书籍内容、音频时间点、VIP 续费、听书币账单或播放故障；涉及写操作（取消自动续费、申请退款）严格走白名单页面跳转确认，AI 只读不写。
2. **个人听书数据问答（C → 问数）**：听众询问“我近30天听了多久”“我完播率最高的分类是什么”，由 `ai-service` 的 `personal_stats` Skill 路由至微调后的 `audiobook-sql` 模型（强制 `dialect=postgresql` 与 `WHERE listener_id = jwt.uid`）。
3. **客诉与卡点反哺数仓（C → B）**：`customer-service` 与 `kb-service` 将转人工工单、情绪分、伴读提问主题与未命中拒答日志同步至数仓 `fact_service_feedback` 表。
4. **内容与商业化联合归因（B 端）**：运营、商业化及版权方通过 `data-agent` 对“播放完播行为 + 付费转化 + 客诉原声”做联合归因，定位流失集数并反向优化讲书稿与音文知识库。

---

## 2. 中间件收敛方案

原三项目合计使用 9 套存储组件，融合后收敛为 **5+1 套**，显著降低部署与运维成本：

| 组件 | 统一职责 | 替代/合并的原组件 |
| :--- | :--- | :--- |
| **PostgreSQL 16** | 唯一 OLTP 数据库：听书业务库、客服会话/工单/轨迹库、问数元数据库、LangGraph Checkpoint，并在本地轻量模式下兼作 `audiobook_dw` | 小二 PG + 问数 MySQL + 智库 MongoDB |
| **Elasticsearch 8** | 数仓维度值全文召回、表/字段/指标语义向量召回、书名与主播名模糊检索 | 问数 ES + 替代 Qdrant |
| **Milvus 2.4**（`rag` profile） | 存放讲书稿、电子书、ASR 字幕切片及平台制度的 BGE-M3 稠密+稀疏向量 | 保留自掌柜智库 |
| **Redis 7** | WebSocket 实时事件 Pub/Sub、热书缓存、元数据导入租约锁 | 小二 Redis + 智数归因 Redis |
| **MinIO** | 原始音频（MP3/M4A）、PDF/EPUB 文档、插图及沙箱分析图表 | 保留自掌柜智库 |
| **Apache Doris 2.1**（可选 `doris` profile） | 生产级 OLAP 听书数仓，承担海量播放会话、付费与客诉联合分析及 RBAC 行列隔离 | 保留自 `dataagent-mini` |

---

## 3. 服务间通信与安全边界

- **用户端 / 管理端 → `customer-service`**：JWT 鉴权 + WebSocket 实时推送（Redis Pub/Sub 解耦）。
- **`customer-service` → `ai-service`**：携带 `X-Internal-Service-Token` + 透传用户 `Authorization: Bearer <JWT>`，确保业务工具权限校验落在 `audiobook-service`。
- **`ai-service` → `kb-service`**：内部令牌调用，传递隐式播放上下文 `current_album_id`、`current_chapter_no`。
- **`ai-service` / B 端网关 → `data-agent`**：传递调用角色（`listener` / `content_ops` / `commercial_growth` / `copyright_partner` / `admin`）、目标方言（`postgresql` / `doris`）、授权表清单与强制 `row_filter`。
- **模型推理路由**：
  - 通用对话 / 伴读总结 / 规划与审查：云端模型（DeepSeek / Qwen）；
  - Text2SQL 生成与纠错：优先路由至微调后的 **`audiobook-sql`（vLLM 部署，Qwen2.5-7B-Instruct LoRA）**；当服务不可达或连续 2 次校验失败时，自动降级至云端兜底模型。
