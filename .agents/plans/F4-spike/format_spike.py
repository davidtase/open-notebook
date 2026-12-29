"""F4 spike c: answer format Q (quote-first) vs I (inline). Metrics only.

Run from repo root: uv run --env-file .env --with rapidfuzz python <this> [Q|I|both] [reps]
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

PASSAGES = """# RETRIEVED PASSAGES

Passages found by search in the selected sources for the user's latest question. Use them as main evidence; if they do not cover the question, say so. Each passage starts with its passage id in brackets, e.g. [source:abc#12].

{{retrieved}}
"""

FORMAT_Q = """
# ANSWER FORMAT (RETRIEVED PASSAGES)

This overrides the CITING INSTRUCTIONS for the retrieved passages. Answer in two parts.

Part 1, a quotes block with up to 6 quotes that support your answer:
<quotes>
[1] <passage id> "<quote>"
[2] <passage id> "<quote>"
</quotes>
- Each quote is copied character for character from ONE passage: the same words in the same order with the same punctuation, 5 to 40 words, ideally one whole sentence. Do not reword, shorten, merge sentences, translate or use "...". Keep the passage's language even if you answer in another one.
- <passage id> is the id in brackets directly above the passage the quote comes from, with the "source:" prefix, e.g. source:abc123#4.

Part 2, the answer. After each sentence that relies on a quote put its number: [1] or [1][2].
- In part 2 cite ONLY with these numbers. Never write a passage id, a source id like [source:...] or "passage N" in part 2.

If the passages do not cover the question, write <quotes></quotes> and say so.

Example (fake ids):
<quotes>
[1] source:abc123#4 "The model reaches 92% accuracy on the held-out test set."
[2] source:abc123#7 "Training took three days on eight GPUs."
</quotes>
The model reaches 92% accuracy on held-out data [1]. Training it took three days [2].
"""

FORMAT_I = """
# ANSWER FORMAT (RETRIEVED PASSAGES)

This overrides the CITING INSTRUCTIONS for the retrieved passages. Support each claim with an inline quote right after it, in this exact form:
[<passage id> "<quote>"]
- The quote is copied character for character from ONE passage: the same words in the same order with the same punctuation, 5 to 40 words, ideally one whole sentence. Do not reword, shorten, merge sentences, translate or use "...". Keep the passage's language even if you answer in another one.
- <passage id> is the id in brackets directly above the passage the quote comes from, with the "source:" prefix, e.g. source:abc123#4.
- Never write a bare [source:...] without a quote, and never write "passage N". Use at most 6 quotes.

If the passages do not cover the question, say so.

