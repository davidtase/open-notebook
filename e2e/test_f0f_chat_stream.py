"""F0f: chat speed (HIP graphs decode) + real token streaming (API side).

Fixture = user notebook "high energy" (read only). Tester makes own scratch chat
sessions there and deletes them after; user session must stay unchanged.
Run: uv run --with pytest-playwright --with httpx pytest e2e/test_f0f_chat_stream.py -q -s
"""

from __future__ import annotations

import json
import random
import re
import subprocess
import threading
import time
from pathlib import Path

import httpx
import pytest
from conftest import API, LLM, ROOT, WEB

NB = "notebook:xjbd3y66892e47ubv4yn"
SRC = "source:zucgy17nv5bwfw71ouj9"
USER_SESSION = "chat_session:hzav7xa73fptz8hucpl4"
Q1 = "What is this paper about?"
Q2 = "What are the conclusions of the experiment?"
TOPIC = re.compile(r"collider|residual[- ]quanti|event generation|token", re.I)
EVID = "F0f"


def _log(evidence_dir: Path, name: str, data) -> None:
    (evidence_dir / f"{EVID}-{name}.txt").write_text(
        data if isinstance(data, str) else json.dumps(data, indent=2, default=str)
    )


# ---------------------------------------------------------------- helpers
def sse_post(url: str, body: dict, timeout: float = 240) -> dict:
    """POST, read SSE body. Returns status, events [(t_rel, ev)], total."""
    t0 = time.monotonic()
    events: list[tuple[float, dict]] = []
    raw: list[str] = []
    with httpx.stream("POST", url, json=body, timeout=timeout) as r:
        status = r.status_code
        headers = dict(r.headers)
        if status != 200:
            r.read()
            return {"status": status, "body": r.text, "events": [], "headers": headers}
        for line in r.iter_lines():
            raw.append(line)
            if line.startswith("data: "):
                try:
                    ev = json.loads(line[6:])
                except json.JSONDecodeError:
                    ev = {"type": "_badjson", "raw": line}
                events.append((time.monotonic() - t0, ev))
    return {
        "status": status,
        "events": events,
        "total": time.monotonic() - t0,
        "headers": headers,
        "raw_lines": len(raw),
    }


def summary(res: dict) -> dict:
    ev = res["events"]
    ai = [(t, e) for t, e in ev if e.get("type") == "ai_message"]
    return {
        "status": res["status"],
        "n_events": len(ev),
        "n_ai": len(ai),
        "first_ai_s": round(ai[0][0], 2) if ai else None,
        "last_ai_s": round(ai[-1][0], 2) if ai else None,
        "total_s": round(res.get("total", 0), 2),
        "types": [e.get("type") for _, e in ev][:3]
        + ["..."]
        + [e.get("type") for _, e in ev][-3:],
        "text": "".join(e.get("content") or "" for _, e in ai),
    }


def ctx(api, mode: str = "full content") -> dict:
    r = api.post(
        "/api/chat/context",
        json={
            "notebook_id": NB,
            "context_config": {"sources": {SRC: mode}, "notes": {}},
        },
    )
    r.raise_for_status()
    return r.json()["context"]


def new_session(api, title: str) -> str:
    r = api.post("/api/chat/sessions", json={"notebook_id": NB, "title": title})
    r.raise_for_status()
    return r.json()["id"]


def msgs(api, sid: str) -> list[dict]:
    r = api.get(f"/api/chat/sessions/{sid}")
    r.raise_for_status()
    return r.json()["messages"]


@pytest.fixture(scope="module")
def scratch(api):
    made: list[str] = []
    before = api.get(f"/api/chat/sessions/{USER_SESSION}").json()

    def make(title: str) -> str:
        sid = new_session(api, f"tester-f0f {title}")
        made.append(sid)
        return sid

    yield make
    for sid in made:
        api.delete(f"/api/chat/sessions/{sid}")
    after = api.get(f"/api/chat/sessions/{USER_SESSION}").json()
    assert after["messages"] == before["messages"], "user session changed"


