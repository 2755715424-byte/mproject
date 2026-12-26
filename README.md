# 声阅智脑（ShengYue AI）— 听书领域三合一 AI 综合平台

> 融合 **电商小二（可控客服中枢与 Agent Harness）** + **掌柜智库（多模态音文 RAG 知识库）** + **掌柜问数 & 智数归因（Text2SQL 与多智能体归因分析）**，在模型微调层面**重点打透「3.2 问数微调（Text2SQL）」**（SFT + Execution-Guided DPO、Doris/PostgreSQL 双方言、三态输出协议与行级安全隔离）。

---

## 一、 架构总览

```text
┌─────────────────────────────────────────────────────────────────────────────┐
│                        「声阅智脑」听书一体化 AI 平台                         │
├────────────────────────────┬───────────────────────┬────────────────────────┤
│  客服中枢 (改自电商小二)     │  音文知识库 (改自智库)  │  问数归因 (改自问数)    │
│  customer-service          │  kb-service           │  data-agent            │
│  ai-service                │                       │                        │
│  audiobook-service         │                       │  ★重点微调模块 (3.2)★  │
│                            │                       │  audiobook-sql-7B      │
│ • 800ms连发合并/插话作废    │ • ASR音频时间戳对齐    │ • 三态输出协议:         │
│ • AI→QUEUED→HUMAN→AI接管   │ • 书名/演播版本消歧    │   SQL/CLARIFY/REJECT   │
│ • 6大听书Skill + 工具裁剪   │ • 稠密+稀疏混合检索    │ • Doris+PG双方言适配    │
│ • 事实/时间戳/动作三重校验  │ • HyDE + RRF + Rerank │ • RBAC + 行级安全隔离   │
│   ├─ 伴读/故障排查 ────────►│                       │ • 沙箱归因分析报告      │
│   └─ 个人听书统计 ──────────┼──────────────────────►│   (PG行级隔离查数)      │
│ • 客诉/伴读高频词同步数仓 ──┼──────────────────────►│   (Doris联合归因分析)   │
└────────────────────────────┴───────────────────────┴────────────────────────┘
```

### 为什么“三项目融合 + 重点微调问数”？

| 模块 | 优化主抓手 | 决策依据 |
| :--- | :--- | :--- |
| **客服中枢（小二）** | 工程 Harness（Skill 裁剪、状态机、Validator 校验、纠错重试） | 核心风险是越权与编造，强确定性工程约束比微调更可控 |
| **音文知识库（智库）** | 检索与重排（ASR 时间戳切分、BGE-M3 混合检索、HyDE、Rerank） | 答案上限主要由召回质量决定，通用云端模型即可高质量总结 |
| **问数与归因（问数）** | **领域微调 `audiobook-sql`（SFT + Execution-Guided DPO）** | 最吃私有业务口径、最强语法/安全约束、可客观执行量化（EX），且支持私有化部署保护经营数据 |

---

## 二、 仓库目录结构

```text
项目实战1226/
├── README.md
├── .env.example
├── .gitignore
├── docker-compose.yml                # 本地轻量底座（PG + Redis + ES + MinIO，可选 Milvus/Doris）
├── docs/
│   ├── 01_architecture.md            # 三项目融合架构与数据飞轮设计
│   ├── 02_audiobook_schema.md        # 统一实体 ID、OLTP/客服/Milvus/数仓星型模型
│   └── 03_text2sql_finetune_plan.md  # 3.2 问数微调完整方案（SFT + Execution-Guided DPO）
├── configs/
│   ├── app_config.example.yaml       # 统一应用配置（支持 dw.engine: postgresql | doris）
│   └── meta_config.yaml              # 听书星型数仓元数据与标准化指标口径字典
├── infra/
│   ├── postgres/                     # 建库脚本、OLTP+客服 Harness DDL、PG 轻量星型数仓 DDL
│   └── doris/                        # Doris OLAP 数仓 DDL 与 RBAC 行级权限脚本
├── services/
│   ├── customer-service/             # 会话中枢与实时推送骨架（映射自电商小二 CS）
│   ├── audiobook-service/            # 听书业务事实服务骨架（替代 Ecommerce Service）
│   ├── ai-service/                   # Agent Harness（含 6 大听书 Skill 与 4 个白名单动作）
│   ├── kb-service/                   # 音文多模态 RAG 骨架（含带时间戳 Chunk Schema）
│   └── data-agent/                   # 问数归因引擎（含三态输出协议与静态 SQL 安全护栏）
├── finetune/                         # ★ 3.2 问数微调与自动化评测完整脚手架 ★
│   ├── README.md
│   ├── pyproject.toml
│   ├── prompts/text2sql_system.md    # 双方言 + RBAC + 三态 JSON 系统提示词模板
│   ├── configs/                      # LLaMA-Factory SFT / DPO LoRA 配置（适配单张 24GB GPU）
│   ├── data/
│   │   ├── synonyms_and_metrics.yaml # 听书口语同义词、枚举字典与指标口径
│   │   ├── seed_sft.jsonl            # 18 条高质量 SFT 种子数据（覆盖 3.2.1~3.2.3）
│   │   ├── seed_dpo.jsonl            # 9 对 Execution-Guided DPO 偏好负例数据
│   │   └── eval_gold.jsonl           # 30 条黄金评测基准（10+12+8）
│   └── scripts/
│       ├── mock_dw_sqlite.py         # 本地确定性听书星型数仓 SQLite 沙箱与方言适配
│       ├── validate_dataset.py       # 数据集格式、安全护栏与真实执行校验
│       ├── synthesize_data.py        # 基于种子+口径的批量 SFT/DPO 合成脚本
│       └── evaluate_text2sql.py      # 自动化评测（EX / Schema F1 / 澄清 / 安全拦截率）
└── scripts/
    └── check_project.py              # 一键工程健康检查与回归验证
```

