"""ai-service FastAPI 主应用（端口 8002）。"""

import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

import httpx
from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

AI_ROOT = Path(__file__).resolve().parents[1]
ROOT = Path(__file__).resolve().parents[3]
for p in (str(AI_ROOT), str(ROOT / "services")):
    if p not in sys.path:
        sys.path.insert(0, p)

from ai_svc.harness import AudiobookAgentRunner  # noqa: E402
from ai_svc.models import AgentToolCall, AgentTrace, Base  # noqa: E402
from shared.auth import (  # noqa: E402
    Principal,
    get_current_principal,
    get_raw_bearer_token,
    require_internal_service,
)


class AgentRunRequest(BaseModel):
    conversation_id: str
    message: str = Field(..., min_length=1)
    history: list[dict[str, Any]] = Field(default_factory=list)
    current_album_id: str | None = None
    current_chapter_no: int | None = None


def _default_db_url() -> str:
    env_url = os.getenv("AUDIOBOOK_AI_DB_URL", "").strip()
    if env_url:
        return env_url
    vol = ROOT / "volumes"
    vol.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{(vol / 'ai.db').as_posix()}"


def create_app(
    db_url: str | None = None,
    http_transports: dict[str, httpx.AsyncBaseTransport] | None = None,
) -> FastAPI:
    url = db_url or _default_db_url()
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    eng = create_engine(url, connect_args=connect_args, future=True)
    session_factory = sessionmaker(bind=eng, autoflush=False, autocommit=False, expire_on_commit=False)
    runner = AudiobookAgentRunner(session_factory, http_transports=http_transports)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        Base.metadata.create_all(bind=eng)
        yield
        eng.dispose()

    app = FastAPI(title="声阅智脑 · AI Agent Harness 服务", version="0.2.0", lifespan=lifespan)
    app.state.engine = eng
    app.state.session_factory = session_factory
    app.state.runner = runner

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health")
    def health():
        return {"status": "ok", "service": "ai-service"}

    @app.post("/internal/v1/agent/runs", dependencies=[Depends(require_internal_service)])
    async def run_agent(
        req: AgentRunRequest,
        principal: Annotated[Principal, Depends(get_current_principal)],
        raw_token: Annotated[str, Depends(get_raw_bearer_token)],
    ):
        return await runner.run(
            conversation_id=req.conversation_id,
            user_id=principal.user_id,
            access_token=raw_token,
            message=req.message,
            history=req.history,
            current_album_id=req.current_album_id,
            current_chapter_no=req.current_chapter_no,
        )

    @app.get("/api/v1/admin/metrics")
    def get_metrics():
        with session_factory() as db:
            total = db.scalar(select(func.count(AgentTrace.trace_id))) or 0
            avg_lat = db.scalar(select(func.avg(AgentTrace.latency_ms))) or 0.0
            in_tok = db.scalar(select(func.sum(AgentTrace.input_tokens))) or 0
            out_tok = db.scalar(select(func.sum(AgentTrace.output_tokens))) or 0
            handoffs = db.scalar(select(func.count(AgentTrace.trace_id)).where(AgentTrace.reply_type == "REQUEST_HANDOFF")) or 0
            return {
                "total_runs": total,
                "handoff_runs": handoffs,
                "avg_latency_ms": round(float(avg_lat), 1),
                "total_input_tokens": int(in_tok),
                "total_output_tokens": int(out_tok),
            }

    @app.get("/api/v1/runs")
    def list_runs():
        with session_factory() as db:
            rows = db.scalars(select(AgentTrace).order_by(AgentTrace.created_at.desc()).limit(30)).all()
            return {
                "items": [
                    {
                        "trace_id": r.trace_id,
                        "conversation_id": r.conversation_id,
                        "user_id": r.user_id,
                        "skill_code": r.skill_code,
                        "state": r.reply_type or r.status,
                        "model_name": r.model_name,
                        "input_tokens": r.input_tokens,
                        "output_tokens": r.output_tokens,
                        "latency_ms": r.latency_ms,
                        "created_at": r.created_at.isoformat(),
                    }
                    for r in rows
                ]
            }

    @app.get("/api/v1/runs/{trace_id}")
    def get_run_detail(trace_id: str):
        with session_factory() as db:
            tr = db.get(AgentTrace, trace_id)
            if not tr:
                raise HTTPException(status_code=404, detail=f"未找到轨迹 {trace_id}")
            calls = db.scalars(select(AgentToolCall).where(AgentToolCall.trace_id == trace_id).order_by(AgentToolCall.id)).all()
            return {
                "trace_id": tr.trace_id,
                "conversation_id": tr.conversation_id,
                "user_id": tr.user_id,
                "status": tr.status,
                "skill_code": tr.skill_code,
                "reply_type": tr.reply_type,
                "prompt_version": tr.prompt_version,
                "model_name": tr.model_name,
                "result": tr.result,
                "input_tokens": tr.input_tokens,
                "output_tokens": tr.output_tokens,
                "latency_ms": tr.latency_ms,
                "tool_calls": [
                    {
                        "id": c.id,
                        "tool_name": c.tool_name,
                        "tool_category": c.tool_category,
                        "arguments": c.arguments,
                        "result": c.result,
                        "success": c.success,
                        "latency_ms": c.latency_ms,
                    }
                    for c in calls
                ],
            }

    return app


app = create_app()