# ---------------------------------------------------------------- 1 raw LLM
def _probe(prompt: str, max_tokens: int = 300) -> dict:
    t0 = time.monotonic()
    times: list[float] = []
    usage = {}
    body = {
        "model": "local-llm",
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "min_tokens": max_tokens,
        "ignore_eos": True,
        "temperature": 0.7,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    with httpx.stream(
        "POST", f"{LLM}/v1/chat/completions", json=body, timeout=300
    ) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if not line.startswith("data: ") or line == "data: [DONE]":
                continue
            d = json.loads(line[6:])
            if d.get("usage"):
                usage = d["usage"]
            for ch in d.get("choices", []):
                delta = ch.get("delta", {})
                if (
                    delta.get("content")
                    or delta.get("reasoning_content")
                    or delta.get("reasoning")
                ):
                    times.append(time.monotonic() - t0)
    n = usage.get("completion_tokens", len(times))
    dec = (n - 1) / (times[-1] - times[0]) if len(times) > 1 else 0
    return {
        "prompt_tok": usage.get("prompt_tokens"),
        "out_tok": n,
        "ttft_s": round(times[0], 2) if times else None,
        "decode_tok_s": round(dec, 1),
        "total_s": round(time.monotonic() - t0, 2),
    }


def _filler(n_words: int) -> str:
    rnd = random.Random()
    words = [
        "quark",
        "gluon",
        "detector",
        "energy",
        "jet",
        "lepton",
        "boson",
        "hadron",
        "vertex",
        "trigger",
        "luminosity",
        "calorimeter",
        "muon",
        "track",
        "decay",
    ]
    return " ".join(rnd.choice(words) for _ in range(n_words))


def test_f0f_1_raw_llm_speed(evidence_dir):
    nonce = f"[run {random.randint(0, 1 << 30)}] "
    short = _probe(nonce + "Write a long essay about why the sky is blue.")
    long_ = _probe(
        nonce + _filler(19000) + "\n\nSummarize the text above in a long essay."
    )
    _log(evidence_dir, "1-raw-llm", {"short": short, "long": long_})
    print("short", short, "long", long_)
    assert short["decode_tok_s"] >= 30, short
    assert long_["prompt_tok"] >= 18000, long_
    assert long_["ttft_s"] <= 4.0, long_
    assert long_["decode_tok_s"] >= 30, long_


# ---------------------------------------------------------------- 2 GPU / KV
def test_f0f_2_gpu_kv(evidence_dir):
    log = (ROOT / ".run" / "llm.log").read_text(errors="replace")
    smi = subprocess.run(
        ["bash", str(ROOT / "ops" / "stack.sh"), "gpu"],
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout
    kv = re.findall(r"GPU KV cache size: ([\d,]+) tokens", log)
    eager = log.count("Enforce eager set")
    vram = {
        int(g): int(p)
        for g, p in re.findall(
            r"GPU\[(\d+)\]\s*: GPU Memory Allocated \(VRAM%\): (\d+)", smi
        )
    }
    procs = re.findall(r"^\d+\s+\S+\s+(\d+)\s+(\d+)", smi, re.M)
    _log(
        evidence_dir,
        "2-gpu",
        {"kv": kv, "eager_lines": eager, "vram_pct": vram, "procs": procs, "smi": smi},
    )
    assert kv and int(kv[-1].replace(",", "")) >= 150_000, kv
    assert eager == 0
    assert all(g == "1" for g, _ in procs), procs
    assert sum(int(b) for g, b in procs if g == "1") <= 64 * 1024**3
    assert vram.get(0, 0) <= 2, vram


# ---------------------------------------------------------------- 3,4,6,7 stream API
@pytest.fixture(scope="module")
def q1q2(api, scratch, evidence_dir):
    sid = scratch("q1q2")
    c = ctx(api)
    r1 = sse_post(
        f"{API}/api/chat/execute/stream",
        {"session_id": sid, "message": Q1, "context": c},
    )
    r2 = sse_post(
        f"{API}/api/chat/execute/stream",
        {"session_id": sid, "message": Q2, "context": c},
    )
    out = {"sid": sid, "q1": summary(r1), "q2": summary(r2), "headers": r1["headers"]}
    _log(evidence_dir, "3-4-stream-api", out)
    out["r1"], out["r2"] = r1, r2
    return out


def test_f0f_3_stream_q1(q1q2):
    s = q1q2["q1"]
    print("Q1", {k: v for k, v in s.items() if k != "text"})
    assert s["status"] == 200
    assert "text/event-stream" in q1q2["headers"].get("content-type", "")
    assert s["n_ai"] >= 20, s
    assert s["types"][-1] == "complete", s
    assert s["first_ai_s"] <= 12, s
    assert s["total_s"] <= 31, s
    # spread over time, not one burst
    assert s["last_ai_s"] - s["first_ai_s"] >= 3, s


def test_f0f_4_stream_q2_followup(q1q2):
    s = q1q2["q2"]
    print("Q2", {k: v for k, v in s.items() if k != "text"})
    assert s["n_ai"] >= 20 and s["types"][-1] == "complete", s
    assert s["first_ai_s"] <= 3, s
    assert s["total_s"] <= 24, s


def test_f0f_6_saved_messages_match(api, q1q2, evidence_dir):
    m = msgs(api, q1q2["sid"])
    _log(evidence_dir, "6-saved", m)
    assert [x["type"] for x in m] == ["human", "ai", "human", "ai"], [
        x["type"] for x in m
    ]
    assert m[0]["content"] == Q1 and m[2]["content"] == Q2
    assert m[1]["content"].strip() == q1q2["q1"]["text"].strip()
    assert m[3]["content"].strip() == q1q2["q2"]["text"].strip()


def test_f0f_7_grounded(api, q1q2):
    text = q1q2["q1"]["text"]
    assert TOPIC.search(text), text[:400]
    ids = re.findall(r"\[((?:source|insight|source_insight|note):[a-z0-9]+)\]", text)
    assert ids, f"no citation: {text[:600]}"
    ok = {SRC}
    ins = api.get(f"/api/sources/{SRC}/insights")
    if ins.status_code == 200:
        ok |= {i["id"] for i in ins.json()}
    bad = [
        i
        for i in ids
        if i not in ok and i.replace("insight:", "source_insight:") not in ok
    ]
    assert not bad, (bad, ok)


# ---------------------------------------------------------------- 5 via web port
def test_f0f_5_stream_via_web_port(api, scratch, evidence_dir):
    sid = scratch("web")
    r = sse_post(
        f"{WEB}/api/chat/execute/stream",
        {
            "session_id": sid,
            "message": "In two sentences, what is this paper about?",
            "context": ctx(api, "insights"),
        },
    )
    s = summary(r)
    _log(evidence_dir, "5-web-port", {**s, "headers": r["headers"]})
    assert s["status"] == 200 and s["types"][-1] == "complete", s
    assert s["n_ai"] >= 10, s
    assert s["last_ai_s"] - s["first_ai_s"] >= 1.0, s  # incremental, not one burst
    assert s["total_s"] - s["first_ai_s"] >= 1.0, s


# ---------------------------------------------------------------- 8 error path
def test_f0f_8_error_bogus_model(api, scratch, evidence_dir):
    sid = scratch("err")
    r = sse_post(
        f"{API}/api/chat/execute/stream",
        {
            "session_id": sid,
            "message": "hello?",
            "context": ctx(api, "insights"),
            "model_override": "model:doesnotexist123",
        },
    )
    s = summary(r)
    m = msgs(api, sid)
    _log(
        evidence_dir,
        "8-error",
        {"sse": s, "events": r["events"], "status_body": r.get("body"), "msgs": m},
    )
    assert r["status"] == 200, r
    types = [e.get("type") for _, e in r["events"]]
    assert "error" in types, types
    assert "complete" not in types, types
    err = next(e for _, e in r["events"] if e.get("type") == "error")
    assert err.get("message"), err
    assert m == [], m


def test_f0f_8b_unknown_session_404(api):
    r = sse_post(
        f"{API}/api/chat/execute/stream",
        {"session_id": "chat_session:nope000000000", "message": "x", "context": {}},
    )
    assert r["status"] == 404, r


# ---------------------------------------------------------------- 9 sync endpoint
def test_f0f_9_sync_execute_unchanged(api, scratch):
    sid = scratch("sync")
    r = api.post(
        "/api/chat/execute",
        json={
            "session_id": sid,
            "message": "Name the paper topic in one short sentence.",
            "context": ctx(api, "insights"),
        },
    )
    assert r.status_code == 200, r.text
    m = r.json()["messages"]
    assert [x["type"] for x in m] == ["human", "ai"], m
    assert m[1]["content"].strip()


# ---------------------------------------------------------------- 11 source chat API
def test_f0f_11_source_chat_stream(api, evidence_dir):
    r = api.post(
        f"/api/sources/{SRC}/chat/sessions",
        json={"source_id": SRC, "title": "tester-f0f src"},
    )
    r.raise_for_status()
    sid = r.json()["id"]
    try:
        res = sse_post(
            f"{API}/api/sources/{SRC}/chat/sessions/{sid}/messages",
            {"message": "In three sentences, what is this source about?"},
        )
        s = summary(res)
        types = [e.get("type") for _, e in res["events"]]
        got = api.get(f"/api/sources/{SRC}/chat/sessions/{sid}").json()
        _log(
            evidence_dir,
            "11-source-chat",
            {**s, "all_types_tail": types[-4:], "saved": got.get("messages")},
        )
        assert types[0] == "user_message", types[:3]
        assert s["n_ai"] >= 10, s
        assert types[-2:] == ["context_indicators", "complete"], types[-4:]
        assert s["last_ai_s"] - s["first_ai_s"] >= 1.0, s
        saved = got["messages"]
        assert [x["type"] for x in saved] == ["human", "ai"], saved
        assert saved[1]["content"].strip() == s["text"].strip()
    finally:
        api.delete(f"/api/sources/{SRC}/chat/sessions/{sid}")


# ---------------------------------------------------------------- break: disconnect mid stream
def test_f0f_break_client_disconnect_mid_stream(api, scratch, evidence_dir):
    """Client drops after few tokens -> turn finishes server side, saved once; next turn ok."""
    sid = scratch("disc")
    c = ctx(api, "insights")
    t0 = time.monotonic()
    n = 0
    with httpx.stream(
        "POST",
        f"{API}/api/chat/execute/stream",
        json={
            "session_id": sid,
            "message": "List five key points of this paper.",
            "context": c,
        },
        timeout=120,
    ) as r:
        for line in r.iter_lines():
            if '"ai_message"' in line:
                n += 1
                if n >= 3:
                    break
    t_drop = time.monotonic() - t0
    # wait for server side to finish
    m: list = []
    for _ in range(90):
        m = msgs(api, sid)
        if len(m) >= 2:
            break
        time.sleep(1)
    # follow-up works
    r2 = sse_post(
        f"{API}/api/chat/execute/stream",
        {"session_id": sid, "message": "Thanks. Which was point 2?", "context": c},
    )
    m2 = msgs(api, sid)
    _log(
        evidence_dir,
        "break-disconnect",
        {
            "t_drop": t_drop,
            "after_drop": m,
            "after_followup": [x["type"] for x in m2],
            "followup": summary(r2),
        },
    )
    assert [x["type"] for x in m] == ["human", "ai"], m
    assert len(m[1]["content"]) > 50
    assert [x["type"] for x in m2] == ["human", "ai", "human", "ai"], m2


# ---------------------------------------------------------------- break: stream must not block API
def test_f0f_break_api_responsive_during_stream(api, scratch, evidence_dir):
    sid = scratch("busy")
    c = ctx(api, "insights")
    lat: list[float] = []
    done = threading.Event()

    def poke():
        with httpx.Client(timeout=30) as cl:
            while not done.is_set():
                t = time.monotonic()
                cl.get(f"{API}/api/notebooks")
                lat.append(time.monotonic() - t)
                time.sleep(0.5)

    th = threading.Thread(target=poke)
    th.start()
    try:
        res = sse_post(
            f"{API}/api/chat/execute/stream",
            {
                "session_id": sid,
                "message": "Explain the method in detail.",
                "context": c,
            },
        )
    finally:
        done.set()
        th.join()
    _log(
        evidence_dir,
        "break-responsive",
        {"lat": [round(x, 3) for x in lat], "stream": summary(res)},
    )
    assert lat and max(lat) < 2.0, lat


# ---------------------------------------------------------------- break: two parallel streams, different sessions
def test_f0f_break_parallel_streams(api, scratch, evidence_dir):
    a, b = scratch("parA"), scratch("parB")
    c = ctx(api, "insights")
    out: dict = {}

    def run(sid, key):
        out[key] = sse_post(
            f"{API}/api/chat/execute/stream",
            {
                "session_id": sid,
                "message": f"Give a short summary ({key}).",
                "context": c,
            },
        )

    ths = [
        threading.Thread(target=run, args=(a, "A")),
        threading.Thread(target=run, args=(b, "B")),
    ]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    sa, sb = summary(out["A"]), summary(out["B"])
    ma, mb = msgs(api, a), msgs(api, b)
    _log(evidence_dir, "break-parallel", {"A": sa, "B": sb, "ma": ma, "mb": mb})
    # tokens must not cross sessions
    assert ma[1]["content"].strip() == sa["text"].strip()
    assert mb[1]["content"].strip() == sb["text"].strip()
    assert sa["types"][-1] == "complete" and sb["types"][-1] == "complete"
