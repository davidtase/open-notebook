import json
import sys
from pathlib import Path

D = Path(__file__).parent


def pct(xs, p):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    return round(xs[min(len(xs) - 1, int(round(p * (len(xs) - 1))))], 2)


for name in sys.argv[1:]:
    r = json.loads((D / name).read_text())
    qs = [q for x in r for q in x["quotes"]]
    nq = max(1, len(qs))
    fu = [x for x in r if x["turn"] == 2]
    out = {
        "file": name,
        "turns": len(r),
        "compliance": round(sum(x["ok"] for x in r) / len(r), 3),
    }
    out["noncompliant"] = [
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
    ]
    out["quotes"] = len(qs)
    out["quotes_per_answer"] = round(len(qs) / len(r), 2)
    for th in (90, 85):
        out[f"verified{th}"] = round(sum(q["own"] >= th for q in qs) / nq, 3)
        out[f"verified{th}_remap"] = round(
            sum(q["own"] >= th or q["other"] >= th for q in qs) / nq, 3
        )
        out[f"wrong_chunk{th}"] = sum(q["own"] < th and q["other"] >= 90 for q in qs)
    out["exact"] = round(sum(q["own"] >= 100 for q in qs) / nq, 3)
    out["unknown_ref"] = sum(not q["ref_known"] for q in qs)
    out["legacy_ref"] = sum(q["kind"] == "legacy" for q in qs)
    out["ellipsis"] = sum(q["ellipsis"] for q in qs)
    out["p_in_body"] = sum(x["p_in_body"] for x in r)
    out["passage_str"] = sum(x["passage_str"] for x in r)
    out["ids_in_body"] = sum(x["ids_in_body"] for x in r)
    out["retrieval_p50"] = pct([x["retrieval_s"] for x in r], 0.5)
    out["vis_ttft_p50"] = pct([x["visible_ttft"] for x in r], 0.5)
    out["vis_ttft_p95"] = pct([x["visible_ttft"] for x in r], 0.95)
    out["ttft_p50"] = pct([x["ttft"] for x in r], 0.5)
    out["total_p50"] = pct([x["total"] for x in r], 0.5)
    out["out_tok_p50"] = pct([x["out_tok"] for x in r], 0.5)
    out["max_tokens_hits"] = sum(bool(x["length_hit"]) for x in r)
    out["followup_compliance"] = round(sum(x["ok"] for x in fu) / max(1, len(fu)), 3)
    out["below90"] = sorted(round(q["own"]) for q in qs if q["own"] < 90)
    print(json.dumps(out))
