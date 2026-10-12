"""F2 UI: "Search passages" switch in notebook chat context bar (plan check 11).

Default source mode = Insights; click the card context icon once -> Full, then the
switch shows (ON by default, persisted in localStorage 'chat-retrieval-storage').
Scratch chat session only, deleted after. Headless chrome.
Run: uv run --with pytest-playwright --with httpx pytest e2e/test_f2_search_toggle_ui.py -q -s --browser-channel chrome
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
IGNORE_CONSOLE = ("Download the React DevTools", "[Fast Refresh]", "[HMR]")
AI_BUBBLES = "div.flex.gap-3.justify-start .rounded-lg.px-4.py-2"


def _save(evidence_dir: Path, name: str, data: Any) -> None:
    (evidence_dir / f"F2-ui-{name}.txt").write_text(
        json.dumps(data, indent=2, default=str)
    )


def _console(page: Page) -> list[str]:
    errs: list[str] = []
    page.on(
        "console",
        lambda m: errs.append(m.text)
        if m.type == "error" and not any(s in m.text for s in IGNORE_CONSOLE)
        else None,
    )
    page.on("pageerror", lambda e: errs.append(f"pageerror: {e}"))
    return errs


def _input(page: Page):
    return page.get_by_placeholder(re.compile("Ask anything about your sources"))


def _switch(page: Page):
    return page.get_by_role("switch", name=re.compile("Search passages"))


def _open(page: Page, path: str) -> None:
    page.goto(WEB, wait_until="networkidle")
    page.goto(f"{WEB}{path}", wait_until="networkidle")
    expect(_input(page)).to_be_enabled(timeout=30_000)
    page.wait_for_timeout(1500)


def _source_to_full(page: Page) -> None:
    """Default Insights -> one click on the source card context icon -> Full."""
    btn = page.locator("button:has(svg.lucide-lightbulb)").first
    expect(btn).to_be_visible(timeout=15_000)
    btn.click()
    expect(page.locator("button:has(svg.lucide-file-text)").first).to_be_visible()
    page.wait_for_timeout(1500)


def _tokens(page: Page) -> float:
    """Token count shown in the chat context bar ("3.2K tokens" -> 3200)."""
    txt = page.locator("span", has_text=re.compile(r"^[\d.]+[KM]? tokens$")).first
    expect(txt).to_be_visible(timeout=15_000)
    m = re.match(r"([\d.]+)([KM]?) tokens", txt.inner_text().strip())
    assert m, txt.inner_text()
    return float(m.group(1)) * {"": 1, "K": 1e3, "M": 1e6}[m.group(2)]


def _wait_tokens(page: Page, pred, timeout: float = 15) -> float:
    t0 = time.monotonic()
    val = _tokens(page)
    while not pred(val) and time.monotonic() - t0 < timeout:
        page.wait_for_timeout(500)
        val = _tokens(page)
    return val


def test_f2_ui_search_switch(browser: Browser, api, evidence_dir: Path):
    r = api.post(
        "/api/chat/sessions", json={"notebook_id": NB, "title": "tester-f2 ui"}
    )
    r.raise_for_status()
    sid = r.json()["id"]
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    page = ctx.new_page()
    errs = _console(page)
    reqs: list[dict] = []
    page.on(
        "request",
        lambda q: reqs.append({"url": q.url, "body": q.post_data})
        if q.method == "POST" and ("/chat/context" in q.url or "/chat/execute" in q.url)
        else None,
    )
    log: dict[str, Any] = {"sid": sid}
    try:
        _open(page, f"/notebooks/{NB}")
        # hidden with no Full source
        log["switch_before_full"] = _switch(page).count()
        assert log["switch_before_full"] == 0, log
        _source_to_full(page)
        sw = _switch(page)
        expect(sw).to_be_visible()
        expect(sw).to_have_attribute("aria-checked", "true")
        log["tokens_on"] = _wait_tokens(page, lambda v: v < 5000)
        page.screenshot(path=str(evidence_dir / "F2-ui-switch-on.png"))
        assert log["tokens_on"] < 5000, log
        # hint tooltip
        sw.hover()
        page.wait_for_timeout(800)
        log["hint"] = page.get_by_role("tooltip").all_inner_texts()

        # ask -> streamed answer + citation chip
        _input(page).fill("What are the conclusions of the experiment?")
        _input(page).press("Control+Enter")
        t0 = time.monotonic()
        seen_busy = False
        while time.monotonic() - t0 < 180:
            busy = _input(page).is_disabled()
            seen_busy |= busy
            if seen_busy and not busy:
                break
            page.wait_for_timeout(300)
        log["answer_s"] = round(time.monotonic() - t0, 1)
        page.wait_for_timeout(1500)
        bubble = page.locator(AI_BUBBLES).last
        answer = bubble.inner_text()
        log["answer"] = answer[:1500]
        chips = bubble.locator("button.text-primary")
        log["chips"] = chips.count()
        log["chip_texts"] = chips.all_inner_texts()[:10]
        log["stray_passage_text"] = re.findall(r".{0,20}passage \d+.{0,5}", answer)[:10]
        page.screenshot(path=str(evidence_dir / "F2-ui-answer.png"), full_page=False)
        exec_bodies = [
            json.loads(q["body"])
            for q in reqs
            if "/chat/execute" in q["url"] and q["body"]
        ]
        log["exec_context"] = exec_bodies[-1]["context"] if exec_bodies else None
        assert exec_bodies and exec_bodies[-1]["context"].get("search_sources") == [
            SRC
        ], log
        assert log["chips"] >= 1, log
        # citation chip opens source
        chips.first.click()
        dlg = page.get_by_role("dialog")
        expect(dlg).to_be_visible(timeout=15_000)
        page.screenshot(path=str(evidence_dir / "F2-ui-citation.png"))
        page.keyboard.press("Escape")
        expect(dlg).to_be_hidden()

        # switch OFF -> full content tokens
        sw.click()
        expect(sw).to_have_attribute("aria-checked", "false")
        log["tokens_off"] = _wait_tokens(page, lambda v: v > 20000)
        page.screenshot(path=str(evidence_dir / "F2-ui-switch-off.png"))
        assert log["tokens_off"] > 20000, log
        log["storage"] = page.evaluate(
            "() => localStorage.getItem('chat-retrieval-storage')"
        )

        # reload -> OFF persists (source mode resets to Insights -> Full again)
        page.reload(wait_until="networkidle")
        expect(_input(page)).to_be_enabled(timeout=30_000)
        page.wait_for_timeout(1500)
        _source_to_full(page)
        expect(_switch(page)).to_have_attribute("aria-checked", "false")
        log["tokens_after_reload"] = _wait_tokens(page, lambda v: v > 20000)
        assert log["tokens_after_reload"] > 20000, log

        # back ON for user default
        _switch(page).click()
        expect(_switch(page)).to_have_attribute("aria-checked", "true")
        log["tokens_on_again"] = _wait_tokens(page, lambda v: v < 5000)
        assert log["tokens_on_again"] < 5000, log

        # source chat panel: no switch
        _open(page, f"/sources/{SRC}")
        page.wait_for_timeout(1500)
        log["source_page_switch"] = _switch(page).count()
        page.screenshot(path=str(evidence_dir / "F2-ui-source-chat.png"))
        assert log["source_page_switch"] == 0, log
        log["console"] = errs
        assert not errs, errs
    finally:
        _save(evidence_dir, "switch", log)
        api.delete(f"/api/chat/sessions/{sid}")
        ctx.close()
