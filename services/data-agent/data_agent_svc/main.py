"""data-agent FastAPI 主应用（端口 8004）。"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

DA_ROOT = Path(__file__).resolve().parents[1]
if str(DA_ROOT) not in sys.path:
    sys.path.insert(0, str(DA_ROOT))

from data_agent_svc.engine import ROLE_POLICIES, AudiobookDataEngine  # noqa: E402


class DataQueryRequest(BaseModel):
    question: str = Field(..., min_length=1)
    role: str = Field(default="admin")
    dialect: str = Field(default="doris")
    history: list[dict[str, str]] = Field(default_factory=list)
    user_id: str | None = None
    copyright_id: str | None = None


class AttributionRequest(BaseModel):
    topic: str = Field(default="2026年Q1 完播率、试听转化与客诉联合归因")


def create_app() -> FastAPI:
    engine = AudiobookDataEngine()
    app = FastAPI(title="声阅智脑 · 问数与联合归因服务", version="0.2.0")
    app.state.engine = engine

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health")
    def health():
        return {"status": "ok", "service": "data-agent", "tables": len(engine.meta["tables"]), "metrics": len(engine.meta["metrics"])}

    @app.get("/api/v1/data/metadata")
    def get_metadata():
        return {
            "tables": engine.meta["tables"],
            "metrics": engine.meta["metrics"],
            "roles": {k: {"description": v["description"], "allowed_tables": v["allowed_tables"], "row_filter": v["row_filter"]} for k, v in ROLE_POLICIES.items()},
        }

    @app.post("/api/v1/data/query")
    async def data_query(req: DataQueryRequest) -> dict[str, Any]:
        return await engine.run_query(
            question=req.question,
            role=req.role,
            dialect=req.dialect,
            history=req.history,
            user_id=req.user_id,
            copyright_id=req.copyright_id,
        )

    @app.post("/api/v1/data/attribute")
    def data_attribute(req: AttributionRequest) -> dict[str, Any]:
        return engine.run_attribution_pipeline(topic=req.topic)

    return app


app = create_app()
