"""F4 tester: two sources in "search" mode + Spanish question, API + UI.

Scratch notebook "tester-f4 multi" with 2 tiny text sources (known facts),
embedded by the app's local embed service; all deleted after. Live LLM.
Checks:
  - stream: retrieval chunks from both sources; citations quotes verified
    with source_id of each source; verbatim (ws-normalized) in that source's
    full_text; body markers resolve
  - Spanish question: answer has the fact (412), quotes verified
  - UI: chip of each source opens the right source dialog, callout mark ==
    verbatim; no raw <quotes> / P labels in rendered answers
Run: uv run --with pytest-playwright --with httpx pytest e2e/test_f4_multisource.py -q -s --browser-channel chrome
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import API, WEB
from playwright.sync_api import Browser, expect

FACT_A = (
    "Zorblax Reactor Field Notes. The Zorblax reactor operates at a steady "
    "temperature of 412 kelvin during normal runs. Its coolant is liquid "
    "argon pumped at nine litres per minute. The reactor was commissioned in "
    "the town of Velmora in 2019 by engineer Ada Quint. During the winter "
    "campaign the reactor produced 3.8 megawatts of thermal power. A safety "
    "review found that the Zorblax shielding blocks 99.2 percent of stray "
    "neutrons. The team plans to raise the temperature only after a second "
    "review in 2027."
)
FACT_B = (
    "Quillon Telescope Survey. The Quillon telescope has a primary mirror "
    "7.3 metres wide, polished from a single glass blank. It sits on Mount "
    "Ostrava at 2,950 metres above sea level. The survey catalogued 18,400 "
    "faint galaxies in its first season. Astronomer Lio Varga found that "
    "cold nights below minus twelve degrees improved image sharpness by "
    "fourteen percent. The mirror is recoated with aluminium every eighteen "
    "months to keep its reflectivity above 90 percent."
)
Q_BOTH = (
    "At what temperature does the Zorblax reactor operate, and how wide is "
    "the Quillon telescope mirror?"
)
Q_ES = "¿A qué temperatura funciona el reactor Zorblax y quién lo puso en marcha?"
RAW = re.compile(r"<quotes>|\[P\d|passage \d|\bP\d+ \"")
OK = ("verified", "fuzzy")


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


@pytest.fixture(scope="module")
def nb(api: httpx.Client) -> Iterator[dict[str, Any]]:
    nb_id = api.post(
        "/api/notebooks", json={"name": "tester-f4 multi", "description": "scratch"}
    ).json()["id"]
    srcs: list[str] = []
    try:
        for title, text in (("Zorblax notes", FACT_A), ("Quillon survey", FACT_B)):
            r = api.post(
                "/api/sources",
                data={
                    "type": "text",
                    "content": text,
                    "title": title,
                    "notebooks": json.dumps([nb_id]),
                    "embed": "true",
                    "async_processing": "false",
                },
            )
            assert r.status_code == 200, r.text
            srcs.append(r.json()["id"])
        t0 = time.monotonic()
        while time.monotonic() - t0 < 300:
            ok = all(
                api.post(
                    "/api/search/chunks",
                    json={"query": "temperature mirror", "source_ids": [s], "limit": 2},
                ).json()["results"]
                for s in srcs
            )
            if ok:
                break
            time.sleep(3)
        else:
            raise AssertionError("sources not embedded in 300 s")
        yield {"id": nb_id, "sources": srcs}
    finally:
        for s in srcs:
            api.delete(f"/api/sources/{s}")
        api.delete(f"/api/notebooks/{nb_id}")


def _turn(sid: str, msg: str, ctx: dict) -> dict:
    events: list[dict] = []
    with httpx.stream(
        "POST",
        f"{API}/api/chat/execute/stream",
        json={"session_id": sid, "message": msg, "context": ctx},
        timeout=600,
    ) as r:
        assert r.status_code == 200
        for line in r.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return {
        "types": [e["type"] for e in events],
        "text": "".join(
            e.get("content", "") for e in events if e["type"] == "ai_message"
        ),
        "retrieval": next((e for e in events if e["type"] == "retrieval"), None),
        "citations": next((e for e in events if e["type"] == "citations"), None),
    }


def test_f4_two_sources_and_spanish(
    browser: Browser, api: httpx.Client, nb: dict[str, Any], evidence_dir: Path
) -> None:
    a, b = nb["sources"]
    ctx = api.post(
        "/api/chat/context",
        json={
            "notebook_id": nb["id"],
            "context_config": {"sources": {a: "search", b: "search"}, "notes": {}},
        },
    ).json()["context"]
    full = {s: _norm(api.get(f"/api/sources/{s}").json()["full_text"]) for s in (a, b)}
    titles = {a: "Zorblax notes", b: "Quillon survey"}
    sid = api.post(
        "/api/chat/sessions", json={"notebook_id": nb["id"], "title": "tester-f4 multi"}
    ).json()["id"]
    log: dict[str, Any] = {}
    try:
        t1 = _turn(sid, Q_BOTH, ctx)
        t2 = _turn(sid, Q_ES, ctx)
        for name, t in (("both", t1), ("es", t2)):
            cit = t["citations"] or {"quotes": [], "marker_map": {}}
            log[name] = {
                "types_tail": t["types"][-3:],
                "retrieval_sources": sorted(
                    {c["source_id"] for c in (t["retrieval"] or {}).get("chunks", [])}
                ),
                "quotes": [
                    (
                        q["n"],
                        q["status"],
                        q["source_id"],
                        (q["verbatim"] or q["quote"])[:80],
                    )
                    for q in cit["quotes"]
                ],
                "marker_map": cit["marker_map"],
                "unresolved": cit.get("unresolved_markers"),
                "text": t["text"][-600:],
            }
            assert t["types"][-1] == "complete"
            assert t["citations"], name
            for q in cit["quotes"]:
                if q["status"] in OK:
                    assert _norm(q["verbatim"]) in full[q["source_id"]], (name, q)
        assert set(log["both"]["retrieval_sources"]) == {a, b}, log["both"]
        both_src = {q[2] for q in log["both"]["quotes"] if q[1] in OK}
        assert both_src == {a, b}, log["both"]
        body_both = re.split(r"</quotes>", t1["text"], flags=re.I)[-1]
        assert "412" in body_both and "7.3" in body_both, body_both
        body_es = re.split(r"</quotes>", t2["text"], flags=re.I)[-1]
        assert "412" in body_es, body_es
        assert re.search(r"\b(el|la|de|que|reactor)\b", body_es), body_es
        assert any(q[1] in OK for q in log["es"]["quotes"]), log["es"]

        # UI: chips of both sources open the right source
        bctx = browser.new_context(viewport={"width": 1440, "height": 900})
        page = bctx.new_page()
        try:
            page.goto(WEB, wait_until="networkidle")
            page.goto(f"{WEB}/notebooks/{nb['id']}", wait_until="networkidle")
            expect(
                page.locator("textarea[name=chat-message]:visible").first
            ).to_be_enabled(timeout=60_000)
            page.wait_for_timeout(1500)
            answers = page.get_by_test_id("cited-answer")
            if answers.count() < 2:
                page.get_by_role("button", name="Sessions").click()
                dlg = page.get_by_role("dialog")
                dlg.get_by_text("tester-f4 multi", exact=True).first.click()
                page.wait_for_timeout(500)
                if dlg.is_visible():
                    page.keyboard.press("Escape")
            expect(answers.nth(1)).to_be_visible(timeout=30_000)
            log["ui_texts"] = [
                answers.nth(i).inner_text() for i in range(answers.count())
            ]
            for txt in log["ui_texts"]:
                assert not RAW.search(txt), txt
            page.screenshot(path=str(evidence_dir / "f4/verify/multi-answers.png"))
            quotes = {q["n"]: q for q in t1["citations"]["quotes"]}
            chips = answers.nth(0).locator(
                "[data-testid=citation-chip]:not([data-testid=quotes-list] *)"
            )
            log["ui_chips"] = chips.all_inner_texts()
            opened: dict[str, str] = {}
            for i in range(chips.count()):
                n = int(chips.nth(i).inner_text().strip("[]"))
                q = quotes[n]
                if q["status"] not in OK or q["source_id"] in opened:
                    continue
                chips.nth(i).click()
                dialog = page.get_by_role("dialog")
                expect(dialog).to_be_visible(timeout=15_000)
                expect(page.get_by_test_id("cited-passage")).to_be_visible(
                    timeout=15_000
                )
                page.wait_for_timeout(1000)
                heading = dialog.inner_text()[:200]
                mark = (
                    page.get_by_test_id("cited-passage")
                    .locator("mark.citation")
                    .inner_text()
                )
                assert titles[q["source_id"]] in heading, (heading, q["source_id"])
                assert _norm(mark) == _norm(q["verbatim"]), (mark, q["verbatim"])
                opened[q["source_id"]] = heading
                page.screenshot(
                    path=str(evidence_dir / f"f4/verify/multi-dialog-{len(opened)}.png")
                )
                page.keyboard.press("Escape")
                expect(dialog).to_be_hidden()
            log["ui_opened"] = opened
            assert set(opened) == {a, b}, log
        finally:
            bctx.close()
    finally:
        (evidence_dir / "f4/verify/multi-source.json").write_text(
            json.dumps(log, indent=2, ensure_ascii=False, default=str)
        )
        api.delete(f"/api/chat/sessions/{sid}")
