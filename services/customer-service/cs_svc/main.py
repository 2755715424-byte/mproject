"""customer-service FastAPI 主应用（端口 8000）：会话中枢 + 人工接管 + WebSocket + 统一前端网关。"""

import asyncio
import os
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Any

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

CS_ROOT = Path(__file__).resolve().parents[1]
ROOT = Path(__file__).resolve().parents[3]
for p in (str(CS_ROOT), str(ROOT / "services")):
    if p not in sys.path:
        sys.path.insert(0, p)

from cs_svc.models import Base, Conversation, ConversationTurn, Handoff, Message, uid, utcnow  # noqa: E402
from cs_svc.realtime import EventBus  # noqa: E402
from cs_svc.workers import (  # noqa: E402
    add_event,
    ai_worker_loop,
    flush_realtime_events,
    realtime_worker_loop,
)
from shared.auth import (  # noqa: E402
    Principal,
    decode_access_token,
    get_current_principal,
    get_raw_bearer_token,
    require_roles,
)

PROXY_TARGETS = {
    "audiobook": os.getenv("AUDIOBOOK_SERVICE_URL", "http://127.0.0.1:8001"),
    "ai": os.getenv("AI_SERVICE_URL", "http://127.0.0.1:8002"),
    "kb": os.getenv("KB_SERVICE_URL", "http://127.0.0.1:8003"),
    "data": os.getenv("DATA_AGENT_URL", "http://127.0.0.1:8004"),
}


class ChatMessageIn(BaseModel):
    message_id: str = Field(..., min_length=1)
    text: str = Field(..., min_length=1)
    message_type: str = Field(default="text")
    current_album_id: str | None = None
    current_chapter_no: int | None = None


class StaffMessageIn(BaseModel):
    text: str = Field(..., min_length=1)


def _default_db_url() -> str:
    env_url = os.getenv("AUDIOBOOK_CS_DB_URL", "").strip()
    if env_url:
        return env_url
    vol = ROOT / "volumes"
    vol.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{(vol / 'cs.db').as_posix()}"


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _msg_out(m: Message) -> dict[str, Any]:
    return {
        "id": m.id,
        "message_id": m.message_id,
        "conversation_id": m.conversation_id,
        "role": m.role,
        "message_type": m.message_type,
        "content": m.content,
        "created_at": m.created_at.isoformat(),
    }


def _handoff_out(h: Handoff) -> dict[str, Any]:
    return {
        "id": h.id,
        "conversation_id": h.conversation_id,
        "user_id": h.user_id,
        "staff_id": h.staff_id,
        "category": h.category,
        "anger_score": h.anger_score,
        "summary": h.summary,
        "status": h.status,
        "created_at": h.created_at.isoformat(),
    }


