"""掌柜智库改造：基于 LangGraph StateGraph 的音文导入图与多路召回查询图。"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any, TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT / "services") not in sys.path:
    sys.path.insert(0, str(ROOT / "services"))

from kb_svc.store import HybridChunkStore  # noqa: E402
from shared.llm_client import chat_completion_with_fallback, get_general_endpoints  # noqa: E402

KB_ROOT = Path(__file__).resolve().parents[1]
if str(KB_ROOT) not in sys.path:
    sys.path.insert(0, str(KB_ROOT))
from shared import load_module_from_file  # noqa: E402

_schema_mod = load_module_from_file("kb_svc_schema", KB_ROOT / "app" / "schema.py")
AudioTextChunk = _schema_mod.AudioTextChunk
format_ms_to_mmss = _schema_mod.format_ms_to_mmss


# ---------- 导入图（ImportGraph）----------

class ImportState(TypedDict, total=False):
    doc_type: str
    album_id: str | None
    book_title: str | None
    narrator: str | None
    chapter_no: int | None
    chapter_title: str | None
    doc_title: str | None
    section_ref: str | None
    start_ms: int | None
    end_ms: int | None
    raw_text: str
    chunks: list[AudioTextChunk]
    indexed_count: int


def build_import_graph(store: HybridChunkStore):
    def node_split(state: ImportState) -> dict[str, Any]:
        raw = state.get("raw_text", "").strip()
        paras = [p.strip() for p in re.split(r"\n{2,}", raw) if p.strip()]
        if not paras:
            paras = [raw] if raw else []
        chunks: list[AudioTextChunk] = []
        base_start = state.get("start_ms")
        base_end = state.get("end_ms")
        step_ms = 0
        if base_start is not None and base_end is not None and len(paras) > 0:
            step_ms = max(1000, (base_end - base_start) // len(paras))
        for idx, text in enumerate(paras, start=1):
            s_ms = (base_start + (idx - 1) * step_ms) if base_start is not None else None
            e_ms = (min(base_end, base_start + idx * step_ms)) if (base_start is not None and base_end is not None) else None
            cid = f"CHK_{uuid4().hex[:8].upper()}_{idx:02d}"
            chunks.append(
                AudioTextChunk(
                    chunk_id=cid,
                    doc_type=state["doc_type"],  # type: ignore[arg-type]
                    album_id=state.get("album_id"),
                    book_title=state.get("book_title"),
                    narrator=state.get("narrator"),
                    chapter_no=state.get("chapter_no"),
                    chapter_title=state.get("chapter_title"),
                    doc_title=state.get("doc_title"),
                    section_ref=state.get("section_ref"),
                    start_ms=s_ms,
                    end_ms=e_ms,
                    content=text,
                )
            )
        return {"chunks": chunks}

    def node_index(state: ImportState) -> dict[str, Any]:
        chunks = state.get("chunks", [])
        for c in chunks:
            store.upsert(c)
        return {"indexed_count": len(chunks)}

    g = StateGraph(ImportState)
    g.add_node("split_chunks", node_split)
    g.add_node("index_chunks", node_index)
    g.add_edge(START, "split_chunks")
    g.add_edge("split_chunks", "index_chunks")
    g.add_edge("index_chunks", END)
    return g.compile()


# ---------- 查询图（QueryGraph）----------

class QueryState(TypedDict, total=False):
    query: str
    current_album_id: str | None
    current_chapter_no: int | None
    doc_types: list[str] | None
    top_k: int
    resolved_album_id: str | None
    hybrid_hits: list[tuple[AudioTextChunk, float]]
    hyde_hits: list[tuple[AudioTextChunk, float]]
    fused_hits: list[tuple[AudioTextChunk, float]]
    reranked_hits: list[tuple[AudioTextChunk, float]]
    answer: str
    citations: list[dict[str, Any]]
    insufficient_evidence: bool


def _generate_hyde_text(query: str) -> str:
    """轻量 HyDE 扩展：将口语化提问补充为书面常见表述词，提升召回。"""
    expansions = {
        "退钱": "退款 无理由退款 7天 未超过3集",
        "取消扣费": "自动续费 关闭 24小时 到期",
        "卡住": "车载蓝牙 播放卡顿 杜比音效 离线缓存",
        "脑子": "本能脑 情绪脑 理智脑 元认知",
        "糖果": "自控力 延迟满足",
        "朱重八": "朱元璋 明朝 红巾军 郭子兴 高筑墙",
        "森林": "黑暗森林 猜疑链 技术爆炸 文明",
    }
    extra = [v for k, v in expansions.items() if k in query]
    return query + (" " + " ".join(extra) if extra else "")


def build_query_graph(store: HybridChunkStore):
    def node_entity_confirm(state: QueryState) -> dict[str, Any]:
        q = state["query"]
        matched = store.resolve_album_titles(q)
        resolved = state.get("current_album_id")
        if matched:
            resolved = matched[0]["album_id"]
        # 如果是规则/故障查询，不强制限定 album_id
        if any(kw in q for kw in ("VIP", "SVIP", "续费", "退款", "蓝牙", "车机", "缓存", "卡顿")):
            resolved = None
        return {"resolved_album_id": resolved}

    def node_hybrid_recall(state: QueryState) -> dict[str, Any]:
        hits = store.search_hybrid(
            query=state["query"],
            top_k=6,
            album_id=state.get("resolved_album_id"),
            doc_types=state.get("doc_types"),
            mode="hybrid",
        )
        # 若按当前播放专辑过滤后无足够高分结果，自动放宽至全知识库重检一次
        if state.get("resolved_album_id") and (not hits or hits[0][1] < 0.18):
            broad_hits = store.search_hybrid(
                query=state["query"],
                top_k=6,
                album_id=None,
                doc_types=state.get("doc_types"),
                mode="hybrid",
            )
            if broad_hits and broad_hits[0][1] >= (hits[0][1] if hits else 0.0):
                return {"hybrid_hits": broad_hits, "resolved_album_id": None}
        return {"hybrid_hits": hits}

    def node_hyde_recall(state: QueryState) -> dict[str, Any]:
        hyde_q = _generate_hyde_text(state["query"])
        hits = store.search_hybrid(
            query=hyde_q,
            top_k=6,
            album_id=state.get("resolved_album_id"),
            doc_types=state.get("doc_types"),
            mode="hybrid",
        )
        return {"hyde_hits": hits}

    def node_rrf_fusion(state: QueryState) -> dict[str, Any]:
        rrf_k = 60.0
        scores: dict[str, float] = {}
        raw_best: dict[str, float] = {}
        by_id: dict[str, AudioTextChunk] = {}

        for hit_list in (state.get("hybrid_hits", []), state.get("hyde_hits", [])):
            for rank, (chunk, raw_score) in enumerate(hit_list, start=1):
                by_id[chunk.chunk_id] = chunk
                scores[chunk.chunk_id] = scores.get(chunk.chunk_id, 0.0) + 1.0 / (rrf_k + rank)
                raw_best[chunk.chunk_id] = max(raw_best.get(chunk.chunk_id, 0.0), raw_score)

        fused = sorted(
            [(by_id[cid], round(raw_best[cid], 4)) for cid in scores],
            key=lambda x: (scores[x[0].chunk_id], x[1]),
            reverse=True,
        )
        return {"fused_hits": fused}

    def node_rerank_cliff(state: QueryState) -> dict[str, Any]:
        fused = state.get("fused_hits", [])
        top_k = state.get("top_k", 3)
        if not fused:
            return {"reranked_hits": [], "insufficient_evidence": True}
        top_score = fused[0][1]
        if top_score < 0.18:
            return {"reranked_hits": [], "insufficient_evidence": True}
        # 断崖截断：丢弃得分低于最高分 45% 的弱相关片段
        kept = [(c, s) for c, s in fused if s >= max(0.18, top_score * 0.45)][:top_k]
        return {"reranked_hits": kept, "insufficient_evidence": len(kept) == 0}

    async def node_answer(state: QueryState) -> dict[str, Any]:
        hits = state.get("reranked_hits", [])
        if state.get("insufficient_evidence") or not hits:
            return {
                "answer": "当前音文知识库中未检索到足够的相关依据，无法为您编造回答。建议：1）确认书名或章节范围；2）切换至人工客服进一步核实。",
                "citations": [],
                "insufficient_evidence": True,
            }

        citations: list[dict[str, Any]] = []
        context_lines: list[str] = []
        for idx, (chunk, score) in enumerate(hits, start=1):
            label = chunk.build_source_label(idx)
            ts_range = None
            if chunk.start_ms is not None and chunk.end_ms is not None:
                ts_range = f"{format_ms_to_mmss(chunk.start_ms)}-{format_ms_to_mmss(chunk.end_ms)}"
            citations.append({
                "index": idx,
                "label": label,
                "chunk_id": chunk.chunk_id,
                "doc_type": chunk.doc_type,
                "album_id": chunk.album_id,
                "book_title": chunk.book_title,
                "chapter_no": chunk.chapter_no,
                "chapter_title": chunk.chapter_title,
                "start_ms": chunk.start_ms,
                "end_ms": chunk.end_ms,
                "timestamp_range": ts_range,
                "score": score,
                "content": chunk.content,
            })
            context_lines.append(f"{label}\n{chunk.content}")

        endpoints = get_general_endpoints()
        llm_res = await chat_completion_with_fallback(
            messages=[
                {
                    "role": "system",
                    "content": "你是听书伴读与规则问答助手。只能依据下方带编号片段作答，每条关键结论标注 [S1]/[S2]；若片段不包含答案请如实拒答，不要编造集数或时间戳。",
                },
                {
                    "role": "user",
                    "content": f"问题：{state['query']}\n\n检索片段：\n" + "\n\n".join(context_lines),
                },
            ],
            endpoints=endpoints,
            temperature=0.1,
        )
        if llm_res is not None:
            return {"answer": llm_res.content, "citations": citations, "insufficient_evidence": False}

        # 本地无 LLM Key 时的确定性引文整合回答
        parts = [f"根据当前音文知识库检索结果，为您整理如下："]
        for c in citations[:2]:
            parts.append(f"- {c['content']} {c['label']}")
        return {"answer": "\n".join(parts), "citations": citations, "insufficient_evidence": False}

    g = StateGraph(QueryState)
    g.add_node("entity_confirm", node_entity_confirm)
    g.add_node("hybrid_recall", node_hybrid_recall)
    g.add_node("hyde_recall", node_hyde_recall)
    g.add_node("rrf_fusion", node_rrf_fusion)
    g.add_node("rerank_cliff", node_rerank_cliff)
    g.add_node("generate_answer", node_answer)

    g.add_edge(START, "entity_confirm")
    g.add_edge("entity_confirm", "hybrid_recall")
    g.add_edge("entity_confirm", "hyde_recall")
    g.add_edge("hybrid_recall", "rrf_fusion")
    g.add_edge("hyde_recall", "rrf_fusion")
    g.add_edge("rrf_fusion", "rerank_cliff")
    g.add_edge("rerank_cliff", "generate_answer")
    g.add_edge("generate_answer", END)
    return g.compile()