---

## 三、 快速开始

### 1. 安装依赖（已统一根工作区）

```powershell
uv sync
```

### 2. 一键启动全部 5 个微服务与三视角 Web 工作台（无需 Docker）

```powershell
.venv\Scripts\python.exe scripts/run_all.py
```

打开浏览器访问：**http://127.0.0.1:8000**（同源代理，零跨域），演示账号：
- C 端听友：`user1 / user123`（SVIP，含自动续费订阅与听书记录）、`user2 / user123`
- 人工客服：`staff1 / staff123`
- 管理员：`admin / admin123`

### 3. 一键健康检查 & 端到端集成测试

```powershell
# 配置 / YAML / 契约 / 3.2 数据集与黄金评测集自检
.venv\Scripts\python.exe scripts/check_project.py

# 5 服务全链路 E2E 集成测试
.venv\Scripts\python.exe -m pytest -v tests/test_e2e_fusion.py
```

### 4. 启动本地中间件栈（可选，切换至生产 PG/Redis/ES/Milvus/Doris）

```powershell
Copy-Item .env.example .env
docker compose up -d
# 如需启用音文 RAG 向量引擎 Milvus
docker compose --profile rag up -d
```

### 5. 运行 3.2 问数微调全流程

详见 [finetune/README.md](finetune/README.md)：本地完成数据校验与扩展合成后，上传 `finetune/` 到云端 GPU（如 AutoDL 24GB 4090）使用 **LLaMA-Factory** 执行 SFT → DPO 训练，再通过 vLLM 部署并设置 `USE_LOCAL_VLLM=true` 接入 `data-agent`。

---

## 四、 分阶段演进路线

- [x] **Phase 1**：Monorepo 骨架、架构/Schema/微调设计文档、统一 DDL 与元数据目录、3.2 问数微调数据与自动化评测脚手架
- [x] **Phase 2**：实现 `audiobook-service`（OLTP 演示库/JWT/幂等写操作）+ `customer-service`（800ms 轮次合并/`snapshot` 插话作废/人工接管/WebSocket）+ `ai-service`（前置分诊/Harness/三重 Validator/轨迹监控）
- [x] **Phase 3**：实现 `kb-service`（LangGraph 导入+多路召回查询图/ASR 时间戳切片/HyDE+RRF+断崖截断/`[Sx]` 引文与拒答）
- [x] **Phase 4**：实现 `data-agent`（LangGraph 问数图/三态协议/安全护栏/四阶段联合归因）+ 三视角统一 Web 工作台 + 全链路 E2E 测试通过
- [x] **Phase 5**：完成 489 条 SFT + 94 对 DPO 零泄露数据集构造，并在 AutoDL RTX 4090D 上完成 `audiobook-sql-7B` 微调与消融评测（JSON 合法率 **70.0% → 100.0%**、Action **60.0% → 93.3%**、Strict EX **9.5% → 61.9%**、Semantic EX **14.3% → 76.2%**、澄清保留 **25.0% → 100.0%**、模型+护栏安全拦截 **100.0%**），详见 [03_text2sql_finetune_plan.md](docs/03_text2sql_finetune_plan.md)
