"""F4 tester: crafted quote-first answers rendered in the real UI (deterministic).

Model output varies (B19-B21 cases show up only some runs), so the answers here
are crafted: citations come from the real verify endpoint on real zucg chunks,
then the scratch session's GET response is replaced in the browser (route
fulfil). No DB write besides one empty scratch session, deleted after.
Cases:
  A  body [P2], [P1, P2], unknown [P5], code `[0, 1]`  -> chips [1] [2][1], no P label (B21)
  B  quotes block only, empty body                      -> quotes list open (B19)
  C  lenient [7] for quote 2 (P7 not in turn -> ref P7) -> chip [2], no [7]
  D  not_found quote                                    -> amber dashed chip + tooltip
  E  legacy answer after quote turn with "[1, 2]"       -> bare markers gone, legacy chip kept (B20)
  chip click (A) -> dialog Content tab, callout mark == verbatim, CSS highlight in view;
  Insights tab and back keeps callout; close + reopen source from list -> no callout.
Run: uv run --with pytest-playwright --with httpx pytest e2e/test_f4_crafted_ui.py -q -s --browser-channel chrome
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx
from conftest import WEB
from playwright.sync_api import Browser, Page, Route, expect

NB = "notebook:xjbd3y66892e47ubv4yn"
SRC = "source:zucgy17nv5bwfw71ouj9"
TITLE = "tester-f4 crafted"
GONE = "source:tester0gone0source0"
P_TEXT = re.compile(r"\[P\d|\bP\d+\b|<quotes>")


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _sentences(api: httpx.Client) -> tuple[list[str], str, str]:
    rows = api.post(
        "/api/search/chunks",
        json={
            "query": "What are the conclusions of the experiment?",
            "source_ids": [SRC],
            "limit": 8,
        },
    ).json()["results"]

    def pick(content: str, avoid: str) -> str | None:
        for s in re.split(r"(?<=[.!?])\s+", content):
            s = _norm(s)
            ok = 6 <= len(s.split()) <= 25 and not re.search(r'["$\\\[\]]', s)
            if ok and s not in _norm(avoid):
                return s
        return None

    for i in range(len(rows) - 1):
        a, b = rows[i], rows[i + 1]
        s1, s2 = pick(a["content"], b["content"]), pick(b["content"], a["content"])
        if s1 and s2:
            return [a["id"], b["id"]], s1, s2
    raise AssertionError("no clean sentences")


def _verify(api: httpx.Client, answer: str, ids: list[str]) -> dict:
    r = api.post(
        "/api/search/citations/verify", json={"answer": answer, "chunk_ids": ids}
    )
    assert r.status_code == 200, r.text
    return r.json()


def _bubbles(page: Page):
    return page.locator("div.flex.gap-3.justify-start")


def _body_chips(bubble):
    return bubble.locator(
        "[data-testid=citation-chip]:not([data-testid=quotes-list] *)"
    )


def test_f4_crafted_answers(
    browser: Browser, api: httpx.Client, evidence_dir: Path
) -> None:
    ids, s1, s2 = _sentences(api)
    ans_a = (
        f'<quotes>\n[1] P2 "{s2}"\n[2] P1 "{s1}"\n</quotes>\n'
        "First claim [P2]. Both [P1, P2]. Unknown [P5]. Interval `[0, 1]` stays."
    )
    ans_b = f'<quotes>\n[1] P1 "{s1}"\n[2] P2 "{s2}"\n</quotes>\n'
    ans_c = f'<quotes>\n[1] P1 "{s1}"\n[2] P7 "{s2}"\n</quotes>\nLenient claim [7].'
    ans_d = (
        f'<quotes>\n[1] P1 "{s1}"\n'
        '[2] P2 "The detector was built entirely from gold foil in 1850."\n'
        "</quotes>\nReal [1]. Made up [2]."
    )
    ans_e = f"Summary of both answers [1, 2]. See [{SRC}]."
    cits = {k: _verify(api, a, ids) for k, a in (("a", ans_a), ("b", ans_b))}
    cits["c"] = _verify(api, ans_c, ids)
    cits["d"] = _verify(api, ans_d, ids)
    # F: answer whose source was deleted since (stored passages copy stays)
    ans_f = f'<quotes>\n[1] P1 "{s1}"\n</quotes>\nDeleted source claim [1].'
    cits["f"] = json.loads(json.dumps(_verify(api, ans_f, ids)).replace(SRC, GONE))
    log: dict[str, Any] = {"marker_maps": {k: v["marker_map"] for k, v in cits.items()}}
    assert cits["c"]["marker_map"] == {"7": 2}, cits["c"]
    assert [q["status"] for q in cits["d"]["quotes"]][1] == "not_found"

    msgs: list[dict] = []
    for i, (content, cit) in enumerate(
        (
            (ans_a, cits["a"]),
            (ans_b, cits["b"]),
            (ans_c, cits["c"]),
            (ans_d, cits["d"]),
            (ans_e, None),
            (ans_f, cits["f"]),
        )
    ):
        msgs.append(
            {"id": f"h{i}", "type": "human", "content": f"q{i}", "citations": None}
        )
        msgs.append({"id": f"a{i}", "type": "ai", "content": content, "citations": cit})

    sid = api.post(
        "/api/chat/sessions", json={"notebook_id": NB, "title": TITLE}
    ).json()["id"]
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    page = ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)))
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
    try:
        page.goto(WEB, wait_until="networkidle")
        page.goto(f"{WEB}/notebooks/{NB}", wait_until="networkidle")
        expect(page.locator("textarea[name=chat-message]:visible").first).to_be_enabled(
            timeout=60_000
        )
        page.get_by_role("button", name="Sessions").click()
        dlg = page.get_by_role("dialog")
        dlg.get_by_text(TITLE, exact=True).first.click()
        page.wait_for_timeout(500)
        if dlg.is_visible():
            page.keyboard.press("Escape")
        expect(page.get_by_text("Lenient claim")).to_be_visible(timeout=30_000)
        page.wait_for_timeout(1000)
        b = _bubbles(page)
        texts = [b.nth(i).inner_text() for i in range(b.count())]
        log["texts"] = texts
        assert b.count() == 6, texts

        # A: B21 -- [Pk] -> chip of quote from Pk, unknown dropped, no P label
        a = b.nth(0)
        log["a_chips"] = _body_chips(a).all_inner_texts()
        assert log["a_chips"] == ["[1]", "[2]", "[1]"], log["a_chips"]
        assert not P_TEXT.search(texts[0]), texts[0]
        assert "[0, 1]" in texts[0], texts[0]

        # B: B19 -- quotes-only answer shows the list open
        bq = b.nth(1)
        expect(bq.get_by_test_id("quotes-list")).to_be_visible()
        log["b_list_items"] = bq.get_by_test_id("quotes-list").locator("li").count()
        assert log["b_list_items"] == 2

        # C: lenient [7] -> [2]
        c = b.nth(2)
        log["c_chips"] = _body_chips(c).all_inner_texts()
        assert log["c_chips"] == ["[2]"] and "[7]" not in texts[2], (log, texts[2])

        # D: not_found chip amber + tooltip
        dchip = _body_chips(b.nth(3)).nth(1)
        assert dchip.get_attribute("data-status") == "not_found"
        cls = dchip.get_attribute("class") or ""
        assert "border-dashed" in cls and "cite-warn" in cls, cls
        dchip.hover()
        page.wait_for_timeout(800)
        log["d_tooltip"] = page.get_by_test_id("citation-tooltip").last.inner_text()
        assert "Quote not found in the source" in log["d_tooltip"], log["d_tooltip"]
        page.mouse.move(0, 0)
        page.wait_for_timeout(300)

        # E: B20 -- bare markers dropped, legacy source chip kept
        e = b.nth(4)
        log["e_text"] = texts[4]
        assert not re.search(r"\[\d+(?:\s*,\s*\d+)*\]", texts[4].split("References")[0])
        assert e.locator("a, button").count() >= 1, texts[4]
        page.screenshot(path=str(evidence_dir / "f4/verify/crafted-answers.png"))

        # chip click (A [1] = s2 from P2) -> dialog, callout, highlight
        _body_chips(a).first.click()
        dialog = page.get_by_role("dialog")
        expect(dialog).to_be_visible(timeout=15_000)
        callout = page.get_by_test_id("cited-passage")
        expect(callout).to_be_visible(timeout=15_000)
        page.wait_for_timeout(1500)
        q1 = cits["a"]["quotes"][0]
        log["callout_mark"] = callout.locator("mark.citation").inner_text()
        assert _norm(log["callout_mark"]) == _norm(q1["verbatim"]), log
        log["hl"] = page.evaluate(
            """() => { const h = CSS.highlights && CSS.highlights.get('citation');
              if (!h) return null; const r = [...h][0];
              const b = r.getBoundingClientRect();
              return {text: r.toString(), inView: b.bottom > 0 && b.top < innerHeight} }"""
        )
        note = page.get_by_text(re.compile("could not be located")).count()
        log["not_in_view_note"] = note
        assert (log["hl"] and log["hl"]["inView"]) or note, log
        if log["hl"]:
            assert _norm(s2)[:40] in _norm(log["hl"]["text"]), log["hl"]
        page.screenshot(path=str(evidence_dir / "f4/verify/crafted-highlight.png"))
        # Insights tab and back: callout survives
        dialog.get_by_role("tab", name=re.compile("Insights")).click()
        page.wait_for_timeout(500)
        dialog.get_by_role("tab", name=re.compile("Content")).click()
        page.wait_for_timeout(1200)
        expect(page.get_by_test_id("cited-passage")).to_be_visible()
        log["hl_after_tab"] = page.evaluate(
            "() => !!(CSS.highlights && CSS.highlights.has('citation'))"
        )
        log["note_after_tab"] = page.get_by_text(
            re.compile("could not be located")
        ).count()
        page.wait_for_timeout(2500)
        log["hl_after_tab_3s"] = page.evaluate(
            "() => !!(CSS.highlights && CSS.highlights.has('citation'))"
        )
        page.screenshot(path=str(evidence_dir / "f4/verify/crafted-after-tab.png"))
        page.keyboard.press("Escape")
        expect(dialog).to_be_hidden()
        log["hl_after_close"] = page.evaluate(
            "() => !!(CSS.highlights && CSS.highlights.has('citation'))"
        )
        assert not log["hl_after_close"], log
        # chip of the other quote -> its own verbatim
        _body_chips(a).nth(1).click()
        expect(page.get_by_test_id("cited-passage")).to_be_visible(timeout=15_000)
        page.wait_for_timeout(1000)
        mark2 = (
            page.get_by_test_id("cited-passage").locator("mark.citation").inner_text()
        )
        assert _norm(mark2) == _norm(cits["a"]["quotes"][1]["verbatim"]), mark2
        page.keyboard.press("Escape")
        expect(page.get_by_role("dialog")).to_be_hidden()

        # F: chip of a deleted source -> no crash, dialog says so or closes
        _body_chips(b.nth(5)).first.click()
        page.wait_for_timeout(3000)
        dlg_f = page.get_by_role("dialog")
        log["f_dialog"] = dlg_f.inner_text()[:400] if dlg_f.count() else None
        page.screenshot(path=str(evidence_dir / "f4/verify/crafted-deleted-source.png"))
        if dlg_f.count():
            page.keyboard.press("Escape")
        assert not errs, errs
    finally:
        (evidence_dir / "f4/verify/crafted-ui.json").write_text(
            json.dumps(log, indent=2, ensure_ascii=False, default=str)
        )
        ctx.close()
        api.delete(f"/api/chat/sessions/{sid}")


def _open_crafted(browser: Browser, api: httpx.Client, msgs: list[dict], title: str):
    """Empty scratch session whose GET returns `msgs`; returns (sid, ctx, page)."""
    sid = api.post(
        "/api/chat/sessions", json={"notebook_id": NB, "title": title}
    ).json()["id"]
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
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
    page.goto(f"{WEB}/notebooks/{NB}", wait_until="networkidle")
    expect(page.locator("textarea[name=chat-message]:visible").first).to_be_enabled(
        timeout=60_000
    )
    page.get_by_role("button", name="Sessions").click()
    dlg = page.get_by_role("dialog")
    dlg.get_by_text(title, exact=True).first.click()
    page.wait_for_timeout(500)
    if dlg.is_visible():
        page.keyboard.press("Escape")
    expect(page.get_by_test_id("cited-answer").first).to_be_visible(timeout=30_000)
    page.wait_for_timeout(1000)
    return sid, ctx, page


def test_b26_highlight_survives_tab_switch(
    browser: Browser, api: httpx.Client, evidence_dir: Path
) -> None:
    ids, s1, _ = _sentences(api)
    ans = f'<quotes>\n[1] P1 "{s1}"\n</quotes>\nClaim [1].'
    msgs: list[dict[Any, Any]] = [
        {"id": "h0", "type": "human", "content": "q", "citations": None},
        {"id": "a0", "type": "ai", "content": ans, "citations": _verify(api, ans, ids)},
    ]
    sid, ctx, page = _open_crafted(browser, api, msgs, "tester-f4 b26")
    log: dict[str, Any] = {}
    try:
        _body_chips(page.get_by_test_id("cited-answer").first).first.click()
        dialog = page.get_by_role("dialog")
        expect(page.get_by_test_id("cited-passage")).to_be_visible(timeout=15_000)
        page.wait_for_timeout(1500)
        has = "() => !!(CSS.highlights && CSS.highlights.has('citation'))"
        log["before"] = page.evaluate(has)
        dialog.get_by_role("tab", name=re.compile("Insights")).click()
        page.wait_for_timeout(500)
        dialog.get_by_role("tab", name=re.compile("Content")).click()
        page.wait_for_timeout(2500)
        log["after"] = page.evaluate(has)
        log["note"] = page.get_by_text(re.compile("could not be located")).count()
        page.screenshot(path=str(evidence_dir / "f4/verify/B26-after-tab.png"))
        assert log["before"], log
        assert log["after"] or log["note"], log
    finally:
        (evidence_dir / "f4/verify/B26-tab-switch.json").write_text(json.dumps(log))
        ctx.close()
        api.delete(f"/api/chat/sessions/{sid}")


def test_b27_tooltip_readable_for_glued_source_text(
    browser: Browser, api: httpx.Client, evidence_dir: Path
) -> None:
    """Source PDF text has words without spaces ("Weapplydiscrete...").
    Model quotes it with spaces -> verified (space-insensitive match); the
    tooltip shows the glued slice."""
    quote = (
        "We apply discrete autoregressive modeling to conditional full-event "
        "simulation, demonstrating how residual-quantized representations of "
        "point-clouds enable generation of particle-level detector responses."
    )
    rows = api.post(
        "/api/search/chunks",
        json={"query": quote, "source_ids": [SRC], "limit": 8},
    ).json()["results"]
    row = next(
        r
        for r in rows
        if "Weapplydiscreteautoregressive" in r["content"].replace(" ", "")
    )
    ans = f'<quotes>\n[1] P1 "{quote}"\n</quotes>\nClaim [1].'
    cit = _verify(api, ans, [row["id"]])
    assert cit["quotes"][0]["status"] in ("verified", "fuzzy"), cit["quotes"][0]
    msgs: list[dict[Any, Any]] = [
        {"id": "h0", "type": "human", "content": "q", "citations": None},
        {"id": "a0", "type": "ai", "content": ans, "citations": cit},
    ]
    sid, ctx, page = _open_crafted(browser, api, msgs, "tester-f4 b27")
    log: dict[str, Any] = {"verbatim": cit["quotes"][0]["verbatim"]}
    try:
        _body_chips(page.get_by_test_id("cited-answer").first).first.hover()
        page.wait_for_timeout(800)
        log["tooltip"] = page.get_by_test_id(
            "citation-tooltip-quote"
        ).first.inner_text()
        page.screenshot(path=str(evidence_dir / "f4/verify/B27-glued-tooltip.png"))
        assert "We apply discrete" in log["tooltip"], log
    finally:
        (evidence_dir / "f4/verify/B27-glued-tooltip.json").write_text(
            json.dumps(log, ensure_ascii=False)
        )
        ctx.close()
        api.delete(f"/api/chat/sessions/{sid}")
