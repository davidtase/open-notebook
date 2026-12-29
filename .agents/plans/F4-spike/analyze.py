import json
import sys
from pathlib import Path

D = Path(__file__).parent
rows = json.loads(
    (D / (sys.argv[1] if len(sys.argv) > 1 else "format_rows_both.json")).read_text()
)


def pct(xs, p):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    return round(xs[min(len(xs) - 1, int(round(p * (len(xs) - 1))))], 2)


for fmt in ("Q", "I"):
    r = [x for x in rows if x["fmt"] == fmt]
    if not r:
        continue
    qs = [q for x in r for q in x["quotes"]]
    nq = max(1, len(qs))
    exact = sum(q["own"] >= 100 for q in qs)
    f90 = sum(q["own"] >= 90 for q in qs)
    f85 = sum(q["own"] >= 85 for q in qs)
    wrong = sum(q["own"] < 85 and q["other"] >= 90 for q in qs)
    unknown = sum(not q["ref_known"] for q in qs)
    nopre = sum(q.get("noprefix", False) for q in qs)
    ell = sum(q["ellipsis"] for q in qs)
    fu = [x for x in r if x["turn"] == 2]
    print(
        json.dumps(
            {
                "fmt": fmt,
                "turns": len(r),
                "compliance": round(sum(x["ok"] for x in r) / len(r), 3),
                "noncompliant_reasons": [
                    (
                        x["q"][:25],
                        x["turn"],
                        x["parsed"],
                        x["bad_lines"],
                        x["unresolved"],
                        x["n_quotes"],
                    )
                    for x in r
                    if not x["ok"]
                ],
                "quotes": len(qs),
                "quotes_per_answer": round(len(qs) / len(r), 2),
                "exact": round(exact / nq, 3),
                "verified90": round(f90 / nq, 3),
                "verified85": round(f85 / nq, 3),
                "wrong_chunk": wrong,
                "unknown_ref": unknown,
                "noprefix": nopre,
                "ellipsis": ell,
                "retrieval_p50": pct([x["retrieval_s"] for x in r], 0.5),
                "vis_ttft_p50": pct([x["visible_ttft"] for x in r], 0.5),
                "vis_ttft_p95": pct([x["visible_ttft"] for x in r], 0.95),
                "ttft_p50": pct([x["ttft"] for x in r], 0.5),
                "total_p50": pct([x["total"] for x in r], 0.5),
                "out_tok_p50": pct([x["out_tok"] for x in r], 0.5),
                "passage_str": sum(x["passage_str"] for x in r),
                "ids_in_body": sum(x["ids_in_body"] for x in r),
                "followup_compliance": round(
                    sum(x["ok"] for x in fu) / max(1, len(fu)), 3
                ),
                "score_hist_below90": sorted(
                    round(q["own"]) for q in qs if q["own"] < 90
                ),
            }
        )
    )
