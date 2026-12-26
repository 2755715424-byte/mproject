"""客服中枢后台 Worker：800ms 轮次合并领取、snapshot 插话作废（SUPERSEDED）、AI 调用与 Outbox 实时推送。"""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT / "services") not in sys.path:
    sys.path.insert(0, str(ROOT / "services"))

from cs_svc.models import Conversation, ConversationTurn, Handoff, Message, RealtimeEvent, uid, utcnow  # noqa: E402
from cs_svc.realtime import EventBus  # noqa: E402
from shared.auth import INTERNAL_SERVICE_TOKEN  # noqa: E402

AI_SVC_URL = os.getenv("AI_SERVICE_URL", "http://127.0.0.1:8002")


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def add_event(db: Session, target: str, event_type: str, data: dict[str, Any]) -> None:
    """与业务修改在同一事务写入 Outbox 表，禁止单独 commit。"""
    db.add(RealtimeEvent(target=target, event_type=event_type, data=data))


def _msg_dict(m: Message) -> dict[str, Any]:
    return {
        "id": m.id,
        "message_id": m.message_id,
        "conversation_id": m.conversation_id,
        "role": m.role,
        "message_type": m.message_type,
        "content": m.content,
        "created_at": m.created_at.isoformat(),
    }


def claim_due_turn(session_factory: sessionmaker, ignore_window: bool = False) -> dict[str, Any] | None:
    """领取一个到期的 COLLECTING 轮次，记录 snapshot_message_id 并按 ID 划定本轮输入范围。"""
    now = utcnow()
    with session_factory() as db:
        stmt = select(ConversationTurn).where(ConversationTurn.status == "COLLECTING")
        if not ignore_window:
            stmt = stmt.where(ConversationTurn.collect_until <= now)
        turn = db.scalar(stmt.order_by(ConversationTurn.collect_until.asc()).limit(1))
        if not turn:
            return None
        conv = db.get(Conversation, turn.conversation_id)
        if not conv or conv.mode != "AI":
            turn.status = "SUPERSEDED"
            db.commit()
            return None

        # 查找本会话最新一条用户消息 ID 作为 snapshot
        latest_user_id = db.scalar(
            select(Message.id)
            .where(Message.conversation_id == conv.id, Message.role == "USER")
            .order_by(Message.id.desc())
            .limit(1)
        )
        if latest_user_id is None:
            turn.status = "SUPERSEDED"
            db.commit()
            return None

        # 以最后一条 AI/HUMAN 回复 ID 作为起点
        last_reply_id = db.scalar(
            select(Message.id)
            .where(Message.conversation_id == conv.id, Message.role.in_(("AI", "HUMAN")))
            .order_by(Message.id.desc())
            .limit(1)
        ) or 0

        turn_msgs = db.scalars(
            select(Message)
            .where(
                Message.conversation_id == conv.id,
                Message.role == "USER",
                Message.id > last_reply_id,
                Message.id <= latest_user_id,
            )
            .order_by(Message.id.asc())
        ).all()
        hist_msgs = db.scalars(
            select(Message)
            .where(Message.conversation_id == conv.id, Message.id <= last_reply_id)
            .order_by(Message.id.desc())
            .limit(30)
        ).all()

        turn.status = "RUNNING"
        turn.attempts += 1
        turn.snapshot_message_id = latest_user_id
        db.commit()

        # 合并本轮多条连发消息
        texts = [str((m.content or {}).get("text", "")).strip() for m in turn_msgs if (m.content or {}).get("text")]
        if len(texts) <= 1:
            combined = texts[0] if texts else ""
        else:
            numbered = "\n".join(f"{i}. {t}" for i, t in enumerate(texts, start=1))
            combined = f"用户连续发送了多条消息，请作为一个整体理解并回复：\n{numbered}"

        return {
            "turn_id": turn.id,
            "conversation_id": conv.id,
            "user_id": conv.user_id,
            "snapshot_message_id": latest_user_id,
            "attempts": turn.attempts,
            "access_token": turn.access_token_hint or "",
            "message": combined,
            "message_count": len(turn_msgs),
            "history": [{"role": m.role, "content": m.content} for m in reversed(hist_msgs)],
            "current_album_id": conv.current_album_id,
            "current_chapter_no": conv.current_chapter_no,
        }