Example (fake ids):
The model reaches 92% accuracy on held-out data [source:abc123#4 "The model reaches 92% accuracy on the held-out test set."]. Training took three days [source:abc123#7 "Training took three days on eight GPUs."].
"""


def build_template(fmt: str) -> jinja2.Template:
    src = (ROOT / "prompts/chat/system.jinja").read_text()
    start = src.index("{% if retrieved %}")
    end = src.index("{% endif %}", start) + len("{% endif %}")
    block = "{% if retrieved %}\n" + PASSAGES + "{% endif %}"
    src = src[:start] + block + src[end:]
    src = src.replace(
        "## EXAMPLE",
        "For RETRIEVED PASSAGES use the ANSWER FORMAT below instead.\n\n## EXAMPLE",
        1,
    )
    src += (
        "\n{% if retrieved %}"
        + (FORMAT_Q if fmt == "Q" else FORMAT_I)
        + "{% endif %}\n"
    )
    return jinja2.Template(src)


def format_passages(chunks) -> str:
    groups: dict = {}
    titles: dict = {}
    for c in chunks:
        groups.setdefault(c.source_id, []).append(c)
        titles.setdefault(c.source_id, c.source_title)
    parts = []
    for sid, items in groups.items():
        parts.append(f"## {titles.get(sid) or 'Untitled source'} [{sid}]")
        for c in sorted(items, key=lambda x: (x.order is None, x.order or 0)):
            ref = f"{c.source_id}#{c.order}" if c.order is not None else c.source_id
            parts.append(f"[{ref}]\n{c.content.strip()}")
        parts.append("")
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


QLINE = re.compile(
    r'^\s*\[(\d+)\]\s*((?:source:)?[A-Za-z0-9_]+#\d+|source:[A-Za-z0-9_]+)\s*[:\-–]?\s*["“](.+?)["”]\s*$'
)
INLINE = re.compile(
    r'\[((?:source:)?[A-Za-z0-9_]+#\d+|source:[A-Za-z0-9_]+)\s*[:,]?\s*["“](.+?)["”]\s*\]'
)
BAD_INLINE = re.compile(r"\[source:[A-Za-z0-9_]+(?:#\d+)?(?:[^\]\"“]*)\]")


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
            quotes.append((int(qm.group(1)), qm.group(2), qm.group(3)))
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


def parse_I(text: str):
    quotes = [
        (i + 1, m.group(1), m.group(2)) for i, m in enumerate(INLINE.finditer(text))
    ]
    stripped = INLINE.sub("", text)
    bad = len(BAD_INLINE.findall(stripped))
    return {
        "quotes": quotes,
        "body": stripped,
        "ok": bool(quotes) and bad == 0,
        "bad_lines": bad,
        "unresolved": [],
    }


def verify(quote: str, content: str):
    nq, nc = norm(quote), norm(content)
    if nq and nq in nc:
        return 100.0
    if not nq:
        return 0.0
    return fuzz.partial_ratio_alignment(nq, nc).score


async def ask(messages, out):
    t0 = time.perf_counter()
    text = ""
    first = None
    vis = None
    usage = None
    async with httpx.AsyncClient(timeout=600) as c:
        async with c.stream(
            "POST",
            LLM,
            json={
                "model": "local-llm",
                "messages": messages,
                "temperature": 1.0,
                "top_p": 0.9,
                "max_tokens": 8192,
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
                    delta = ch.get("delta", {}).get("content") or ""
                    if delta:
                        now = time.perf_counter() - t0
                        if first is None:
                            first = now
                        text += delta
                        if vis is None and out == "I":
                            vis = first
                        if vis is None and out == "Q":
                            low = text.lower()
                            if "</quotes>" in low:
                                tail = text[low.index("</quotes>") + 9 :]
                                if tail.strip():
                                    vis = now
                            elif len(text) > 40 and "<quotes>" not in low:
                                vis = first  # no block at all
    return text, {
        "ttft": first,
        "visible_ttft": vis,
        "total": time.perf_counter() - t0,
        "out_tok": (usage or {}).get("completion_tokens"),
    }


async def run_format(fmt: str, questions, reps: int):
    nb = await Notebook.get(NB)
    tpl = build_template(fmt)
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
                system = tpl.render(
                    notebook=nb, context=ctx, retrieved=format_passages(res.chunks)
                )
                msgs = (
                    [{"role": "system", "content": system}]
                    + history
                    + [{"role": "user", "content": q}]
                )
                text, tm = await ask(msgs, fmt)
                history += [
                    {"role": "user", "content": q},
                    {"role": "assistant", "content": text},
                ]
                prev_q = q
                p = parse_Q(text) if fmt == "Q" else parse_I(text)
                by_ref = {f"{c.source_id}#{c.order}": c for c in res.chunks}
                qres = []
                for n, ref, quote in p["quotes"] if p else []:
                    noprefix = not ref.startswith("source:")
                    ref = ref if not noprefix else "source:" + ref
                    c = by_ref.get(ref)
                    s_own = verify(quote, c.content) if c else -1
                    s_other = max(
                        (verify(quote, o.content) for o in res.chunks if o is not c),
                        default=0,
                    )
                    qres.append(
                        {
                            "noprefix": noprefix,
                            "ref_known": c is not None,
                            "own": s_own,
                            "other": s_other,
                            "words": len(quote.split()),
                            "ellipsis": "..." in quote or "…" in quote,
                        }
                    )
                body = p["body"] if p else text
                rows.append(
                    {
                        "fmt": fmt,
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
                        "ids_in_body": len(re.findall(r"source:[A-Za-z0-9_]+", body))
                        if fmt == "Q"
                        else 0,
                        **{
                            k: (round(v, 2) if isinstance(v, float) else v)
                            for k, v in tm.items()
                        },
                        "_text": text,
                    }
                )
                print(
                    fmt,
                    rep,
                    ti + 1,
                    rows[-1]["ok"],
                    rows[-1]["n_quotes"],
                    rows[-1]["visible_ttft"],
                    flush=True,
                )
    return rows


async def main():
    which = sys.argv[1] if len(sys.argv) > 1 else "both"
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
    out = []
    for fmt in ["Q", "I"] if which == "both" else [which]:
        out += await run_format(fmt, qs, reps)
    (D / f"format_rows_{which}.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1)
    )


asyncio.run(main())
