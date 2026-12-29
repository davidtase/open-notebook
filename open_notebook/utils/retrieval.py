"""Chunk retrieval for chat: vector + BM25 candidates, optional CPU rerank.

Used by notebook chat (sources in ``"search"`` context mode) and
``POST /api/search/chunks``. Works on ``source_embedding`` rows (one per
chunk) directly; the older ``fn::text_search`` / ``fn::vector_search``
functions group by parent source, so they are not reused here.

Pipeline for ``mode="auto"`` (ADR-014):

- reranker configured: vector top-N and BM25 top-N run in parallel, fuse
  with RRF (k=60), rerank the top ``candidates`` with the cross-encoder,
  keep ``top_k`` -> ``mode_used="hybrid_rerank"``.
- reranker unset, failing or timing out: vector top-k -> ``"vector"``
  (plain RRF ranked worse than vector in the F2 spike, so it is never the
  fallback).
- vector search failed: BM25 top-k -> ``"bm25"``.
- both failed or nothing found: empty result -> ``"none"``.

The reranker is configured by environment (``OPEN_NOTEBOOK_RERANKER_*``) and
created through Esperanto's ``jina`` reranker provider, which speaks the
Jina/Cohere ``POST {base_url}/rerank`` protocol.
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Optional, Sequence, Tuple

from loguru import logger

from open_notebook.database.repository import ensure_record_id, repo_query
from open_notebook.utils.embedding import generate_embedding

RetrievalMode = Literal["auto", "vector", "bm25", "hybrid"]

RRF_K = 60
MAX_QUERY_TERMS = 12
RERANK_TIMEOUT_S = 10.0

_STOPWORDS = frozenset(
    """a about above after again against all am an and any are as at be because been
