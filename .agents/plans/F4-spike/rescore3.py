"""F4 rev 3 step 1: re-score saved re-spike rows with the lenient body-marker rule. No LLM.

Run: python3 -I .agents/plans/F4-spike/rescore3.py <rows_T0.0.json> [<rows_T0.3.json> ...]
Regexes copied from format_spike2.py (that file runs the spike on import).
"""

import json
import re
import sys
from pathlib import Path

P_REF = r"\[?\s*(?:P|passage\s*)\s*\d+\s*\]?"
LEGACY_REF = r"(?:source:)?[A-Za-z0-9_]+(?:#\d+)?"
QLINE = re.compile(
    rf'^\s*\[(\d+)\]\s*({P_REF}|{LEGACY_REF})\s*[:\-–]?\s*["“«](.+?)["”»]\s*$',
    re.I,
)
P_NUM = re.compile(r"^\[?\s*(?:P|passage\s*)\s*(\d+)\s*\]?$", re.I)
MARKER = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")
P_BODY = re.compile(r"\[\s*P\d+", re.I)
GATE = 0.85


def parse_block(text):
    m = re.search(r"<quotes>(.*?)</quotes>", text, re.S | re.I)
    if not m:
        return None
    quotes, bad = [], 0
    for line in m.group(1).splitlines():
        if not line.strip():
            continue
        qm = QLINE.match(line)
        if qm:
            quotes.append((int(qm.group(1)), qm.group(2).strip(), qm.group(3)))
        else:
            bad += 1
    return {"quotes": quotes, "bad": bad, "body": text[m.end() :]}


def resolve_markers(body, quotes):
    ns = {n for n, _, _ in quotes}
    by_label = {}
    for n, ref, _ in sorted(quotes, key=lambda q: q[0]):
        pm = P_NUM.match(ref)
        if pm:
            by_label.setdefault(int(pm.group(1)), n)
    mapping, lenient, unresolved = {}, 0, []
    for m in MARKER.finditer(body):
        for k in (int(x) for x in re.split(r"\s*,\s*", m.group(1))):
            if k in ns:
                mapping[k] = k
            elif k in by_label:
                mapping[k] = by_label[k]
                lenient += 1
            elif k not in unresolved:
                unresolved.append(k)
    return mapping, lenient, unresolved


def score(path):
    rows = json.loads(Path(path).read_text())
    out = {"file": Path(path).name, "turns": len(rows)}
    ok_n, lenient_n, unresolved_n, fails = 0, 0, 0, []
    for r in rows:
        p = parse_block(r["_text"])
        if p is None:
            fails.append((r["q"][:25], r["turn"], "no_block"))
            continue
        mapping, len_k, unres = resolve_markers(p["body"], p["quotes"])
        p_body = len(P_BODY.findall(p["body"]))
        lenient_n += len_k
        unresolved_n += len(unres)
        ok = (
            p["bad"] == 0
            and not unres
            and (bool(mapping) or p_body > 0 or not p["quotes"])
        )
        ok_n += ok
        if not ok:
            fails.append(
                (
                    r["q"][:25],
                    r["turn"],
                    f"bad={p['bad']} unres={unres} map={len(mapping)} p_body={p_body}",
                )
            )
    qs = [q for r in rows for q in r["quotes"]]
    nq = max(1, len(qs))
    out["lenient_compliance"] = round(ok_n / len(rows), 3)
    out["strict_ok"] = round(sum(r["ok"] for r in rows) / len(rows), 3)
    out["lenient_mapped_markers"] = lenient_n
    out["unresolved_markers"] = unresolved_n
    for th in (90, 85):
        out[f"verified{th}"] = round(sum(q["own"] >= th for q in qs) / nq, 3)
        out[f"verified{th}_remap"] = round(
            sum(q["own"] >= th or q["other"] >= th for q in qs) / nq, 3
        )
        out[f"wrong_chunk{th}"] = sum(q["own"] < th and q["other"] >= 90 for q in qs)
    out["lenient_fail"] = fails
    return out


def main():
    results = [score(p) for p in sys.argv[1:]]
    for res in results:
        print(json.dumps(res, ensure_ascii=False))
    t0 = [r for r in results if "T0.0" in r["file"]]
    if t0:
        lc = t0[0]["lenient_compliance"]
        print(
            f"GATE T=0.0 lenient_compliance {lc} >= {GATE}: {'PASS' if lc >= GATE else 'FAIL'}"
        )
        sys.exit(0 if lc >= GATE else 1)


main()
