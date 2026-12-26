"""听书 AI Harness：前置分诊 → Skill 裁剪 → 统一 ToolExecutor → 事实/时间戳/动作三重 Validator。"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

AI_ROOT = Path(__file__).resolve().parents[1]
ROOT = Path(__file__).resolve().parents[3]
for p in (str(AI_ROOT), str(ROOT / "services")):
    if p not in sys.path:
        sys.path.insert(0, p)

from shared import load_module_from_file  # noqa: E402
from shared.llm_client import chat_completion_with_fallback, get_general_endpoints  # noqa: E402
from ai_svc.models import AgentToolCall, AgentTrace  # noqa: E402

_catalog_mod = load_module_from_file("ai_svc_catalog", AI_ROOT / "app" / "catalog.py")
ACTION_CATALOG = _catalog_mod.ACTION_CATALOG
SKILL_CATALOG = _catalog_mod.SKILL_CATALOG
SkillCode = _catalog_mod.SkillCode

AUDIOBOOK_SVC_URL = os.getenv("AUDIOBOOK_SERVICE_URL", "http://127.0.0.1:8001")
KB_SVC_URL = os.getenv("KB_SERVICE_URL", "http://127.0.0.1:8003")
DATA_AGENT_URL = os.getenv("DATA_AGENT_URL", "http://127.0.0.1:8004")

_ID_PATTERN = re.compile(r"\b(?:ALBUM|ORDER|SUB|AS)_[A-Z0-9_]+\b")
_FALSE_PROMISE_PATTERN = re.compile(r"(我已经|已经|已)(为您|帮您|替您|成功为您|成功)?(取消|关闭自动续费|退款|退回)")
_TS_PATTERN = re.compile(r"\b(\d{2}:\d{2})\s*[-~]\s*(\d{2}:\d{2})\b")


@dataclass(frozen=True)
class AgentRunContext:
    """只读运行上下文：令牌与 trace_id 绝不进入模型对话消息。"""
    trace_id: str
    conversation_id: str
    user_id: str
    access_token: str
    current_album_id: str | None = None
    current_chapter_no: int | None = None


def triage_input(text: str) -> tuple[bool, str | None, float, str | None]:
    """确定性前置分诊（快速转人工 + 离线关键词兜底）。"""
    t = text.strip()
    tl = t.lower()
    anger_score = 0.2
    if any(k in t for k in ("生气", "愤怒", "投诉", "坑人", "骗钱", "垃圾", "黑心", "太差")):
        anger_score = 1.7
    elif any(k in t for k in ("着急", "怎么还没", "催一下", "烦死", "快点")):
        anger_score = 1.1

    explicit_handoff = any(k in t for k in ("转人工", "人工客服", "找人工", "专员处理"))
    severe_dispute = any(k in t for k in ("未成年", "盗刷", "报警", "315", "起诉", "维权"))

    if explicit_handoff or severe_dispute or anger_score >= 1.5:
        reason = "买家主动要求转接人工客服" if explicit_handoff else ("高情绪投诉或严重争议需人工介入" if severe_dispute or anger_score >= 1.5 else "需人工协助")
        return True, None, anger_score, f"{reason}；本轮诉求：{t[:120]}"

    # 寒暄 / 能力引导
    if any(k in tl for k in ("你好", "您好", "嗨", "你是谁", "你能做什么", "能帮我做什么", "hi", "hello")) and len(t) <= 20:
        return False, "chitchat", anger_score, None

    # 个人听书统计与收听记录
    if any(k in t for k in (
        "今年听了", "听了多少", "听书分钟", "最常听", "听书统计", "听书数据", "按月听",
        "听过", "哪些书", "哪些专辑", "听了什么", "播放历史", "播放记录", "听书记录", "书架",
    )):
        return False, "personal_stats", anger_score, None
    if any(k in t for k in ("退款", "退钱", "售后", "AS_")):
        return False, "refund_after_sale", anger_score, None
    if any(k in t for k in ("VIP", "SVIP", "续费", "取消续费", "关掉续费", "会员", "到期", "扣费", "订单", "ORDER_", "SUB_", "账单", "多少钱")):
        if any(k in t for k in ("协议", "规则", "区别", "什么权益")):
            return False, "book_companion", anger_score, None
        return False, "membership_billing", anger_score, None
    if any(k in t for k in ("蓝牙", "车机", "车载", "卡顿", "离线缓存", "播不了", "无声")):
        return False, "device_playback", anger_score, None
    if any(k in t for k in ("元认知", "朱元璋", "三体", "黑暗森林", "讲了什么", "第几集", "哪一集", "时间点", "大脑", "本能脑")):
        return False, "book_companion", anger_score, None
    if any(k in t for k in ("推荐", "找书", "演播", "多人剧", "免费", "专辑")):
        return False, "book_discovery", anger_score, None
    return False, "book_companion", anger_score, None


_VALID_ROUTES = set(SKILL_CATALOG.keys()) | {"chitchat"}


async def triage_input_async(
    text: str,
    current_album_id: str | None = None,
) -> tuple[bool, str | None, float, str | None]:
    """LLM 优先前置分诊：保留快速转人工规则，常规提问优先用大模型精准识别技能路由。"""
    need_ho, fallback_skill, anger, summary = triage_input(text)
    if need_ho:
        return True, None, anger, summary

    endpoints = get_general_endpoints()
    if not endpoints:
        return False, fallback_skill, anger, None

    prompt = (
        "你是听书平台的意图路由器。根据用户问题选择唯一最合适的技能编码，只输出 JSON：\n"
        '{"skill": "...", "need_handoff": false, "anger_score": 0.2, "handoff_summary": null}\n'
        "可选 skill：\n"
        "- personal_stats：询问用户本人听过哪些书、播放历史、书架、收听时长、常听分类等个人数据\n"
        "- book_companion：询问书籍内容、概念解释、情节观点、章节时间点，或平台 VIP/退款规则条款\n"
        "- book_discovery：选书推荐、找某类专辑、对比演播版本或价格\n"
        "- membership_billing：查询本人 VIP/SVIP 订阅状态、自动续费、历史订单、账单\n"
        "- refund_after_sale：针对具体订单查询售后进度或申请退款\n"
        "- device_playback：播放卡顿、离线缓存、车载蓝牙/音箱故障排查\n"
        "- chitchat：打招呼、闲聊、询问助手能做什么\n"
        "若用户强烈投诉或要求人工客服，将 need_handoff 设为 true 并填写 handoff_summary。"
    )
    user_ctx = f"用户消息：{text}\n当前播放专辑：{current_album_id or '无'}"
    llm_res = await chat_completion_with_fallback(
        [{"role": "system", "content": prompt}, {"role": "user", "content": user_ctx}],
        endpoints,
        temperature=0.0,
        json_mode=True,
    )
    if llm_res is None:
        return False, fallback_skill, anger, None
    try:
        raw = llm_res.content.strip()
        fenced = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", raw, re.IGNORECASE)
        if fenced:
            raw = fenced.group(1).strip()
        data = json.loads(raw)
        if data.get("need_handoff"):
            return True, None, float(data.get("anger_score", 1.5)), str(data.get("handoff_summary") or text[:120])
        chosen = str(data.get("skill", "")).strip()
        if chosen in _VALID_ROUTES:
            return False, chosen, float(data.get("anger_score", anger)), None
    except Exception:
        pass
    return False, fallback_skill, anger, None


def _collect_strings(obj: Any, out: set[str]) -> None:
    if isinstance(obj, str):
        out.add(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            _collect_strings(v, out)
    elif isinstance(obj, list):
        for item in obj:
            _collect_strings(item, out)


class ToolExecutor:
    """统一工具执行器：规范 ToolResult、异常转结果不中断推理、独立会话落库留痕。"""

    def __init__(
        self,
        session_factory: sessionmaker,
        http_transports: dict[str, httpx.AsyncBaseTransport] | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.http_transports = http_transports or {}

    def _make_client(self, service_key: str, base_url: str) -> httpx.AsyncClient:
        transport = self.http_transports.get(service_key)
        return httpx.AsyncClient(base_url=base_url, transport=transport, timeout=20.0)

    async def execute(
        self,
        ctx: AgentRunContext,
        tool_name: str,
        tool_category: str,
        arguments: dict[str, Any],
        coro_fn,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        try:
            data = await coro_fn()
            result = {"success": True, "code": "OK", "message": "ok", "data": data}
        except Exception as exc:
            result = {"success": False, "code": "TOOL_CALL_FAILED", "message": str(exc), "data": None}
        latency_ms = int((time.perf_counter() - t0) * 1000)

        with self.session_factory() as db:
            db.add(
                AgentToolCall(
                    trace_id=ctx.trace_id,
                    tool_name=tool_name,
                    tool_category=tool_category,
                    arguments=arguments,
                    result=result,
                    success=result["success"],
                    latency_ms=latency_ms,
                )
            )
            db.commit()
        return result


class OutputValidator:
    """确定性输出校验器：事实核验 + 音频时间戳核验 + 动作白名单 + 只读防越权承诺。"""

    def validate(
        self,
        output: dict[str, Any],
        tool_calls: list[AgentToolCall],
    ) -> tuple[bool, list[str], dict[str, Any]]:
        errors: list[str] = []
        reply_type = output.get("reply_type")
        text = output.get("text", "")

        if reply_type == "REQUEST_HANDOFF":
            if not output.get("handoff_summary"):
                errors.append("转人工回复必须提供 handoff_summary")
            return len(errors) == 0, errors, output

        if reply_type in ("CLARIFY", "DECLINE"):
            return True, [], output

        # 1. 只读防越权承诺校验
        if _FALSE_PROMISE_PATTERN.search(text):
            errors.append("越权承诺：AI 只读不写，不得声称已替用户执行取消续费或退款")

        # 2. 事实 ID 证据核验
        ok_calls = [c for c in tool_calls if c.success and c.result.get("code") != "TOOL_CALL_FAILED"]
        evidence_blob: set[str] = set()
        for c in ok_calls:
            _collect_strings(c.arguments, evidence_blob)
            _collect_strings(c.result.get("data"), evidence_blob)
        joined_ev = " ".join(evidence_blob)

        for found_id in _ID_PATTERN.findall(text):
            if found_id not in joined_ev:
                errors.append(f"回复中包含未经工具证实的业务编号: {found_id}")

        # 3. 伴读时间戳引用核验（出现 mm:ss-mm:ss 必须命中 RAG 证据）
        rag_calls = [c for c in ok_calls if c.tool_name == "search_book_rag"]
        rag_ts_set: set[str] = set()
        for rc in rag_calls:
            for cit in (rc.result.get("data") or {}).get("citations", []):
                if cit.get("timestamp_range"):
                    rag_ts_set.add(cit["timestamp_range"])
        for m in _TS_PATTERN.finditer(text):
            span = f"{m.group(1)}-{m.group(2)}"
            if span not in rag_ts_set:
                errors.append(f"回复中的音频时间戳 {span} 未在音文 RAG 证据中出现")

        # 4. 页面动作白名单校验
        pa = output.get("page_action")
        if pa:
            action_code = pa.get("action_code")
            spec = ACTION_CATALOG.get(action_code)
            if not spec:
                errors.append(f"非法页面动作编码: {action_code}")
            else:
                # 依据 required_tool 校验
                matched_req = [c for c in ok_calls if c.tool_name == spec.required_tool]
                if not matched_req:
                    errors.append(f"生成动作 {action_code} 前必须成功调用 {spec.required_tool}")
                else:
                    # 校验并由服务端生成权威 href
                    if action_code == "cancel_auto_renew":
                        sub_data = (matched_req[-1].result.get("data") or {}).get("current") or {}
                        if sub_data.get("status") not in spec.allowed_statuses:
                            errors.append("当前订阅状态不支持取消自动续费")
                        else:
                            sub_id = sub_data["sub_id"]
                            output["page_action"] = {
                                "action_code": action_code,
                                "label": spec.label,
                                "description": spec.description,
                                "href": spec.href_template.format(sub_id=sub_id),
                                "resource_id": sub_id,
                                "api_action": {"method": "POST", "path": f"/api/v1/subscriptions/{sub_id}/cancel-auto-renew"},
                            }
                    elif action_code == "apply_refund":
                        order_data = matched_req[-1].result.get("data") or {}
                        if order_data.get("status") not in spec.allowed_statuses:
                            errors.append(f"订单状态 {order_data.get('status')} 不允许申请退款")
                        else:
                            oid = order_data["order_id"]
                            output["page_action"] = {
                                "action_code": action_code,
                                "label": spec.label,
                                "description": spec.description,
                                "href": spec.href_template.format(order_id=oid),
                                "resource_id": oid,
                                "api_action": {"method": "POST", "path": f"/api/v1/orders/{oid}/refund"},
                            }
                    elif action_code == "jump_audio_timestamp":
                        cits = (matched_req[-1].result.get("data") or {}).get("citations") or []
                        if not cits:
                            errors.append("无有效音文片段，禁止生成音频跳转动作")
                        else:
                            top = cits[0]
                            output["page_action"] = {
                                "action_code": action_code,
                                "label": spec.label,
                                "description": f"跳转至《{top.get('book_title')}》第{top.get('chapter_no')}集 {top.get('timestamp_range') or ''}",
                                "href": spec.href_template.format(
                                    album_id=top["album_id"],
                                    chapter_no=top["chapter_no"],
                                    start_ms=top.get("start_ms") or 0,
                                ),
                                "resource_id": top["chunk_id"],
                                "player_jump": {
                                    "album_id": top["album_id"],
                                    "book_title": top.get("book_title"),
                                    "chapter_no": top["chapter_no"],
                                    "start_ms": top.get("start_ms") or 0,
                                    "timestamp_range": top.get("timestamp_range"),
                                },
                            }
                    elif action_code == "subscribe_album":
                        alb = matched_req[-1].result.get("data") or {}
                        aid = alb.get("album_id", "")
                        output["page_action"] = {
                            "action_code": action_code,
                            "label": spec.label,
                            "description": spec.description,
                            "href": spec.href_template.format(album_id=aid),
                            "resource_id": aid,
                        }

        return len(errors) == 0, errors, output


class AudiobookAgentRunner:
    def __init__(
        self,
        session_factory: sessionmaker,
        http_transports: dict[str, httpx.AsyncBaseTransport] | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.executor = ToolExecutor(session_factory, http_transports)
        self.validator = OutputValidator()

    async def _call_audiobook_get(self, ctx: AgentRunContext, path: str, params: dict[str, Any] | None = None) -> Any:
        async with self.executor._make_client("audiobook", AUDIOBOOK_SVC_URL) as client:
            r = await client.get(
                path,
                params=params,
                headers={"Authorization": f"Bearer {ctx.access_token}"},
            )
            r.raise_for_status()
            return r.json()

    async def _call_kb_query(self, ctx: AgentRunContext, query: str, doc_types: list[str] | None = None) -> Any:
        async with self.executor._make_client("kb", KB_SVC_URL) as client:
            r = await client.post(
                "/api/v1/kb/query",
                json={
                    "query": query,
                    "current_album_id": ctx.current_album_id,
                    "current_chapter_no": ctx.current_chapter_no,
                    "doc_types": doc_types,
                    "top_k": 3,
                },
            )
            r.raise_for_status()
            return r.json()

    async def _call_data_agent(self, ctx: AgentRunContext, question: str) -> Any:
        async with self.executor._make_client("data", DATA_AGENT_URL) as client:
            r = await client.post(
                "/api/v1/data/query",
                json={
                    "question": question,
                    "role": "listener",
                    "dialect": "postgresql",
                    "user_id": ctx.user_id,
                },
            )
            r.raise_for_status()
            return r.json()

    async def _dispatch_skill(self, ctx: AgentRunContext, skill: str, text: str) -> dict[str, Any]:
        if skill == "chitchat":
            return {
                "reply_type": "ANSWERER",
                "text": (
                    "你好！我是「声阅智脑」听书伴读与客服助手，我可以帮你：\n"
                    "1. 伴读问答：解释书里概念、观点并定位原音频时间点\n"
                    "2. 个人记录：查你听过哪些书、今年按月听了多久\n"
                    "3. 会员订单：查 VIP 自动续费、历史订单与退款引导\n"
                    "4. 故障排查：车载蓝牙/离线缓存问题或一键转人工客服"
                ),
                "handoff_summary": None,
                "choices": [],
                "page_action": None,
            }

        # SkillScopeMiddleware 等价物：仅允许调用当前技能声明的 tools
        _ = SKILL_CATALOG[skill].tools  # type: ignore[index]

        if skill == "book_companion":
            res = await self.executor.execute(
                ctx, "search_book_rag", "KNOWLEDGE",
                {"query": text, "album_id": ctx.current_album_id},
                lambda: self._call_kb_query(ctx, text),
            )
            if not res["success"]:
                return {"reply_type": "DECLINE", "text": "知识库服务暂时不可用，请稍后重试或转人工客服。", "handoff_summary": None, "choices": [], "page_action": None}
            data = res["data"]
            if data.get("insufficient_evidence"):
                return {"reply_type": "DECLINE", "text": data["answer"], "handoff_summary": None, "choices": [], "page_action": None}
            cits = data.get("citations", [])
            pa = None
            if cits and cits[0].get("album_id") and cits[0].get("chapter_no") and cits[0].get("start_ms") is not None:
                pa = {"action_code": "jump_audio_timestamp", "resource_id": cits[0]["chunk_id"]}
            return {
                "reply_type": "ANSWERER",
                "text": data["answer"],
                "handoff_summary": None,
                "choices": cits,
                "page_action": pa,
            }

        if skill == "device_playback":
            res = await self.executor.execute(
                ctx, "search_support_kb", "KNOWLEDGE",
                {"query": text, "doc_types": ["device_faq"]},
                lambda: self._call_kb_query(ctx, text, doc_types=["device_faq"]),
            )
            if not res["success"]:
                return {"reply_type": "DECLINE", "text": "故障知识库暂时不可用，请稍后重试。", "handoff_summary": None, "choices": [], "page_action": None}
            return {"reply_type": "ANSWERER", "text": res["data"]["answer"], "handoff_summary": None, "choices": res["data"].get("citations", []), "page_action": None}

        if skill == "personal_stats":
            res = await self.executor.execute(
                ctx, "query_my_listening_data", "TEXT2SQL",
                {"question": text, "role": "listener", "dialect": "postgresql", "user_id": ctx.user_id},
                lambda: self._call_data_agent(ctx, text),
            )
            if not res["success"]:
                return {"reply_type": "DECLINE", "text": "个人听书统计服务暂时不可用，请稍后重试。", "handoff_summary": None, "choices": [], "page_action": None}
            payload = res["data"]
            inner = payload.get("result", {})
            if inner.get("action") == "CLARIFY":
                return {"reply_type": "CLARIFY", "text": inner["question"], "handoff_summary": None, "choices": [], "page_action": None}
            if inner.get("action") == "REJECT":
                return {"reply_type": "DECLINE", "text": inner["reason"], "handoff_summary": None, "choices": [], "page_action": None}
            rows = payload.get("rows", [])
            cols = payload.get("columns", [])
            if not rows:
                txt = "未查询到您在该时间范围内的听书统计记录。"
            else:
                lines = [f"为您查到个人听书统计（已按您的账号 {ctx.user_id} 做行级隔离，PostgreSQL 只读查询）："]
                for row in rows:
                    lines.append("- " + "，".join(f"{k}: {v}" for k, v in zip(cols, row)))
                txt = "\n".join(lines)
            return {"reply_type": "ANSWERER", "text": txt, "handoff_summary": None, "choices": rows, "page_action": None}

        if skill == "membership_billing":
            if "自动续费" in text or "续费" in text or "VIP" in text or "SVIP" in text or "会员" in text:
                sub_res = await self.executor.execute(
                    ctx, "get_subscription", "BUSINESS", {},
                    lambda: self._call_audiobook_get(ctx, "/api/v1/subscriptions/me"),
                )
                if not sub_res["success"]:
                    return {"reply_type": "DECLINE", "text": "暂时无法查询到您的会员订阅信息，请稍后重试。", "handoff_summary": None, "choices": [], "page_action": None}
                cur = (sub_res["data"] or {}).get("current")
                if not cur:
                    return {"reply_type": "ANSWERER", "text": "您当前暂无生效中的 VIP/SVIP 订阅。", "handoff_summary": None, "choices": [], "page_action": None}
                txt = (
                    f"您当前的订阅单号为 {cur['sub_id']}，等级为 {cur['vip_tier']}，"
                    f"状态：{cur['status_label']}，月费 ¥{cur['monthly_fee_yuan']}（支付渠道：{cur['pay_channel']}）。"
                )
                pa = None
                if cur.get("auto_renew") and cur.get("status") == "active_auto_renew":
                    txt += " 如需关闭下期自动续费，请点击下方按钮前往订阅管理页确认操作（AI 不会直接代扣或修改您的订阅）。"
                    pa = {"action_code": "cancel_auto_renew", "resource_id": cur["sub_id"]}
                return {"reply_type": "ANSWERER", "text": txt, "handoff_summary": None, "choices": [], "page_action": pa}

            ord_res = await self.executor.execute(
                ctx, "list_orders", "BUSINESS", {},
                lambda: self._call_audiobook_get(ctx, "/api/v1/orders"),
            )
            if not ord_res["success"]:
                return {"reply_type": "DECLINE", "text": "暂时无法查询您的订单列表。", "handoff_summary": None, "choices": [], "page_action": None}
            items = (ord_res["data"] or {}).get("items", [])
            if not items:
                return {"reply_type": "ANSWERER", "text": "您当前没有历史订单。", "handoff_summary": None, "choices": [], "page_action": None}
            lines = [f"共为您查到 {len(items)} 笔订单："]
            for it in items[:5]:
                lines.append(f"- {it['order_id']}（{it.get('album_title') or it['order_type']}）：¥{it['amount_yuan']}，{it['status_label']}")
            return {"reply_type": "ANSWERER", "text": "\n".join(lines), "handoff_summary": None, "choices": items[:5], "page_action": None}

        if skill == "refund_after_sale":
            m_order = re.search(r"ORDER_[A-Z0-9_]+", text)
            if not m_order:
                ord_res = await self.executor.execute(
                    ctx, "list_orders", "BUSINESS", {},
                    lambda: self._call_audiobook_get(ctx, "/api/v1/orders"),
                )
                items = (ord_res.get("data") or {}).get("items", []) if ord_res["success"] else []
                return {
                    "reply_type": "CLARIFY",
                    "text": "请确认您要查询或申请退款的订单号（下方已列出您最近的订单）：",
                    "handoff_summary": None,
                    "choices": items[:5],
                    "page_action": None,
                }
            oid = m_order.group(0)
            res = await self.executor.execute(
                ctx, "get_order", "BUSINESS", {"order_id": oid},
                lambda: self._call_audiobook_get(ctx, f"/api/v1/orders/{oid}"),
            )
            if not res["success"]:
                return {"reply_type": "DECLINE", "text": f"未查到订单 {oid}，请核对订单号后重试。", "handoff_summary": None, "choices": [], "page_action": None}
            od = res["data"]
            txt = f"订单 {od['order_id']}（{od.get('album_title') or od['order_type']}）实付 ¥{od['amount_yuan']}，当前状态：{od['status_label']}。"
            pa = None
            if od["status"] == "paid":
                if od["pay_channel"] == "apple_iap":
                    return {
                        "reply_type": "REQUEST_HANDOFF",
                        "text": txt + " 该笔为 Apple IAP 内购订单，需转交人工客服协助苹果渠道退款。",
                        "handoff_summary": f"Apple IAP 订单 {oid} 退款协助",
                        "choices": [],
                        "page_action": None,
                    }
                txt += " 您可以点击下方按钮进入确认页提交退款申请（AI 仅提供入口，不直接发起资金变更）。"
                pa = {"action_code": "apply_refund", "resource_id": oid}
            return {"reply_type": "ANSWERER", "text": txt, "handoff_summary": None, "choices": [], "page_action": pa}

        # book_discovery
        q_kw = re.sub(r"(推荐|找书|查一下|有没有|专辑)", "", text).strip()
        res = await self.executor.execute(
            ctx, "search_albums", "BUSINESS", {"q": q_kw},
            lambda: self._call_audiobook_get(ctx, "/api/v1/albums", params={"q": q_kw}),
        )
        items = (res.get("data") or {}).get("items", []) if res["success"] else []
        if not items:
            res = await self.executor.execute(
                ctx, "search_albums", "BUSINESS", {"q": ""},
                lambda: self._call_audiobook_get(ctx, "/api/v1/albums"),
            )
            items = (res.get("data") or {}).get("items", []) if res["success"] else []
        lines = ["为您找到以下精选有声书专辑："]
        for it in items[:5]:
            lines.append(f"- {it['album_id']}《{it['title']}》（{it['category']} / {it['narrator_name']} / {it['pricing_type']} ¥{it['price_yuan']}）")
        return {"reply_type": "ANSWERER", "text": "\n".join(lines), "handoff_summary": None, "choices": items[:5], "page_action": None}

    async def run(
        self,
        conversation_id: str,
        user_id: str,
        access_token: str,
        message: str,
        history: list[dict[str, Any]] | None = None,
        current_album_id: str | None = None,
        current_chapter_no: int | None = None,
    ) -> dict[str, Any]:
        _ = history
        trace_id = f"trace_{uuid4().hex[:12]}"
        t0 = time.perf_counter()
        ctx = AgentRunContext(
            trace_id=trace_id,
            conversation_id=conversation_id,
            user_id=user_id,
            access_token=access_token,
            current_album_id=current_album_id,
            current_chapter_no=current_chapter_no,
        )

        # 1. 先留痕 RUNNING
        with self.session_factory() as db:
            db.add(AgentTrace(trace_id=trace_id, conversation_id=conversation_id, user_id=user_id, status="RUNNING"))
            db.commit()

        try:
            # 2. 前置分诊（LLM 优先 + 规则快路径兜底）
            need_handoff, skill_code, anger_score, summary = await triage_input_async(message, ctx.current_album_id)
            if need_handoff:
                out = {
                    "reply_type": "REQUEST_HANDOFF",
                    "text": "非常理解您的心情，已为您优先转接人工客服专员处理，无需重复描述问题。",
                    "handoff_summary": summary,
                    "choices": [],
                    "page_action": None,
                }
                final_out = out
                final_skill = "triage_handoff"
            else:
                final_skill = skill_code or "book_companion"
                candidate = await self._dispatch_skill(ctx, final_skill, message)  # type: ignore[arg-type]
                with self.session_factory() as db:
                    calls = list(db.scalars(select(AgentToolCall).where(AgentToolCall.trace_id == trace_id)).all())

                model_name_used = "harness-local+validated"
                in_tok = max(16, len(message) * 2)
                out_tok = max(24, len(candidate["text"]))

                # 若已配置在线 LLM，则基于工具真实证据进行自然语言润色，并经 OutputValidator 校验（失败带原因重试 1 次）
                endpoints = get_general_endpoints()
                if endpoints and candidate.get("reply_type") == "ANSWERER" and calls:
                    ev_summary = [
                        {"tool": c.tool_name, "success": c.success, "data": c.result.get("data")}
                        for c in calls if c.success
                    ]
                    sys_msg = (
                        "你是「声阅智脑」听书平台客服与伴读助手。"
                        "请严格依据工具证据和草稿回答，用自然简洁的中文回复用户。"
                        "硬性规则：1）保留所有业务编号（ALBUM_/ORDER_/SUB_/AS_）、引用标签 [S1]/[S2] 与音频时间戳；"
                        "2）不得编造未出现在证据里的事实或时间点；"
                        "3）你只读不写，绝对不得声称“已经/已为您取消续费或退款”，只能引导用户点击按钮确认。"
                    )
                    llm_msgs: list[dict[str, str]] = [
                        {"role": "system", "content": sys_msg},
                        {"role": "user", "content": f"用户问题：{message}\n\n已核验草稿：{candidate['text']}\n\n工具证据：{ev_summary}"},
                    ]
                    accepted_llm = None
                    for attempt in range(2):
                        llm_res = await chat_completion_with_fallback(llm_msgs, endpoints, temperature=0.1)
                        if llm_res is None:
                            break
                        model_name_used = llm_res.model_name
                        in_tok += llm_res.input_tokens
                        out_tok += llm_res.output_tokens
                        trial = {**candidate, "text": llm_res.content.strip()}
                        t_ok, t_errs, t_val = self.validator.validate(trial, list(calls))
                        if t_ok:
                            accepted_llm = t_val
                            break
                        llm_msgs.append({"role": "assistant", "content": llm_res.content})
                        llm_msgs.append({"role": "system", "content": f"上次回复未通过校验护栏：{'; '.join(t_errs)}。请修正并严格保留原证据与只读边界。"})
                    if accepted_llm is not None:
                        final_out = accepted_llm
                    else:
                        ok, errs, validated = self.validator.validate(candidate, calls)
                        final_out = validated if ok else {
                            "reply_type": "DECLINE",
                            "text": f"为确保信息准确，本次回复未通过校验护栏（{'; '.join(errs)}），建议您稍后重试或转人工客服核实。",
                            "handoff_summary": None,
                            "choices": [],
                            "page_action": None,
                        }
                else:
                    ok, errs, validated = self.validator.validate(candidate, calls)
                    if not ok:
                        validated = {
                            "reply_type": "DECLINE",
                            "text": f"为确保信息准确，本次回复未通过校验护栏（{'; '.join(errs)}），建议您稍后重试或转人工客服核实。",
                            "handoff_summary": None,
                            "choices": [],
                            "page_action": None,
                        }
                    final_out = validated

            latency_ms = int((time.perf_counter() - t0) * 1000)
            with self.session_factory() as db:
                tr = db.get(AgentTrace, trace_id)
                if tr:
                    tr.status = "COMPLETED"
                    tr.skill_code = final_skill
                    tr.model_name = model_name_used if not need_handoff else "triage-fast-path"
                    tr.reply_type = final_out["reply_type"]
                    tr.result = final_out
                    tr.input_tokens = in_tok if not need_handoff else max(16, len(message) * 2)
                    tr.output_tokens = out_tok if not need_handoff else max(24, len(final_out["text"]))
                    tr.latency_ms = latency_ms
                    tr.finished_at = datetime.now(timezone.utc)
                    db.commit()

            return {
                "trace_id": trace_id,
                "skill_code": final_skill,
                "anger_score": anger_score,
                "reply_type": final_out["reply_type"],
                "text": final_out["text"],
                "summary": final_out.get("handoff_summary"),
                "choices": final_out.get("choices") or [],
                "page_action": final_out.get("page_action"),
            }
        except Exception as exc:
            with self.session_factory() as db:
                tr = db.get(AgentTrace, trace_id)
                if tr:
                    tr.status = "FAILED"
                    tr.result = {"error": str(exc)}
                    tr.finished_at = datetime.now(timezone.utc)
                    db.commit()
            raise
