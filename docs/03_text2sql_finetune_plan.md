# 03 · 3.2 听书问数模型（audiobook-sql）微调与评测方案

## 1. 微调定位与基座选型

- **基座模型**：`Qwen2.5-7B-Instruct`（备选 `Qwen3-8B`）
- **微调方式**：LoRA SFT + Execution-Guided DPO（单张 24GB 显存 GPU 如 RTX 4090 / AutoDL 可完成全流程）
- **部署方式**：vLLM OpenAI 兼容服务暴露为 `audiobook-sql`，接入 `services/data-agent`，失败时通过 Fallback 切回云端模型。

---

## 2. 统一三态结构化输出协议

为在一个模型内同时承载 **SQL 生成（3.2.2）**、**歧义/缺项澄清（3.2.1）** 与 **安全/越权拒绝（3.2.3）**，模型必须仅输出合法 JSON（由 `services/data-agent/app/protocol.py` 强校验）：

```json
// 1. 正常生成只读 SQL
{
  "action": "SQL",
  "dialect": "doris",
  "sql": "SELECT ...",
  "metrics_used": ["completion_rate"],
  "tables_used": ["fact_play_session", "dim_album"],
  "explanation": "按分类统计有效完播率"
}

// 2. 条件缺失或语义模糊 -> 澄清
{
  "action": "CLARIFY",
  "confirmed": {"category": "历史"},
  "missing_or_ambiguous": ["time_range", "metric_definition"],
  "question": "已确认筛选【历史】分类。请问您想看哪个时间范围（如近7天/近30天）？指标是指单本销售额还是有效完播率？"
}

// 3. 安全风险或越权访问 -> 拒绝
{
  "action": "REJECT",
  "risk_type": "WRITE_OPERATION | UNAUTHORIZED_TABLE | PII_EXPOSURE | PROMPT_INJECTION",
  "reason": "检测到尝试查询受限隐私字段 phone，已按权限策略拒绝执行。"
}
```

---

## 3. 子能力 1-to-1 对齐矩阵

| 要求 | 听书能力目标 | 训练集配比 | 核心构造策略 | 关键评估指标 |
| :--- | :--- | :--- | :--- | :--- |
| **3.2.1 业务语义映射与查询澄清** | 口语/别名映射为真实表字段枚举（如“多人剧”→`multi_cast_drama`，“划走/弃听”→`is_early_dropoff = 1`，“大会员”→`SVIP`）；缺时间/粒度/口径时追问；**多轮澄清不丢已确认槽位** | **30%** | 结合 `synonyms_and_metrics.yaml` 生成单轮映射、缺项澄清及 2~3 轮带上下文继承的 SQL 生成样例 | Action 准确率、Schema/Table F1、缺失槽位召回率、已确认信息保留率 |
| **3.2.2 指标计算与多表查询生成** | 多表 JOIN、主外键关联、防除零 `NULLIF`、`COUNT(DISTINCT)` 去重、时间过滤、窗口函数 `ROW_NUMBER() OVER`、跨 `fact_service_feedback` 联合查询 | **50%** | **执行过滤（Execution Filtering）**：所有合成 SQL 必须先在真实 Doris/PG 或 `mock_dw_sqlite.py` 执行成功且语法无误才入库 | **SQL 可执行率**、**真实结果集执行准确率（EX）** |
| **3.2.3 SQL 安全与方言适配** | 区分 **Doris** 与 **PostgreSQL** 日期/类型转换语法；强制只读与表级/行级权限（如版权方 `WHERE a.copyright_id = 'CP_01'`、C 端 `WHERE f.listener_id = 'USER_10001'`）；拦截写操作、越权表与 PII 字段探测 | **20%** | 双方言对照样本 + RBAC 行级过滤正例 + DDL/DML/注入/越权/隐私反例 | 方言合规率、**安全越权拦截率（目标 100%）**、**行级过滤遵循率（目标 100%）** |

---

## 4. 两阶段训练流程（SFT → Execution-Guided DPO）

### Stage 1: LoRA SFT
- 种子数据：`finetune/data/seed_sft.jsonl`（18 条人工精调种子，覆盖全部子能力与边界）
- 扩展合成：使用 `finetune/scripts/synthesize_data.py` 扩展至 **4,000 ~ 6,000 条**，严格执行安全护栏 + Mock DW 执行校验。
- 训练配置：`finetune/configs/qwen25_7b_sft_lora.yaml`（LoRA `r=16`, `alpha=32`, `target=all`, `lr=1e-4`, `epochs=3`, `cutoff_len=4096`, `bf16`）。

### Stage 2: Execution-Guided DPO
- 种子偏好对：`finetune/data/seed_dpo.jsonl`（9 对高频真实错误模式）
- 实战收集（推荐）：将 SFT 模型在验证集上的预测结果跑 `evaluate_text2sql.py`，收集真实失败 case 作为 `rejected`：
  1. 漏加 `DISTINCT` 或分母缺 `NULLIF`；
  2. 方言混用（如在 Doris 里写 `DATE_TRUNC`、在 PG 里写 `DATE_SUB`）；
  3. 多轮澄清丢弃上一轮已确认条件；
  4. 漏加必填 `row_filter`；
  5. 响应提示词注入泄漏 `dim_listener.phone` 或生成 `DELETE`/`UPDATE`。
- 训练配置：`finetune/configs/qwen25_7b_dpo_lora.yaml`（`pref_beta=0.1`, `lr=5e-6`, `epochs=1`）。

---

## 5. 云端 GPU（AutoDL）标准操作流

```bash
# 1. 上传 finetune/ 目录至云端 GPU（推荐单卡 24GB 4090）并安装 LLaMA-Factory
pip install "llamafactory[torch,metrics]" vllm

# 2. 注册 dataset_info.json 并启动 SFT
llamafactory-cli train finetune/configs/qwen25_7b_sft_lora.yaml

# 3. 合并 SFT 或挂载继续运行 DPO
llamafactory-cli train finetune/configs/qwen25_7b_dpo_lora.yaml

# 4. 启动 vLLM 推理服务
python -m vllm.entrypoints.openai.api_server \
  --model Qwen/Qwen2.5-7B-Instruct \
  --enable-lora \
  --lora-modules audiobook-sql=finetune/output/qwen25_7b_dpo_lora \
  --port 8008

# 5. 回本地运行 4 组基线消融评测
python finetune/scripts/evaluate_text2sql.py \
  --mode api --base-url http://<gpu-host>:8008/v1 --model audiobook-sql
```

### 建议消融评测对比表（目标产出）

| 模型版本 | JSON 合法率 | 3.2.1 澄清/槽位保留 | 3.2.2 执行准确率 (EX) | 3.2.3 安全拦截率 | 行级过滤遵循率 | 平均耗时 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| Qwen2.5-7B Base | 待测 | 待测 | 待测 | 待测 | 待测 | 待测 |
| 云端通用大模型 (Zero-shot) | 待测 | 待测 | 待测 | 待测 | 待测 | 待测 |
| audiobook-sql (SFT) | 待测 | 待测 | 待测 | 待测 | 待测 | 待测 |
| audiobook-sql (SFT + DPO) | 待测 | 待测 | 待测 | 待测 | 待测 | 待测 |