def finish_turn(
    session_factory: sessionmaker,
    claimed: dict[str, Any],
    ai_result: dict[str, Any] | None = None,
    call_error: str | None = None,
) -> str:
    """结算轮次：检查 snapshot 插话作废、重试退回、自动转人工或保存 AI 回复与事件。"""
    with session_factory() as db:
        turn = db.get(ConversationTurn, claimed["turn_id"])
        conv = db.get(Conversation, claimed["conversation_id"])
        if not turn or not conv:
            return "MISSING"

        latest_user_id = db.scalar(
            select(Message.id)
            .where(Message.conversation_id == conv.id, Message.role == "USER")
            .order_by(Message.id.desc())
            .limit(1)
        )
        # 1. 插话作废检测：用户在 AI 处理期间又发了新消息
        if latest_user_id != claimed["snapshot_message_id"]:
            turn.status = "SUPERSEDED"
            # 若当前没有新的 COLLECTING 轮次，则立刻创建一个承接新旧未回答消息
            existing_col = db.scalar(
                select(ConversationTurn).where(
                    ConversationTurn.conversation_id == conv.id,
                    ConversationTurn.status == "COLLECTING",
                )
            )
            if not existing_col and conv.mode == "AI":
                db.add(
                    ConversationTurn(
                        conversation_id=conv.id,
                        status="COLLECTING",
                        collect_until=utcnow() + timedelta(milliseconds=800),
                        access_token_hint=claimed["access_token"],
                    )
                )
            db.commit()
            return "SUPERSEDED"

        # 2. 调用失败分支
        if call_error is not None or ai_result is None:
            if turn.attempts < 3:
                turn.status = "COLLECTING"
                turn.collect_until = utcnow() + timedelta(seconds=2)
                db.commit()
                return "RETRY"
            turn.status = "FAILED"
            conv.mode = "QUEUED"
            handoff = Handoff(
                conversation_id=conv.id,
                user_id=conv.user_id,
                category="ai_error",
                summary=f"AI 服务连续重试失败，自动转人工：{call_error}",
                status="WAITING",
            )
            db.add(handoff)
            msg = Message(
                message_id=uid("msg_ai"),
                conversation_id=conv.id,
                role="AI",
                content={"text": "抱歉，AI 助手暂时繁忙，已自动为您转接人工客服，请稍候。"},
            )
            db.add(msg)
            db.flush()
            add_event(db, conv.user_id, "message.created", {"conversation_mode": conv.mode, "message": _msg_dict(msg)})
            add_event(db, "staff", "handoff.created", {"handoff_id": handoff.id, "conversation_id": conv.id, "summary": handoff.summary})
            db.commit()
            return "FAILED_HANDOFF"

        # 3. 请求转人工分支
        if ai_result.get("reply_type") == "REQUEST_HANDOFF":
            turn.status = "COMPLETED"
            conv.mode = "QUEUED"
            handoff = Handoff(
                conversation_id=conv.id,
                user_id=conv.user_id,
                category="user_handoff",
                anger_score=ai_result.get("anger_score"),
                summary=ai_result.get("summary") or claimed["message"][:150],
                status="WAITING",
            )
            db.add(handoff)
            msg = Message(
                message_id=uid("msg_ai"),
                conversation_id=conv.id,
                role="AI",
                content={
                    "text": ai_result.get("text", "正在为您转接人工客服。"),
                    "reply_type": "REQUEST_HANDOFF",
                    "trace_id": ai_result.get("trace_id"),
                },
            )
            db.add(msg)
            db.flush()
            add_event(db, conv.user_id, "message.created", {"conversation_mode": conv.mode, "message": _msg_dict(msg)})
            add_event(db, "staff", "handoff.created", {"handoff_id": handoff.id, "conversation_id": conv.id, "summary": handoff.summary, "anger_score": handoff.anger_score})
            db.commit()
            return "HANDOFF"

        # 4. 普通 AI 回复
        turn.status = "COMPLETED"
        msg = Message(
            message_id=uid("msg_ai"),
            conversation_id=conv.id,
            role="AI",
            content={
                "text": ai_result.get("text", ""),
                "reply_type": ai_result.get("reply_type", "ANSWERER"),
                "skill_code": ai_result.get("skill_code"),
                "trace_id": ai_result.get("trace_id"),
                "choices": ai_result.get("choices") or [],
                "page_action": ai_result.get("page_action"),
                "coalesced_count": claimed["message_count"],
            },
        )
        db.add(msg)
        db.flush()
        add_event(db, conv.user_id, "message.created", {"conversation_mode": conv.mode, "message": _msg_dict(msg)})
        db.commit()
        return "COMPLETED"


