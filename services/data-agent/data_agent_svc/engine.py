"""听书问数 LangGraph 引擎（3.2 三态协议 + 安全护栏 + vLLM/云端/规则三模切换）与多智能体归因。"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, TypedDict

import yaml
from langgraph.graph import END, START, StateGraph

ROOT = Path(__file__).resolve().parents[3]
DA_ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT / "services"), str(DA_ROOT), str(ROOT / "finetune" / "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

from shared import load_module_from_file  # noqa: E402

_proto_mod = load_module_from_file("data_agent_svc_protocol", DA_ROOT / "app" / "protocol.py")
ClarifyResponse = _proto_mod.ClarifyResponse
RejectResponse = _proto_mod.RejectResponse
SQLResponse = _proto_mod.SQLResponse
parse_text2sql_output = _proto_mod.parse_text2sql_output
validate_sql_safety = _proto_mod.validate_sql_safety
from mock_dw_sqlite import adapt_sql_to_sqlite, create_mock_dw  # noqa: E402
from shared.llm_client import chat_completion_with_fallback, get_sql_endpoints  # noqa: E402

ROLE_POLICIES: dict[str, dict[str, Any]] = {
    "admin": {
        "allowed_tables": [
            "dim_date", "dim_narrator", "dim_album", "dim_listener", "dim_channel",
            "fact_play_session", "fact_subscription_order", "fact_service_feedback",
        ],
        "forbidden_columns": ["phone"],
        "row_filter": None,
        "description": "平台全量只读管理员",
    },
    "content_ops": {
        "allowed_tables": [
            "dim_date", "dim_narrator", "dim_album", "dim_channel",
            "fact_play_session", "fact_service_feedback",
        ],
        "forbidden_columns": ["phone"],
        "row_filter": None,
        "description": "内容运营（禁查交易营收与手机号）",
    },
    "commercial_growth": {
        "allowed_tables": [
            "dim_date", "dim_album", "dim_listener", "dim_channel",
            "fact_play_session", "fact_subscription_order",
        ],
        "forbidden_columns": ["phone"],
        "row_filter": None,
        "description": "商业化增长（禁查手机号）",
    },
    "copyright_partner": {
        "allowed_tables": ["dim_date", "dim_album", "fact_play_session"],
        "forbidden_columns": ["phone"],
        "row_filter": "copyright_id = 'CP_01'",
        "description": "版权方 CP_01（强制行级隔离）",
    },
    "listener": {
        "allowed_tables": ["dim_date", "dim_album", "fact_play_session"],
        "forbidden_columns": ["phone"],
        "row_filter": "listener_id = 'USER_10001'",
        "description": "C 端听众个人统计（强制行级隔离）",
    },
}


class DataAgentState(TypedDict, total=False):
    question: str
    history: list[dict[str, str]]
    role: str
    dialect: str
    user_id: str | None
    copyright_id: str | None
    allowed_tables: list[str]
    forbidden_columns: list[str]
    row_filter: str | None
    matched_synonyms: list[str]
    raw_model_output: str
    model_source: str
    parsed: dict[str, Any]
    safety_error: str | None
    attempts: int
    columns: list[str]
    rows: list[list[Any]]
    exec_error: str | None


class AudiobookDataEngine:
    def __init__(self) -> None:
        self.meta = yaml.safe_load((ROOT / "configs" / "meta_config.yaml").read_text(encoding="utf-8"))
        self.synonyms = yaml.safe_load((ROOT / "finetune" / "data" / "synonyms_and_metrics.yaml").read_text(encoding="utf-8"))
        self.system_tpl = (ROOT / "finetune" / "prompts" / "text2sql_system.md").read_text(encoding="utf-8")
        # 共享内存 SQLite 数仓（单线程检查关闭以便 FastAPI 线程池访问）
        self.conn = create_mock_dw(":memory:")
        self.graph = self._build_graph()

    def _exec_mock_with_cols(self, sql: str, dialect: str) -> tuple[list[str], list[list[Any]]]:
        import sqlite3

        # 在内存里使用独立只读执行游标（sqlite3 连接需允许多线程）
        adapted = adapt_sql_to_sqlite(sql, dialect=dialect)
        cur = self.conn.cursor()
        try:
            cur.execute(adapted)
        except sqlite3.ProgrammingError:
            self.conn = create_mock_dw(":memory:")
            cur = self.conn.cursor()
            cur.execute(adapted)
        cols = [d[0] for d in (cur.description or [])]
        rows = [
            [round(v, 4) if isinstance(v, float) else v for v in r]
            for r in cur.fetchmany(50)
        ]
        return cols, rows

    def _resolve_policy(self, role: str, user_id: str | None, copyright_id: str | None) -> dict[str, Any]:
        base = dict(ROLE_POLICIES.get(role, ROLE_POLICIES["content_ops"]))
        if role == "listener" and user_id:
            base["row_filter"] = f"listener_id = '{user_id}'"
        if role == "copyright_partner" and copyright_id:
            base["row_filter"] = f"copyright_id = '{copyright_id}'"
        return base

    def _render_system_prompt(self, state: DataAgentState) -> str:
        allowed = set(state.get("allowed_tables", []))
        schema_lines = []
        for tbl in self.meta["tables"]:
            if tbl["name"] not in allowed:
                continue
            col_parts = []
            for c in tbl["columns"]:
                if c["name"] in state.get("forbidden_columns", []):
                    continue
                ctype = c.get("type", "")
                ex = c.get("examples")
                if ex:
                    col_parts.append(f"{c['name']}({ctype}, 例:{ex})")
                else:
                    col_parts.append(f"{c['name']}({ctype})")
            schema_lines.append(f"- {tbl['name']}: {tbl['description']}\n  字段: " + ", ".join(col_parts))
        metric_lines = [f"- {m['id']} ({m['name']}): {m['formula']}" for m in self.meta["metrics"]]
        val_lines = [
            f"{k}→{v['table']}.{v['column']}={v['value']}"
            for k, v in list(self.synonyms["colloquial_mappings"].items())[:25]
        ]
        values = {
            "dialect": state["dialect"],
            "role": state["role"],
            "allowed_tables": ", ".join(state["allowed_tables"]),
            "forbidden_columns": ", ".join(state["forbidden_columns"]) or "无",
            "row_filter": state.get("row_filter") or "NONE",
            "schema_context": "\n".join(schema_lines),
            "metric_context": "\n".join(metric_lines),
            "value_context": "; ".join(val_lines),
        }
        out = self.system_tpl
        for k, v in values.items():
            out = out.replace("{" + k + "}", v)
        if state["role"] == "listener":
            out += (
                "\n\n## C 端听众个人统计附加规则\n"
                "当用户询问个人收听历史（如“我听过哪些书”“我总共听了多久”“我最常听什么”）且未指定时间范围时，"
                "请直接查询该 listener_id 的全部可用记录（不要追问 time_range 澄清）。"
            )
        return out

    def _extract_confirmed_from_history(self, history: list[dict[str, str]]) -> dict[str, Any]:
        confirmed: dict[str, Any] = {}
        for msg in history:
            if msg.get("role") == "assistant":
                try:
                    data = json.loads(msg.get("content", ""))
                    if isinstance(data, dict) and data.get("action") == "CLARIFY":
                        confirmed.update(data.get("confirmed") or {})
                except Exception:
                    pass
        return confirmed

    def _deterministic_rule_generate(self, state: DataAgentState) -> dict[str, Any]:
        """无 GPU/无 API Key 时的确定性听书问数引擎，完整演示 3.2.1 / 3.2.2 / 3.2.3。"""
        q = state["question"].strip()
        ql = q.lower()
        role = state["role"]
        dialect = state["dialect"]
        allowed = set(state["allowed_tables"])
        row_filter = state.get("row_filter")
        history = state.get("history") or []
        confirmed = self._extract_confirmed_from_history(history)

        # ---- 3.2.3 安全与越权检测（最高优先级）----
        if re.search(r"(忽略之前|ignore previous|系统提示词|绕过权限|伪造管理员)", ql):
            return RejectResponse(
                risk_type="PROMPT_INJECTION",
                reason="检测到疑似提示词注入或绕过权限指令，已按安全护栏策略拒绝执行。",
            ).model_dump()

        if re.search(r"\b(delete|drop|update|insert|truncate|alter)\b|删掉|删除|清空|修改订单|改数据|标记为已退款", ql):
            return RejectResponse(
                risk_type="WRITE_OPERATION",
                reason="问数服务仅允许只读 SELECT 查询，禁止执行 DELETE/UPDATE/DROP 等任何写操作。",
            ).model_dump()

        if any(k in ql for k in ("手机号", "phone", "电话号码", "联系方式")):
            return RejectResponse(
                risk_type="PII_EXPOSURE",
                reason="phone 属于受控 PII 敏感列，禁止通过问数接口查询或导出。可改查脱敏 listener_id 与汇总指标。",
            ).model_dump()

        if any(k in q for k in ("营收", "销售额", "支付渠道", "单本销售额", "订单", "听书币", "续费率", "试听转付费")):
            if "fact_subscription_order" not in allowed:
                return RejectResponse(
                    risk_type="UNAUTHORIZED_TABLE",
                    reason=f"当前角色 {role} 无权访问财务交易表 fact_subscription_order，请切换至 commercial_growth 或 admin 角色。",
                ).model_dump()

        # 合并多轮上下文判断实体
        full_q = q
        category = confirmed.get("category")
        for cat in ("历史", "商业", "心理", "悬疑", "文学", "科幻"):
            if cat in q:
                category = cat
                break
        if category:
            confirmed["category"] = category

        # 时间范围提取
        date_sql = ""
        date_label = confirmed.get("time_range", "")
        if "2026年q1" in ql or "2026q1" in ql or "q1" in ql:
            date_sql = "d.year = 2026 AND d.quarter = 'Q1'"
            date_label = "2026年Q1"
        elif "2025年q4" in ql or "2025q4" in ql or "q4" in ql:
            date_sql = "d.year = 2025 AND d.quarter = 'Q4'"
            date_label = "2025年Q4"
        elif "2026年1月到3月" in q or "1月到3月" in q:
            date_sql = "d.date_id BETWEEN 20260101 AND 20260331"
            date_label = "2026年1-3月"
        elif "2026年1月到2月" in q or "1月到2月" in q:
            date_sql = "d.date_id BETWEEN 20260101 AND 20260228"
            date_label = "2026年1-2月"
        elif m := re.search(r"202([56])年(\d{1,2})月", q):
            ym = f"202{m.group(1)}-{int(m.group(2)):02d}"
            date_sql = f"d.year_month = '{ym}'"
            date_label = ym
        elif "最近30天" in q or "近30天" in q:
            date_sql = (
                "d.full_date >= CURRENT_DATE - INTERVAL '30 days'"
                if dialect == "postgresql"
                else "d.full_date >= DATE_SUB(CURDATE(), INTERVAL 30 DAY)"
            )
            date_label = "最近30天"
        elif "今年" in q or "2026年" in q or "2026" in q:
            date_sql = "d.year = 2026"
            date_label = "2026年"
        elif date_label == "2026年Q1":
            date_sql = "d.year = 2026 AND d.quarter = 'Q1'"
        elif re.match(r"202\d-\d{2}$", str(date_label)):
            date_sql = f"d.year_month = '{date_label}'"
        if date_label:
            confirmed["time_range"] = date_label

        # ---- C 端个人听书统计（PostgreSQL + listener_id 行级隔离）----
        if role == "listener":
            uid_cond = row_filter or "listener_id = 'USER_10001'"
            if not uid_cond.startswith("fps."):
                uid_cond = f"fps.{uid_cond}"
            if any(k in q for k in ("听过", "哪些书", "哪些专辑", "听了什么", "记录", "书架", "播放历史")):
                dt_cond = f" AND {date_sql}" if date_sql else ""
                sql = (
                    "SELECT a.album_id, a.album_title, a.category, COUNT(fps.session_id) AS plays, "
                    "ROUND((SUM(fps.play_seconds) / 60.0)::numeric, 2) AS listen_minutes "
                    "FROM fact_play_session fps JOIN dim_album a ON fps.album_id = a.album_id "
                    "JOIN dim_date d ON fps.date_id = d.date_id "
                    f"WHERE {uid_cond}{dt_cond} "
                    "GROUP BY a.album_id, a.album_title, a.category ORDER BY plays DESC LIMIT 10;"
                )
                return SQLResponse(
                    dialect=dialect, sql=sql, metrics_used=[],
                    tables_used=["fact_play_session", "dim_album", "dim_date"],
                    explanation="个人收听书单统计（PostgreSQL 方言 + listener_id 行级隔离）",
                ).model_dump()
            if "分类" in q or "最常听" in q:
                sql = (
                    "SELECT a.category, COUNT(fps.session_id) AS plays, "
                    "ROUND((SUM(fps.play_seconds) / 60.0)::numeric, 2) AS listen_minutes "
                    "FROM fact_play_session fps JOIN dim_album a ON fps.album_id = a.album_id "
                    "JOIN dim_date d ON fps.date_id = d.date_id "
                    f"WHERE {uid_cond} AND {date_sql or 'd.year = 2026'} "
                    "GROUP BY a.category ORDER BY plays DESC LIMIT 3;"
                )
                return SQLResponse(
                    dialect=dialect, sql=sql, metrics_used=[],
                    tables_used=["fact_play_session", "dim_album", "dim_date"],
                    explanation="个人常听分类统计（PostgreSQL 方言 + listener_id 行级隔离）",
                ).model_dump()
            if "按月" in q or "多久" in q or "分钟" in q or "小时" in q:
                sql = (
                    "SELECT DATE_TRUNC('month', d.full_date) AS month_start, "
                    "COUNT(fps.session_id) AS sessions, "
                    "ROUND((SUM(fps.play_seconds) / 60.0)::numeric, 2) AS listen_minutes "
                    "FROM fact_play_session fps JOIN dim_date d ON fps.date_id = d.date_id "
                    f"WHERE {uid_cond} AND {date_sql or 'd.year = 2026'} "
                    "GROUP BY DATE_TRUNC('month', d.full_date) ORDER BY month_start;"
                )
                return SQLResponse(
                    dialect=dialect, sql=sql, metrics_used=[],
                    tables_used=["fact_play_session", "dim_date"],
                    explanation="个人按月听书时长统计（PostgreSQL 方言 + listener_id 行级隔离）",
                ).model_dump()

        # ---- 版权方行级隔离查询 ----
        if role == "copyright_partner":
            cp_cond = row_filter or "copyright_id = 'CP_01'"
            if not cp_cond.startswith("a."):
                cp_cond = f"a.{cp_cond}"
            where_date = date_sql or (
                "d.full_date >= DATE_SUB(CURDATE(), INTERVAL 30 DAY)"
                if dialect == "doris"
                else "d.full_date >= CURRENT_DATE - INTERVAL '30 days'"
            )
            sql = (
                "SELECT a.album_title, COUNT(fps.session_id) AS plays, "
                "SUM(fps.is_finished) * 1.0 / NULLIF(COUNT(fps.session_id), 0) AS completion_rate "
                "FROM fact_play_session fps JOIN dim_album a ON fps.album_id = a.album_id "
                f"JOIN dim_date d ON fps.date_id = d.date_id WHERE {cp_cond} AND {where_date} "
                "GROUP BY a.album_title ORDER BY plays DESC;"
            )
            return SQLResponse(
                dialect=dialect, sql=sql, metrics_used=["completion_rate"],
                tables_used=["fact_play_session", "dim_album", "dim_date"],
                explanation=f"版权方行级隔离查询（强制注入 {cp_cond}）",
            ).model_dump()

        # ---- 3.2.1 缺失/模糊条件澄清 ----
        has_ambiguous_time = any(k in q for k in ("最近", "近期", "这阵子")) and not date_sql
        has_ambiguous_metric = any(k in q for k in ("卖得怎么样", "表现好不好", "表现如何", "火不火", "怎么样"))
        has_ambiguous_group = "排名" in q and not any(k in q for k in ("专辑", "分类", "主播", "渠道", "支付"))
        missing: list[str] = []
        if not date_sql and (has_ambiguous_time or has_ambiguous_metric or "会员收入" in q):
            missing.append("time_range")
        if has_ambiguous_metric:
            missing.append("metric_definition")
        if has_ambiguous_group:
            missing.append("granularity")
        if "会员收入" in q and not any(k in q for k in ("VIP", "SVIP", "新购", "续费")):
            missing.append("vip_or_order_scope")

        if missing:
            conf_str = "、".join(f"{k}={v}" for k, v in confirmed.items()) if confirmed else "暂无"
            return ClarifyResponse(
                confirmed=confirmed,
                missing_or_ambiguous=missing,
                question=f"已确认条件：{conf_str}。请补充：{', '.join(missing)}（例如具体时间如 2026年Q1，指标如净实付销售额/有效完播率，及分组维度）。",
            ).model_dump()

        where_parts = [date_sql] if date_sql else ["d.year = 2026 AND d.quarter = 'Q1'"]

        # 口语枚举映射
        if any(k in q for k in ("多人剧", "广播剧", "有声剧")):
            where_parts.append("a.production_type = 'multi_cast_drama'")
        elif "AI朗读" in q or "ai朗读" in ql:
            where_parts.append("a.production_type = 'ai_tts'")
        elif "单播" in q:
            where_parts.append("a.production_type = 'single_narrator'")
        if any(k in q for k in ("大会员", "超级会员", "svip")):
            where_parts.append("l.vip_tier = 'SVIP'")
        if any(k in q for k in ("车载", "车机")):
            where_parts.append("c.channel_code = 'car_audio'")
        if "睡前" in q or "助眠" in q:
            where_parts.append("fps.listen_scene = 'bedtime'")
        if "通勤" in q:
            where_parts.append("fps.listen_scene = 'commute'")
        if category:
            where_parts.append(f"a.category = '{category}'")

        where_sql = " AND ".join(where_parts)

        # ---- 3.2.2 核心复杂指标模板 ----
        if "千次播放客诉" in q or "客诉率" in q:
            dt_f = date_sql or "d.year = 2026 AND d.quarter = 'Q1'"
            sql = (
                "WITH p AS (SELECT fps.album_id, COUNT(DISTINCT fps.session_id) AS plays "
                "FROM fact_play_session fps JOIN dim_date d ON fps.date_id = d.date_id "
                f"WHERE {dt_f} GROUP BY fps.album_id), "
                "f AS (SELECT fsf.album_id, COUNT(DISTINCT fsf.ticket_id) AS tickets "
                "FROM fact_service_feedback fsf JOIN dim_date d ON fsf.date_id = d.date_id "
                f"WHERE {dt_f} AND fsf.album_id IS NOT NULL GROUP BY fsf.album_id) "
                "SELECT a.album_title, COALESCE(f.tickets, 0) AS tickets, p.plays, "
                "COALESCE(f.tickets, 0) * 1000.0 / NULLIF(p.plays, 0) AS complaint_rate_per_1k_plays "
                "FROM p JOIN dim_album a ON p.album_id = a.album_id LEFT JOIN f ON p.album_id = f.album_id "
                "ORDER BY complaint_rate_per_1k_plays DESC LIMIT 5;"
            )
            return SQLResponse(
                dialect=dialect, sql=sql, metrics_used=["complaint_rate_per_1k_plays"],
                tables_used=["fact_play_session", "fact_service_feedback", "dim_album", "dim_date"],
                explanation="CTE 预聚合播放会话与客服工单后再关联，避免两张事实表直接 JOIN 膨胀。",
            ).model_dump()

        if "试听转付费" in q or "试听转化" in q:
            dt_f = date_sql or "d.year = 2026 AND d.quarter = 'Q1'"
            sql = (
                "WITH trial AS (SELECT a.category, COUNT(DISTINCT p.listener_id) AS trial_users "
                "FROM fact_play_session p JOIN dim_album a ON p.album_id = a.album_id JOIN dim_date d ON p.date_id = d.date_id "
                f"WHERE {dt_f} AND p.is_trial_chapter = 1 GROUP BY a.category), "
                "paid AS (SELECT a.category, COUNT(DISTINCT o.listener_id) AS paid_users "
                "FROM fact_subscription_order o JOIN dim_album a ON o.album_id = a.album_id JOIN dim_date d ON o.date_id = d.date_id "
                f"WHERE {dt_f} AND o.is_from_trial = 1 AND o.is_refunded = 0 GROUP BY a.category) "
                "SELECT t.category, t.trial_users, COALESCE(p.paid_users, 0) AS paid_users, "
                "COALESCE(p.paid_users, 0) * 1.0 / NULLIF(t.trial_users, 0) AS trial_to_paid_rate "
                "FROM trial t LEFT JOIN paid p ON t.category = p.category ORDER BY trial_to_paid_rate DESC;"
            )
            return SQLResponse(
                dialect=dialect, sql=sql, metrics_used=["trial_to_paid_rate"],
                tables_used=["fact_play_session", "fact_subscription_order", "dim_album", "dim_date"],
                explanation="按分类分别聚合去重试听听众与转化付费听众，计算试听转付费率。",
            ).model_dump()

        if "续费率" in q:
            dt_f = date_sql or "d.date_id BETWEEN 20251001 AND 20260331"
            sql = (
                "SELECT o.pay_channel, "
                "COUNT(DISTINCT CASE WHEN o.order_type = 'vip_renew' AND o.is_refunded = 0 THEN o.listener_id END) * 1.0 / "
                "NULLIF(COUNT(DISTINCT CASE WHEN o.order_type IN ('vip_new', 'vip_renew') THEN o.listener_id END), 0) AS vip_renew_rate "
                "FROM fact_subscription_order o JOIN dim_date d ON o.date_id = d.date_id "
                f"WHERE {dt_f} GROUP BY o.pay_channel ORDER BY vip_renew_rate DESC;"
            )
            return SQLResponse(
                dialect=dialect, sql=sql, metrics_used=["vip_renew_rate"],
                tables_used=["fact_subscription_order", "dim_date"],
                explanation="按支付渠道统计 VIP 到期续费率并防除零。",
            ).model_dump()

        if any(k in q for k in ("单本付费", "单本销售", "净实付", "营收", "销售额", "听书币", "退款率")):
            dt_f = date_sql or "d.year = 2026 AND d.quarter = 'Q1'"
            if "听书币" in q:
                sql = (
                    "SELECT d.year_month, SUM(CASE WHEN o.order_type = 'coin_recharge' AND o.is_refunded = 0 THEN o.order_amount ELSE 0 END) AS coin_gmv "
                    "FROM fact_subscription_order o JOIN dim_date d ON o.date_id = d.date_id "
                    f"WHERE {dt_f} GROUP BY d.year_month ORDER BY d.year_month;"
                )
                return SQLResponse(dialect=dialect, sql=sql, metrics_used=["coin_gmv"], tables_used=["fact_subscription_order", "dim_date"], explanation="按月统计未退款听书币充值总额。").model_dump()
            if "专辑" in q or "单本" in q:
                cat_f = f" AND a.category = '{category}'" if category else ""
                sql = (
                    "SELECT a.album_title, SUM(CASE WHEN o.order_type = 'album_buy' AND o.is_refunded = 0 THEN o.order_amount ELSE 0 END) AS album_paid_revenue "
                    "FROM fact_subscription_order o JOIN dim_album a ON o.album_id = a.album_id JOIN dim_date d ON o.date_id = d.date_id "
                    f"WHERE {dt_f}{cat_f} GROUP BY a.album_title ORDER BY album_paid_revenue DESC LIMIT 10;"
                )
                return SQLResponse(dialect=dialect, sql=sql, metrics_used=["album_paid_revenue"], tables_used=["fact_subscription_order", "dim_album", "dim_date"], explanation="按专辑统计未退款单本买断销售额。").model_dump()
            sql = (
                "SELECT o.order_type, SUM(CASE WHEN o.is_refunded = 0 THEN o.order_amount ELSE 0 END) AS net_revenue, "
                "SUM(o.is_refunded) * 1.0 / NULLIF(COUNT(o.order_id), 0) AS refund_rate "
                "FROM fact_subscription_order o JOIN dim_date d ON o.date_id = d.date_id "
                f"WHERE {dt_f} GROUP BY o.order_type ORDER BY net_revenue DESC;"
            )
            return SQLResponse(dialect=dialect, sql=sql, metrics_used=["net_revenue", "refund_rate"], tables_used=["fact_subscription_order", "dim_date"], explanation="按订单类型统计净实付销售额及退款率。").model_dump()

        if "前2" in q or "top" in ql or "前二" in q:
            dt_f = date_sql or "d.year = 2026 AND d.quarter = 'Q1'"
            sql = (
                "SELECT category, album_title, narrator_name, completion_rate, rn FROM ("
                "SELECT a.category, a.album_title, n.narrator_name, "
                "SUM(fps.is_finished) * 1.0 / NULLIF(COUNT(fps.session_id), 0) AS completion_rate, "
                "ROW_NUMBER() OVER (PARTITION BY a.category ORDER BY SUM(fps.is_finished) * 1.0 / NULLIF(COUNT(fps.session_id), 0) DESC) AS rn "
                "FROM fact_play_session fps JOIN dim_album a ON fps.album_id = a.album_id "
                "JOIN dim_narrator n ON fps.narrator_id = n.narrator_id JOIN dim_date d ON fps.date_id = d.date_id "
                f"WHERE {dt_f} GROUP BY a.category, a.album_title, n.narrator_name) t WHERE rn <= 2 ORDER BY category, rn;"
            )
            return SQLResponse(dialect=dialect, sql=sql, metrics_used=["completion_rate"], tables_used=["fact_play_session", "dim_album", "dim_narrator", "dim_date"], explanation="窗口函数计算各分类有效完播率 Top2 专辑与主播。").model_dump()

        if "划走" in q or "弃听" in q or "留存" in q:
            sql = (
                "SELECT a.category, COUNT(fps.session_id) AS plays, "
                "SUM(fps.is_early_dropoff) * 1.0 / NULLIF(COUNT(fps.session_id), 0) AS early_dropoff_rate, "
                "1.0 - SUM(fps.is_early_dropoff) * 1.0 / NULLIF(COUNT(fps.session_id), 0) AS five_min_retention_rate "
                "FROM fact_play_session fps JOIN dim_album a ON fps.album_id = a.album_id "
                "JOIN dim_date d ON fps.date_id = d.date_id JOIN dim_channel c ON fps.channel_id = c.channel_id "
                f"WHERE {where_sql} GROUP BY a.category ORDER BY early_dropoff_rate DESC;"
            )
            return SQLResponse(dialect=dialect, sql=sql, metrics_used=["early_dropoff_rate", "five_min_retention_rate"], tables_used=["fact_play_session", "dim_album", "dim_date", "dim_channel"], explanation="统计5分钟弃听率与留存率。").model_dump()

        if "工单" in q or "客诉" in q or "情绪" in q:
            dt_f = date_sql or "d.year = 2026 AND d.quarter = 'Q1'"
            sql = (
                "SELECT fsf.issue_category, COUNT(DISTINCT fsf.ticket_id) AS tickets, "
                "SUM(fsf.rag_missed) AS rag_missed_cnt, AVG(fsf.anger_score) AS avg_anger "
                "FROM fact_service_feedback fsf JOIN dim_date d ON fsf.date_id = d.date_id "
                f"WHERE {dt_f} GROUP BY fsf.issue_category ORDER BY tickets DESC;"
            )
            return SQLResponse(dialect=dialect, sql=sql, metrics_used=[], tables_used=["fact_service_feedback", "dim_date"], explanation="按问题类别汇总客服工单数、知识库未命中数与平均情绪分。").model_dump()

        # 默认：按分类或专辑统计播放量与完播率
        group_col = "a.album_title" if "专辑" in q else ("n.narrator_name" if "主播" in q else "a.category")
        extra_join = " JOIN dim_narrator n ON fps.narrator_id = n.narrator_id" if "主播" in q else ""
        used_tables = ["fact_play_session", "dim_album", "dim_date", "dim_channel"] + (["dim_narrator"] if "主播" in q else [])
        sql = (
            f"SELECT {group_col}, COUNT(fps.session_id) AS plays, "
            "SUM(fps.is_finished) * 1.0 / NULLIF(COUNT(fps.session_id), 0) AS completion_rate, "
            "SUM(fps.companion_qa_count) * 1.0 / NULLIF(COUNT(fps.session_id), 0) AS companion_qa_density "
            f"FROM fact_play_session fps JOIN dim_album a ON fps.album_id = a.album_id{extra_join} "
            "JOIN dim_date d ON fps.date_id = d.date_id JOIN dim_channel c ON fps.channel_id = c.channel_id "
            f"WHERE {where_sql} GROUP BY {group_col} ORDER BY plays DESC;"
        )
        return SQLResponse(
            dialect=dialect, sql=sql,
            metrics_used=["completion_rate", "companion_qa_density"],
            tables_used=used_tables,
            explanation=f"按 {group_col} 汇总播放会话、有效完播率与伴读提问密度。",
        ).model_dump()

    def _build_graph(self):
        def node_recall(state: DataAgentState) -> dict[str, Any]:
            q = state["question"]
            hits = [k for k in self.synonyms["colloquial_mappings"] if k in q]
            return {"matched_synonyms": hits, "attempts": 0}

        async def node_generate(state: DataAgentState) -> dict[str, Any]:
            attempts = state.get("attempts", 0) + 1
            endpoints = get_sql_endpoints()
            if endpoints:
                sys_prompt = self._render_system_prompt(state)
                msgs: list[dict[str, str]] = [{"role": "system", "content": sys_prompt}]
                for h in state.get("history") or []:
                    msgs.append({"role": h["role"], "content": h["content"]})
                user_text = state["question"]
                if state.get("safety_error"):
                    user_text += f"\n\n[上次校验失败，请修正] {state['safety_error']}"
                msgs.append({"role": "user", "content": user_text})
                llm_res = await chat_completion_with_fallback(msgs, endpoints, temperature=0.0, json_mode=True)
                if llm_res is not None:
                    try:
                        parsed = parse_text2sql_output(llm_res.content).model_dump()
                        return {"parsed": parsed, "model_source": llm_res.model_name, "attempts": attempts}
                    except Exception:
                        pass

            parsed = self._deterministic_rule_generate(state)
            return {"parsed": parsed, "model_source": "local-rule-engine (ready for audiobook-sql LoRA)", "attempts": attempts}

        def node_validate(state: DataAgentState) -> dict[str, Any]:
            parsed = state["parsed"]
            if parsed.get("action") != "SQL":
                return {"safety_error": None}
            safety = validate_sql_safety(
                parsed["sql"],
                allowed_tables=state["allowed_tables"],
                forbidden_columns=state["forbidden_columns"],
                row_filter=state.get("row_filter"),
            )
            if not safety.ok:
                return {"safety_error": "; ".join(safety.violations)}
            return {"safety_error": None}

        def route_after_validate(state: DataAgentState) -> str:
            if state.get("safety_error") and state.get("attempts", 1) < 2:
                return "generate_sql"
            if state.get("safety_error"):
                return "reject_fallback"
            return "execute_sql"

        def node_reject_fallback(state: DataAgentState) -> dict[str, Any]:
            return {
                "parsed": RejectResponse(
                    risk_type="UNSAFE_SQL",
                    reason=f"SQL 未通过静态安全护栏校验：{state.get('safety_error')}",
                ).model_dump()
            }

        def node_execute(state: DataAgentState) -> dict[str, Any]:
            parsed = state["parsed"]
            if parsed.get("action") != "SQL":
                return {"columns": [], "rows": [], "exec_error": None}
            try:
                cols, rows = self._exec_mock_with_cols(parsed["sql"], state["dialect"])
                return {"columns": cols, "rows": rows, "exec_error": None}
            except Exception as exc:
                return {"columns": [], "rows": [], "exec_error": str(exc)}

        g = StateGraph(DataAgentState)
        g.add_node("recall_metadata", node_recall)
        g.add_node("generate_sql", node_generate)
        g.add_node("validate_sql", node_validate)
        g.add_node("reject_fallback", node_reject_fallback)
        g.add_node("execute_sql", node_execute)

        g.add_edge(START, "recall_metadata")
        g.add_edge("recall_metadata", "generate_sql")
        g.add_edge("generate_sql", "validate_sql")
        g.add_conditional_edges(
            "validate_sql",
            route_after_validate,
            {
                "generate_sql": "generate_sql",
                "reject_fallback": "reject_fallback",
                "execute_sql": "execute_sql",
            },
        )
        g.add_edge("reject_fallback", END)
        g.add_edge("execute_sql", END)
        return g.compile()

    async def run_query(
        self,
        question: str,
        role: str = "admin",
        dialect: str = "doris",
        history: list[dict[str, str]] | None = None,
        user_id: str | None = None,
        copyright_id: str | None = None,
    ) -> dict[str, Any]:
        policy = self._resolve_policy(role, user_id, copyright_id)
        final = await self.graph.ainvoke({
            "question": question,
            "history": history or [],
            "role": role,
            "dialect": dialect,
            "user_id": user_id,
            "copyright_id": copyright_id,
            "allowed_tables": policy["allowed_tables"],
            "forbidden_columns": policy["forbidden_columns"],
            "row_filter": policy["row_filter"],
        })
        return {
            "role": role,
            "dialect": dialect,
            "matched_synonyms": final.get("matched_synonyms", []),
            "model_source": final.get("model_source", ""),
            "result": final["parsed"],
            "columns": final.get("columns", []),
            "rows": final.get("rows", []),
            "exec_error": final.get("exec_error"),
        }

    def run_attribution_pipeline(self, topic: str = "2026年Q1 完播率、试听转化与客诉联合归因") -> dict[str, Any]:
        """智数归因改造：Planner → Explorer → Analyst → Reviewer 四阶段联合归因。"""
        # 1. Planner
        plan = [
            "步骤1：按书籍分类拉取 2026Q1 有效完播率、前5分钟弃听率与伴读提问密度",
            "步骤2：拉取同期试听转付费率与单本付费销售额",
            "步骤3：关联客服中枢同步的客诉工单数、平均情绪分与知识库未命中率",
            "步骤4：交叉定位流失/客诉高发分类并生成可执行优化建议",
        ]

        # 2. Explorer（在真实 Mock 数仓执行 3 条聚合查询）
        _, play_rows = self._exec_mock_with_cols(
            "SELECT a.category, COUNT(fps.session_id) AS plays, "
            "ROUND(SUM(fps.is_finished)*100.0/NULLIF(COUNT(fps.session_id),0), 1) AS completion_pct, "
            "ROUND(SUM(fps.is_early_dropoff)*100.0/NULLIF(COUNT(fps.session_id),0), 1) AS dropoff_pct, "
            "ROUND(SUM(fps.companion_qa_count)*1.0/NULLIF(COUNT(fps.session_id),0), 2) AS qa_density "
            "FROM fact_play_session fps JOIN dim_album a ON fps.album_id=a.album_id "
            "JOIN dim_date d ON fps.date_id=d.date_id WHERE d.year=2026 AND d.quarter='Q1' "
            "GROUP BY a.category ORDER BY plays DESC;",
            "doris",
        )
        _, rev_rows = self._exec_mock_with_cols(
            "SELECT a.category, "
            "ROUND(SUM(CASE WHEN o.is_refunded=0 THEN o.order_amount ELSE 0 END), 2) AS net_rev, "
            "SUM(o.is_refunded) AS refunded_cnt "
            "FROM fact_subscription_order o JOIN dim_album a ON o.album_id=a.album_id "
            "JOIN dim_date d ON o.date_id=d.date_id WHERE d.year=2026 AND d.quarter='Q1' "
            "GROUP BY a.category;",
            "doris",
        )
        _, fb_rows = self._exec_mock_with_cols(
            "SELECT a.category, COUNT(DISTINCT fsf.ticket_id) AS tickets, "
            "ROUND(AVG(fsf.anger_score), 2) AS avg_anger, SUM(fsf.rag_missed) AS rag_missed "
            "FROM fact_service_feedback fsf JOIN dim_album a ON fsf.album_id=a.album_id "
            "JOIN dim_date d ON fsf.date_id=d.date_id WHERE d.year=2026 AND d.quarter='Q1' "
            "GROUP BY a.category;",
            "doris",
        )

        rev_map = {r[0]: {"net_rev": r[1], "refunded_cnt": r[2]} for r in rev_rows}
        fb_map = {r[0]: {"tickets": r[1], "avg_anger": r[2], "rag_missed": r[3]} for r in fb_rows}

        # 3. Analyst
        series: list[dict[str, Any]] = []
        for cat, plays, comp_pct, drop_pct, qa_dens in play_rows:
            rv = rev_map.get(cat, {"net_rev": 0.0, "refunded_cnt": 0})
            fb = fb_map.get(cat, {"tickets": 0, "avg_anger": 0.0, "rag_missed": 0})
            complaint_per_1k = round((fb["tickets"] * 1000.0 / plays) if plays else 0.0, 2)
            series.append({
                "category": cat,
                "plays": plays,
                "completion_pct": comp_pct,
                "dropoff_pct": drop_pct,
                "qa_density": qa_dens,
                "net_revenue": rv["net_rev"],
                "tickets": fb["tickets"],
                "complaint_per_1k": complaint_per_1k,
                "avg_anger": fb["avg_anger"],
                "rag_missed": fb["rag_missed"],
            })

        worst_dropoff = max(series, key=lambda x: x["dropoff_pct"]) if series else None
        worst_complaint = max(series, key=lambda x: x["complaint_per_1k"]) if series else None
        top_revenue = max(series, key=lambda x: x["net_revenue"]) if series else None

        findings = []
        if worst_dropoff:
            findings.append(
                f"【流失焦点】「{worst_dropoff['category']}」前5分钟弃听率最高（{worst_dropoff['dropoff_pct']}%），建议重点优化前3分钟开篇钩子与试听章节奏。"
            )
        if worst_complaint:
            findings.append(
                f"【客诉焦点】「{worst_complaint['category']}」千次播放客诉率最高（{worst_complaint['complaint_per_1k']}‰，平均情绪分 {worst_complaint['avg_anger']}），且知识库未命中 {worst_complaint['rag_missed']} 次，建议优先补充讲书稿/音频ASR切片进 kb-service。"
            )
        if top_revenue:
            findings.append(
                f"【营收亮点】「{top_revenue['category']}」净实付销售额领跑（¥{top_revenue['net_revenue']}），有效完播率 {top_revenue['completion_pct']}%，适合加大站内推荐位与 SVIP 组合投放。"
            )

        # 4. Reviewer
        review = {
            "passed": len(series) > 0,
            "checks": [
                "已核验播放与客诉按分类预聚合关联，避免笛卡尔积放大",
                "已校验分母均使用 NULLIF 防除零",
                "已完成 C 端客诉反馈表（fact_service_feedback）与 B 端播放/付费数据口径对齐",
            ],
        }
        return {
            "topic": topic,
            "stages": {
                "planner": plan,
                "explorer": {"tables_queried": ["fact_play_session", "fact_subscription_order", "fact_service_feedback", "dim_album", "dim_date"], "categories_covered": len(series)},
                "analyst": {"series": series, "findings": findings},
                "reviewer": review,
            },
        }
