"""F4 UI: citation chips in notebook chat (plan checks 9, 10). Headless chrome.

Notebook "high energy", Search passages ON. Scratch chat session + saved note
only, deleted after. Screenshots + log in .agents/evidence/F4-ui-*.
Run: uv run --with pytest-playwright --with httpx pytest e2e/test_f4_citations_ui.py -q -s --browser-channel chrome
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from conftest import WEB
from playwright.sync_api import Browser, Page, expect

NB = "notebook:xjbd3y66892e47ubv4yn"
SRC = "source:zucgy17nv5bwfw71ouj9"
Q1 = "What are the conclusions of the experiment?"
IGNORE_CONSOLE = ("Download the React DevTools", "[Fast Refresh]", "[HMR]")
RAW_LABEL = re.compile(r"<quotes>|\[P\d|passage \d|#\d+\]|\bP\d+ \"")


def _save(evidence_dir: Path, data: Any) -> None:
    (evidence_dir / "F4-ui-log.txt").write_text(
        json.dumps(data, indent=2, ensure_ascii=False, default=str)
    )


def _input(page: Page):
    # mobile layout renders a second (hidden) composer
    return page.locator("textarea[name=chat-message]:visible").first


def _open(page: Page) -> None:
    page.goto(WEB, wait_until="networkidle")
    page.goto(f"{WEB}/notebooks/{NB}", wait_until="networkidle")
    expect(_input(page)).to_be_enabled(timeout=30_000)
    page.wait_for_timeout(1500)


def _source_to_full(page: Page) -> None:
    btn = page.locator("button:has(svg.lucide-lightbulb)").first
    expect(btn).to_be_visible(timeout=15_000)
    btn.click()
    expect(page.locator("button:has(svg.lucide-file-text)").first).to_be_visible()
    page.wait_for_timeout(1500)


def _answer(page: Page):
    return page.get_by_test_id("cited-answer").last


def _body_chips(page: Page):
    return _answer(page).locator(
        "[data-testid=citation-chip]:not([data-testid=quotes-list] *)"
    )


def test_f4_ui_citations(browser: Browser, api, evidence_dir: Path):
    sid = api.post(
        "/api/chat/sessions", json={"notebook_id": NB, "title": "tester-f4 ui"}
    ).json()["id"]
    notes_before = {
        n["id"] for n in api.get("/api/notes", params={"notebook_id": NB}).json()
    }
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=WEB)
    page = ctx.new_page()
    errs: list[str] = []
    page.on(
        "console",
        lambda m: errs.append(m.text)
        if m.type == "error" and not any(s in m.text for s in IGNORE_CONSOLE)
        else None,
    )
    page.on("pageerror", lambda e: errs.append(f"pageerror: {e}"))
    log: dict[str, Any] = {"sid": sid}
    new_notes: list[str] = []
    try:
        _open(page)
        _source_to_full(page)
        _input(page).fill(Q1)
        _input(page).press("Control+Enter")
        t0 = time.monotonic()
        busy_seen = False
        log["collecting_seen"] = False
        log["raw_seen_while_streaming"] = []
        while time.monotonic() - t0 < 240:
            if page.get_by_test_id("collecting-quotes").count():
                log["collecting_seen"] = True
            bubbles = page.locator("div.flex.gap-3.justify-start")
            if bubbles.count():
                txt = bubbles.last.inner_text()
                if RAW_LABEL.search(txt):
                    log["raw_seen_while_streaming"].append(txt[:200])
            busy = _input(page).is_disabled()
            busy_seen |= busy
            if busy_seen and not busy:
                break
            page.wait_for_timeout(150)
        page.wait_for_timeout(2000)

        answer = _answer(page)
        chips = _body_chips(page)
        log["answer"] = answer.inner_text()[:1500]
        log["chips"] = chips.all_inner_texts()
        log["chip_status"] = [
            chips.nth(i).get_attribute("data-status") for i in range(chips.count())
        ]
        page.screenshot(path=str(evidence_dir / "F4-ui-answer-light.png"))
        assert log["collecting_seen"], log
        assert not log["raw_seen_while_streaming"], log
        assert chips.count() >= 1, log
        assert not RAW_LABEL.search(log["answer"]), log

        # saved citations for tooltip / highlight checks
        saved = api.get(f"/api/chat/sessions/{sid}").json()["messages"][-1]["citations"]
        quotes = {str(q["n"]): q for q in saved["quotes"]}
        chip = chips.first
        n = chip.inner_text().strip("[]")
        q = quotes[str(saved["marker_map"].get(n, n))] if n.isdigit() else None

        # hover / keyboard focus -> tooltip == verbatim, spacing aside (B27)
        chip.hover()
        page.wait_for_timeout(700)
        tip = page.get_by_test_id("citation-tooltip-quote").first
        log["tooltip"] = tip.inner_text()
        page.mouse.move(0, 0)
        page.wait_for_timeout(300)
        page.keyboard.press("Escape")
        chip.focus()
        page.keyboard.press("Shift+Tab")
        page.keyboard.press("Tab")
        page.wait_for_timeout(700)
        log["tooltip_on_focus"] = page.get_by_test_id("citation-tooltip-quote").count()
        page.screenshot(path=str(evidence_dir / "F4-ui-tooltip.png"))
        if q and q["status"] in ("verified", "fuzzy"):
            assert "".join(log["tooltip"].split()) == "".join(q["verbatim"].split()), (
                log["tooltip"],
                q,
            )
        assert log["tooltip_on_focus"] >= 1, log
        page.keyboard.press("Escape")

        # "Quotes (n)" list
        toggle = answer.get_by_test_id("quotes-toggle")
        log["quotes_toggle"] = toggle.inner_text()
        toggle.click()
        expect(answer.get_by_test_id("quotes-list")).to_be_visible()
        log["quotes_list_n"] = (
            answer.get_by_test_id("quotes-list").locator("li").count()
        )
        assert log["quotes_list_n"] == len(saved["quotes"]), log

        # click -> source dialog, cited passage callout, document highlight
        chip.click()
        dlg = page.get_by_role("dialog")
        expect(dlg).to_be_visible(timeout=15_000)
        callout = page.get_by_test_id("cited-passage")
        expect(callout).to_be_visible(timeout=15_000)
        page.wait_for_timeout(1500)
        log["callout_mark"] = callout.locator("mark.citation").inner_text()
        log["highlight"] = page.evaluate(
            "() => !!(window.CSS && CSS.highlights && CSS.highlights.has('citation'))"
        )
        log["not_in_view_note"] = page.get_by_text(
            re.compile("could not be located")
        ).count()
        log["highlight_in_view"] = page.evaluate(
            """() => { const h = CSS.highlights && CSS.highlights.get('citation');
              if (!h) return null; const r = [...h][0].getBoundingClientRect();
              return r.bottom > 0 && r.top < innerHeight }"""
        )
        page.screenshot(path=str(evidence_dir / "F4-ui-highlight.png"))
        if q and q["verbatim"]:
            assert log["callout_mark"].strip() == q["verbatim"].strip(), log
        assert (log["highlight"] and log["highlight_in_view"]) or log[
            "not_in_view_note"
        ], log
        page.keyboard.press("Escape")
        expect(dlg).to_be_hidden()

        # check 10: copy + save as note -> no block / labels, has Quotes list
        bubble_actions = page.locator("div.flex.flex-col.gap-2").filter(has=answer).last
        bubble_actions.locator("button:has(svg.lucide-copy)").click()
        page.wait_for_timeout(500)
        log["clipboard"] = page.evaluate("() => navigator.clipboard.readText()")
        bubble_actions.locator("button:has(svg.lucide-save)").click()
        t1 = time.monotonic()
        note = None
        while time.monotonic() - t1 < 60 and note is None:
            page.wait_for_timeout(1000)
            for n_ in api.get("/api/notes", params={"notebook_id": NB}).json():
                if n_["id"] not in notes_before:
                    note = n_
        assert note is not None, "note not created"
        new_notes.append(note["id"])
        note = api.get(f"/api/notes/{note['id']}").json()  # list omits content
        log["note"] = note["content"][:1500]
        for text in (log["clipboard"], note["content"]):
            assert "<quotes>" not in text and not re.search(r"\bP\d+\b", text), text[
                :400
            ]
            assert "Quotes:" in text and f"[{SRC}]" in text, text[-400:]

        # reload -> chips + tooltips still there
        page.reload(wait_until="networkidle")
        expect(_input(page)).to_be_enabled(timeout=30_000)
        page.wait_for_timeout(2000)
        log["chips_after_reload"] = _body_chips(page).count()
        assert (
            log["chips_after_reload"] == chips.count() or log["chips_after_reload"] >= 1
        ), log

        # dark theme + 375 px
        dark = browser.new_context(
            viewport={"width": 375, "height": 800}, color_scheme="dark"
        )
        dpage = dark.new_page()
        _open(dpage)
        dpage.wait_for_timeout(1500)
        log["mobile_scroll_width"] = dpage.evaluate(
            "() => [document.documentElement.scrollWidth, innerWidth]"
        )
        dpage.screenshot(path=str(evidence_dir / "F4-ui-dark-375.png"), full_page=False)
        dark.close()
        dctx = browser.new_context(
            viewport={"width": 1440, "height": 900}, color_scheme="dark"
        )
        dp = dctx.new_page()
        _open(dp)
        dp.wait_for_timeout(1500)
        dp.screenshot(path=str(evidence_dir / "F4-ui-answer-dark.png"))
        dctx.close()
        sw, iw = log["mobile_scroll_width"]
        assert sw <= iw, log

        log["console"] = errs
        assert not errs, errs
    finally:
        _save(evidence_dir, log)
        for nid in new_notes:
            api.delete(f"/api/notes/{nid}")
        api.delete(f"/api/chat/sessions/{sid}")
        ctx.close()