async def flush_realtime_events(session_factory: sessionmaker, bus: EventBus) -> int:
    count = 0
    with session_factory() as db:
        events = db.scalars(
            select(RealtimeEvent).where(RealtimeEvent.published_at.is_(None)).order_by(RealtimeEvent.id.asc()).limit(50)
        ).all()
        for ev in events:
            await bus.publish(ev.target, {"event_type": ev.event_type, "data": ev.data, "event_id": ev.id})
            ev.published_at = utcnow()
            count += 1
        if count:
            db.commit()
    return count


async def call_ai_service(
    claimed: dict[str, Any],
    ai_transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    token = os.getenv("INTERNAL_SERVICE_TOKEN", INTERNAL_SERVICE_TOKEN)
    async with httpx.AsyncClient(base_url=AI_SVC_URL, transport=ai_transport, timeout=30.0) as client:
        resp = await client.post(
            "/internal/v1/agent/runs",
            headers={
                "X-Internal-Service-Token": token,
                "Authorization": f"Bearer {claimed['access_token']}",
            },
            json={
                "conversation_id": claimed["conversation_id"],
                "message": claimed["message"],
                "history": claimed["history"],
                "current_album_id": claimed["current_album_id"],
                "current_chapter_no": claimed["current_chapter_no"],
            },
        )
        resp.raise_for_status()
        return resp.json()


async def process_one_turn_once(
    session_factory: sessionmaker,
    bus: EventBus,
    ai_transport: httpx.AsyncBaseTransport | None = None,
    ignore_window: bool = False,
) -> str | None:
    claimed = claim_due_turn(session_factory, ignore_window=ignore_window)
    if not claimed:
        return None
    try:
        ai_res = await call_ai_service(claimed, ai_transport=ai_transport)
        outcome = finish_turn(session_factory, claimed, ai_result=ai_res)
    except Exception as exc:
        outcome = finish_turn(session_factory, claimed, call_error=str(exc))
    await flush_realtime_events(session_factory, bus)
    return outcome


async def ai_worker_loop(
    session_factory: sessionmaker,
    bus: EventBus,
    stop_event: asyncio.Event,
    ai_transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    while not stop_event.is_set():
        try:
            outcome = await process_one_turn_once(session_factory, bus, ai_transport=ai_transport)
            if outcome is None:
                await asyncio.sleep(0.15)
        except Exception:
            await asyncio.sleep(0.3)


async def realtime_worker_loop(
    session_factory: sessionmaker,
    bus: EventBus,
    stop_event: asyncio.Event,
) -> None:
    while not stop_event.is_set():
        try:
            sent = await flush_realtime_events(session_factory, bus)
            if sent == 0:
                await asyncio.sleep(0.12)
        except Exception:
            await asyncio.sleep(0.3)
