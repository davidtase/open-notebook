"""F4 re-spike: quote-first format with per-turn P labels, temperature sweep. Metrics only.

Run from repo root: uv run --env-file .env --with rapidfuzz python <this> <temperature> [reps]
"""

import asyncio
import json
import random
import re
import sys
import time
import unicodedata
from pathlib import Path

import httpx
import jinja2
from rapidfuzz import fuzz

sys.path.insert(0, "/app/open-notebook")
from open_notebook.domain.notebook import Notebook  # noqa: E402
from open_notebook.utils.retrieval import retrieve_chunks  # noqa: E402

D = Path(__file__).parent
ROOT = Path("/app/open-notebook")
NB = "notebook:xjbd3y66892e47ubv4yn"
SRC = "source:zucgy17nv5bwfw71ouj9"
LLM = "http://127.0.0.1:8011/v1/chat/completions"
MAX_TOKENS = 8192

PASSAGES_Q = """# RETRIEVED PASSAGES

Passages found by search in the selected sources for the user's latest question. Use them as main evidence; if they do not cover the question, say so. Each passage starts with its label in brackets, e.g. [P2].

{{retrieved}}

# ANSWER FORMAT

When you use the RETRIEVED PASSAGES, answer in two parts.

1. First a quotes block. Copy up to 6 short quotes from the passages that support your answer:
<quotes>
[1] <passage label> "<quote>"
[2] <passage label> "<quote>"
</quotes>
Each quote is one contiguous span of 5 to 40 words copied character for character from a single passage, in the passage's original language (even if you answer in another language). Never shorten a quote with "..." and never fix or reword it. <passage label> is the label shown in brackets above the passage the quote comes from, without the brackets (e.g. P3).

2. Then the answer. Put [n] right after each sentence that relies on quote n, e.g. [1] or [1][2]. In the answer cite only with [n]; never write P labels, source ids or "passage N".

If the passages do not cover the question, write an empty block <quotes></quotes> and say so.

Example (fake passages):
<quotes>
[1] P2 "the model reaches 92% accuracy on the held-out test set"
[2] P5 "training took three days on eight GPUs"
</quotes>
The model reaches 92% accuracy on held-out data [1]. Training it took three days [2].
"""


def build_template() -> jinja2.Template:
    src = (ROOT / "prompts/chat/system.jinja").read_text()
    start = src.index("{% if retrieved %}")
    end = src.index("{% endif %}", start) + len("{% endif %}")
    block = "{% if retrieved %}\n" + PASSAGES_Q + "{% endif %}"
    src = src[:start] + block + src[end:]
    src = src.replace(
        "## EXAMPLE",
        "{% if retrieved %}For RETRIEVED PASSAGES use the ANSWER FORMAT above instead.\n\n{% endif %}## EXAMPLE",
        1,
    )
    return jinja2.Template(src)


def label_passages(chunks):
    groups: dict = {}
    for c in chunks:
        groups.setdefault(c.source_id, []).append(c)
    out = []
    for items in groups.values():
        for c in sorted(items, key=lambda x: (x.order is None, x.order or 0)):
            out.append((f"P{len(out) + 1}", c))
    return out


