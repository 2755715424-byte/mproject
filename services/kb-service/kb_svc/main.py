"""kb-service FastAPI 主应用（端口 8003）。"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

KB_ROOT = Path(__file__).resolve().parents[1]
if str(KB_ROOT) not in sys.path:
    sys.path.insert(0, str(KB_ROOT))

from kb_svc.graphs import build_import_graph, build_query_graph  # noqa: E402
from kb_svc.store import HybridChunkStore  # noqa: E402


class KBImportRequest(BaseModel):
    doc_type: str = Field(default="audio_asr")
    album_id: str | None = None
    book_title: str | None = None
    narrator: str | None = None
    chapter_no: int | None = None
    chapter_title: str | None = None
    doc_title: str | None = None
    section_ref: str | None = None
    start_ms: int | None = None
    end_ms: int | None = None
    raw_text: str = Field(..., min_length=1)


class KBQueryRequest(BaseModel):
    query: str = Field(..., min_length=1)
    current_album_id: str | None = None
    current_chapter_no: int | None = None
    doc_types: list[str] | None = None
    top_k: int = Field(default=3, ge=1, le=8)


def create_app() -> FastAPI:
    store = HybridChunkStore()
    import_graph = build_import_graph(store)
    query_graph = build_query_graph(store)

    app = FastAPI(title="声阅智脑 · 音文多模态 RAG 服务", version="0.2.0")
    app.state.store = store
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health")
    def health():
        return {"status": "ok", "service": "kb-service", "chunk_count": len(store.list_chunks())}

    @app.post("/api/v1/kb/import")
    async def import_doc(req: KBImportRequest):
        res = await import_graph.ainvoke(req.model_dump())
        return {
            "ok": True,
            "indexed_count": res.get("indexed_count", 0),
            "chunk_ids": [c.chunk_id for c in res.get("chunks", [])],
        }

    @app.post("/api/v1/kb/search")
    def search_chunks(req: KBQueryRequest):
        hits = store.search_hybrid(
            query=req.query,
            top_k=req.top_k,
            album_id=req.current_album_id,
            doc_types=req.doc_types,
        )
        return {
            "items": [
                {
                    **c.model_dump(),
                    "score": score,
                    "label": c.build_source_label(idx),
                }
                for idx, (c, score) in enumerate(hits, start=1)
            ]
        }

    @app.post("/api/v1/kb/query")
    async def query_kb(req: KBQueryRequest) -> dict[str, Any]:
        res = await query_graph.ainvoke({
            "query": req.query,
            "current_album_id": req.current_album_id,
            "current_chapter_no": req.current_chapter_no,
            "doc_types": req.doc_types,
            "top_k": req.top_k,
        })
        return {
            "query": req.query,
            "resolved_album_id": res.get("resolved_album_id"),
            "answer": res.get("answer", ""),
            "citations": res.get("citations", []),
            "insufficient_evidence": bool(res.get("insufficient_evidence", False)),
        }

    return app


app = create_app()
