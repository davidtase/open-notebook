"""F4 extra: old pre-F4 user session renders as before. READ ONLY.

User session chat_session:hzav7xa73fptz8hucpl4 ("What is this paper about?",
4 msgs, legacy [source:x] cites, no citations metadata). Test never writes:
every non-GET API call from the page (except POST /api/chat/context, a pure
token count) is aborted + recorded; session JSON + checkpoint rows compared
before/after.

Baseline = pre-F4 frontend (git HEAD) served on E2E_BASELINE_WEB, e.g.
  git archive HEAD frontend | tar -x -C $SCRATCH/headfe
  cp -al frontend/node_modules $SCRATCH/headfe/frontend/
  (cd $SCRATCH/headfe/frontend && next dev -H 127.0.0.1 -p 3100)
  E2E_BASELINE_WEB=http://127.0.0.1:3100
Without it only the current-UI checks run.
Run: uv run --with pytest-playwright --with httpx pytest e2e/test_f4_old_session_ui.py -q -s --browser-channel chrome
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

from conftest import ROOT, WEB
from playwright.sync_api import Browser, Page, expect

NB = "notebook:xjbd3y66892e47ubv4yn"
OLD = "chat_session:hzav7xa73fptz8hucpl4"
OLD_TITLE = "What is this paper about?"
BASE = os.environ.get("E2E_BASELINE_WEB", "")
CKPT = ROOT / "data/sqlite-db/checkpoints.sqlite"
STRAY = re.compile(r"\[source:|passage \d|#\d+\]|\[P\d|<quotes>", re.I)


def _ckpt() -> tuple:
    c = sqlite3.connect(f"file:{CKPT}?mode=ro", uri=True)
    try:
        a = c.execute(
            "select count(*), max(checkpoint_id) from checkpoints where thread_id=?",
            (OLD,),
        ).fetchone()
        b = c.execute(
            "select count(*) from writes where thread_id=?", (OLD,)
        ).fetchone()
        return (*a, *b)
    finally:
        c.close()


def _guard(page: Page, blocked: list[str]) -> None:
    def handle(route, request):
        if request.method != "GET" and not request.url.endswith("/api/chat/context"):
            blocked.append(f"{request.method} {request.url}")
            return route.abort()
        return route.continue_()

    page.route(re.compile(r".*/api/.*"), handle)


def _open_old(page: Page, web: str) -> None:
    page.goto(web, wait_until="networkidle")
    page.goto(f"{web}/notebooks/{NB}", wait_until="networkidle")
    expect(page.locator("textarea[name=chat-message]:visible").first).to_be_enabled(
        timeout=60_000
    )
    page.get_by_role("button", name="Sessions").click()
    dlg = page.get_by_role("dialog")
    expect(dlg).to_be_visible()
    dlg.get_by_text(OLD_TITLE, exact=True).first.click()
    page.wait_for_timeout(500)
    if dlg.is_visible():
        page.keyboard.press("Escape")
    expect(
        page.get_by_text("What are the conlusions of the experiment?")
    ).to_be_visible(timeout=30_000)
    page.wait_for_timeout(2000)


def _render(page: Page) -> list[dict[str, Any]]:
    out = []
    bubbles = page.locator("div.flex.gap-3.justify-start")
    for i in range(bubbles.count()):
        b = bubbles.nth(i)
        text = b.inner_text()
        if len(text.strip()) < 200:
            continue
        chips = [
            t.strip()
            for t in b.locator("button").all_inner_texts()
            if t.strip() and re.fullmatch(r"\[?[\w\s,.:-]{1,40}\]?", t.strip())
        ]
        out.append(
            {
                "text": re.sub(r"\s+", " ", text).strip(),
                "chips": chips,
                "cited_answer": b.get_by_test_id("cited-answer").count(),
                "citation_chip": b.get_by_test_id("citation-chip").count(),
                "html_len": len(b.inner_html()),
            }
        )
    return out


def test_f4_old_session_renders_as_before_readonly(
    browser: Browser, api, evidence_dir: Path
):
    before = api.get(f"/api/chat/sessions/{OLD}").json()
    ck_before = _ckpt()
    assert before["message_count"] == 4 and before["title"] == OLD_TITLE
    assert all(m.get("citations") is None for m in before["messages"])
    log: dict[str, Any] = {"ckpt_before": ck_before}
    blocked: list[str] = []
    errs: list[str] = []
    ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    try:
        page = ctx.new_page()
        page.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: errs.append(f"pageerror: {e}"))
        _guard(page, blocked)
        _open_old(page, WEB)
        cur = _render(page)
        log["current"] = cur
        page.screenshot(path=str(evidence_dir / "f4/F4-old-session-current.png"))
        assert len(cur) == 2, cur
        for r in cur:
            assert r["cited_answer"] == 0 and r["citation_chip"] == 0, r  # legacy path
            assert r["chips"], r  # legacy [source:x] chips rendered
            assert not STRAY.search(r["text"]), r["text"][:300]

        # legacy chip still opens the source
        page.locator("div.flex.gap-3.justify-start").filter(
            has_text="Residual-Quantized"
        ).first.locator("button").filter(
            has_text=re.compile(r"^\[?\d+\]?$")
        ).first.click()
        expect(page.get_by_role("dialog")).to_be_visible(timeout=15_000)
        log["chip_opens_dialog"] = True
        page.keyboard.press("Escape")

        if BASE:
            bp = ctx.new_page()
            _guard(bp, blocked)
            _open_old(bp, BASE)
            base = _render(bp)
            log["baseline"] = base
            bp.screenshot(path=str(evidence_dir / "f4/F4-old-session-baseline.png"))
            assert [r["text"] for r in cur] == [r["text"] for r in base]
            assert [r["chips"] for r in cur] == [r["chips"] for r in base]
            assert [r["html_len"] for r in cur] == [r["html_len"] for r in base]
        else:
            log["baseline"] = "skipped (E2E_BASELINE_WEB unset)"
    finally:
        ctx.close()
        after = api.get(f"/api/chat/sessions/{OLD}").json()
        log["blocked_writes"] = blocked
        log["ckpt_after"] = _ckpt()
        log["session_unchanged"] = after == before
        log["console_errors"] = errs
        (evidence_dir / "f4/F4-old-session.json").write_text(
            json.dumps(log, indent=2, ensure_ascii=False)
        )
    assert after == before
    assert log["ckpt_after"] == ck_before
    assert not blocked, blocked
