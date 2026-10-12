"""F0g break: chat expand toggle under stress. Headless chrome.

- nested Radix layers (model dialog > select listbox): Esc peels one layer, chat stays expanded
- stream survives collapse/expand mid-answer (scratch session, deleted after)
- citation click while expanded -> source modal above overlay, Esc closes modal only
- resize desktop <-> mobile while expanded
- reload resets to normal layout (not persisted)
- rapid toggle spam, keyboard Tab focus stays inside overlay

Run: uv run --with pytest-playwright --with httpx pytest e2e/test_f0g_break.py -q -s --browser-channel chrome
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from conftest import WEB
from playwright.sync_api import Browser, Page, expect

NB = "notebook:xjbd3y66892e47ubv4yn"
NB_PATH = f"/notebooks/{NB.replace(':', '%3A')}"
TOGGLE = '[data-testid="chat-expand-toggle"]'
IGNORE_CONSOLE = ("Download the React DevTools", "[Fast Refresh]", "[HMR]")
DESKTOP = {"width": 1440, "height": 900}
WRAP_JS = (
    "document.querySelector('[data-testid=\"chat-expand-toggle\"]:not([hidden])')"
    "?.closest('.fixed.inset-0')"
)
AI_TEXT_JS = """
() => {
  const rows = [...document.querySelectorAll('div.flex.gap-3.justify-start')]
    .filter(r => r.offsetParent !== null);
  const last = rows[rows.length - 1];
  const b = last && last.querySelector('.rounded-lg.px-4.py-2');
  return b ? b.innerText.trim() : '';
}
"""


def _console(page: Page) -> list[str]:
    errs: list[str] = []
    page.on(
        "console",
        lambda m: errs.append(f"{m.type}: {m.text}")
        if m.type in ("error", "warning")
        and not any(s in m.text for s in IGNORE_CONSOLE)
        else None,
    )
    page.on("pageerror", lambda e: errs.append(f"pageerror: {e}"))
    return errs


def _page(browser: Browser, viewport=DESKTOP) -> Page:
    return browser.new_context(viewport=viewport).new_page()


def _open(page: Page) -> None:
    page.goto(WEB, wait_until="networkidle")
    page.goto(f"{WEB}{NB_PATH}", wait_until="networkidle")
    page.wait_for_timeout(1500)


def _toggle(page: Page):
    return page.locator(f"{TOGGLE}:visible").first


def _pressed(page: Page) -> str | None:
    return _toggle(page).get_attribute("aria-pressed")


def _input(page: Page):
    return page.locator("textarea:visible").first


def _save(evidence_dir: Path, name: str, data) -> None:
    (evidence_dir / f"F0g-break-{name}.txt").write_text(
        json.dumps(data, indent=2, default=str)
    )


# ---------------------------------------------------------------- nested layers + Esc
def test_f0g_esc_peels_nested_layers(browser: Browser, evidence_dir):
    page = _page(browser)
    errs = _console(page)
    _open(page)
    _toggle(page).click()
    expect(_toggle(page)).to_have_attribute("aria-pressed", "true")
    log: dict[str, Any] = {}
    # model override dialog (trigger lives in composer)
    wrap = page.locator(".fixed.inset-0").filter(has=page.locator(TOGGLE))
    model_btn = wrap.locator("div.flex.items-center.justify-between button").last
    model_btn.click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible()
    combo = dialog.get_by_role("combobox").first
    combo.click()
    listbox = page.get_by_role("listbox")
    expect(listbox).to_be_visible()
    page.screenshot(path=str(evidence_dir / "F0g-break-layers.png"))
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    log["after_esc1"] = {
        "listbox": listbox.count() and listbox.is_visible(),
        "dialog": dialog.is_visible(),
        "pressed": _pressed(page),
    }
    expect(listbox).to_be_hidden()
    expect(dialog).to_be_visible()
    assert _pressed(page) == "true", log
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    log["after_esc2"] = {"dialog": dialog.is_visible(), "pressed": _pressed(page)}
    expect(dialog).to_be_hidden()
    assert _pressed(page) == "true", log
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    log["after_esc3"] = {"pressed": _pressed(page)}
    assert _pressed(page) == "false", log
    log["console"] = errs
    _save(evidence_dir, "layers", log)
    assert not errs, errs
    page.context.close()


# ---------------------------------------------------------------- stream survives toggle + citation modal
def test_f0g_stream_survives_toggle_and_citation(browser: Browser, api, evidence_dir):
    r = api.post("/api/chat/sessions", json={"notebook_id": NB, "title": "tester-f0g"})
    r.raise_for_status()
    sid = r.json()["id"]
    page = _page(browser)
    errs = _console(page)
    log: dict = {"sid": sid}
    try:
        _open(page)
        expect(_input(page)).to_be_enabled(timeout=30_000)
        _toggle(page).click()
        expect(_toggle(page)).to_have_attribute("aria-pressed", "true")
        q = "What is this paper about? Cite the source."
        _input(page).fill(q)
        _input(page).press("Control+Enter")
        t0 = time.monotonic()
        lens: list[tuple[float, int, str]] = []
        toggled: list[tuple[float, int]] = []
        seen_busy = False
        while time.monotonic() - t0 < 180:
            busy = _input(page).is_disabled()
            seen_busy |= busy
            n = len(page.evaluate(AI_TEXT_JS))
            lens.append((round(time.monotonic() - t0, 2), n, _pressed(page) or ""))
            # toggle twice mid-stream once text started
            if busy and n > 30 and len(toggled) < 3:
                _toggle(page).click()
                toggled.append((round(time.monotonic() - t0, 2), n))
                page.wait_for_timeout(500)
            if seen_busy and not busy:
                break
            page.wait_for_timeout(200)
        log["toggled_at"] = toggled
        log["lens"] = lens[::5]
        final = page.evaluate(AI_TEXT_JS)
        log["final"] = final[:400]
        page.screenshot(path=str(evidence_dir / "F0g-break-stream-end.png"))
        shrink = [(a, b) for a, b in zip(lens, lens[1:]) if b[1] < a[1] - 40]
        log["shrink"] = shrink[:5]
        msgs = api.get(f"/api/chat/sessions/{sid}").json()["messages"]
        log["saved"] = [m["type"] for m in msgs]
        assert len(toggled) == 3, log
        assert not shrink, log
        assert log["saved"] == ["human", "ai"], log
        assert len(final) > 100, log
        assert _pressed(page) == "false", log  # expanded + 3 toggles = collapsed
        _toggle(page).click()
        expect(_toggle(page)).to_have_attribute("aria-pressed", "true")

        # citation while expanded -> modal above overlay, Esc closes only modal
        cite = page.locator(
            "div.flex.gap-3.justify-start .rounded-lg.px-4.py-2 button.text-primary:visible"
        ).first
        log["cite_count"] = cite.count()
        if cite.count():
            cite.click()
            dlg = page.get_by_role("dialog")
            expect(dlg).to_be_visible(timeout=15_000)
            b = dlg.bounding_box()
            hit = page.evaluate(
                "([x,y]) => !!document.querySelector('[role=dialog]')"
                "?.contains(document.elementFromPoint(x,y))",
                [b["x"] + b["width"] / 2, b["y"] + b["height"] / 2],
            )
            log["cite_modal_on_top"] = hit
            page.screenshot(path=str(evidence_dir / "F0g-break-citation.png"))
            assert hit, log
            page.keyboard.press("Escape")
            expect(dlg).to_be_hidden()
            page.wait_for_timeout(300)
            log["after_cite_esc_pressed"] = _pressed(page)
            assert _pressed(page) == "true", log
        log["console"] = errs
        assert not errs, errs
    finally:
        _save(evidence_dir, "stream", log)
        api.delete(f"/api/chat/sessions/{sid}")
        page.context.close()


# ---------------------------------------------------------------- resize while expanded
def test_f0g_resize_while_expanded(browser: Browser, evidence_dir):
    page = _page(browser)
    errs = _console(page)
    _open(page)
    _toggle(page).click()
    expect(_toggle(page)).to_have_attribute("aria-pressed", "true")
    page.set_viewport_size({"width": 390, "height": 844})
    page.wait_for_timeout(1500)
    log: dict = {}
    t = _toggle(page)
    log["mobile_toggle_visible"] = t.count() and t.is_visible()
    log["mobile_pressed"] = _pressed(page) if t.count() else None
    w = page.evaluate(
        f"(() => {{ const w = {WRAP_JS}; if (!w) return null;"
        " const r = w.getBoundingClientRect(); return [r.width, r.height]; })()"
    )
    log["mobile_wrapper"] = w
    page.screenshot(path=str(evidence_dir / "F0g-break-resize-mobile.png"))
    # collapse on mobile, then back to desktop
    if t.count():
        t.click()
        page.wait_for_timeout(400)
    page.set_viewport_size(DESKTOP)
    page.wait_for_timeout(1500)
    log["desktop_pressed"] = _pressed(page)
    expect(page.get_by_text("Sources", exact=True).first).to_be_visible()
    page.screenshot(path=str(evidence_dir / "F0g-break-resize-desktop.png"))
    log["console"] = errs
    _save(evidence_dir, "resize", log)
    assert log["mobile_toggle_visible"], log
    assert log["mobile_pressed"] == "true", log
    assert w and w[0] >= 380 and w[1] >= 800, log
    assert log["desktop_pressed"] == "false", log
    assert not errs, errs
    page.context.close()


# ---------------------------------------------------------------- reload + spam
def test_f0g_reload_resets_and_spam(browser: Browser, evidence_dir):
    page = _page(browser)
    errs = _console(page)
    _open(page)
    _toggle(page).click()
    expect(_toggle(page)).to_have_attribute("aria-pressed", "true")
    page.reload(wait_until="networkidle")
    page.wait_for_timeout(1500)
    expect(_toggle(page)).to_have_attribute("aria-pressed", "false")
    for _ in range(21):
        _toggle(page).click()
    page.wait_for_timeout(500)
    expect(_toggle(page)).to_have_attribute("aria-pressed", "true")
    _toggle(page).click()
    expect(_toggle(page)).to_have_attribute("aria-pressed", "false")
    _save(evidence_dir, "spam", {"console": errs})
    assert not errs, errs
    page.context.close()


# ---------------------------------------------------------------- keyboard focus trapped in overlay
@pytest.mark.xfail(strict=True, reason="B13: Tab focus leaves expanded chat overlay")
def test_f0g_tab_focus_stays_in_overlay(browser: Browser, evidence_dir):
    page = _page(browser)
    _open(page)
    _toggle(page).click()
    expect(_toggle(page)).to_have_attribute("aria-pressed", "true")
    _toggle(page).focus()
    escaped = []
    for i in range(60):
        page.keyboard.press("Tab")
        info = page.evaluate(
            f"""(() => {{
              const a = document.activeElement; const w = {WRAP_JS};
              if (!a || a === document.body) return null;
              if (w && w.contains(a)) return null;
              const r = a.getBoundingClientRect();
              return {{tag: a.tagName, text: (a.innerText||a.getAttribute('aria-label')||'').slice(0,40),
                       x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width)}};
            }})()"""
        )
        if info:
            escaped.append((i, info))
    _save(evidence_dir, "focus", {"escaped": escaped[:20], "n": len(escaped)})
    if escaped:
        page.screenshot(path=str(evidence_dir / "F0g-break-focus.png"))
    page.context.close()
    assert not escaped, escaped[:5]
