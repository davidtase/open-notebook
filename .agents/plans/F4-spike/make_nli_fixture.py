"""F4 spike a: NLI fixture via local Gemma. Prints counts only."""

import asyncio
import json
import random
import re
import sys
from pathlib import Path

import httpx
from pydantic import BaseModel

sys.path.insert(0, "/app/open-notebook")
from open_notebook.database.repository import repo_query  # noqa: E402

SOURCES = [
    "source:zucgy17nv5bwfw71ouj9",
    "source:ac4isz34prb6ftb9pak3",
    "source:v4e42282fh9zk3gfhxum",
]
OUT = Path("/app/open-notebook/e2e/fixtures/f4_nli_pairs.json")
LLM = "http://127.0.0.1:8011/v1/chat/completions"
REF_RE = re.compile(
    r"^\s*\[\d+\]|(\[\d+\][^\[]{0,300}){4,}|(et al\.[^.]{0,200}){4,}", re.S
)


class Hyp(BaseModel):
    entailed: str
    unsupported: str
    contradicted: str


SCHEMA = Hyp.model_json_schema()

PROMPT_EN = """Below is a passage from a scientific document. Write three single-sentence claims in English:
- "entailed": a one-sentence paraphrase of one specific fact the passage clearly states (do not copy word for word).
- "unsupported": a plausible claim on the same topic that the passage does NOT state (it is neither confirmed nor denied by the passage).
- "contradicted": a claim that the passage directly contradicts (for example a changed number, swapped entity or negation of a stated fact).
Each claim must be understandable on its own, 8-30 words.

PASSAGE:
{p}"""

PROMPT_ES = PROMPT_EN.replace("in English", "in Spanish (español)")


async def gen(client: httpx.AsyncClient, passage: str, lang: str) -> Hyp:
    prompt = (PROMPT_ES if lang == "es" else PROMPT_EN).format(p=passage)
    last: Exception | None = None
    for _ in range(2):
        r = await client.post(
            LLM,
            json={
                "model": "local-llm",
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0,
                "max_tokens": 600,
                "chat_template_kwargs": {"enable_thinking": False},
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "hyp", "schema": SCHEMA},
                },
            },
        )
        r.raise_for_status()
        try:
            return Hyp.model_validate_json(r.json()["choices"][0]["message"]["content"])
        except Exception as e:  # retry 1x
            last = e
    raise RuntimeError(f"gen failed: {last}")


async def main() -> None:
    rows = await repo_query(
        "SELECT id, source, order, content FROM source_embedding WHERE source IN $s",
        {
            "s": [
                __import__(
                    "open_notebook.database.repository", fromlist=["x"]
                ).ensure_record_id(x)
                for x in SOURCES
            ]
        },
    )
    by_src: dict[str, list] = {s: [] for s in SOURCES}
    skipped = 0
    for r in rows:
        c = r.get("content") or ""
        if len(c) < 300 or REF_RE.search(c):
            skipped += 1
            continue
        by_src[str(r["source"])].append(r)
    rng = random.Random(4)
    picked = []
    quota = {SOURCES[0]: 10, SOURCES[1]: 10, SOURCES[2]: 10}
    for s in SOURCES:
        lst = sorted(by_src[s], key=lambda r: r["order"])
        picked += rng.sample(lst, quota[s])
    print(
        f"chunks {len(rows)} eligible {sum(len(v) for v in by_src.values())} skipped {skipped} picked {len(picked)}"
    )
    es_ids = {str(r["id"]) for r in rng.sample(picked, 10)}
    out = []
    async with httpx.AsyncClient(timeout=300) as client:
        jobs = []
        for r in picked:
            jobs.append((r, "en"))
            if str(r["id"]) in es_ids:
                jobs.append((r, "es"))
        res = await asyncio.gather(
            *(gen(client, r["content"], lang) for r, lang in jobs)
        )
    for (r, lang), h in zip(jobs, res):
        for label in ("entailed", "unsupported", "contradicted"):
            out.append(
                {
                    "chunk_id": str(r["id"]),
                    "source_id": str(r["source"]),
                    "order": r["order"],
                    "hypothesis": getattr(h, label).strip(),
                    "label": label,
                    "lang": lang,
                }
            )
    OUT.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")
    from collections import Counter

    print(len(out), Counter((x["label"], x["lang"]) for x in out))


asyncio.run(main())
