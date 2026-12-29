"""F2 tester: hybrid retrieval in notebook chat (live API). Plan checks 1-3, 5, 6,
8, 9 + break cases (foreign sources, bad payloads, sync execute, rerank edges).

Fixture = user notebook "high energy" (read only). Scratch chat sessions only,
deleted after. User session hzav7xa73fptz8hucpl4 must stay unchanged.
Fallback checks that restart embed (check 7 + embed down) live in
e2e/test_f2_fallback.py (opt-in, E2E_F2_RESTART=1).
Run: uv run --with pytest-playwright --with httpx pytest e2e/test_f2_break.py -q -s
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import API, EMBED, LLM, ROOT

NB = "notebook:xjbd3y66892e47ubv4yn"
SRC = "source:zucgy17nv5bwfw71ouj9"
FOREIGN = "source:ac4isz34prb6ftb9pak3"  # Black-holes notebook
ORPHAN = "source:v4e42282fh9zk3gfhxum"  # in no notebook
USER_SESSION = "chat_session:hzav7xa73fptz8hucpl4"
RERANK_MODEL = "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"
Q1 = "What are the conclusions of the experiment?"
Q2 = "And what limitations do they mention?"
EVID = "F2"


def _log(evidence_dir: Path, name: str, data: Any) -> None:
    (evidence_dir / f"{EVID}-{name}.txt").write_text(
        data if isinstance(data, str) else json.dumps(data, indent=2, default=str)
    )


def prompt_tokens() -> float:
    text = httpx.get(f"{LLM}/metrics", timeout=10).text
    return sum(
        float(v)
        for v in re.findall(
            r"^vllm:prompt_tokens_total\{[^}]*\} ([0-9.e+]+)", text, re.M
        )
    )


def context(api: httpx.Client, sources: dict[str, str]) -> dict:
    r = api.post(
        "/api/chat/context",
        json={"notebook_id": NB, "context_config": {"sources": sources, "notes": {}}},
    )
    assert r.status_code == 200, r.text
    return r.json()


def turn(session_id: str, message: str, ctx: Any) -> dict:
    p0 = prompt_tokens()
    t0 = time.monotonic()
    events: list[tuple[float, dict]] = []
    with httpx.stream(
        "POST",
        f"{API}/api/chat/execute/stream",
        json={"session_id": session_id, "message": message, "context": ctx},
        timeout=300,
    ) as r:
        status = r.status_code
        if status != 200:
            r.read()
            return {"status": status, "body": r.text, "events": []}
        for line in r.iter_lines():
            if line.startswith("data: "):
                events.append((time.monotonic() - t0, json.loads(line[6:])))
    time.sleep(1)
    evs = [e for _, e in events]
    return {
        "status": status,
        "events": evs,
        "types": [e["type"] for e in evs],
        "text": "".join(e.get("content", "") for e in evs if e["type"] == "ai_message"),
        "n_ai": sum(1 for e in evs if e["type"] == "ai_message"),
        "first_ai": next((t for t, e in events if e["type"] == "ai_message"), None),
        "total": time.monotonic() - t0,
        "prompt_tokens": prompt_tokens() - p0,
    }


def _short(t: dict) -> dict:
    out = {k: v for k, v in t.items() if k not in ("events", "text")}
    out["text"] = t.get("text", "")[:600]
    out["first_event"] = t["events"][0] if t.get("events") else None
    return out


def _user_session_hash(api: httpx.Client) -> str:
    r = api.get(f"/api/chat/sessions/{USER_SESSION}")
    r.raise_for_status()
    return hashlib.md5(
        json.dumps(r.json().get("messages", []), sort_keys=True).encode()
    ).hexdigest()


@pytest.fixture(scope="module")
def user_session_guard(api: httpx.Client) -> Iterator[None]:
    before = _user_session_hash(api)
    yield
    assert _user_session_hash(api) == before, "user session changed"


@pytest.fixture
def session(api: httpx.Client, user_session_guard: None) -> Iterator[str]:
    r = api.post("/api/chat/sessions", json={"notebook_id": NB, "title": "tester-f2"})
    r.raise_for_status()
    sid = r.json()["id"]
    yield sid
    api.delete(f"/api/chat/sessions/{sid}")


# ---------------------------------------------------------------- check 1
def test_c1_rerank_endpoint(evidence_dir: Path):
    body = {
        "query": "capital of France",
        "documents": [
            "Berlin is in Germany",
            "Paris is the capital of France",
            "Bananas are yellow",
        ],
        "top_n": 2,
    }
    t0 = time.monotonic()
    r = httpx.post(f"{EMBED}/v1/rerank", json=body, timeout=30)
    dt = time.monotonic() - t0
    assert r.status_code == 200, r.text
    res = r.json()["results"]
    assert len(res) == 2 and res[0]["index"] == 1, res
    assert res[0]["relevance_score"] > res[1]["relevance_score"]
    assert dt < 1.0, dt
    h = httpx.get(f"{EMBED}/health", timeout=10).json()
    assert h["rerank_model"] == RERANK_MODEL, h
    # bad input: 400 / 422, never 500
    bad = {
        "empty q": {"query": " ", "documents": ["a"]},
        "empty docs": {"query": "x", "documents": []},
        "no docs": {"query": "x"},
        "null doc": {"query": "x", "documents": ["a", None]},
    }
    codes = {
        k: httpx.post(f"{EMBED}/v1/rerank", json=b, timeout=30).status_code
        for k, b in bad.items()
    }
    _log(
        evidence_dir, "c1-rerank", {"dt": dt, "results": res, "health": h, "bad": codes}
    )
    assert codes == {"empty q": 400, "empty docs": 400, "no docs": 422, "null doc": 422}


# ---------------------------------------------------------------- check 2
def test_c2_bm25_chunks(api: httpx.Client, evidence_dir: Path):
    r = api.post(
        "/api/search/chunks", json={"query": Q1, "notebook_id": NB, "mode": "bm25"}
    )
    assert r.status_code == 200, r.text
    d = r.json()
    _log(
        evidence_dir,
        "c2-bm25",
        {**d, "results": [{**x, "content": x["content"][:80]} for x in d["results"]]},
    )
    assert d["mode_used"] == "bm25"
    assert d["results"]
    for x in d["results"]:
        assert x["id"].startswith("source_embedding:")
        assert x["source_id"] == SRC
        assert (
            isinstance(x["order"], int)
            and x["content"]
            and isinstance(x["score"], float)
        )


# ---------------------------------------------------------------- check 3
def test_c3_exact_paraphrase_es(api: httpx.Client, evidence_dir: Path):
    gold = json.loads((ROOT / "e2e/fixtures/f2_golden.json").read_text())
    hard = json.loads((ROOT / "e2e/fixtures/f2_golden_hard.json").read_text())
    picks = [
        next(g for g in gold if g["kind"] == "exact"),
        next(g for g in gold if g["kind"] == "paraphrase"),
    ]
    es = next(g for g in hard if g["kind"] == "es")
    out = []
    cases: list[tuple[dict[str, Any], dict[str, Any]]] = [
        (picks[0], {"notebook_id": NB}),
        (picks[1], {"notebook_id": NB}),
        (es, {"source_ids": [es["source_id"]]}),
    ]
    for g, scope in cases:
        r = api.post(
            "/api/search/chunks", json={"query": g["q"], "mode": "auto", **scope}
        )
        assert r.status_code == 200, r.text
        d = r.json()
        got = [(x["source_id"], x["order"]) for x in d["results"]]
        out.append(
            {
                "q": g["q"],
                "kind": g["kind"],
                "target": [g["source_id"], g["order"]],
                "got": got,
                "mode_used": d["mode_used"],
            }
        )
    _log(evidence_dir, "c3-exact-para-es", out)
    for o in out:
        assert o["mode_used"] == "hybrid_rerank", o
        assert tuple(o["target"]) in o["got"][:8], o


# ---------------------------------------------------------------- search API breaks
def test_search_chunks_bad_input(api: httpx.Client, evidence_dir: Path):
    cases: dict[str, dict] = {
        "no scope": {"query": "x"},
        "empty source_ids": {"query": "x", "source_ids": []},
        "empty q": {"query": "", "notebook_id": NB},
        "space q": {"query": "   ", "notebook_id": NB},
        "bad mode": {"query": "x", "notebook_id": NB, "mode": "foo"},
        "limit 0": {"query": "x", "notebook_id": NB, "limit": 0},
        "limit 51": {"query": "x", "notebook_id": NB, "limit": 51},
        "cand 101": {"query": "x", "notebook_id": NB, "candidates": 101},
        "unknown nb": {"query": "x", "notebook_id": "notebook:doesnotexist"},
    }
    want = {
        "no scope": 400,
        "empty source_ids": 400,
        "empty q": 400,
        "space q": 400,
        "bad mode": 422,
        "limit 0": 422,
        "limit 51": 422,
        "cand 101": 422,
        "unknown nb": 404,
    }
    got = {
        k: api.post("/api/search/chunks", json=b).status_code for k, b in cases.items()
    }
    _log(evidence_dir, "search-bad-input", got)
    assert got == want


def test_search_chunks_scope_and_injection(api: httpx.Client):
    # notebook scope never returns another notebook's chunks
    r = api.post(
        "/api/search/chunks",
        json={"query": "black hole spin", "notebook_id": NB, "limit": 50},
    )
    assert r.status_code == 200
    assert {x["source_id"] for x in r.json()["results"]} <= {SRC}
    # notebook + foreign source -> intersection = empty
    r = api.post(
        "/api/search/chunks",
        json={"query": "black hole", "notebook_id": NB, "source_ids": [FOREIGN]},
    )
    assert r.status_code == 200 and r.json()["results"] == []
    # surreal syntax in query / ids is data, no 500
    for body in (
        {"query": "energy'); DELETE source; --", "notebook_id": NB, "mode": "bm25"},
        {"query": "energy", "source_ids": ["source:x'; DELETE source_embedding; --"]},
        {"query": "@1@ $term OR 1=1", "notebook_id": NB, "mode": "bm25"},
    ):
        r = api.post("/api/search/chunks", json=body)
        assert r.status_code == 200, (body, r.text)
    # chunks still there
    r = api.post(
        "/api/search/chunks",
        json={"query": "energy", "notebook_id": NB, "mode": "bm25"},
    )
    assert r.json()["results"]


# ---------------------------------------------------------------- check 5
def test_c5_context_search_mode(api: httpx.Client, evidence_dir: Path):
    d = context(api, {SRC: "search"})
    full = context(api, {SRC: "full content"})
    bare = context(api, {SRC.split(":", 1)[1]: "search"})  # id without table prefix
    _log(
        evidence_dir,
        "c5-context",
        {
            "search": {k: v for k, v in d.items() if k != "context"}
            | {"ctx": d["context"]},
            "full_tokens": full["token_count"],
            "bare": bare["context"].get("search_sources"),
        },
    )
    assert d["context"]["search_sources"] == [SRC]
    assert d["context"]["sources"] == []
    assert d["token_count"] < 2000
    assert full["token_count"] >= 24000
    assert "search_sources" not in full["context"]
    assert bare["context"]["search_sources"] == [SRC]


# ---------------------------------------------------------------- checks 6 + 9
def test_c6_c9_search_turn_and_follow_up(
    api: httpx.Client, session: str, evidence_dir: Path
):
    ctx = context(api, {SRC: "search"})["context"]
    t1 = turn(session, Q1, ctx)
    t2 = turn(session, Q2, ctx)
    msgs = api.get(f"/api/chat/sessions/{session}").json()["messages"]
    _log(
        evidence_dir,
        "c6-c9-turns",
        {
            "t1": _short(t1),
            "t2": _short(t2),
            "saved": [(m["type"], len(m["content"])) for m in msgs],
        },
    )
    for t in (t1, t2):
        assert t["status"] == 200
        ev = t["events"]
        assert t["types"][0] == "retrieval", t["types"][:3]
        assert ev[0]["mode_used"] == "hybrid_rerank", ev[0]
        assert 1 <= len(ev[0]["chunks"]) <= 8
        assert {c["source_id"] for c in ev[0]["chunks"]} == {SRC}
        assert all(c["id"].startswith("source_embedding:") for c in ev[0]["chunks"])
        assert t["types"][-1] == "complete" and "error" not in t["types"]
        assert t["text"].strip()
    assert t1["n_ai"] >= 20, t1["n_ai"]
    assert t1["first_ai"] is not None and t1["first_ai"] <= 5.0, t1["first_ai"]
    # citation present: F4 quote-first block + citations event on SRC
    assert "<quotes>" in t1["text"].lower(), t1["text"][:400]
    cit = next((e for e in t1["events"] if e["type"] == "citations"), None)
    assert cit and any(q["source_id"] == SRC for q in cit["quotes"]), cit
    assert t1["prompt_tokens"] <= 8000, t1["prompt_tokens"]
    assert [m["type"] for m in msgs] == ["human", "ai", "human", "ai"]
    assert msgs[1]["content"].strip() and msgs[3]["content"].strip()


# ---------------------------------------------------------------- check 8
def test_c8_toggle_off_full_content(
    api: httpx.Client, session: str, evidence_dir: Path
):
    ctx = context(api, {SRC: "full content"})["context"]
    t = turn(session, Q1, ctx)
    _log(evidence_dir, "c8-full", _short(t))
    assert "retrieval" not in t["types"]
    assert t["types"][-1] == "complete"
    assert t["prompt_tokens"] >= 24000, t["prompt_tokens"]


# ---------------------------------------------------------------- break: foreign sources
def test_foreign_search_sources_ignored(
    api: httpx.Client, session: str, evidence_dir: Path
):
    """Client sends another notebook's source / orphan source as search_sources:
    must not be searched (no chunks from it reach the prompt)."""
    ctx = {"sources": [], "notes": [], "search_sources": [FOREIGN, ORPHAN, SRC]}
    t = turn(session, "What happens to a spinning black hole as its mass grows?", ctx)
    _log(evidence_dir, "break-foreign", _short(t))
    assert t["status"] == 200
    assert t["types"][0] == "retrieval"
    assert {c["source_id"] for c in t["events"][0]["chunks"]} == {SRC}
    assert t["types"][-1] == "complete"
    assert FOREIGN not in t["text"] and ORPHAN not in t["text"]


def test_b14_search_citation_plain_format(api: httpx.Client, evidence_dir: Path):
    """4 questions, fresh sessions: no "passage N" / "#N" inside bracket cites
    of the answer body. F4: passages are labelled P1..Pn (no chunk order in
    the prompt) and answers cite [n] quotes; pre-fix ~50% of answers had
    [source:x, passage N]."""
    ctx = context(api, {SRC: "search"})["context"]
    out = []
    for q in (
        Q1,
        "What is this paper about?",
        "How do they measure physical fidelity?",
        "What scaling behaviour do they find?",
    ):
        sid = api.post(
            "/api/chat/sessions", json={"notebook_id": NB, "title": "tester-f2-b14"}
        ).json()["id"]
        try:
            t = turn(sid, q, ctx)
        finally:
            api.delete(f"/api/chat/sessions/{sid}")
        body = re.split(r"</quotes>", t["text"], flags=re.I)[-1]
        out.append(
            {
                "q": q,
                "complete": t["types"][-1] == "complete",
                "bad_cites": re.findall(r"\[[^\]]*(?:passage\s*\d|#\d)[^\]]*\]", body),
                "cites": re.findall(r"\[[^\]\n]{1,40}\]", body)[:20],
            }
        )
    _log(evidence_dir, "b14-cites", out)
    for o in out:
        assert o["complete"], out
        assert not o["bad_cites"], out


@pytest.mark.xfail(strict=True, reason="B15: search_sources int -> 500")
def test_bad_search_sources_payload(
    api: httpx.Client, session: str, evidence_dir: Path
):
    out = {}
    for name, val in (("string", SRC), ("int", 5), ("dicts", [{"id": SRC}])):
        t = turn(
            session,
            "Hi, one word answer: ok?",
            {"sources": [], "notes": [], "search_sources": val},
        )
        out[name] = {
            "status": t["status"],
            "types": t.get("types"),
            "body": t.get("body"),
        }
    _log(evidence_dir, "break-bad-payload", out)
    for name, o in out.items():
        assert o["status"] in (200, 422), (name, o)
        if o["status"] == 200:
            assert o["types"][-1] == "complete", (name, o)


def test_sync_execute_with_search(api: httpx.Client, session: str, evidence_dir: Path):
    ctx = context(api, {SRC: "search"})["context"]
    p0 = prompt_tokens()
    r = api.post(
        "/api/chat/execute", json={"session_id": session, "message": Q1, "context": ctx}
    )
    pt = prompt_tokens() - p0
    _log(
        evidence_dir,
        "break-sync-execute",
        {"status": r.status_code, "prompt_tokens": pt, "body": r.text[:800]},
    )
    assert r.status_code == 200, r.text
    ai = [m for m in r.json()["messages"] if m["type"] == "ai"]
    # F4: search turns answer quote-first; sync execute carries citations too
    assert ai and "<quotes>" in ai[-1]["content"].lower(), ai[-1]["content"][:300]
    cit = ai[-1]["citations"]
    assert cit and any(q["source_id"] == SRC for q in cit["quotes"]), cit
    assert pt <= 8000, pt


def test_retrieval_not_stuck_from_previous_turn(
    api: httpx.Client, session: str, evidence_dir: Path
):
    """Turn 1 search, turn 2 toggle off (full content): turn 2 prompt must hold
    full text and no retrieval; turn 3 back to search -> retrieval again."""
    s_ctx = context(api, {SRC: "search"})["context"]
    f_ctx = context(api, {SRC: "full content"})["context"]
    t1 = turn(session, Q1, s_ctx)
    t2 = turn(session, "Summarize the abstract in one sentence.", f_ctx)
    t3 = turn(session, "Which datasets are used for evaluation?", s_ctx)
    _log(
        evidence_dir,
        "break-mode-switch",
        {"t1": _short(t1), "t2": _short(t2), "t3": _short(t3)},
    )
    assert t1["types"][0] == "retrieval" and t3["types"][0] == "retrieval"
    assert "retrieval" not in t2["types"]
    assert t2["prompt_tokens"] >= 24000
    # t3 prompt carries history but not the full doc again
    assert t3["prompt_tokens"] <= 12000, t3["prompt_tokens"]


# ---------------------------------------------------------------- side bugs (xfail strict)
@pytest.mark.xfail(strict=True, reason="B16: no query length cap on /search/chunks")
def test_b16_long_query_bounded(api: httpx.Client, evidence_dir: Path):
    """20k-char query: must be rejected (4xx) or cut, answered < 5 s."""
    t0 = time.monotonic()
    r = api.post(
        "/api/search/chunks",
        json={"query": "particle " * 2500, "notebook_id": NB, "mode": "vector"},
    )
    dt = time.monotonic() - t0
    _log(evidence_dir, "b16-long-query", {"status": r.status_code, "s": dt})
    assert r.status_code in (400, 422) or dt < 5.0, (r.status_code, dt)


@pytest.mark.xfail(strict=True, reason="B17: retrieval waits 2 embed slices under load")
def test_b17_retrieval_under_embed_load(api: httpx.Client, evidence_dir: Path):
    """2 parallel 16-text embed loops (source being embedded) -> chat retrieval
    p50 <= idle + 2.5 s (plan risk: waits <= 1 slice ~2 s)."""
    import statistics
    import threading

    def q(i: int) -> float:
        t0 = time.monotonic()
        r = api.post(
            "/api/search/chunks",
            json={"query": f"{Q1} {i}", "notebook_id": NB},
        )
        assert r.json()["mode_used"] == "hybrid_rerank"
        return time.monotonic() - t0

    idle = statistics.median(q(i) for i in range(3))
    stop = threading.Event()
    texts = [
        ("collider particle physics token " * 40)[:1100] + str(i) for i in range(16)
    ]

    def spam() -> None:
        while not stop.is_set():
            httpx.post(
                f"{EMBED}/v1/embeddings",
                json={"model": "Qwen/Qwen3-Embedding-0.6B", "input": texts},
                timeout=600,
            )

    ths = [threading.Thread(target=spam, daemon=True) for _ in range(2)]
    for t in ths:
        t.start()
    time.sleep(5)
    try:
        loaded = [q(i) for i in range(6)]
    finally:
        stop.set()
        for t in ths:
            t.join(timeout=120)
    p50 = statistics.median(loaded)
    _log(evidence_dir, "b17-load", {"idle_p50": idle, "loaded": loaded, "p50": p50})
    assert p50 <= idle + 2.5, (idle, loaded)
