"""F4 break (API): citation verify endpoint edges + event-loop blocking.

No LLM. Uses real chunks of source zucg (read only).
Run: uv run --with httpx pytest e2e/test_f4_break.py -q -s
"""

from __future__ import annotations

import json
import random
import string
import threading
import time
from pathlib import Path
from typing import Any

import httpx
from conftest import API

SRC = "source:zucgy17nv5bwfw71ouj9"
VERIFY = "/api/search/citations/verify"


def _chunks(api: httpx.Client, n: int) -> list[dict]:
    r = api.post(
        "/api/search/chunks",
        json={"query": "transformer tokens scaling", "source_ids": [SRC], "limit": n},
    )
    r.raise_for_status()
    return r.json()["results"][:n]


def test_f4_verify_endpoint_validation(api: httpx.Client, evidence_dir: Path):
    rows = _chunks(api, 3)
    ids = [r["id"] for r in rows]
    real = rows[0]["content"].strip().split("\n")[0][:80]
    out: dict[str, Any] = {}
    cases = {
        "too_long_answer": {"answer": "x" * 20001, "chunk_ids": ids},
        "too_many_ids": {"answer": "x", "chunk_ids": ids * 7},
        "empty_ids": {"answer": "x", "chunk_ids": []},
        "blank_ids": {"answer": "x", "chunk_ids": ["  "]},
        "blank_answer": {"answer": " \n ", "chunk_ids": ids},
        "foreign_table_id": {"answer": "x", "chunk_ids": [SRC]},
        "missing_field": {"answer": "x"},
        "ids_not_list": {"answer": "x", "chunk_ids": ids[0]},
    }
    for name, body in cases.items():
        r = api.post(VERIFY, json=body)
        out[name] = [r.status_code, r.text[:200]]
    # valid + bogus id: bogus skipped, labels follow found chunks
    r = api.post(
        VERIFY,
        json={
            "answer": f'<quotes>\n[1] P1 "{real}"\n</quotes>\nBody [1].',
            "chunk_ids": [ids[0], "source_embedding:nope"],
        },
    )
    out["mixed_valid_bogus"] = [
        r.status_code,
        r.json() if r.status_code == 200 else r.text,
    ]
    # bare id without table prefix is accepted
    r = api.post(
        VERIFY,
        json={
            "answer": f'<quotes>\n[1] P1 "{real}"\n</quotes>\nBody [1].',
            "chunk_ids": [ids[0].split(":", 1)[1]],
        },
    )
    out["bare_id"] = [r.status_code]
    (evidence_dir / "f4/F4-brk-verify-validation.json").write_text(
        json.dumps(out, indent=2, ensure_ascii=False, default=str)
    )
    assert out["too_long_answer"][0] == 422
    assert out["too_many_ids"][0] == 422
    assert out["empty_ids"][0] in (400, 422)
    assert out["blank_ids"][0] in (400, 422)
    assert out["blank_answer"][0] == 400
    assert out["foreign_table_id"][0] == 400
    assert out["missing_field"][0] == 422
    assert out["ids_not_list"][0] == 422
    assert out["mixed_valid_bogus"][0] == 200
    m = out["mixed_valid_bogus"][1]
    assert m["quotes"][0]["status"] == "verified" and list(m["passages"]) == ["P1"]
    assert out["bare_id"][0] == 200


def test_b18_verify_does_not_block_api(api: httpx.Client, evidence_dir: Path):
    """20 KB answer (~477 fabricated quotes) x 20 chunks: verify takes ~7 s
    of CPU on the API event loop -> /health stalls the whole time."""
    ids = [r["id"] for r in _chunks(api, 20)]
    random.seed(1)
    lines: list[str] = []
    n = 1
    while True:
        q = "".join(random.choice(string.ascii_lowercase + "    ") for _ in range(30))
        line = f'[{n}] P1 "{q}"'
        if sum(len(x) + 1 for x in lines) + len(line) + 40 > 20000:
            break
        lines.append(line)
        n += 1
    answer = "<quotes>\n" + "\n".join(lines) + "\n</quotes>\nBody [1]."
    lat: list[float] = []
    stop = threading.Event()

    def ping() -> None:
        while not stop.is_set():
            t = time.monotonic()
            try:
                httpx.get(f"{API}/health", timeout=120)
            except httpx.HTTPError:
                pass
            lat.append(time.monotonic() - t)
            time.sleep(0.2)

    th = threading.Thread(target=ping)
    th.start()
    time.sleep(1)
    t0 = time.monotonic()
    r = api.post(VERIFY, json={"answer": answer, "chunk_ids": ids}, timeout=600)
    elapsed = time.monotonic() - t0
    time.sleep(1)
    stop.set()
    th.join()
    out: dict[str, Any] = {
        "status": r.status_code,
        "quotes": len(lines),
        "chunks": len(ids),
        "elapsed_s": round(elapsed, 2),
        "timings_ms": r.json().get("timings_ms") if r.status_code == 200 else r.text,
        "health_max_s": round(max(lat), 2),
        "health_p50_s": round(sorted(lat)[len(lat) // 2], 3),
    }
    (evidence_dir / "f4/F4-brk-b18-event-loop.json").write_text(
        json.dumps(out, indent=2)
    )
    assert r.status_code == 200
    assert out["health_max_s"] < 1.0, out


def test_b18_parallel_heavy_verify_responsive(api: httpx.Client, evidence_dir: Path):
    """Tester verify B18: 8 parallel verify calls, each at the 50-quote cap
    with 360-char fabricated quotes x 20 chunks (~7-12 s CPU each in worker
    threads). /health must stay < 1 s; all 200, 50 quotes each."""
    ids = [r["id"] for r in _chunks(api, 20)]
    random.seed(2)
    lines = [
        f'[{n}] P{(n % 20) + 1} "'
        + "".join(random.choice(string.ascii_lowercase + "    ") for _ in range(360))
        + '"'
        for n in range(1, 51)
    ]
    answer = "<quotes>\n" + "\n".join(lines) + "\n</quotes>\nBody [1]."
    lat: list[float] = []
    res: list[tuple[int, int]] = []
    stop = threading.Event()

    def ping() -> None:
        while not stop.is_set():
            t = time.monotonic()
            try:
                httpx.get(f"{API}/health", timeout=120)
            except httpx.HTTPError:
                pass
            lat.append(time.monotonic() - t)
            time.sleep(0.1)

    def one() -> None:
        r = httpx.post(
            f"{API}{VERIFY}", json={"answer": answer, "chunk_ids": ids}, timeout=600
        )
        res.append((r.status_code, len(r.json().get("quotes", []))))

    th = threading.Thread(target=ping)
    th.start()
    time.sleep(0.5)
    t0 = time.monotonic()
    workers = [threading.Thread(target=one) for _ in range(8)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    wall = time.monotonic() - t0
    stop.set()
    th.join()
    out: dict[str, Any] = {
        "wall_s": round(wall, 2),
        "results": res,
        "health_max_s": round(max(lat), 3),
        "health_p50_s": round(sorted(lat)[len(lat) // 2], 3),
    }
    (evidence_dir / "f4/verify/B18-parallel.json").write_text(json.dumps(out, indent=2))
    assert res == [(200, 50)] * 8, out
    assert out["health_max_s"] < 1.0, out
