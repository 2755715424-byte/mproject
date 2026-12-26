# 02 · 听书平台统一数据模型与实体规范

## 1. 统一实体 ID 命名规范

所有微服务（OLTP、客服 Harness 正则校验器、音文 RAG 元数据、数仓星型模型）共享同一套前缀规范：

| 实体 | 前缀示例 | 说明 |
| :--- | :--- | :--- |
| 听众 / 用户 | `USER_10001` | 贯穿 JWT `sub`、客服会话、订单、播放数仓 |
| 专辑 / 有声书 | `ALBUM_001` | 跨 OLTP、Milvus Chunk、`dim_album` 唯一主键 |
| 章节 / 单集 | `CHAP_001_03` | 格式 `CHAP_{album}_{chapter_no}` |
| 主播 / 演播团队 | `NAR_001` | 关联 `dim_narrator` |
| 版权方 | `CP_01` | 用于版权方 RBAC 行级数据隔离 |
| VIP 订阅 | `SUB_20001` | 含 `auto_renew` 状态，用于续费查询与取消动作校验 |
| 订单 | `ORDER_30001` | 含 VIP 开通、单本买断、听书币充值 |
| 售后 / 退款单 | `AS_40001` | 误扣费退款、版权下架补偿 |
| 客服工单 | `TICKET_50001` | 与数仓 `fact_service_feedback` 关联 |
| 会话 / 轮次 | `conv_xxx` / `turn_xxx` | 沿用电商小二命名 |

---

## 2. 数据库划分

在 PostgreSQL 实例中按职责逻辑分库（详见 `infra/postgres/init_databases.sql`）：

1. `audiobook_oltp`：专辑、章节、VIP 订阅、订单、播放进度、售后退款记录。
2. `audiobook_cs`：会话 `conversations`、消息 `messages`、轮次 `conversation_turns`、人工工单 `handoffs`、实时事件 `realtime_events`、Agent 轨迹 `agent_traces` 与工具证据 `agent_tool_calls`。
   - **关键并发约束**：
     - `uq_open_conversation_per_user`：同一用户最多一条 `mode IN ('AI','QUEUED','HUMAN')` 的活动会话；
     - `uq_collecting_turn_per_conversation` / `uq_executing_turn_per_conversation`：同一会话同时最多一个收集/执行轮次；
     - `uq_open_handoff_per_conversation`：同一会话同时最多一张未解决工单。
3. `audiobook_meta`：问数元数据目录与同步水位。
4. `audiobook_dw`：本地轻量开发模式的星型数仓（表结构与 Doris OLAP 逻辑一致）。
5. `audiobook_langgraph`：LangGraph 会话 Checkpoint 持久化。

---

## 3. 音文知识库（Milvus）Chunk 元数据规范

`kb-service` 切片入库时，每个 Chunk 强制携带以下结构化字段（详见 `services/kb-service/app/schema.py`）：

```json
{
  "chunk_id": "CHK_ALBUM001_C03_004",
  "doc_type": "audio_asr",
  "album_id": "ALBUM_001",
  "book_title": "明朝那些事儿",
  "narrator": "声阅工作室-林川",
  "chapter_no": 3,
  "chapter_title": "朱元璋的早期军旅",
  "start_ms": 452000,
  "end_ms": 581000,
  "source_ref": "[S1 | 专辑:《明朝那些事儿》| 第3集 07:32-09:41]",
  "content": "..."
}
```

`doc_type` 枚举：`audio_asr`（音频转写字幕）、`book_script`（讲书稿）、`ebook`（电子书正文）、`platform_policy`（会员/退款/版权条款）、`device_faq`（车载/蓝牙/离线缓存故障指南）。

---

## 4. 听书星型数仓模型（Doris / PostgreSQL 双实现）

### 4.1 维度表（5 张）
- `dim_date`：日期键 `date_id`（`yyyyMMdd`）、年/季/月/日、是否周末、月度标识 `year_month`。
- `dim_album`：专辑/书名、分类（历史/商业/心理/悬疑/文学/科幻）、演播形式（`single_narrator` / `dual_host` / `multi_cast_drama` / `ai_tts`）、版权方 ID/名称、总集数、免费试听集数、定价类型（`vip_free` / `paid_album` / `freemium` / `free`）。
- `dim_narrator`：主播/团队 ID、姓名、演播风格、签约等级（S/A/B/C）。
- `dim_listener`：听众 ID、昵称、性别、年龄段、会员等级（`FREE` / `VIP` / `SVIP`）、常驻省份/城市、**隐私敏感字段 `phone`（仅限授权角色，禁止模型查询返回）**。
- `dim_channel`：播放与交易终端渠道（`app_ios` / `app_android` / `car_audio` / `smart_speaker` / `mini_program`）。

### 4.2 事实表（3 张）
- `fact_play_session`：单次播放会话粒度，记录播放秒数 `play_seconds`、章节总时长、有效完播标记 `is_finished`、前5分钟弃听标记 `is_early_dropoff`、倍速、收听场景（`commute` / `bedtime` / `work` / `leisure`）、是否试听转付费引导、伴读提问次数 `companion_qa_count`。
- `fact_subscription_order`：交易粒度，记录订单类型（`vip_new` / `vip_renew` / `album_buy` / `coin_recharge`）、支付方式（`wechat` / `alipay` / `apple_iap`）、实付金额 `order_amount`、听书币消耗 `coin_amount`、是否退款 `is_refunded`。
- `fact_service_feedback`：**跨模块融合表**，记录来自客服中枢的工单类别（`billing_dispute` / `auto_renew` / `playback_bug` / `copyright_issue` / `content_error`）、情绪分 `anger_score`、是否转人工 `is_handoff`、是否已解决 `is_resolved`。

### 4.3 核心标准化指标口径
完整机器可读定义见 [configs/meta_config.yaml](../configs/meta_config.yaml)：
- **有效完播率**：`SUM(is_finished) * 1.0 / NULLIF(COUNT(session_id), 0)`
- **5分钟弃听率**：`SUM(is_early_dropoff) * 1.0 / NULLIF(COUNT(session_id), 0)`
- **试听转付费率**：`COUNT(DISTINCT paid_listener) / NULLIF(COUNT(DISTINCT trial_listener), 0)`（按付费与试听关联口径）
- **VIP 到期续费率**：`vip_renew` 人数 / 同期有效续费期订单总人数
- **千次播放客诉率**：`COUNT(DISTINCT ticket_id) * 1000.0 / NULLIF(COUNT(DISTINCT session_id), 0)`
- **伴读提问密度**：`SUM(companion_qa_count) * 1.0 / NULLIF(COUNT(session_id), 0)`
