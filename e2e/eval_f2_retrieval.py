"""F2 retrieval eval (live): both golden sets via POST /api/search/chunks.

Scope = the 3 embedded sources (topical distractors). Prints hit@1 / r@5 / r@8 /
MRR / p50 / p95 per mode and per question kind, then asserts plan check 4.
Read only (no DB writes). Run: uv run python e2e/eval_f2_retrieval.py
"""

from __future__ import annotations

import json
import os
import statistics
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
API = os.environ.get("E2E_API", "http://127.0.0.1:5055")
SOURCES = [
    "source:zucgy17nv5bwfw71ouj9",
    "source:ac4isz34prb6ftb9pak3",
    "source:v4e42282fh9zk3gfhxum",
]
LIMIT = 8
MODES: dict[str, dict] = {
    "vector": {"mode": "vector"},
    "bm25": {"mode": "bm25"},
    "hybrid": {"mode": "hybrid", "rerank": False},
    "auto_off": {"mode": "auto", "rerank": False},
    "auto": {"mode": "auto"},
}


def _pct(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p * (len(xs) - 1))))]


def _metrics(ranked: list[list[tuple]], targets: list[tuple]) -> dict:
    h1 = r5 = r8 = 0
    mrr = 0.0
    for ids, t in zip(ranked, targets):
        if t in ids:
            p = ids.index(t) + 1
            h1 += p == 1
            r5 += p <= 5
            r8 += p <= 8
            mrr += 1 / p
    n = max(1, len(targets))
    return {"hit1": h1, "r5": r5, "r8": r8, "mrr": mrr / n, "n": len(targets)}


def main() -> int:
    gold = json.loads((ROOT / "e2e/fixtures/f2_golden.json").read_text())
    gold += json.loads((ROOT / "e2e/fixtures/f2_golden_hard.json").read_text())
    targets = [(g["source_id"], g["order"]) for g in gold]
    kinds = sorted({g["kind"] for g in gold})
    ranked: dict[str, list] = {m: [] for m in MODES}
    ids: dict[str, list] = {m: [] for m in MODES}
    used: dict[str, set] = {m: set() for m in MODES}
    lat: dict[str, list] = {m: [] for m in MODES}
    with httpx.Client(base_url=API, timeout=120) as c:
        for g in gold:
            for m, extra in MODES.items():
                body = {"query": g["q"], "source_ids": SOURCES, "limit": LIMIT, **extra}
                t0 = time.perf_counter()
                r = c.post("/api/search/chunks", json=body)
                lat[m].append(time.perf_counter() - t0)
                r.raise_for_status()
                d = r.json()
                used[m].add(d["mode_used"])
                ranked[m].append([(x["source_id"], x["order"]) for x in d["results"]])
                ids[m].append([x["id"] for x in d["results"]])

    print(f"{len(gold)} Q, scope {len(SOURCES)} sources, limit {LIMIT}")
    head = f"{'mode':9s} {'used':16s} {'hit1':>4s} {'r@5':>4s} {'r@8':>4s} {'MRR':>6s} {'p50':>6s} {'p95':>6s}"
    print(head + " | " + " | ".join(f"{k} h1/r8/MRR" for k in kinds))
    res: dict[str, dict] = {}
    per_kind: dict[str, dict] = {}
    for m in MODES:
        a = _metrics(ranked[m], targets)
        res[m] = a
        per_kind[m] = {}
        cols = []
        for k in kinds:
            sel = [i for i, g in enumerate(gold) if g["kind"] == k]
            km = _metrics([ranked[m][i] for i in sel], [targets[i] for i in sel])
            per_kind[m][k] = km
            cols.append(f"{km['hit1']}/{km['r8']}/{km['mrr']:.3f} ({km['n']})")
        print(
            f"{m:9s} {','.join(sorted(used[m])):16s} {a['hit1']:4d} {a['r5']:4d} {a['r8']:4d} "
            f"{a['mrr']:6.3f} {statistics.median(lat[m]):6.2f} {_pct(lat[m], 0.95):6.2f} | "
            + " | ".join(cols)
        )

    fails: list[str] = []
    # 4a: rerank off = exactly the vector ranking
    if used["auto_off"] != {"vector"}:
        fails.append(
            f"4a auto rerank:false mode_used {used['auto_off']} != {{'vector'}}"
        )
    diff = sum(1 for a, b in zip(ids["auto_off"], ids["vector"]) if a != b)
    if diff:
        fails.append(f"4a auto rerank:false differs from vector on {diff} Q")
    # 4b: rerank on beats vector
    v, a = res["vector"], res["auto"]
    if "hybrid_rerank" not in used["auto"]:
        fails.append(f"4b auto never reranked (mode_used {used['auto']})")
    if a["mrr"] < v["mrr"] + 0.03:
        fails.append(f"4b MRR auto {a['mrr']:.3f} < vector {v['mrr']:.3f} + 0.03")
    if a["hit1"] < v["hit1"]:
        fails.append(f"4b hit@1 auto {a['hit1']} < vector {v['hit1']}")
    if a["r8"] < v["r8"] - 1:
        fails.append(f"4b r@8 auto {a['r8']} < vector {v['r8']} - 1")
    for k in kinds:
        if per_kind["auto"][k]["mrr"] < per_kind["vector"][k]["mrr"] - 0.05:
            fails.append(
                f"4b kind {k} MRR auto {per_kind['auto'][k]['mrr']:.3f} < vector "
                f"{per_kind['vector'][k]['mrr']:.3f} - 0.05"
            )
    # 4c: latency
    if statistics.median(lat["auto"]) > 1.5:
        fails.append(f"4c auto p50 {statistics.median(lat['auto']):.2f}s > 1.5s")
    if statistics.median(lat["vector"]) > 0.6:
        fails.append(f"4c vector p50 {statistics.median(lat['vector']):.2f}s > 0.6s")

    print("PASS" if not fails else "FAIL:\n  " + "\n  ".join(fails))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