def format_passages(labeled) -> str:
    parts = []
    cur = None
    for label, c in labeled:
        if c.source_id != cur:
            if cur is not None:
                parts.append("")
            parts.append(f"## {c.source_title or 'Untitled source'} [{c.source_id}]")
            cur = c.source_id
        parts.append(f"[{label}]\n{c.content.strip()}")
    return "\n\n".join(parts).strip()


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s)
    s = s.translate(
        str.maketrans(
            {"“": '"', "”": '"', "‘": "'", "’": "'", "–": "-", "—": "-", "­": ""}
        )
    )
    s = re.sub(r"-\n\s*", "", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip().lower()


P_REF = r"\[?\s*(?:P|passage\s*)\s*\d+\s*\]?"
LEGACY_REF = r"(?:source:)?[A-Za-z0-9_]+(?:#\d+)?"
QLINE = re.compile(
    rf'^\s*\[(\d+)\]\s*({P_REF}|{LEGACY_REF})\s*[:\-–]?\s*["“«](.+?)["”»]\s*$',
    re.I,
)
P_NUM = re.compile(r"^\[?\s*(?:P|passage\s*)\s*(\d+)\s*\]?$", re.I)


def parse_Q(text: str):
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
    body = text[m.end() :]
    ns = {q[0] for q in quotes}
    used = {int(x) for x in re.findall(r"\[(\d+)\]", body)}
    ok = bad == 0 and used <= ns and (bool(used) or not quotes)
    return {
        "quotes": quotes,
        "body": body,
        "ok": ok,
        "bad_lines": bad,
        "unresolved": sorted(used - ns),
    }


def resolve(ref: str, labeled):
    """Return (candidates, kind)."""
    pm = P_NUM.match(ref)
    if pm:
        lab = f"P{int(pm.group(1))}"
        return [c for lb, c in labeled if lb == lab], "label"
    sid, _, order = ref.partition("#")
    if not sid.startswith("source:"):
        sid = "source:" + sid
    if order:
        return [
            c for _, c in labeled if c.source_id == sid and str(c.order) == order
        ], "legacy"
    return [c for _, c in labeled if c.source_id == sid], "legacy"


def verify(quote: str, content: str):
    nq, nc = norm(quote), norm(content)
    if nq and nq in nc:
        return 100.0
    if not nq:
        return 0.0
    return fuzz.partial_ratio_alignment(nq, nc).score


async def ask(messages, temperature):
    t0 = time.perf_counter()
    text = ""
    first = None
    vis = None
    usage = None
    finish = None
    async with httpx.AsyncClient(timeout=900) as c:
        async with c.stream(
            "POST",
            LLM,
            json={
                "model": "local-llm",
                "messages": messages,
                "temperature": temperature,
                "top_p": 0.9,
                "max_tokens": MAX_TOKENS,
                "stream": True,
                "stream_options": {"include_usage": True},
            },
        ) as r:
            async for line in r.aiter_lines():
                if not line.startswith("data: ") or line == "data: [DONE]":
                    continue
                d = json.loads(line[6:])
                if d.get("usage"):
                    usage = d["usage"]
                for ch in d.get("choices", []):
                    if ch.get("finish_reason"):
                        finish = ch["finish_reason"]
                    delta = ch.get("delta", {}).get("content") or ""
                    if delta:
                        now = time.perf_counter() - t0
                        if first is None:
                            first = now
                        text += delta
                        if vis is None:
                            low = text.lower()
                            if "</quotes>" in low:
                                tail = text[low.index("</quotes>") + 9 :]
                                if tail.strip():
                                    vis = now
                            elif len(text) > 40 and "<quotes>" not in low:
                                vis = first
    return text, {
        "ttft": first,
        "visible_ttft": vis,
        "total": time.perf_counter() - t0,
        "out_tok": (usage or {}).get("completion_tokens"),
        "length_hit": finish == "length",
    }


async def run(temperature: float, questions, reps: int):
    nb = await Notebook.get(NB)
    tpl = build_template()
    ctx = {"sources": [], "notes": []}
    rows = []
    for rep in range(reps):
        for item in questions:
            history = []
            turns = [item["q"]] + ([item["follow"]] if item.get("follow") else [])
            prev_q = None
            for ti, q in enumerate(turns):
                query = q if len(q.split()) > 4 or not prev_q else f"{prev_q} {q}"
                t0 = time.perf_counter()
                res = await retrieve_chunks(query, [SRC], mode="auto")
                rt = time.perf_counter() - t0
                labeled = label_passages(res.chunks)
                system = tpl.render(
                    notebook=nb, context=ctx, retrieved=format_passages(labeled)
                )
                msgs = (
                    [{"role": "system", "content": system}]
                    + history
                    + [{"role": "user", "content": q}]
                )
                text, tm = await ask(msgs, temperature)
                history += [
                    {"role": "user", "content": q},
                    {"role": "assistant", "content": text},
                ]
                prev_q = q
                p = parse_Q(text)
                qres = []
                for n, ref, quote in p["quotes"] if p else []:
                    cands, kind = resolve(ref, labeled)
                    s_own = max((verify(quote, c.content) for c in cands), default=-1)
                    s_other = max(
                        (
                            verify(quote, c.content)
                            for _, c in labeled
                            if c not in cands
                        ),
                        default=0,
                    )
                    qres.append(
                        {
                            "ref": ref,
                            "kind": kind,
                            "ref_known": bool(cands),
                            "own": s_own,
                            "other": s_other,
                            "words": len(quote.split()),
                            "ellipsis": "..." in quote or "…" in quote,
                        }
                    )
                body = p["body"] if p else text
                rows.append(
                    {
                        "fmt": "Q",
                        "temp": temperature,
                        "q": q[:60],
                        "turn": ti + 1,
                        "retrieval_s": round(rt, 2),
                        "mode": res.mode_used,
                        "parsed": p is not None,
                        "ok": bool(p and p["ok"]),
                        "bad_lines": p["bad_lines"] if p else None,
                        "unresolved": p["unresolved"] if p else None,
                        "n_quotes": len(qres),
                        "quotes": qres,
                        "passage_str": len(re.findall(r"passage\s*\d", body, re.I)),
                        "p_in_body": len(re.findall(r"\bP\d+\b", body)),
                        "ids_in_body": len(re.findall(r"source:[A-Za-z0-9_]+", body)),
                        **{
                            k: (round(v, 2) if isinstance(v, float) else v)
                            for k, v in tm.items()
                        },
                        "_text": text,
                    }
                )
                print(
                    temperature,
                    rep,
                    ti + 1,
                    rows[-1]["ok"],
                    rows[-1]["n_quotes"],
                    rows[-1]["visible_ttft"],
                    flush=True,
                )
    return rows


async def main():
    temperature = float(sys.argv[1])
    reps = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    g = json.loads((ROOT / "e2e/fixtures/f2_golden.json").read_text())
    h = json.loads((ROOT / "e2e/fixtures/f2_golden_hard.json").read_text())
    rnd = random.Random(4)
    qs = [
        {
            "q": "What are the conclusions of the experiment?",
            "follow": "And what limitations do they mention?",
        },
        {"q": "What is this paper about?", "follow": "Why?"},
    ]
    qs += [{"q": x["q"]} for x in rnd.sample(g, 4)]
    qs += [{"q": x["q"]} for x in h if x["kind"] == "es" and x["source_id"] == SRC][:2]
    rows = await run(temperature, qs, reps)
    (D / f"rows_T{temperature}.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=1)
    )


asyncio.run(main())