before being below between both but by can could did do does doing down during each few
for from further had has have having he her here hers herself him himself his how i if in
into is it its itself just me more most my myself no nor not now of off on once only or
other our ours ourselves out over own same she should so some such than that the their
theirs them themselves then there these they this those through to too under until up very
was we were what when where which while who whom why will with would you your yours
yourself yourselves also say says said tell describe explain according""".split()
)


@dataclass
class RetrievedChunk:
    id: str
    source_id: str
    source_title: Optional[str]
    order: Optional[int]
    content: str
    score: float
    ranks: Dict[str, int] = field(default_factory=dict)


@dataclass
class RetrievalResult:
    chunks: List[RetrievedChunk]
    timings_ms: Dict[str, float]
    mode_used: str


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, "") or default))
    except ValueError:
        return default


def default_top_k() -> int:
    return _env_int("OPEN_NOTEBOOK_RETRIEVAL_TOP_K", 8)


def default_candidates() -> int:
    return _env_int("OPEN_NOTEBOOK_RETRIEVAL_CANDIDATES", 20)


def query_terms(text: str) -> List[str]:
    """Lowercased keyword terms for BM25: stopwords and 1-char tokens dropped
    (digits kept), deduplicated in order, capped at ``MAX_QUERY_TERMS``."""
    out: List[str] = []
    for term in re.findall(r"\w+", text.lower()):
        if term in _STOPWORDS:
            continue
        if len(term) < 2 and not term.isdigit():
            continue
        if term not in out:
            out.append(term)
    return out[:MAX_QUERY_TERMS]


def rrf(
    ranked_lists: Sequence[Sequence[str]], k: int = RRF_K
) -> List[Tuple[str, float]]:
    """Reciprocal rank fusion: score(id) = sum 1 / (k + rank), rank 1-based."""
    scores: Dict[str, float] = defaultdict(float)
    for lst in ranked_lists:
        for rank, chunk_id in enumerate(lst, start=1):
            scores[chunk_id] += 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda item: -item[1])


def _record_ids(ids: Sequence[str]) -> List[Any]:
    return [ensure_record_id(i) for i in ids]


async def bm25_chunks(
    terms: Sequence[str], source_ids: Sequence[str], limit: int
) -> List[Tuple[str, float]]:
    """BM25 over chunk content, OR of terms.

    SurrealDB 2.x ``@1@`` with a multi-word string is an AND of all terms, so
    a natural question rarely matches. One query per term, scores summed per
    chunk, gives OR semantics.
    """
    if not terms or not source_ids:
        return []
    src = _record_ids(source_ids)

    async def one(term: str) -> List[Dict[str, Any]]:
        return await repo_query(
            "SELECT id, search::score(1) AS s FROM source_embedding "
            "WHERE content @1@ $term AND source IN $src",
            {"term": term, "src": src},
        )

    totals: Dict[str, float] = defaultdict(float)
    for rows in await asyncio.gather(*(one(t) for t in terms)):
        for row in rows or []:
            totals[str(row["id"])] += float(row.get("s") or 0.0)
    return sorted(totals.items(), key=lambda item: -item[1])[:limit]


async def vector_chunks(
    query: str, source_ids: Sequence[str], limit: int
) -> List[Tuple[str, float]]:
    """Cosine similarity over chunk embeddings (brute force, notebook scope)."""
    if not source_ids:
        return []
    vec = await generate_embedding(query)
    rows = await repo_query(
        "SELECT id, vector::similarity::cosine(embedding, $vec) AS s "
        "FROM source_embedding WHERE source IN $src AND embedding != NONE "
        "AND array::len(embedding) = array::len($vec) "
        "ORDER BY s DESC LIMIT $limit",
        {"vec": vec, "src": _record_ids(source_ids), "limit": limit},
    )
    return [(str(r["id"]), float(r.get("s") or 0.0)) for r in rows or []]


async def _load_chunks(ids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    if not ids:
        return {}
    rows = await repo_query(
        "SELECT id, source, order, content, source.title AS source_title "
        "FROM source_embedding WHERE id IN $ids",
        {"ids": _record_ids(ids)},
    )
    return {str(r["id"]): r for r in rows or []}


async def load_chunks(ids: Sequence[str]) -> List[RetrievedChunk]:
    """Chunks (``source_embedding`` rows) by id, in the given order; missing
    ids are skipped. ``score`` is 0."""
    ranked = [(i, 0.0) for i in dict.fromkeys(ids)]
    return await _materialize(ranked, {})


_reranker_cache: Dict[Tuple[str, str, str, str], Any] = {}


def reranker_configured() -> bool:
    return bool(os.environ.get("OPEN_NOTEBOOK_RERANKER_PROVIDER", "").strip())


def _get_reranker() -> Any:
    provider = os.environ.get("OPEN_NOTEBOOK_RERANKER_PROVIDER", "").strip()
    if not provider:
        return None
    base_url = os.environ.get("OPEN_NOTEBOOK_RERANKER_BASE_URL", "").strip()
    model = os.environ.get("OPEN_NOTEBOOK_RERANKER_MODEL", "").strip()
    api_key = os.environ.get("OPEN_NOTEBOOK_RERANKER_API_KEY", "").strip() or "local"
    key = (provider, base_url, model, api_key)
    if key not in _reranker_cache:
        from esperanto import AIFactory

        config: Dict[str, Any] = {"api_key": api_key, "timeout": RERANK_TIMEOUT_S}
        if base_url:
            config["base_url"] = base_url
        _reranker_cache[key] = AIFactory.create_reranker(
            provider, model_name=model or None, config=config
        )
    return _reranker_cache[key]


async def rerank(
    query: str, chunks: Sequence[RetrievedChunk], top_k: int
) -> Optional[List[RetrievedChunk]]:
    """Rerank with the configured cross-encoder. ``None`` when no reranker is
    configured or it fails (caller falls back); never raises."""
    if not chunks:
        return []
    try:
        model = _get_reranker()
        if model is None:
            return None
        resp = await asyncio.wait_for(
            model.arerank(query, [c.content for c in chunks], top_k=len(chunks)),
            timeout=RERANK_TIMEOUT_S + 1,
        )
    except Exception as e:
        logger.warning(f"Reranker failed, falling back to vector ranking: {e!r}")
        return None
    out: List[RetrievedChunk] = []
    for rank, res in enumerate(resp.results, start=1):
        if not 0 <= res.index < len(chunks):
            continue
        c = chunks[res.index]
        c.score = float(res.relevance_score)
        c.ranks["rerank"] = rank
        out.append(c)
    return out[:top_k]


def _ms(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000, 1)


async def _materialize(
    ranked: Sequence[Tuple[str, float]], ranks: Dict[str, Dict[str, int]]
) -> List[RetrievedChunk]:
    rows = await _load_chunks([i for i, _ in ranked])
    out: List[RetrievedChunk] = []
    for chunk_id, score in ranked:
        row = rows.get(chunk_id)
        if not row:
            continue
        out.append(
            RetrievedChunk(
                id=chunk_id,
                source_id=str(row.get("source")),
                source_title=row.get("source_title"),
                order=row.get("order"),
                content=row.get("content") or "",
                score=float(score),
                ranks=dict(ranks.get(chunk_id, {})),
            )
        )
    return out


async def retrieve_chunks(
    query: str,
    source_ids: Sequence[str],
    *,
    mode: RetrievalMode = "auto",
    rerank_enabled: Optional[bool] = None,
    top_k: Optional[int] = None,
    candidates: Optional[int] = None,
) -> RetrievalResult:
    """Find the chunks of ``source_ids`` most relevant to ``query``.

    ``mode="auto"`` is the chat path (see module docstring). ``vector``,
    ``bm25`` and ``hybrid`` (RRF, reranked only with ``rerank_enabled=True``)
    are explicit modes for evaluation. ``rerank_enabled=False`` turns the
    reranker off for ``auto``.
    """
    top_k = top_k or default_top_k()
    candidates = max(candidates or default_candidates(), top_k)
    timings: Dict[str, float] = {}
    t_all = time.perf_counter()
    src = list(dict.fromkeys(source_ids))
    if not query.strip() or not src:
        return RetrievalResult([], timings, "none")

    want_rerank = (
        rerank_enabled is True
        if mode == "hybrid"
        else (mode == "auto" and rerank_enabled is not False and reranker_configured())
    )
    need_vector = mode in ("auto", "vector", "hybrid")
    need_bm25 = mode in ("bm25", "hybrid") or (mode == "auto" and want_rerank)
    n_lists = candidates if (want_rerank or mode == "hybrid") else top_k

    async def timed(name: str, coro: Any) -> Any:
        t0 = time.perf_counter()
        try:
            return await coro
        finally:
            timings[name] = _ms(t0)

    tasks: Dict[str, Any] = {}
    if need_vector:
        tasks["vector"] = timed("vector", vector_chunks(query, src, n_lists))
    if need_bm25:
        tasks["bm25"] = timed("bm25", bm25_chunks(query_terms(query), src, n_lists))
    results = await asyncio.gather(*tasks.values(), return_exceptions=True)
    lists: Dict[str, Optional[List[Tuple[str, float]]]] = {}
    for name, res in zip(tasks.keys(), results):
        if isinstance(res, BaseException):
            logger.warning(f"Chunk {name} search failed: {res!r}")
            lists[name] = None
        else:
            lists[name] = res

    vec = lists.get("vector")
    bm = lists.get("bm25")
    ranks: Dict[str, Dict[str, int]] = defaultdict(dict)
    for name, lst in (("vector", vec), ("bm25", bm)):
        for rank, (chunk_id, _) in enumerate(lst or [], start=1):
            ranks[chunk_id][name] = rank

    chunks: List[RetrievedChunk] = []
    mode_used = "none"
    t0 = time.perf_counter()
    if mode == "vector":
        if vec:
            chunks, mode_used = await _materialize(vec[:top_k], ranks), "vector"
    elif mode == "bm25":
        if bm:
            chunks, mode_used = await _materialize(bm[:top_k], ranks), "bm25"
    else:
        fused: List[Tuple[str, float]] = []
        if want_rerank and (vec or bm):
            fused = rrf([[i for i, _ in (vec or [])], [i for i, _ in (bm or [])]])
            for rank, (chunk_id, _) in enumerate(fused, start=1):
                ranks[chunk_id]["rrf"] = rank
            cands = await _materialize(fused[:candidates], ranks)
            timings["load"] = _ms(t0)
            t1 = time.perf_counter()
            reranked = await rerank(query, cands, top_k)
            timings["rerank"] = _ms(t1)
            if reranked is not None:
                chunks, mode_used = reranked, "hybrid_rerank"
            elif mode == "hybrid":  # explicit eval mode: keep RRF order
                chunks, mode_used = cands[:top_k], "hybrid"
        elif mode == "hybrid" and (vec or bm):
            fused = rrf([[i for i, _ in (vec or [])], [i for i, _ in (bm or [])]])
            for rank, (chunk_id, _) in enumerate(fused, start=1):
                ranks[chunk_id]["rrf"] = rank
            chunks, mode_used = await _materialize(fused[:top_k], ranks), "hybrid"
        if mode_used == "none":
            if vec:
                chunks, mode_used = await _materialize(vec[:top_k], ranks), "vector"
            elif bm:
                chunks, mode_used = await _materialize(bm[:top_k], ranks), "bm25"
    timings.setdefault("load", _ms(t0))
    timings["total"] = _ms(t_all)
    logger.info(
        f"retrieve_chunks mode={mode} used={mode_used} sources={len(src)} "
        f"chunks={len(chunks)} timings_ms={timings}"
    )
    return RetrievalResult(chunks, timings, mode_used)


def label_passages(
    chunks: Sequence[RetrievedChunk],
) -> List[Tuple[str, RetrievedChunk]]:
    """Give the turn's passages short labels ``P1..Pn`` in prompt order.

    Sources appear in the rank order of their best chunk; inside a source,
    passages follow document order. ``format_passages`` and
    ``build_citations`` both use this, so labels map to the same chunks.
    """
    groups: Dict[str, List[RetrievedChunk]] = {}
    for c in chunks:
        groups.setdefault(c.source_id, []).append(c)
    out: List[Tuple[str, RetrievedChunk]] = []
    for items in groups.values():
        for c in sorted(items, key=lambda x: (x.order is None, x.order or 0)):
            out.append((f"P{len(out) + 1}", c))
    return out


def format_passages(chunks: Sequence[RetrievedChunk]) -> str:
    """Render passages for the chat prompt, grouped by source, labelled ``[Pn]``.

    Chunk ids and orders are kept out of the prompt: the model copied them
    into citations (B14, ADR-015).
    """
    parts: List[str] = []
    cur: Optional[str] = None
    for label, c in label_passages(chunks):
        if c.source_id != cur:
            if cur is not None:
                parts.append("")
            parts.append(f"## {c.source_title or 'Untitled source'} [{c.source_id}]")
            cur = c.source_id
        parts.append(f"[{label}]\n{c.content.strip()}")
    return "\n\n".join(parts).strip()
