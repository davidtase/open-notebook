"""F2: chunk retrieval (vector + BM25 -> rerank, vector fallback), the "search"
context mode, the chat `retrieval` SSE event and POST /api/search/chunks."""

import json
import sqlite3
from types import SimpleNamespace
from typing import Annotated, Optional, TypedDict
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

from open_notebook.utils import retrieval as r
from open_notebook.utils.retrieval import (
    RetrievalResult,
    RetrievedChunk,
    format_passages,
    label_passages,
    query_terms,
    retrieve_chunks,
    rrf,
)

SRC = ["source:a", "source:b"]


def _rows(ids):
    return {
        i: {
            "id": i,
            "source": "source:a",
            "order": n,
            "content": f"text {i}",
            "source_title": "A",
        }
        for n, i in enumerate(ids)
    }


@pytest.fixture
def env_rerank(monkeypatch):
    monkeypatch.setenv("OPEN_NOTEBOOK_RERANKER_PROVIDER", "jina")
    monkeypatch.setenv("OPEN_NOTEBOOK_RERANKER_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("OPEN_NOTEBOOK_RERANKER_MODEL", "m")


@pytest.fixture
def env_no_rerank(monkeypatch):
    monkeypatch.delenv("OPEN_NOTEBOOK_RERANKER_PROVIDER", raising=False)


VEC = [("c1", 0.9), ("c2", 0.8), ("c3", 0.7)]
BM = [("c3", 5.0), ("c4", 4.0)]


def _patch_search(vec=VEC, bm=BM):
    def as_mock(v):
        if isinstance(v, BaseException):
            return AsyncMock(side_effect=v)
        return AsyncMock(return_value=v)

    return (
        patch.object(r, "vector_chunks", new=as_mock(vec)),
        patch.object(r, "bm25_chunks", new=as_mock(bm)),
        patch.object(
            r, "_load_chunks", new=AsyncMock(side_effect=lambda ids: _rows(ids))
        ),
    )


# --- pure helpers -------------------------------------------------------------


def test_query_terms_drops_stopwords_dedupes_and_caps():
    assert query_terms("What are the conclusions of the experiment?") == [
        "conclusions",
        "experiment",
    ]
    assert query_terms("a 5 x Z5 z5 jets") == ["5", "z5", "jets"]
    assert len(query_terms(" ".join(f"w{i}" for i in range(30)))) == 12


def test_rrf_math():
    fused = dict(rrf([["a", "b"], ["b", "c"]], k=60))
    assert fused["b"] == pytest.approx(1 / 62 + 1 / 61)
    assert fused["a"] == pytest.approx(1 / 61)
    assert fused["c"] == pytest.approx(1 / 62)
    assert [i for i, _ in rrf([["a", "b"], ["b", "c"]])][0] == "b"


def test_format_passages_groups_by_source_in_rank_order():
    chunks = [
        RetrievedChunk("e1", "source:b", "B", 7, "seven", 0.9),
        RetrievedChunk("e2", "source:a", "A", 3, "three", 0.8),
        RetrievedChunk("e3", "source:b", "B", 2, "two", 0.7),
    ]
    text = format_passages(chunks)
    assert text.index("## B [source:b]") < text.index("## A [source:a]")
    assert text.index("[P1]\ntwo") < text.index("[P2]\nseven")
    assert "[P3]\nthree" in text
    assert "passage" not in text.lower()


def test_label_passages_source_rank_then_doc_order():
    chunks = [
        RetrievedChunk("e1", "source:b", "B", 7, "seven", 0.9),
        RetrievedChunk("e2", "source:a", "A", 3, "three", 0.8),
        RetrievedChunk("e3", "source:b", "B", 2, "two", 0.7),
        RetrievedChunk("e4", "source:a", "A", None, "none", 0.6),
    ]
    labeled = label_passages(chunks)
    assert [(lab, c.id) for lab, c in labeled] == [
        ("P1", "e3"),
        ("P2", "e1"),
        ("P3", "e2"),
        ("P4", "e4"),
    ]


def test_format_passages_keeps_content_verbatim():
    content = "  Line one,\n  line  two ﬁ.  "
    text = format_passages([RetrievedChunk("e1", "source:a", None, 0, content, 1.0)])
    assert text == "## Untitled source [source:a]\n\n[P1]\n" + content.strip()


@pytest.mark.asyncio
async def test_bm25_chunks_sums_scores_per_term():
    calls = []

    async def fake_query(q, vars):
        calls.append(vars["term"])
        return {
            "jet": [{"id": "c1", "s": 1.0}, {"id": "c2", "s": 2.0}],
            "energy": [{"id": "c1", "s": 2.5}],
        }[vars["term"]]

    with patch.object(r, "repo_query", new=fake_query):
        out = await r.bm25_chunks(["jet", "energy"], ["source:a"], limit=5)
    assert sorted(calls) == ["energy", "jet"]
    assert out == [("c1", 3.5), ("c2", 2.0)]


# --- retrieve_chunks auto -----------------------------------------------------


@pytest.mark.asyncio
async def test_auto_without_reranker_is_vector_order(env_no_rerank):
    p1, p2, p3 = _patch_search()
    rerank = AsyncMock()
    with p1, p2 as bm, p3, patch.object(r, "rerank", new=rerank):
        res = await retrieve_chunks("q", SRC, top_k=2)
    assert res.mode_used == "vector"
    assert [c.id for c in res.chunks] == ["c1", "c2"]
    rerank.assert_not_called()
    bm.assert_not_called()


@pytest.mark.asyncio
async def test_auto_rerank_false_is_vector_order(env_rerank):
    p1, p2, p3 = _patch_search()
    with p1, p2, p3:
        res = await retrieve_chunks("q", SRC, top_k=3, rerank_enabled=False)
    assert res.mode_used == "vector"
    assert [c.id for c in res.chunks] == ["c1", "c2", "c3"]


@pytest.mark.asyncio
async def test_auto_reranker_fails_falls_back_to_vector_not_rrf(env_rerank):
    p1, p2, p3 = _patch_search()
    failing = MagicMock()
    failing.arerank = AsyncMock(side_effect=RuntimeError("down"))
    with p1, p2, p3, patch.object(r, "_get_reranker", return_value=failing):
        res = await retrieve_chunks("q", SRC, top_k=3)
    assert res.mode_used == "vector"
    assert [c.id for c in res.chunks] == ["c1", "c2", "c3"]  # RRF would put c3 first


@pytest.mark.asyncio
async def test_auto_reranker_ok_uses_reranked_order(env_rerank):
    p1, p2, p3 = _patch_search()
    model = MagicMock()

    async def arerank(query, docs, top_k=None):
        # reverse candidate order
        n = len(docs)
        return SimpleNamespace(
            results=[
                SimpleNamespace(index=i, relevance_score=1 - j / n)
                for j, i in enumerate(reversed(range(n)))
            ]
        )

    model.arerank = arerank
    with p1, p2, p3, patch.object(r, "_get_reranker", return_value=model):
        res = await retrieve_chunks("q", SRC, top_k=2)
    assert res.mode_used == "hybrid_rerank"
    # RRF order c3, c1, c2, c4 -> reversed -> c4, c2
    assert [c.id for c in res.chunks] == ["c4", "c2"]
    assert res.chunks[0].ranks["rerank"] == 1
    assert "rerank" in res.timings_ms


@pytest.mark.asyncio
async def test_auto_vector_fails_uses_bm25(env_no_rerank):
    p1, p2, p3 = _patch_search(vec=RuntimeError("embed down"))
    with p1, p2, p3:
        res = await retrieve_chunks("q", SRC, mode="hybrid", top_k=2)
    assert res.mode_used == "hybrid"  # RRF of bm25 alone
    p1, p2, p3 = _patch_search(vec=RuntimeError("embed down"))
    with p1, p2, p3:
        failing = MagicMock()
        failing.arerank = AsyncMock(side_effect=RuntimeError("down"))
        with patch.object(r, "_get_reranker", return_value=failing):
            with patch.object(r, "reranker_configured", return_value=True):
                res = await retrieve_chunks("q", SRC, top_k=2)
    assert res.mode_used == "bm25"
    assert [c.id for c in res.chunks] == ["c3", "c4"]


@pytest.mark.asyncio
async def test_auto_both_fail_is_empty(env_rerank):
    p1, p2, p3 = _patch_search(vec=RuntimeError("x"), bm=RuntimeError("y"))
    with p1, p2, p3:
        res = await retrieve_chunks("q", SRC)
    assert res.mode_used == "none"
    assert res.chunks == []


@pytest.mark.asyncio
async def test_no_sources_or_query_is_empty():
    assert (await retrieve_chunks("q", [])).mode_used == "none"
    assert (await retrieve_chunks("  ", SRC)).mode_used == "none"


# --- build_notebook_context "search" ------------------------------------------


@pytest.mark.asyncio
async def test_context_search_mode_with_chunks_lists_ids_only():
    from open_notebook.utils import context_builder as cb

    src = SimpleNamespace(id="source:a")
    src.get_context = AsyncMock(return_value={"id": "source:a", "full_text": "BODY"})
    with (
        patch.object(
            cb,
            "repo_query",
            new=AsyncMock(return_value=[{"source": "source:a", "n": 4}]),
        ),
        patch.object(cb.Source, "get", new=AsyncMock(return_value=src)),
    ):
        data, text = await cb.build_notebook_context(
            _notebook(), {"sources": {"source:a": "search"}}
        )
    assert data["search_sources"] == ["source:a"]
    assert data["sources"] == []
    assert text == ""
    src.get_context.assert_not_called()


@pytest.mark.asyncio
async def test_context_search_mode_without_chunks_is_full_content():
    from open_notebook.utils import context_builder as cb

    src = SimpleNamespace(id="source:a")
    src.get_context = AsyncMock(return_value={"id": "source:a", "full_text": "BODY"})
    with (
        patch.object(cb, "repo_query", new=AsyncMock(return_value=[])),
        patch.object(cb.Source, "get", new=AsyncMock(return_value=src)),
    ):
        data, text = await cb.build_notebook_context(
            _notebook(), {"sources": {"a": "search"}}
        )
    assert data["search_sources"] == []
    assert data["sources"] == [{"id": "source:a", "full_text": "BODY"}]
    src.get_context.assert_awaited_once_with(context_size="long")
    assert "BODY" in text


# --- chat router ---------------------------------------------------------------


class _State(TypedDict, total=False):
    messages: Annotated[list, add_messages]
    context: dict
    model_override: str
    retrieved: Optional[str]


def _graph(seen: list):
    def node(state, config: RunnableConfig):
        seen.append({"retrieved": state.get("retrieved"), "context": state["context"]})
        model = GenericFakeChatModel(messages=iter([AIMessage(content="Answer here.")]))
        reply = model.invoke(state["messages"], config=config)
        return {"messages": AIMessage(content=reply.content, id=reply.id)}

    builder = StateGraph(_State)
    builder.add_node("agent", node)
    builder.add_edge(START, "agent")
    builder.add_edge("agent", END)
    saver = SqliteSaver(sqlite3.connect(":memory:", check_same_thread=False))
    return builder.compile(checkpointer=saver)


def _sse(text: str) -> list:
    return [json.loads(x[6:]) for x in text.splitlines() if x.startswith("data: ")]


@pytest.fixture
def client():
    from api.main import app

    return TestClient(app)


async def _repo(query, vars=None):
    if "refers_to" in query:
        return [{"out": "notebook:1"}]
    if "reference" in query:
        return ["source:a"]
    return []


def _notebook():
    from open_notebook.domain.notebook import Notebook

    return Notebook.model_construct(id="notebook:1", name="N", description="")


def _chat_patches(graph, retrieve):
    session = MagicMock(model_override=None, save=AsyncMock())
    return (
        patch("api.routers.chat.chat_graph", graph),
        patch(
            "api.routers.chat.get_session_or_404",
            new=AsyncMock(return_value=("chat_session:n", session)),
        ),
        patch("api.routers.chat.repo_query", new=_repo),
        patch(
            "api.routers.chat.Notebook.get",
            new=AsyncMock(return_value=_notebook()),
        ),
        patch("api.routers.chat.retrieve_chunks", new=retrieve),
    )


def _result():
    return RetrievalResult(
        [RetrievedChunk("source_embedding:1", "source:a", "A", 4, "passage text", 0.9)],
        {"total": 12.0},
        "hybrid_rerank",
    )


def test_chat_stream_search_sources_retrieval_event_first(client):
    seen: list = []
    retrieve = AsyncMock(return_value=_result())
    ps = _chat_patches(_graph(seen), retrieve)
    payload = {
        "session_id": "chat_session:n",
        "message": "What are the conclusions of the experiment?",
        "context": {
            "sources": [],
            "notes": [],
            "search_sources": ["source:a", "source:zz"],
        },
    }
    with ps[0], ps[1], ps[2], ps[3], ps[4]:
        resp = client.post("/api/chat/execute/stream", json=payload)
    events = _sse(resp.text)
    assert events[0]["type"] == "retrieval"
    assert events[0]["mode_used"] == "hybrid_rerank"
    assert events[0]["chunks"] == [
        {"id": "source_embedding:1", "source_id": "source:a", "order": 4, "score": 0.9}
    ]
    assert any(e["type"] == "ai_message" for e in events)
    assert events[-1] == {"type": "complete"}
    # out-of-notebook source dropped from scope
    args = retrieve.await_args
    assert args is not None
    assert args.args[1] == ["source:a"]
    assert "[P1]\npassage text" in seen[0]["retrieved"]
    assert "search_sources" not in seen[0]["context"]


def test_chat_stream_without_search_sources_does_not_retrieve(client):
    seen: list = []
    retrieve = AsyncMock(return_value=_result())
    ps = _chat_patches(_graph(seen), retrieve)
    payload = {"session_id": "chat_session:n", "message": "hi", "context": {}}
    with ps[0], ps[1], ps[2], ps[3], ps[4]:
        resp = client.post("/api/chat/execute/stream", json=payload)
    events = _sse(resp.text)
    assert events[0]["type"] == "ai_message"
    retrieve.assert_not_called()
    assert seen[0]["retrieved"] is None


def test_chat_stream_empty_retrieval_falls_back_to_full_content(client):
    seen: list = []
    retrieve = AsyncMock(return_value=RetrievalResult([], {}, "none"))
    ps = _chat_patches(_graph(seen), retrieve)
    fallback = AsyncMock(
        return_value=(
            {"sources": [{"id": "source:a", "full_text": "BODY"}], "notes": []},
            "",
        )
    )
    payload = {
        "session_id": "chat_session:n",
        "message": "question about it",
        "context": {"sources": [], "notes": [], "search_sources": ["source:a"]},
    }
    with ps[0], ps[1], ps[2], ps[3], ps[4]:
        with patch("api.routers.chat.build_notebook_context", new=fallback):
            resp = client.post("/api/chat/execute/stream", json=payload)
    events = _sse(resp.text)
    assert events[0]["type"] == "retrieval"
    assert events[0]["fallback"] == "full content"
    assert events[-1] == {"type": "complete"}
    assert seen[0]["retrieved"] is None
    assert seen[0]["context"]["sources"] == [{"id": "source:a", "full_text": "BODY"}]


def test_short_follow_up_query_prepends_previous_question():
    from langchain_core.messages import HumanMessage

    from api.routers.chat import _retrieval_query

    history = [
        HumanMessage(content="What are the conclusions?"),
        AIMessage(content="x"),
    ]
    assert (
        _retrieval_query("And limits?", history)
        == "What are the conclusions? And limits?"
    )
    long_q = "Please explain in detail what the paper says about jets"
    assert _retrieval_query(long_q, history) == long_q
    assert _retrieval_query("And limits?", []) == "And limits?"


# --- POST /api/search/chunks ---------------------------------------------------


def test_search_chunks_requires_scope_and_query(client):
    assert client.post("/api/search/chunks", json={"query": "x"}).status_code == 400
    resp = client.post(
        "/api/search/chunks", json={"query": "  ", "source_ids": ["source:a"]}
    )
    assert resp.status_code == 400


def test_search_chunks_shape(client):
    retrieve = AsyncMock(return_value=_result())
    with patch("api.routers.search.retrieve_chunks", new=retrieve):
        resp = client.post(
            "/api/search/chunks",
            json={"query": "jets", "source_ids": ["a"], "mode": "bm25", "limit": 3},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["mode_used"] == "hybrid_rerank"
    assert body["results"][0] == {
        "id": "source_embedding:1",
        "source_id": "source:a",
        "source_title": "A",
        "order": 4,
        "content": "passage text",
        "score": 0.9,
        "ranks": {},
    }
    call = retrieve.await_args
    assert call is not None
    assert call.args[1] == ["source:a"]
    assert call.kwargs["mode"] == "bm25"
    assert call.kwargs["top_k"] == 3