def create_app(
    db_url: str | None = None,
    start_workers: bool = True,
    ai_transport: httpx.AsyncBaseTransport | None = None,
    proxy_transports: dict[str, httpx.AsyncBaseTransport] | None = None,
) -> FastAPI:
    url = db_url or _default_db_url()
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    eng = create_engine(url, connect_args=connect_args, future=True)
    session_factory = sessionmaker(bind=eng, autoflush=False, autocommit=False, expire_on_commit=False)
    bus = EventBus()
    stop_event = asyncio.Event()
    tasks: list[asyncio.Task] = []

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        Base.metadata.create_all(bind=eng)
        if start_workers:
            tasks.append(asyncio.create_task(ai_worker_loop(session_factory, bus, stop_event, ai_transport=ai_transport)))
            tasks.append(asyncio.create_task(realtime_worker_loop(session_factory, bus, stop_event)))
        yield
        stop_event.set()
        for t in tasks:
            t.cancel()
        eng.dispose()

    app = FastAPI(title="声阅智脑 · 客服会话中枢与统一入口", version="0.2.0", lifespan=lifespan)
    app.state.engine = eng
    app.state.session_factory = session_factory
    app.state.bus = bus
    app.state.ai_transport = ai_transport

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health")
    def health():
        return {"status": "ok", "service": "customer-service"}

    frontend_dir = ROOT / "frontend"
    if frontend_dir.exists():
        app.mount("/static", StaticFiles(directory=str(frontend_dir)), name="static")

    @app.get("/")
    def serve_frontend():
        index_path = ROOT / "frontend" / "index.html"
        if not index_path.exists():
            return {"message": "frontend/index.html not found"}
        return FileResponse(index_path)

    # ---------- C 端消息接入（幂等 + 800ms 轮次合并）----------

    @app.post("/api/v1/chat/messages", status_code=204)
    async def post_chat_message(
        req: ChatMessageIn,
        principal: Annotated[Principal, Depends(get_current_principal)],
        raw_token: Annotated[str, Depends(get_raw_bearer_token)],
    ):
        with session_factory() as db:
            # 1. message_id 幂等去重
            dup = db.scalar(select(Message.id).where(Message.message_id == req.message_id))
            if dup is not None:
                return Response(status_code=204)

            # 2. 获取或创建有效会话（AI 模式空闲超 30 分钟关闭并重建）
            conv = db.scalar(
                select(Conversation).where(
                    Conversation.user_id == principal.user_id,
                    Conversation.mode.in_(("AI", "QUEUED", "HUMAN")),
                )
            )
            now = utcnow()
            if conv and conv.mode == "AI" and (now - _as_utc(conv.last_active_at)) >= timedelta(minutes=30):
                conv.mode = "CLOSED"
                db.flush()
                conv = None

            if not conv:
                conv = Conversation(
                    user_id=principal.user_id,
                    mode="AI",
                    current_album_id=req.current_album_id,
                    current_chapter_no=req.current_chapter_no,
                )
                db.add(conv)
                db.flush()
            else:
                if req.current_album_id:
                    conv.current_album_id = req.current_album_id
                if req.current_chapter_no is not None:
                    conv.current_chapter_no = req.current_chapter_no
            conv.last_active_at = now

            msg = Message(
                message_id=req.message_id,
                conversation_id=conv.id,
                role="USER",
                message_type=req.message_type,
                content={"text": req.text},
            )
            db.add(msg)
            db.flush()

            # 3. 根据当前接待模式分流
            if conv.mode == "AI":
                col_turn = db.scalar(
                    select(ConversationTurn).where(
                        ConversationTurn.conversation_id == conv.id,
                        ConversationTurn.status == "COLLECTING",
                    )
                )
                if not col_turn:
                    db.add(
                        ConversationTurn(
                            conversation_id=conv.id,
                            status="COLLECTING",
                            collect_until=now + timedelta(milliseconds=800),
                            access_token_hint=raw_token,
                        )
                    )
                else:
                    # 复用固定 800ms 窗口，不延长截止时间，但更新最新 JWT
                    col_turn.access_token_hint = raw_token
            else:
                # QUEUED / HUMAN 模式直接通知客服工作台
                add_event(
                    db,
                    "staff",
                    "handoff.user_message",
                    {"conversation_id": conv.id, "user_id": principal.user_id, "message": _msg_out(msg)},
                )
            add_event(
                db,
                principal.user_id,
                "message.created",
                {"conversation_mode": conv.mode, "message": _msg_out(msg)},
            )
            db.commit()

        await flush_realtime_events(session_factory, bus)
        return Response(status_code=204)

    @app.get("/api/v1/chat/history")
    def get_chat_history(principal: Annotated[Principal, Depends(get_current_principal)]):
        with session_factory() as db:
            conv = db.scalar(
                select(Conversation).where(
                    Conversation.user_id == principal.user_id,
                    Conversation.mode.in_(("AI", "QUEUED", "HUMAN")),
                )
            )
            if not conv:
                conv = Conversation(user_id=principal.user_id, mode="AI")
                db.add(conv)
                db.commit()
                db.refresh(conv)
            all_conv_ids = list(
                db.scalars(select(Conversation.id).where(Conversation.user_id == principal.user_id)).all()
            )
            msgs = db.scalars(
                select(Message).where(Message.conversation_id.in_(all_conv_ids)).order_by(Message.id.asc())
            ).all()
            return {
                "conversation_id": conv.id,
                "conversation_mode": conv.mode,
                "messages": [_msg_out(m) for m in msgs],
            }

    # ---------- 人工客服接管闭环（WAITING → ACTIVE → RESOLVED）----------

    @app.get("/api/v1/handoffs")
    def list_handoffs(principal: Annotated[Principal, Depends(require_roles("staff", "admin"))]):
        _ = principal
        with session_factory() as db:
            rows = db.scalars(select(Handoff).order_by(Handoff.created_at.desc()).limit(50)).all()
            return {"items": [_handoff_out(h) for h in rows]}

    @app.get("/api/v1/handoffs/{handoff_id}/messages")
    def get_handoff_messages(
        handoff_id: str,
        principal: Annotated[Principal, Depends(require_roles("staff", "admin"))],
    ):
        _ = principal
        with session_factory() as db:
            h = db.get(Handoff, handoff_id)
            if not h:
                raise HTTPException(status_code=404, detail="工单不存在")
            msgs = db.scalars(
                select(Message).where(Message.conversation_id == h.conversation_id).order_by(Message.id.asc())
            ).all()
            return {"handoff": _handoff_out(h), "messages": [_msg_out(m) for m in msgs]}

    @app.post("/api/v1/handoffs/{handoff_id}/accept")
    async def accept_handoff(
        handoff_id: str,
        principal: Annotated[Principal, Depends(require_roles("staff", "admin"))],
    ):
        with session_factory() as db:
            h = db.get(Handoff, handoff_id)
            if not h:
                raise HTTPException(status_code=404, detail="工单不存在")
            if h.status == "ACTIVE":
                return _handoff_out(h)
            if h.status == "RESOLVED":
                raise HTTPException(status_code=409, detail="工单已结束")
            conv = db.get(Conversation, h.conversation_id)
            if not conv:
                raise HTTPException(status_code=404, detail="会话不存在")
            h.status = "ACTIVE"
            h.staff_id = principal.user_id
            conv.mode = "HUMAN"
            welcome = Message(
                message_id=uid("msg_human"),
                conversation_id=conv.id,
                role="HUMAN",
                content={"text": f"您好，人工客服 {principal.username} 已接入为您服务。"},
            )
            db.add(welcome)
            db.flush()
            add_event(db, conv.user_id, "message.created", {"conversation_mode": conv.mode, "message": _msg_out(welcome)})
            add_event(db, "staff", "handoff.updated", {"handoff": _handoff_out(h)})
            db.commit()
            out = _handoff_out(h)
        await flush_realtime_events(session_factory, bus)
        return out

    @app.post("/api/v1/handoffs/{handoff_id}/messages")
    async def send_staff_message(
        handoff_id: str,
        req: StaffMessageIn,
        principal: Annotated[Principal, Depends(require_roles("staff", "admin"))],
    ):
        with session_factory() as db:
            h = db.get(Handoff, handoff_id)
            if not h or h.status != "ACTIVE":
                raise HTTPException(status_code=400, detail="请先接入该工单后再回复")
            conv = db.get(Conversation, h.conversation_id)
            if not conv:
                raise HTTPException(status_code=404, detail="会话不存在")
            msg = Message(
                message_id=uid("msg_human"),
                conversation_id=conv.id,
                role="HUMAN",
                content={"text": req.text, "staff_id": principal.user_id},
            )
            db.add(msg)
            db.flush()
            add_event(db, conv.user_id, "message.created", {"conversation_mode": conv.mode, "message": _msg_out(msg)})
            db.commit()
            out = _msg_out(msg)
        await flush_realtime_events(session_factory, bus)
        return out

    @app.post("/api/v1/handoffs/{handoff_id}/resolve")
    async def resolve_handoff(
        handoff_id: str,
        principal: Annotated[Principal, Depends(require_roles("staff", "admin"))],
    ):
        _ = principal
        with session_factory() as db:
            h = db.get(Handoff, handoff_id)
            if not h:
                raise HTTPException(status_code=404, detail="工单不存在")
            conv = db.get(Conversation, h.conversation_id)
            if not conv:
                raise HTTPException(status_code=404, detail="会话不存在")
            h.status = "RESOLVED"
            conv.mode = "AI"
            bye = Message(
                message_id=uid("msg_ai"),
                conversation_id=conv.id,
                role="AI",
                content={"text": "本次人工服务已结束，后续咨询将继续由 AI 助手为您接待。"},
            )
            db.add(bye)
            db.flush()
            add_event(db, conv.user_id, "message.created", {"conversation_mode": conv.mode, "message": _msg_out(bye)})
            add_event(db, "staff", "handoff.updated", {"handoff": _handoff_out(h)})
            db.commit()
            out = _handoff_out(h)
        await flush_realtime_events(session_factory, bus)
        return out

    # ---------- 跨模块飞轮接口：导出客服工单给数仓 ----------

    @app.get("/internal/v1/feedback/export")
    def export_feedback():
        with session_factory() as db:
            rows = db.scalars(select(Handoff).order_by(Handoff.created_at.desc()).limit(200)).all()
            return {"items": [_handoff_out(h) for h in rows]}

    # ---------- WebSocket 实时通道 ----------

    @app.websocket("/ws/chat")
    async def ws_chat(websocket: WebSocket, token: str = ""):
        try:
            principal = decode_access_token(token)
        except Exception:
            await websocket.close(code=4401)
            return
        await bus.register(principal.user_id, websocket)
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            await bus.unregister(principal.user_id, websocket)

    @app.websocket("/ws/staff")
    async def ws_staff(websocket: WebSocket, token: str = ""):
        try:
            principal = decode_access_token(token)
            if principal.role not in ("staff", "admin"):
                await websocket.close(code=4403)
                return
        except Exception:
            await websocket.close(code=4401)
            return
        await bus.register("staff", websocket)
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            await bus.unregister("staff", websocket)

    # ---------- 统一前端同源代理（零 CORS 调试）----------

    @app.api_route("/proxy/{service}/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
    async def proxy(service: str, path: str, request: Request):
        base = PROXY_TARGETS.get(service)
        if not base:
            raise HTTPException(status_code=404, detail=f"未知代理服务 {service}")
        transport = (proxy_transports or {}).get(service)
        body = await request.body()
        headers = {}
        for k in ("authorization", "content-type", "idempotency-key"):
            v = request.headers.get(k)
            if v:
                headers[k] = v
        async with httpx.AsyncClient(base_url=base, transport=transport, timeout=30.0) as client:
            resp = await client.request(
                request.method,
                f"/{path}",
                params=request.query_params,
                headers=headers,
                content=body if body else None,
            )
        try:
            content = resp.json()
        except Exception:
            content = {"raw": resp.text}
        return JSONResponse(status_code=resp.status_code, content=content)

    return app


app = create_app()
