"""F2: notebook chat with "search" sources (live API; plan checks 2, 5, 6, 8, 9).

Fixture = user notebook "high energy" (read only). Scratch chat sessions only,
deleted after. Check 7 (rerank-fail fallback) needs an env change + restart and
is run by hand (see .agents/plans/F2.md).
Run: uv run --with pytest-playwright --with httpx pytest e2e/test_f2_chat_retrieval.py -q -s
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator

import httpx
import pytest
from conftest import API, LLM

NB = "notebook:xjbd3y66892e47ubv4yn"
SRC = "source:zucgy17nv5bwfw71ouj9"
Q1 = "What are the conclusions of the experiment?"
Q2 = "And what limitations do they mention?"


def _prompt_tokens() -> float:
    text = httpx.get(f"{LLM}/metrics", timeout=10).text
    return sum(
        float(v)
        for v in re.findall(
            r"^vllm:prompt_tokens_total\{[^}]*\} ([0-9.e+]+)", text, re.M
        )
    )


def _context(api: httpx.Client, mode: str) -> dict:
    r = api.post(
        "/api/chat/context",
        json={
            "notebook_id": NB,
            "context_config": {"sources": {SRC: mode}, "notes": {}},
        },
    )
    r.raise_for_status()
    return r.json()


def _turn(session_id: str, message: str, context: dict) -> dict:
    p0 = _prompt_tokens()
    t0 = time.monotonic()
    events: list[tuple[float, dict]] = []
    with httpx.stream(
        "POST",
        f"{API}/api/chat/execute/stream",
        json={"session_id": session_id, "message": message, "context": context},
        timeout=300,
    ) as r:
        assert r.status_code == 200
        for line in r.iter_lines():
            if line.startswith("data: "):
                events.append((time.monotonic() - t0, json.loads(line[6:])))
    time.sleep(1)
    text = "".join(e.get("content", "") for _, e in events if e["type"] == "ai_message")
    first_ai = next((t for t, e in events if e["type"] == "ai_message"), None)
    return {
        "events": [e for _, e in events],
        "text": text,
        "first_ai": first_ai,
        "prompt_tokens": _prompt_tokens() - p0,
    }


@pytest.fixture
def session(api: httpx.Client) -> Iterator[str]:
    r = api.post("/api/chat/sessions", json={"notebook_id": NB, "title": "tester-f2"})
    r.raise_for_status()
    sid = r.json()["id"]
    yield sid
    api.delete(f"/api/chat/sessions/{sid}")


def test_check2_bm25_chunks(api: httpx.Client):
    r = api.post(
        "/api/search/chunks",
        json={"query": Q1, "notebook_id": NB, "mode": "bm25"},
    )
    r.raise_for_status()
    results = r.json()["results"]
    assert results
    for x in results:
        assert x["id"].startswith("source_embedding:")
        assert x["source_id"] and x["content"] and "order" in x and "score" in x


def test_check5_context_search_mode(api: httpx.Client):
    d = _context(api, "search")
    assert d["context"]["search_sources"] == [SRC]
    assert d["token_count"] < 2000


def test_check6_9_search_turn_and_follow_up(api: httpx.Client, session: str):
    ctx = _context(api, "search")["context"]
    t1 = _turn(session, Q1, ctx)
    ev = t1["events"]
    assert ev[0]["type"] == "retrieval", ev[:2]
    assert ev[0]["mode_used"] in ("hybrid_rerank", "vector")
    assert 1 <= len(ev[0]["chunks"]) <= 8
    assert {c["source_id"] for c in ev[0]["chunks"]} == {SRC}
    assert sum(1 for e in ev if e["type"] == "ai_message") >= 20
    assert ev[-1] == {"type": "complete"}
    assert t1["first_ai"] is not None and t1["first_ai"] <= 5.0, t1["first_ai"]
    # F4: search turns answer quote-first with passage labels; the citations
    # event maps the quotes back to the source.
    cit = next((e for e in ev if e["type"] == "citations"), None)
    assert re.search(r"<quotes>\s*\[\d+\]\s*P\d+", t1["text"]) or (
        cit and any(q.get("source_id") == SRC for q in cit["quotes"])
    ), t1["text"][:600]
    assert t1["prompt_tokens"] <= 8000, t1["prompt_tokens"]

    t2 = _turn(session, Q2, ctx)
    ev2 = t2["events"]
    assert ev2[0]["type"] == "retrieval"
    assert ev2[0]["chunks"]
    assert ev2[-1] == {"type": "complete"}
    assert t2["text"].strip()


def test_check8_toggle_off_full_content(api: httpx.Client, session: str):
    ctx = _context(api, "full content")["context"]
    t = _turn(session, Q1, ctx)
    assert not any(e["type"] == "retrieval" for e in t["events"])
    assert t["events"][-1] == {"type": "complete"}
    assert t["prompt_tokens"] >= 24000, t["prompt_tokens"]
