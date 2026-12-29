"""F2 fallbacks (plan checks 7 + 12, + embed fully down). RESTARTS embed svc.

Opt-in: E2E_F2_RESTART=1. Order matters (one test, sequential phases):
  a. baseline: embed with M -> RSS, GPU VRAM
  b. RERANK_MODEL= restart embed (app env still points to /v1/rerank) ->
     rerank 503 -> chat turn mode_used "vector", 1 warning in api log, no 5xx
  c. embed stopped -> vector + rerank fail -> mode_used "bm25", answer ok
  d. restore embed with M -> health rerank_model, RSS, GPU same
Scratch chat sessions only, deleted after.
Run: E2E_F2_RESTART=1 uv run --with pytest-playwright --with httpx pytest e2e/test_f2_fallback.py -q -s
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import EMBED, ROOT
from test_f2_break import NB, Q1, RERANK_MODEL, SRC, context, turn

pytestmark = pytest.mark.skipif(
    os.environ.get("E2E_F2_RESTART") != "1", reason="restarts embed; E2E_F2_RESTART=1"
)


def _stack(*args: str, env_extra: dict[str, str] | None = None) -> str:
    env = dict(os.environ)
    env.update(env_extra or {})
    p = subprocess.run(
        ["bash", "ops/stack.sh", *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )
    return p.stdout + p.stderr


def _embed_rss_mb() -> float:
    pid = (ROOT / ".run/embed.pid").read_text().strip()
    return int(subprocess.check_output(["ps", "-o", "rss=", "-p", pid]).strip()) / 1024


def _gpu_vram() -> list[int]:
    out = _stack("gpu")
    return sorted(int(v) for v in re.findall(r"^\d+\s+\S+\s+\d+\s+(\d+)", out, re.M))


def _wait_embed(timeout: float = 300) -> dict:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        try:
            return httpx.get(f"{EMBED}/health", timeout=5).json()
        except Exception:
            time.sleep(3)
    raise AssertionError("embed not healthy")


def _api_log_tail_from(offset: int) -> str:
    log = ROOT / ".run/api.log"
    with log.open("rb") as f:
        f.seek(offset)
        return f.read().decode(errors="replace")


@pytest.fixture
def session(api: httpx.Client) -> Iterator[str]:
    r = api.post(
        "/api/chat/sessions", json={"notebook_id": NB, "title": "tester-f2-fb"}
    )
    r.raise_for_status()
    sid = r.json()["id"]
    yield sid
    api.delete(f"/api/chat/sessions/{sid}")


def _phase_turn(sid: str, ctx: dict) -> dict:
    off = (ROOT / ".run/api.log").stat().st_size
    t = turn(sid, Q1, ctx)
    time.sleep(1)
    log = _api_log_tail_from(off)
    return {
        "status": t["status"],
        "first": t["events"][0] if t.get("events") else None,
        "types_tail": t.get("types", [])[-2:],
        "first_ai": t.get("first_ai"),
        "total": t.get("total"),
        "prompt_tokens": t.get("prompt_tokens"),
        # F4: search turns cite quote-first; source id lives in citations event
        "cites": any(
            e["type"] == "citations"
            and any(q.get("source_id") == SRC for q in e.get("quotes", []))
            for e in t.get("events", [])
        ),
        "text": t.get("text", "")[:300],
        "warnings": [ln[-220:] for ln in log.splitlines() if "WARNING" in ln],
        "http_5xx": re.findall(r'" 5\d\d', log),
    }


def test_f2_fallbacks(api: httpx.Client, session: str, evidence_dir: Path):
    log: dict[str, Any] = {}
    ctx = context(api, {SRC: "search"})["context"]
    try:
        # a. baseline (fresh restart so RSS is comparable)
        _stack("restart", "embed")
        log["a_health"] = _wait_embed()
        log["a_rss_mb_with_M"] = _embed_rss_mb()
        log["a_gpu"] = _gpu_vram()

        # b. rerank model off, app still configured -> 503 -> vector
        _stack("restart", "embed", env_extra={"RERANK_MODEL": ""})
        log["b_health"] = _wait_embed()
        log["b_rss_mb_no_M"] = _embed_rss_mb()
        log["b_rerank_status"] = httpx.post(
            f"{EMBED}/v1/rerank", json={"query": "x", "documents": ["a"]}, timeout=10
        ).status_code
        r = api.post("/api/search/chunks", json={"query": Q1, "notebook_id": NB})
        log["b_search_mode"] = r.json().get("mode_used")
        log["b_turn"] = _phase_turn(session, ctx)

        # c. embed down -> vector + rerank fail -> bm25
        _stack("down", "embed")
        r = api.post("/api/search/chunks", json={"query": Q1, "notebook_id": NB})
        log["c_search"] = {"status": r.status_code, "mode": r.json().get("mode_used")}
        log["c_turn"] = _phase_turn(session, ctx)
    finally:
        # d. restore
        _stack("up", "embed")
        log["d_health"] = _wait_embed()
        log["d_rss_mb"] = _embed_rss_mb()
        log["d_gpu"] = _gpu_vram()
        (evidence_dir / "F2-fallback.txt").write_text(
            json.dumps(log, indent=2, default=str)
        )

    assert log["a_health"]["rerank_model"] == RERANK_MODEL
    assert log["b_health"]["rerank_model"] == ""
    assert log["b_rerank_status"] == 503
    assert log["b_search_mode"] == "vector"
    b = log["b_turn"]
    assert b["status"] == 200 and b["first"]["type"] == "retrieval", b
    assert b["first"]["mode_used"] == "vector", b
    assert b["types_tail"][-1] == "complete" and b["cites"], b
    assert len([w for w in b["warnings"] if "Reranker failed" in w]) == 1, b["warnings"]
    assert not b["http_5xx"], b
    c = log["c_turn"]
    assert log["c_search"] == {"status": 200, "mode": "bm25"}, log["c_search"]
    assert c["status"] == 200 and c["first"]["mode_used"] == "bm25", c
    assert c["types_tail"][-1] == "complete", c
    assert not c["http_5xx"], c
    assert log["d_health"]["rerank_model"] == RERANK_MODEL
    # check 12: M costs <= 1.5 GB RSS; GPU unchanged (+-0.2 GB per process)
    assert log["a_rss_mb_with_M"] - log["b_rss_mb_no_M"] <= 1536, log
    assert len(log["a_gpu"]) == len(log["d_gpu"]), log
    for x, y in zip(log["a_gpu"], log["d_gpu"]):
        assert abs(x - y) <= 0.2 * 2**30, log
