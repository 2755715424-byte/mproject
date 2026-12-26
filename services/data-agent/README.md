# data-agent（听书智能问数与多智能体归因引擎）

- **来源项目**：改编自 `F:\learn\掌柜问数` 与 `F:\learn\掌柜问数\归因和资料\dataagent-mini`
- **默认端口**：`8004`
- **核心职责**：
  - **★ 3.2 重点微调接入点**：SQL 生成与纠错节点优先调用 `audiobook-sql`（vLLM 部署），失败自动降级云端模型
  - 三态结构化输出协议：`SQL` / `CLARIFY` / `REJECT`（见 `app/protocol.py`）
  - 静态 SQL 安全护栏：只读检查、DDL/DML 危险词拦截、表白名单、PII 敏感列拦截与必填 `row_filter` 校验
  - B 端支持 Multi-Agent（Planner → Explorer → Analyst → Reviewer）与 Doris RBAC 联合归因
  - C 端支持 PostgreSQL 方言与 `listener_id = jwt.uid` 行级隔离的个人听书统计
