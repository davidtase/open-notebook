"""F4: span citations on retrieved passages (live API; plan checks 2-8, 11).

Fixture = user notebook "high energy" (read only), source zucg in "search"
mode. Scratch chat sessions only, deleted after. Check 9 + 10 (UI, copy /
save as note) live in e2e/test_f4_citations_ui.py.
Run: uv run --with pytest-playwright --with httpx pytest e2e/test_f4_citations.py -q -s
"""

from __future__ import annotations

import json
import re
import statistics
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import API, ROOT

NB = "notebook:xjbd3y66892e47ubv4yn"
SRC = "source:zucgy17nv5bwfw71ouj9"
Q1 = "What are the conclusions of the experiment?"
Q2 = "What is this paper about?"
Q3 = "How do they measure physical fidelity?"
Q4 = "What scaling behaviour do they find?"
FOLLOW1 = "And what limitations do they mention?"
FOLLOW2 = "Why?"
OK = ("verified", "fuzzy")
MARKER = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")


def _es_questions() -> list[str]:
    hard = json.loads((ROOT / "e2e/fixtures/f2_golden_hard.json").read_text())
    return [x["q"] for x in hard if x["kind"] == "es" and x["source_id"] == SRC][:2]


def _log(evidence_dir: Path, name: str, data: Any) -> None:
    (evidence_dir / f"F4-{name}.txt").write_text(
        json.dumps(data, indent=2, ensure_ascii=False, default=str)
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
    return r.json()["context"]


def _new_session(api: httpx.Client, title: str = "tester-f4") -> str:
    r = api.post("/api/chat/sessions", json={"notebook_id": NB, "title": title})
    r.raise_for_status()
    return r.json()["id"]


@pytest.fixture
def sessions(api: httpx.Client) -> Iterator[list[str]]:
    made: list[str] = []
    yield made
    for sid in made:
        api.delete(f"/api/chat/sessions/{sid}")


def _turn(session_id: str, message: str, ctx: dict) -> dict:
    t0 = time.monotonic()
    timed: list[tuple[float, dict]] = []
    with httpx.stream(
        "POST",
        f"{API}/api/chat/execute/stream",
        json={"session_id": session_id, "message": message, "context": ctx},
        timeout=600,
    ) as r:
        status = r.status_code
        if status != 200:
            r.read()
            return {"status": status, "body": r.text, "events": [], "types": []}
        for line in r.iter_lines():
            if line.startswith("data: "):
                timed.append((time.monotonic() - t0, json.loads(line[6:])))
    events = [e for _, e in timed]
    text = ""
    visible = None
    for t, e in timed:
        if e["type"] != "ai_message":
            continue
        text += e.get("content", "")
        if visible is None:
            low = text.lower()
            if "</quotes>" in low:
                if text[low.index("</quotes>") + 9 :].strip():
                    visible = t
            elif "<quotes>" not in low and len(text) > 40:
                visible = t
    ai_times = [t for t, e in timed if e["type"] == "ai_message"]
    cit_t = next((t for t, e in timed if e["type"] == "citations"), None)
    ret_t = next((t for t, e in timed if e["type"] == "retrieval"), None)
    return {
        "status": status,
        "events": events,
        "types": [e["type"] for e in events],
        "text": text,
        "citations": next((e for e in events if e["type"] == "citations"), None),
        "retrieval": next((e for e in events if e["type"] == "retrieval"), None),
        "visible_ttft": visible,
        "retrieval_t": ret_t,
        "citations_lag": (cit_t - ai_times[-1]) if cit_t and ai_times else None,
        "total": time.monotonic() - t0,
    }


def _norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _lenient_ok(t: dict) -> bool:
    """Block parsed, body marker resolves (marker_map) or body [Pk] passage."""
    cit = t["citations"]
    if not cit or "<quotes>" not in t["text"].lower():
        return False
    body = re.split(r"</quotes>", t["text"], flags=re.I)[-1]
    p_refs = re.findall(r"\[\s*(P\d+)", body, re.I)
    resolves = bool(cit["marker_map"]) or any(
        p.upper() in cit["passages"] for p in p_refs
    )
    return not cit["unresolved_markers"] and (resolves or not cit["quotes"])


def _check_quotes(t: dict, full_text: str) -> list[str]:
    """Plan check 3: every verified/fuzzy quote is an exact slice of its
    passage and appears (whitespace-normalized) in the source full text."""
    bad = []
    cit = t["citations"] or {"quotes": [], "passages": {}}
    for q in cit["quotes"]:
        if q["status"] not in OK:
            continue
        p = cit["passages"].get(q["label"])
        if not p or q["verbatim"] != p["content"][q["start"] : q["end"]]:
            bad.append(f"slice {q['n']}")
        elif _norm_ws(q["verbatim"]) not in full_text:
            bad.append(f"not in full_text {q['n']}: {q['verbatim'][:60]!r}")
    return bad


def test_f4_checks_2_3_5(api: httpx.Client, sessions: list[str], evidence_dir: Path):
    ctx = _context(api, "search")
    full = _norm_ws(api.get(f"/api/sources/{SRC}").json()["full_text"])
    plan = [(Q1, FOLLOW1), (Q2, FOLLOW2), (Q3, None), (Q4, None)]
    plan += [(q, None) for q in _es_questions()]
    turns: list[dict] = []
    first: dict | None = None
    first_sid = ""
    for q, follow in plan:
        sid = _new_session(api)
        sessions.append(sid)
        for msg in (q, follow) if follow else (q,):
            t = _turn(sid, msg, ctx)
            t["q"] = msg
            turns.append(t)
            if first is None:
                first, first_sid = t, sid

    # check 2 (Q1)
    assert first is not None
    types = first["types"]
    assert types[0] == "retrieval", types[:3]
    assert types.count("ai_message") >= 20
    assert types[-2:] == ["citations", "complete"], types[-4:]
    assert first["text"].lstrip().lower().startswith("<quotes>"), first["text"][:200]
    cit = first["citations"]
    assert cit["quotes"], cit
    assert _lenient_ok(first), {k: cit[k] for k in ("marker_map", "unresolved_markers")}
    chunk_ids = {c["id"] for c in first["retrieval"]["chunks"]}
    for q in cit["quotes"]:
        if q["status"] in OK:
            assert q["chunk_id"] in chunk_ids, q
            assert cit["passages"][q["label"]]["chunk_id"] == q["chunk_id"], q

    # check 5 (persist)
    s = api.get(f"/api/chat/sessions/{first_sid}").json()
    ai = [m for m in s["messages"] if m["type"] == "ai"]
    human = [m for m in s["messages"] if m["type"] == "human"]
    q1_ai = ai[0]
    expected = {k: v for k, v in cit.items() if k not in ("type", "message_id")}
    assert q1_ai["citations"] == expected
    assert q1_ai["id"] == cit["message_id"]
    assert all(m["citations"] is None for m in human)
    assert q1_ai["content"] == first["text"]

    # check 3 (all turns)
    report = []
    bad_all = []
    for t in turns:
        assert t["types"][-1] == "complete", (t["q"], t["types"][-3:])
        bad = _check_quotes(t, full)
        bad_all += bad
        qs = (t["citations"] or {}).get("quotes", [])
        report.append(
            {
                "q": t["q"][:50],
                "quotes": len(qs),
                "statuses": [q["status"] for q in qs],
                "remapped": sum(q["remapped"] for q in qs),
                "marker_map": (t["citations"] or {}).get("marker_map"),
                "unresolved": (t["citations"] or {}).get("unresolved_markers"),
                "lenient_ok": _lenient_ok(t),
                "visible_ttft": t["visible_ttft"],
                "bad": bad,
            }
        )
    all_q = [q for t in turns for q in (t["citations"] or {}).get("quotes", [])]
    summary = {
        "turns": len(turns),
        "quotes": len(all_q),
        "verified_or_fuzzy_share": round(
            sum(q["status"] in OK for q in all_q) / max(1, len(all_q)), 3
        ),
        "lenient_compliance": round(sum(_lenient_ok(t) for t in turns) / len(turns), 3),
        "report": report,
    }
    _log(evidence_dir, "checks-2-3-5", summary)
    assert not bad_all, bad_all


def test_f4_check4_verify_endpoint(api: httpx.Client, sessions: list[str]):
    ctx = _context(api, "search")
    sid = _new_session(api)
    sessions.append(sid)
    t = _turn(sid, Q1, ctx)
    ids = [c["id"] for c in t["retrieval"]["chunks"]]
    rows = api.post(
        "/api/search/chunks",
        json={"query": Q1, "source_ids": [SRC], "limit": 8},
    ).json()["results"]
    by_id = {r["id"]: r for r in rows}
    chunks = [by_id[i] for i in ids if i in by_id]
    assert len(chunks) >= 2

    def sentence(content: str, avoid: str) -> str:
        for s in re.split(r"(?<=[.!?])\s+", content):
            s = _norm_ws(s)
            if 6 <= len(s.split()) <= 30 and '"' not in s and s not in _norm_ws(avoid):
                return s
        raise AssertionError("no sentence")

    c1, c2 = chunks[0], chunks[1]
    s1 = sentence(c1["content"], c2["content"])
    s2 = sentence(c2["content"], c1["content"])
    block = (
        "<quotes>\n"
        f'[1] P1 "{s1}"\n'
        '[2] p2 "The detector was built entirely from gold foil in 1850."\n'
        f'[3] {SRC}#{c1["order"]} "{s1}"\n'
        f'[4] P1 "{s2}"\n'
        f'[5] P9 "{s1}"\n'
        "</quotes>\n"
    )
    r = api.post(
        "/api/search/citations/verify",
        json={
            "answer": block + "Body [1][4]. Body [P2]. Lenient [2] and [9].",
            "chunk_ids": [c1["id"], c2["id"]],
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    q = {x["n"]: x for x in body["quotes"]}
    assert q[1]["status"] == "verified" and q[1]["chunk_id"] == c1["id"]
    assert q[2]["status"] == "not_found"
    assert q[3]["status"] == "verified" and q[3]["chunk_id"] == c1["id"]
    assert (
        q[4]["status"] == "verified"
        and q[4]["remapped"]
        and q[4]["chunk_id"] == c2["id"]
    )
    assert q[5]["remapped"] and q[5]["chunk_id"] == c1["id"]
    assert {"P1", "P2"} <= set(body["passages"])
    assert body["marker_map"] == {"1": 1, "4": 4, "2": 2, "9": 5}
    assert body["unresolved_markers"] == []

    r = api.post(
        "/api/search/citations/verify",
        json={"answer": block + "Text [7].", "chunk_ids": [c1["id"], c2["id"]]},
    )
    assert r.json()["unresolved_markers"] == [7]
    r = api.post(
        "/api/search/citations/verify", json={"answer": "  ", "chunk_ids": [c1["id"]]}
    )
    assert r.status_code == 400
    r = api.post(
        "/api/search/citations/verify",
        json={"answer": "x", "chunk_ids": ["source_embedding:doesnotexist"]},
    )
    assert r.status_code == 400


def test_f4_checks_6_7_8_11(api: httpx.Client, sessions: list[str], evidence_dir: Path):
    search = _context(api, "search")
    full = _context(api, "full content")
    out: dict[str, Any] = {}

    # check 6: T=0 sanity, Q1 twice in fresh sessions; OFF + ON both complete
    answers = []
    for _ in range(2):
        sid = _new_session(api)
        sessions.append(sid)
        answers.append(_turn(sid, Q1, search))
    out["t0_identical"] = answers[0]["text"] == answers[1]["text"]
    out["t0_similarity_words"] = round(
        len(set(answers[0]["text"].split()) & set(answers[1]["text"].split()))
        / max(
            1, len(set(answers[0]["text"].split()) | set(answers[1]["text"].split()))
        ),
        3,
    )

    # check 11: toggle OFF -> legacy format, no retrieval / citations
    sid = _new_session(api)
    sessions.append(sid)
    off = _turn(sid, Q1, full)
    assert off["types"][-1] == "complete", off["types"][-3:]
    assert "retrieval" not in off["types"] and "citations" not in off["types"]
    assert "<quotes>" not in off["text"].lower()
    out["off_cites"] = re.findall(r"\[[^\]]*source:[^\]]*\]", off["text"])[:5]

    # check 7: answer without a block in search mode
    sid = _new_session(api)
    sessions.append(sid)
    hi = _turn(sid, "Say hi in one word, no quotes.", search)
    assert hi["status"] == 200 and hi["types"][-1] == "complete", hi["types"]
    assert hi["citations"] is None or isinstance(hi["citations"]["quotes"], list)
    out["hi"] = {
        "text": hi["text"][:200],
        "quotes": (hi["citations"] or {}).get("quotes"),
    }

    # check 8: latency on 4 English questions (fresh sessions)
    lat = answers[:1]
    for q in (Q2, Q3, Q4):
        sid = _new_session(api)
        sessions.append(sid)
        lat.append(_turn(sid, q, search))
    vis = [t["visible_ttft"] for t in lat if t["visible_ttft"] is not None]
    ret = [t["retrieval_t"] for t in lat if t["retrieval_t"] is not None]
    lags = sorted(t["citations_lag"] for t in lat if t["citations_lag"] is not None)
    out["latency"] = {
        "visible_ttft": vis,
        "retrieval_t": ret,
        "citations_lag": lags,
        "answer_chars": [len(t["text"]) for t in lat],
    }
    _log(evidence_dir, "checks-6-7-8-11", out)
    assert len(vis) == len(lat), out["latency"]
    assert statistics.median(vis) <= statistics.median(ret) + 3.0, out["latency"]
    assert lags and lags[-1] <= 0.5, out["latency"]
    for t in lat:
        assert len(t["text"]) < 8192 * 3, len(t["text"])

    # source chat unchanged: no citations on its messages
    r = api.post(
        f"/api/sources/{SRC}/chat/sessions",
        json={"source_id": SRC, "title": "tester-f4"},
    )
    r.raise_for_status()
    ssid = r.json()["id"]
    try:
        with httpx.stream(
            "POST",
            f"{API}/api/sources/{SRC}/chat/sessions/{ssid}/messages",
            json={"message": "In one sentence, what is this source about?"},
            timeout=600,
        ) as resp:
            assert resp.status_code == 200
            types = [
                json.loads(line[6:])["type"]
                for line in resp.iter_lines()
                if line.startswith("data: ")
            ]
        assert "citations" not in types and types[-1] in ("complete", "done"), types
    finally:
        api.delete(f"/api/sources/{SRC}/chat/sessions/{ssid}")
