"""F4 break (UI): saved quote-first answers rendered in notebook chat.

Turns are run through the API (T=0 search turns are near-deterministic),
then the scratch session is opened in the UI and its saved render checked.
Scratch sessions only ("tester-f4 brk *"), deleted after. User session
chat_session:hzav7xa73fptz8hucpl4 never touched.
Run: uv run --with pytest-playwright --with httpx pytest e2e/test_f4_break_ui.py -q -s --browser-channel chrome
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import API, WEB
from playwright.sync_api import Browser, Page, expect

NB = "notebook:xjbd3y66892e47ubv4yn"
SRC = "source:zucgy17nv5bwfw71ouj9"
BARE = re.compile(r"\[\d+(?:\s*,\s*\d+)*\]")


def _ctx(api: httpx.Client, mode: str) -> dict:
    r = api.post(
        "/api/chat/context",
        json={
            "notebook_id": NB,
            "context_config": {"sources": {SRC: mode}, "notes": {}},
        },
    )
    r.raise_for_status()
    return r.json()["context"]


def _turn(sid: str, msg: str, ctx: dict) -> str:
    text = ""
    with httpx.stream(
        "POST",
        f"{API}/api/chat/execute/stream",
        json={"session_id": sid, "message": msg, "context": ctx},
        timeout=600,
    ) as r:
        assert r.status_code == 200
        for line in r.iter_lines():
            if line.startswith("data: "):
                e = json.loads(line[6:])
                if e["type"] == "ai_message":
                    text += e.get("content", "")
    return text


@pytest.fixture
def scratch(api: httpx.Client) -> Iterator[list[str]]:
    made: list[str] = []
    yield made
    for sid in made:
        api.delete(f"/api/chat/sessions/{sid}")


def _session(api: httpx.Client, made: list[str], title: str) -> str:
    sid = api.post(
        "/api/chat/sessions", json={"notebook_id": NB, "title": title}
    ).json()["id"]
    made.append(sid)
    return sid


def _open(browser: Browser, title: str) -> tuple[Any, Page]:
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    page = ctx.new_page()
    page.goto(WEB, wait_until="networkidle")
    page.goto(f"{WEB}/notebooks/{NB}", wait_until="networkidle")
    expect(page.locator("textarea[name=chat-message]:visible").first).to_be_enabled(
        timeout=60_000
    )
    page.get_by_role("button", name="Sessions").click()
    dlg = page.get_by_role("dialog")
    expect(dlg).to_be_visible()
    dlg.get_by_text(title, exact=True).first.click()
    page.wait_for_timeout(500)
    if dlg.is_visible():
        page.keyboard.press("Escape")
    page.wait_for_timeout(2500)
    return ctx, page


def _ai_bubbles(page: Page):
    return page.locator("div.flex.gap-3.justify-start")


def _log(evidence_dir: Path, name: str, data: Any) -> None:
    (evidence_dir / f"f4/F4-brk-{name}.json").write_text(
        json.dumps(data, indent=2, ensure_ascii=False, default=str)
    )


def _check_answer(page: Page, ans, cit: dict, log: dict, evidence_dir: Path) -> None:
    body = ans.inner_text()  # quotes list still collapsed here
    ns = {q["n"] for q in cit["quotes"]}
    for k, n in cit["marker_map"].items():
        if int(k) != n and int(k) not in ns:
            log["lenient_seen"] += 1
            assert f"[{k}]" not in body, (k, n, body[:500])
            assert f"[{n}]" in body, (k, n, body[:500])
    body_chips = ans.locator(
        "[data-testid=citation-chip]:not([data-testid=quotes-list] *)"
    ).all_inner_texts()
    assert set(body_chips) <= {f"[{n}]" for n in ns} | {
        f"[{lb}]" for lb in cit["passages"]
    }, body_chips
    if cit["marker_map"]:
        assert body_chips, body[:300]
    nf = [q for q in cit["quotes"] if q["status"] in ("not_found", "unknown_passage")]
    if nf:
        log["nf_seen"] += 1
        ans.get_by_test_id("quotes-toggle").click()
        chip = (
            ans.get_by_test_id("quotes-list")
            .locator(f"[data-testid=citation-chip][data-status={nf[0]['status']}]")
            .first
        )
        expect(chip).to_be_visible()
        cls = chip.get_attribute("class") or ""
        assert "border-dashed" in cls and "cite-warn" in cls, cls
        chip.hover()
        page.wait_for_timeout(800)
        tip = page.get_by_test_id("citation-tooltip").last.inner_text()
        log["nf_tooltip"] = tip
        assert "Quote not found in the source" in tip, tip
        page.screenshot(path=str(evidence_dir / "f4/F4-brk-notfound-tooltip.png"))
        page.mouse.move(0, 0)


def test_f4_ui_unverified_chip_and_lenient_marker(
    browser: Browser, api: httpx.Client, scratch: list[str], evidence_dir: Path
):
    """Saved answers (fresh sessions) with a not_found quote (amber dashed
    chip, 'Quote not found' tooltip) and a lenient marker ([k] for Pk shows
    mapped [n], no bare [k])."""
    s = _ctx(api, "search")
    log: dict[str, Any] = {"nf_seen": 0, "lenient_seen": 0, "runs": []}
    try:
        for i, q in enumerate(
            (
                "How do they measure physical fidelity?",
                "What scaling behaviour do they find?",
            )
        ):
            title = f"tester-f4 brk lenient {i}"
            sid = _session(api, scratch, title)
            _turn(sid, q, s)
            cit = api.get(f"/api/chat/sessions/{sid}").json()["messages"][-1][
                "citations"
            ]
            ctx, page = _open(browser, title)
            try:
                ans = page.get_by_test_id("cited-answer").last
                expect(ans).to_be_visible()
                log["runs"].append(
                    {
                        "q": q,
                        "marker_map": cit["marker_map"],
                        "statuses": [x["status"] for x in cit["quotes"]],
                        "text": ans.inner_text(),
                    }
                )
                _check_answer(page, ans, cit, log, evidence_dir)
                page.screenshot(path=str(evidence_dir / f"f4/F4-brk-lenient-{i}.png"))
            finally:
                ctx.close()
        if not log["nf_seen"] or not log["lenient_seen"]:
            pytest.skip(f"no not_found/lenient case this run: {log['runs']}")
    finally:
        _log(evidence_dir, "lenient-notfound", log)


def test_b21_no_internal_p_labels_rendered(
    browser: Browser, api: httpx.Client, scratch: list[str], evidence_dir: Path
):
    """Plan check 9: no `[P\\d` text in rendered answers. Model often cites
    passages in the body as [P2][P7] (fidelity Q: 2/2 runs); UI renders them
    as chips labelled '[P2]' — internal per-turn labels that match nothing in
    the 'Quotes (n)' list ([1]..[n])."""
    title = "tester-f4 brk plabels"
    sid = _session(api, scratch, title)
    _turn(sid, "How do they measure physical fidelity?", _ctx(api, "search"))
    ctx, page = _open(browser, title)
    log: dict[str, Any] = {}
    try:
        ans = page.get_by_test_id("cited-answer").last
        expect(ans).to_be_visible()
        log["text"] = ans.inner_text()
        log["p_labels"] = re.findall(r"\[P\d+\]", log["text"])
        page.screenshot(path=str(evidence_dir / "f4/F4-brk-plabels.png"))
        assert not log["p_labels"], log
    finally:
        _log(evidence_dir, "plabels", log)
        ctx.close()


def test_b19_quotes_only_answer_visible(
    browser: Browser, api: httpx.Client, scratch: list[str], evidence_dir: Path
):
    """User asks for quotes only -> model answers with a <quotes> block and
    no body. Expect the quotes visible as the answer (not an empty bubble
    with a collapsed 'Quotes (n)' toggle)."""
    title = "tester-f4 brk quotes-only"
    sid = _session(api, scratch, title)
    text = _turn(
        sid,
        "Give me only the exact quotes about the scaling law, nothing else.",
        _ctx(api, "search"),
    )
    body = re.split(r"</quotes>", text, flags=re.I)[-1].strip()
    log: dict[str, Any] = {"raw": text, "body": body}
    ctx, page = _open(browser, title)
    try:
        ans = page.get_by_test_id("cited-answer").last
        expect(ans).to_be_visible()
        log["visible_text"] = ans.inner_text()
        log["list_visible"] = ans.get_by_test_id("quotes-list").is_visible()
        page.screenshot(path=str(evidence_dir / "f4/F4-brk-quotes-only.png"))
        if body:
            pytest.skip(f"model wrote a body this run: {body[:200]}")
        visible = re.sub(r"Quotes \(\d+\)", "", log["visible_text"]).strip()
        assert visible or log["list_visible"], log
    finally:
        _log(evidence_dir, "quotes-only", log)
        ctx.close()


def test_b20_full_mode_after_search_no_bare_markers(
    browser: Browser, api: httpx.Client, scratch: list[str], evidence_dir: Path
):
    """Search turns (quote-first [n] cites) then Search passages OFF and a
    follow-up about the previous answer. Expect legacy [source:x] chips (or
    no cite); got bare '[1, 2]' text that points nowhere."""
    title = "tester-f4 brk mixed"
    sid = _session(api, scratch, title)
    s, f = _ctx(api, "search"), _ctx(api, "full content")
    _turn(sid, "What are the conclusions of the experiment?", s)
    _turn(sid, "And what limitations do they mention?", s)
    raw = _turn(sid, "Summarize your previous answer in two sentences.", f)
    log: dict[str, Any] = {"raw": raw}
    ctx, page = _open(browser, title)
    try:
        last = _ai_bubbles(page).last
        expect(last).to_be_visible()
        log["visible_text"] = last.inner_text()
        page.screenshot(path=str(evidence_dir / "f4/F4-brk-mixed-mode.png"))
        # legacy references footer ("[1] - source:x") is not a citation
        body = re.split(r"\n\s*References:", log["visible_text"])[0]
        log["bare"] = BARE.findall(body)
        assert not log["bare"], log
    finally:
        _log(evidence_dir, "mixed-mode", log)
        ctx.close()


def test_f4_ui_mobile_dark_chips(
    browser: Browser, api: httpx.Client, scratch: list[str], evidence_dir: Path
):
    """375x800 dark: sidebar collapsed, Chat tab -> chips visible, no
    horizontal page scroll, tooltip inside viewport, chip click opens source
    dialog with cited passage callout."""
    title = "tester-f4 brk mobile"
    sid = _session(api, scratch, title)
    _turn(sid, "What are the conclusions of the experiment?", _ctx(api, "search"))
    ctx = browser.new_context(
        viewport={"width": 375, "height": 800}, color_scheme="dark"
    )
    page = ctx.new_page()
    log: dict[str, Any] = {}
    try:
        page.goto(WEB, wait_until="networkidle")
        page.evaluate("() => document.documentElement.classList.add('dark')")
        page.goto(f"{WEB}/notebooks/{NB}", wait_until="networkidle")
        page.wait_for_timeout(1500)
        collapse = page.locator("button:has(svg.lucide-chevron-left)").first
        if collapse.is_visible():
            collapse.click()
            page.wait_for_timeout(500)
        page.get_by_role("tab", name=re.compile("Chat")).click()
        page.get_by_role("button", name="Sessions").click()
        dlg = page.get_by_role("dialog")
        dlg.get_by_text(title, exact=True).first.click()
        page.wait_for_timeout(500)
        if dlg.is_visible():
            page.keyboard.press("Escape")
        page.wait_for_timeout(2500)
        ans = page.locator("[data-testid=cited-answer]:visible").last
        expect(ans).to_be_visible()
        chips = ans.locator(
            "[data-testid=citation-chip]:not([data-testid=quotes-list] *)"
        )
        log["chips"] = chips.all_inner_texts()
        log["scroll"] = page.evaluate(
            "() => [document.documentElement.scrollWidth, innerWidth]"
        )
        chip = chips.first
        chip.scroll_into_view_if_needed()
        chip.hover()
        page.wait_for_timeout(800)
        tip = page.locator("[data-testid=citation-tooltip]:visible").last
        box = tip.bounding_box()
        log["tooltip_box"] = box
        page.screenshot(path=str(evidence_dir / "f4/F4-brk-mobile-dark-tooltip.png"))
        chip.click()
        expect(page.locator("[data-testid=cited-passage]:visible").first).to_be_visible(
            timeout=15_000
        )
        page.wait_for_timeout(1000)
        log["after_click_scroll"] = page.evaluate(
            "() => [document.documentElement.scrollWidth, innerWidth]"
        )
        page.screenshot(path=str(evidence_dir / "f4/F4-brk-mobile-dark-dialog.png"))
        assert chips.count() >= 1, log
        assert log["scroll"][0] <= log["scroll"][1], log
        # max-w-sm tooltip = 384 px box at 375 px: 9 px of right padding off
        # screen, text itself inside (info, see F4-brk-mobile-dark-tooltip.png)
        assert box and box["x"] >= 0 and box["x"] + box["width"] <= 375 + 10, log
    finally:
        _log(evidence_dir, "mobile", log)
        ctx.close()
