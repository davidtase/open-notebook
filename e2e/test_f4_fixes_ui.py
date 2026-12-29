"""F4 tester: verify B26 (highlight after tab switch / re-click), B27 (readable
quote vs exact source slice), callout code-point offsets (U+1D465 before quote).

Scratch notebook "tester-f4 fixes" + 1 tiny text source (astral math chars,
a glued sentence) embedded by the app; crafted answer: citations from the real
verify endpoint, session GET replaced in the browser. Note from "save as note"
lives in the scratch notebook. All deleted after.
Run: uv run --with pytest-playwright --with httpx pytest e2e/test_f4_fixes_ui.py -q -s --browser-channel chrome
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
from conftest import WEB, active_embed_jobs
from playwright.sync_api import Browser, Page, Route, expect

TEXT = (
    "Field notes on the Zorblax rig. Let \U0001d465 denote the coolant flow, "
    "\U0001d466 the power and \U0001d467 the loss, with \U0001d465\U0001d466 "
    "\u2248 \U0001d467 over a run of \U0001d461 hours. "
    "The Zorblax reactor operates at a steady temperature of 412 kelvin during "
    "normal runs. Thecoolantisliquidargonpumpedatninelitresperminute. "
    "The reactor was commissioned in the town of Velmora in 2019 by engineer "
    "Ada Quint."
)
Q_EXACT = (
    "The Zorblax reactor operates at a steady temperature of 412 kelvin during "
    "normal runs."
)
Q_GLUED = "The coolant is liquid argon pumped at nine litres per minute."
Q_FUZZY = (
    "The reactor was opened in the town of Velmora in 2019 by the engineer Ada Quint."
)
GLUED_SRC = "Thecoolantisliquidargonpumpedatninelitresperminute."
HAS_HL = "() => !!(CSS.highlights && CSS.highlights.has('citation'))"


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


@pytest.fixture(scope="module")
def nb(api: httpx.Client) -> Iterator[dict[str, Any]]:
    nb_id = api.post(
        "/api/notebooks", json={"name": "tester-f4 fixes", "description": "scratch"}
    ).json()["id"]
    src = ""
    try:
        r = api.post(
            "/api/sources",
            data={
                "type": "text",
                "content": TEXT,
                "title": "Zorblax math notes",
                "notebooks": json.dumps([nb_id]),
                "embed": "true",
                "async_processing": "false",
            },
        )
        assert r.status_code == 200, r.text
        src = r.json()["id"]
        t0 = time.monotonic()
        rows: list[dict] = []
        while time.monotonic() - t0 < 300 and not rows:
            rows = api.post(
                "/api/search/chunks",
                json={"query": "Zorblax reactor", "source_ids": [src], "limit": 4},
            ).json()["results"]
            if not rows:
                time.sleep(3)
        assert rows, "not embedded in 300 s"
        yield {"id": nb_id, "src": src, "chunk_ids": [x["id"] for x in rows]}
    finally:
        t1 = time.monotonic()
        while src and active_embed_jobs(src) and time.monotonic() - t1 < 180:
            time.sleep(2)
        for n in api.get("/api/notes", params={"notebook_id": nb_id}).json():
            api.delete(f"/api/notes/{n['id']}")
        if src:
            api.delete(f"/api/sources/{src}")
        api.delete(f"/api/notebooks/{nb_id}")


def _open(browser: Browser, api: httpx.Client, nb_id: str, msgs: list[dict]):
    sid = api.post(
        "/api/chat/sessions", json={"notebook_id": nb_id, "title": "tester-f4 fixes"}
    ).json()["id"]
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=WEB)
    page = ctx.new_page()
    key = sid.split(":", 1)[1]

    def fake(route: Route) -> None:
        if route.request.method != "GET":
            return route.continue_()
        resp = route.fetch()
        body = resp.json()
        body["messages"] = msgs
        body["message_count"] = len(msgs)
        route.fulfill(response=resp, body=json.dumps(body))

    page.route(re.compile(rf".*/api/chat/sessions/(chat_session(:|%3A))?{key}$"), fake)
    page.goto(WEB, wait_until="networkidle")
    page.goto(f"{WEB}/notebooks/{nb_id}", wait_until="networkidle")
    expect(page.locator("textarea[name=chat-message]:visible").first).to_be_enabled(
        timeout=60_000
    )
    page.wait_for_timeout(1000)
    if not page.get_by_test_id("cited-answer").count():
        page.get_by_role("button", name="Sessions").click()
        dlg = page.get_by_role("dialog")
        dlg.get_by_text("tester-f4 fixes", exact=True).first.click()
        page.wait_for_timeout(500)
        if dlg.is_visible():
            page.keyboard.press("Escape")
    expect(page.get_by_test_id("cited-answer").first).to_be_visible(timeout=30_000)
    page.wait_for_timeout(1000)
    return sid, ctx, page


def _chips(page: Page):
    return page.get_by_test_id("cited-answer").first.locator(
        "[data-testid=citation-chip]:not([data-testid=quotes-list] *)"
    )


def _tab(page: Page, name: str) -> None:
    page.get_by_role("dialog").get_by_role("tab", name=re.compile(name)).click()


def _active_tab(page: Page) -> str:
    return (
        page.get_by_role("dialog")
        .locator("[role=tab][data-state=active]")
        .first.inner_text()
        .strip()
    )


def _hl(page: Page) -> dict | None:
    return page.evaluate(
        """() => { const h = CSS.highlights && CSS.highlights.get('citation');
          if (!h) return null; const r = [...h][0]; const b = r.getBoundingClientRect();
          return {text: r.toString(), inView: b.bottom > 0 && b.top < innerHeight} }"""
    )


def _crafted(api: httpx.Client, nb: dict[str, Any]) -> tuple[str, dict]:
    ans = (
        f'<quotes>\n[1] P1 "{Q_EXACT}"\n[2] P1 "{Q_GLUED}"\n[3] P1 "{Q_FUZZY}"\n'
        "</quotes>\nTemperature [1]. Coolant [2]. Commissioning [3]."
    )
    r = api.post(
        "/api/search/citations/verify",
        json={"answer": ans, "chunk_ids": nb["chunk_ids"][:1]},
    )
    assert r.status_code == 200, r.text
    return ans, r.json()


def test_f4_fixes_b26_b27_codepoints(
    browser: Browser, api: httpx.Client, nb: dict[str, Any], evidence_dir: Path
) -> None:
    ans, cit = _crafted(api, nb)
    q = {x["n"]: x for x in cit["quotes"]}
    passage = cit["passages"]["P1"]["content"]
    log: dict[str, Any] = {
        "statuses": {n: (x["status"], x["start"], x["end"]) for n, x in q.items()},
        "verbatim": {n: x["verbatim"] for n, x in q.items()},
        "astral_before_q1": sum(ord(c) > 0xFFFF for c in passage[: q[1]["start"]]),
    }
    assert q[1]["status"] == "verified" and log["astral_before_q1"] >= 5, log
    assert q[2]["status"] == "verified" and q[2]["verbatim"] == GLUED_SRC, log
    assert q[3]["status"] == "fuzzy", log
    for x in q.values():  # server offsets = code points (python str)
        assert passage[x["start"] : x["end"]] == x["verbatim"]
    msgs: list[dict[Any, Any]] = [
        {"id": "h0", "type": "human", "content": "q", "citations": None},
        {"id": "a0", "type": "ai", "content": ans, "citations": cit},
    ]
    sid, ctx, page = _open(browser, api, nb["id"], msgs)
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
    try:
        chips = _chips(page)
        assert chips.all_inner_texts() == ["[1]", "[2]", "[3]"]

        # B27 tooltip: glued -> model quote; fuzzy -> source slice; exact -> same
        tips = {}
        for i, n in enumerate((1, 2, 3)):
            chips.nth(i).hover()
            page.wait_for_timeout(700)
            tips[n] = page.get_by_test_id("citation-tooltip").last.inner_text()
            page.mouse.move(0, 0)
            page.wait_for_timeout(400)
        log["tooltips"] = tips
        assert Q_GLUED in tips[2] and GLUED_SRC not in tips[2], tips[2]
        assert _norm(q[3]["verbatim"]) in _norm(tips[3]) and Q_FUZZY not in tips[3]
        assert "Close match in the source" in tips[3], tips[3]
        assert Q_EXACT in tips[1]

        # B27 quotes list
        ans_el = page.get_by_test_id("cited-answer").first
        ans_el.get_by_test_id("quotes-toggle").click()
        items = ans_el.get_by_test_id("quotes-list").locator("li").all_inner_texts()
        log["list"] = items
        assert Q_GLUED in items[1] and GLUED_SRC not in items[1], items
        assert _norm(q[3]["verbatim"]) in _norm(items[2]), items
        ans_el.get_by_test_id("quotes-toggle").click()

        # B27 copy + save as note
        actions = page.locator("div.flex.flex-col.gap-2").filter(has=ans_el).last
        actions.locator("button:has(svg.lucide-copy)").click()
        page.wait_for_timeout(500)
        clip = page.evaluate("() => navigator.clipboard.readText()")
        log["clipboard"] = clip
        assert f'[2] "{Q_GLUED}"' in clip and GLUED_SRC not in clip, clip
        assert _norm(q[3]["verbatim"]) in clip, clip
        actions.locator("button:has(svg.lucide-save)").click()
        note = None
        t0 = time.monotonic()
        while note is None and time.monotonic() - t0 < 60:
            page.wait_for_timeout(1000)
            ns = api.get("/api/notes", params={"notebook_id": nb["id"]}).json()
            if ns:
                note = api.get(f"/api/notes/{ns[0]['id']}").json()["content"]
        log["note"] = note
        assert note and Q_GLUED in note and GLUED_SRC not in note, note

        # callout: code-point offsets -> mark == verbatim (after astral chars)
        def open_chip(i: int) -> None:
            _chips(page).nth(i).click()
            expect(page.get_by_test_id("cited-passage")).to_be_visible(timeout=15_000)
            page.wait_for_timeout(1500)

        def mark() -> str:
            return (
                page.get_by_test_id("cited-passage")
                .locator("mark.citation")
                .inner_text()
            )

        open_chip(0)
        log["mark1"] = mark()
        assert log["mark1"] == q[1]["verbatim"], log["mark1"]
        log["hl0"] = _hl(page)
        assert log["hl0"] and log["hl0"]["inView"], log["hl0"]
        assert _norm(log["hl0"]["text"]) == _norm(q[1]["verbatim"]), log["hl0"]

        # B26: Insights <-> Content several times
        log["switch"] = []
        for k in range(4):
            _tab(page, "Insights")
            page.wait_for_timeout(400 if k % 2 else 150)
            _tab(page, "Content")
            page.wait_for_timeout(1500)
            h = _hl(page)
            log["switch"].append(h)
            assert h and h["inView"], (k, h)
            assert _norm(h["text"]) == _norm(q[1]["verbatim"]), (k, h)
        # Details tab too
        _tab(page, "Details")
        page.wait_for_timeout(300)
        _tab(page, "Content")
        page.wait_for_timeout(1500)
        log["after_details"] = _hl(page)
        assert log["after_details"] and log["after_details"]["inView"]
        page.screenshot(path=str(evidence_dir / "f4/verify/fix-b26-switch.png"))

        page.keyboard.press("Escape")
        assert not errs, errs
    finally:
        (evidence_dir / "f4/verify/fixes-b26-b27-cp.json").write_text(
            json.dumps(log, indent=2, ensure_ascii=False, default=str)
        )
        ctx.close()
        api.delete(f"/api/chat/sessions/{sid}")


def test_b26_reclick_highlight(
    browser: Browser, api: httpx.Client, nb: dict[str, Any], evidence_dir: Path
) -> None:
    """Chip -> dialog (highlight ok) -> Insights tab -> close -> same chip
    again, then another chip. Each open: Content tab, mark == verbatim,
    document highlight alive + in view 1.5 s later."""
    ans, cit = _crafted(api, nb)
    q = {x["n"]: x for x in cit["quotes"]}
    msgs: list[dict[Any, Any]] = [
        {"id": "h0", "type": "human", "content": "q", "citations": None},
        {"id": "a0", "type": "ai", "content": ans, "citations": cit},
    ]
    sid, ctx, page = _open(browser, api, nb["id"], msgs)
    log: dict[str, Any] = {"opens": []}
    try:
        for i, left_on in ((0, "Insights"), (0, "Content"), (1, "Insights"), (2, None)):
            _chips(page).nth(i).click()
            expect(page.get_by_test_id("cited-passage")).to_be_visible(timeout=15_000)
            page.wait_for_timeout(1500)
            mark = (
                page.get_by_test_id("cited-passage")
                .locator("mark.citation")
                .inner_text()
            )
            log["opens"].append(
                {
                    "chip": i,
                    "tab": _active_tab(page),
                    "mark_ok": mark == q[i + 1]["verbatim"],
                    "hl": _hl(page),
                }
            )
            if left_on and left_on != "Content":
                _tab(page, left_on)
                page.wait_for_timeout(400)
            page.keyboard.press("Escape")
            expect(page.get_by_role("dialog")).to_be_hidden()
        page.screenshot(path=str(evidence_dir / "f4/verify/B26-reclick.png"))
        for o in log["opens"]:
            assert o["tab"] == "Content" and o["mark_ok"], log
            assert o["hl"] and o["hl"]["inView"] and o["hl"]["text"], log
    finally:
        (evidence_dir / "f4/verify/B26-reclick.json").write_text(
            json.dumps(log, indent=2, ensure_ascii=False, default=str)
        )
        ctx.close()
        api.delete(f"/api/chat/sessions/{sid}")


def test_b30_fuzzy_slice_word_boundaries(api: httpx.Client, nb: dict[str, Any]) -> None:
    """Fuzzy quote "The reactor was opened in ..." -> verbatim should be whole
    words of the source ("The reactor was commissioned ... Ada Quint."), not
    "e reactor ... Ada Quint"."""
    _, cit = _crafted(api, nb)
    q = next(x for x in cit["quotes"] if x["n"] == 3)
    passage = cit["passages"]["P1"]["content"]
    assert q["status"] == "fuzzy", q
    before = passage[q["start"] - 1] if q["start"] else " "
    after = passage[q["end"]] if q["end"] < len(passage) else " "
    assert not before.isalnum() and not after.isalnum(), (before, q["verbatim"], after)


def test_b26_rerender_late_load_text_change(
    browser: Browser, api: httpx.Client, nb: dict[str, Any], evidence_dir: Path
) -> None:
    """Round 3 B26: late source load; 7 re-open combos; re-renders of the open
    dialog (resize, menu, focus, embed job + refetch); full_text change in the
    open dialog (quote moved -> highlight follows; quote gone -> note)."""
    ans, cit = _crafted(api, nb)
    q = {x["n"]: x for x in cit["quotes"]}
    msgs: list[dict[Any, Any]] = [
        {"id": "h0", "type": "human", "content": "q", "citations": None},
        {"id": "a0", "type": "ai", "content": ans, "citations": cit},
    ]
    sid, ctx, page = _open(browser, api, nb["id"], msgs)
    st: dict[str, Any] = {"delay": 3.0, "prefix": "", "drop": None, "unembedded": True}
    src_key = nb["src"].split(":", 1)[1]

    def src_route(route: Route) -> None:
        if route.request.method != "GET":
            return route.continue_()
        if st["delay"]:
            time.sleep(st["delay"])
        resp = route.fetch()
        body = resp.json()
        ft = body.get("full_text") or ""
        if st["drop"]:
            ft = ft.replace(st["drop"], "Sentence removed by tester.")
        body["full_text"] = st["prefix"] + ft
        if st["unembedded"]:
            body["embedded"] = False
        route.fulfill(response=resp, body=json.dumps(body))

    page.route(re.compile(rf".*/api/sources/(source(:|%3A))?{src_key}$"), src_route)
    log: dict[str, Any] = {}
    alive = lambda h, n: bool(  # noqa: E731
        h and h["inView"] and _norm(h["text"]) == _norm(q[n]["verbatim"])
    )

    def dlg():
        return page.get_by_role("dialog")

    def close() -> None:
        page.keyboard.press("Escape")
        expect(dlg()).to_be_hidden()

    def embed_refetch() -> None:
        dlg().locator(
            "button:has(svg.lucide-ellipsis-vertical), button:has(svg.lucide-more-vertical)"
        ).first.click()
        page.get_by_role("menuitem", name=re.compile("Embed Content")).click()
        t0 = time.monotonic()
        while time.monotonic() - t0 < 120 and active_embed_jobs(nb["src"]):
            page.wait_for_timeout(1000)
        page.wait_for_timeout(5000)  # poll 3 s + refetch

    try:
        # late load: source GET delayed 3 s on first chip click
        _chips(page).nth(0).click()
        expect(dlg()).to_be_visible(timeout=15_000)
        page.wait_for_timeout(6000)
        log["late"] = {"tab": _active_tab(page), "hl": _hl(page)}
        assert log["late"]["tab"] == "Content" and alive(log["late"]["hl"], 1), log
        st["delay"] = 0.0
        close()

        # 7 re-open combos
        log["matrix"] = []
        last = 0
        for via, nxt in (
            ("Content", 0),
            ("Insights", 0),
            ("Content", 1),
            ("Insights", 2),
            ("Insights", 0),
            ("Content", 0),
            ("Details", 1),
        ):
            _chips(page).nth(last).click()
            expect(page.get_by_test_id("cited-passage")).to_be_visible(timeout=15_000)
            page.wait_for_timeout(800)
            if via != "Content":
                _tab(page, via)
                page.wait_for_timeout(400)
            close()
            _chips(page).nth(nxt).click()
            expect(page.get_by_test_id("cited-passage")).to_be_visible(timeout=15_000)
            page.wait_for_timeout(1500)
            h = _hl(page)
            log["matrix"].append([last, via, nxt, _active_tab(page), alive(h, nxt + 1)])
            close()
            last = nxt
        assert all(m[3] == "Content" and m[4] for m in log["matrix"]), log["matrix"]

        # re-renders while open
        _chips(page).nth(0).click()
        expect(page.get_by_test_id("cited-passage")).to_be_visible(timeout=15_000)
        page.wait_for_timeout(1500)
        rr: dict[str, bool] = {"start": alive(_hl(page), 1)}
        page.set_viewport_size({"width": 1200, "height": 800})
        page.wait_for_timeout(600)
        page.set_viewport_size({"width": 1440, "height": 900})
        page.wait_for_timeout(800)
        rr["resize"] = alive(_hl(page), 1)
        dlg().locator(
            "button:has(svg.lucide-ellipsis-vertical), button:has(svg.lucide-more-vertical)"
        ).first.click()
        page.wait_for_timeout(500)
        page.keyboard.press("Escape")
        page.wait_for_timeout(500)
        rr["menu_dialog_open"] = dlg().is_visible()
        rr["menu"] = alive(_hl(page), 1)
        page.evaluate(
            "() => { document.dispatchEvent(new Event('visibilitychange'));"
            " window.dispatchEvent(new Event('focus')); }"
        )
        page.wait_for_timeout(1500)
        rr["focus"] = alive(_hl(page), 1)
        embed_refetch()
        rr["embed_refetch"] = alive(_hl(page), 1)
        log["rerender"] = rr
        assert all(rr.values()), rr

        # full_text changes in the open dialog
        st["prefix"] = "NEW HEADER LINE ADDED BY TESTER. "
        embed_refetch()
        doc = dlg().inner_text()
        log["text_change"] = {
            "doc_has_new": "NEW HEADER LINE ADDED BY TESTER" in doc,
            "hl": _hl(page),
        }
        assert log["text_change"]["doc_has_new"], doc[:400]
        assert alive(log["text_change"]["hl"], 1), log["text_change"]
        st["drop"] = q[1]["verbatim"]
        embed_refetch()
        doc = dlg().inner_text()
        note = page.get_by_text(re.compile("could not be located")).count()
        log["quote_gone"] = {
            "doc_has_removed": "Sentence removed by tester." in doc,
            "note": note,
            "hl": _hl(page),
            "callout": page.get_by_test_id("cited-passage").is_visible(),
        }
        page.screenshot(path=str(evidence_dir / "f4/verify/B26-r3-quote-gone.png"))
        assert log["quote_gone"]["doc_has_removed"], doc[:400]
        assert note and log["quote_gone"]["callout"], log["quote_gone"]
        h = log["quote_gone"]["hl"]
        assert not (h and h["text"]), log["quote_gone"]
        close()
    finally:
        (evidence_dir / "f4/verify/B26-r3.json").write_text(
            json.dumps(log, indent=2, ensure_ascii=False, default=str)
        )
        ctx.close()
        api.delete(f"/api/chat/sessions/{sid}")


def test_b30_snap_bounded_on_glued_text(api: httpx.Client, nb: dict[str, Any]) -> None:
    """Round 3 B30: snap only widens fuzzy slices, <= 20 chars per side (+ end
    mark), never runs over a long glued PDF run; verbatim == content[s:e]."""
    zucg = "source:zucgy17nv5bwfw71ouj9"
    rows = api.post(
        "/api/search/chunks",
        json={
            "query": "We apply discrete autoregressive modeling to conditional",
            "source_ids": [zucg],
            "limit": 8,
        },
    ).json()["results"]
    glued = next(r for r in rows if "Weapplydiscreteautoregressive" in r["content"])
    cases = [
        # (chunk id, fuzzy quote)
        (
            glued["id"],
            "apply discrete autoregressive modelling to conditional full-event",
        ),
        (
            glued["id"],
            "residual-quantized representations of point clouds enabling generation",
        ),
        (nb["chunk_ids"][0], "coolant is liquid neon pumped at nine litres"),
        (nb["chunk_ids"][0], "reactor was opened in the town of Velmora in 2019"),
    ]
    out = []
    for cid, quote in cases:
        r = api.post(
            "/api/search/citations/verify",
            json={
                "answer": f'<quotes>\n[1] P1 "{quote}"\n</quotes>\nX [1].',
                "chunk_ids": [cid],
            },
        )
        assert r.status_code == 200, r.text
        body = r.json()
        x = body["quotes"][0]
        content = body["passages"]["P1"]["content"]
        out.append((x["status"], x["verbatim"]))
        if x["status"] not in ("verified", "fuzzy"):
            continue
        assert content[x["start"] : x["end"]] == x["verbatim"], x
        squeezed = len("".join(quote.split()))
        assert len("".join(x["verbatim"].split())) <= squeezed + 41, (
            quote,
            x["verbatim"],
        )
    assert any(s == "fuzzy" for s, _ in out), out
