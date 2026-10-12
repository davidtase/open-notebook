"""F0g UI: notebook chat expand / full-screen toggle. Headless chrome.

Read-only on existing notebook (no message sent, no LLM needed).

Run: uv run --with pytest-playwright --with httpx pytest e2e/test_f0g_chat_expand_ui.py -q -s --browser-channel chrome
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import WEB
from playwright.sync_api import Browser, Page, expect

NB = "notebook:xjbd3y66892e47ubv4yn"
SRC = "source:zucgy17nv5bwfw71ouj9"
NB_PATH = f"/notebooks/{NB.replace(':', '%3A')}"
TOGGLE = '[data-testid="chat-expand-toggle"]'
IGNORE_CONSOLE = ("Download the React DevTools", "[Fast Refresh]", "[HMR]")
DESKTOP = {"width": 1440, "height": 900}
MOBILE = {"width": 390, "height": 844}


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


def _new_page(browser: Browser, viewport: dict, scheme: str = "light") -> Page:
    ctx = browser.new_context(viewport=viewport, color_scheme=scheme)
    return ctx.new_page()


def _open(page: Page, path: str = NB_PATH) -> None:
    page.goto(WEB, wait_until="networkidle")  # settle auth state first (B2)
    page.goto(f"{WEB}{path}", wait_until="networkidle")
    page.wait_for_timeout(1500)


def _visible_toggle(page: Page):
    return page.locator(f"{TOGGLE}:visible").first


def _chat_card(page: Page):
    # Card that holds the visible toggle
    return _visible_toggle(page).locator("xpath=ancestor::*[@data-slot='card'][1]")


def _composer(page: Page):
    return page.locator("textarea:visible").first


def _box(loc) -> dict:
    b = loc.bounding_box()
    assert b, "no bounding box"
    return b


def _hit_inside(page: Page, x: float, y: float, sel_js: str) -> bool:
    """elementFromPoint(x, y) lands inside element found by sel_js."""
    return page.evaluate(
        f"""([x, y]) => {{
          const el = document.elementFromPoint(x, y);
          const target = {sel_js};
          return !!(el && target && target.contains(el));
        }}""",
        [x, y],
    )


CHAT_WRAPPER_JS = (
    "document.querySelector('[data-testid=\"chat-expand-toggle\"]')"
    ".closest('.fixed.inset-0')"
)


def _save(evidence_dir: Path, name: str, data) -> None:
    (evidence_dir / f"F0g-{name}.txt").write_text(
        json.dumps(data, indent=2, default=str)
    )


# ---------------------------------------------------------------- 5-8 desktop
def test_f0g_desktop_expand_collapse(browser: Browser, evidence_dir):
    page = _new_page(browser, DESKTOP)
    errs = _console(page)
    _open(page)
    out: dict = {}

    # 5: normal layout
    toggle = _visible_toggle(page)
    expect(toggle).to_have_attribute("aria-label", "Expand chat")
    expect(toggle).to_have_attribute("aria-pressed", "false")
    sources_hdr = page.get_by_text("Sources", exact=True).first
    expect(sources_hdr).to_be_visible()
    src_box = _box(sources_hdr)
    normal = _box(_chat_card(page))
    out["normal_card"] = normal
    page.screenshot(path=str(evidence_dir / "F0g-5-normal.png"))

    # 6: expand
    toggle.click()
    page.wait_for_timeout(400)
    toggle = _visible_toggle(page)
    expect(toggle).to_have_attribute("aria-label", "Exit full screen")
    expect(toggle).to_have_attribute("aria-pressed", "true")
    exp = _box(_chat_card(page))
    out["expanded_card"] = exp
    assert exp["width"] >= 0.95 * DESKTOP["width"] - 48, exp  # minus p-6 padding
    assert exp["height"] >= 0.95 * DESKTOP["height"] - 48, exp
    wrapper = page.evaluate(
        f"(() => {{ const w = {CHAT_WRAPPER_JS}; if (!w) return null;"
        " const r = w.getBoundingClientRect();"
        " return {x: r.x, y: r.y, w: r.width, h: r.height,"
        " bg: getComputedStyle(w).backgroundColor}; })()"
    )
    out["wrapper"] = wrapper
    assert wrapper and wrapper["w"] >= 0.95 * DESKTOP["width"], wrapper
    assert wrapper["h"] >= 0.95 * DESKTOP["height"], wrapper
    # sidebar (x=40) and Sources column header no longer clickable
    sx, sy = src_box["x"] + src_box["width"] / 2, src_box["y"] + src_box["height"] / 2
    assert _hit_inside(page, sx, sy, CHAT_WRAPPER_JS), "sources column still on top"
    assert _hit_inside(page, 40, 300, CHAT_WRAPPER_JS), "sidebar still on top"
    comp = _composer(page)
    expect(comp).to_be_visible()
    comp.fill("draft kept across toggle")
    page.screenshot(path=str(evidence_dir / "F0g-6-expanded.png"))

    # 7: collapse via button
    _visible_toggle(page).click()
    page.wait_for_timeout(400)
    back = _box(_chat_card(page))
    out["collapsed_card"] = back
    assert abs(back["width"] - normal["width"]) <= 5, (normal, back)
    expect(page.get_by_text("Sources", exact=True).first).to_be_visible()
    # 8b: draft text survived (same instance, no remount)
    assert _composer(page).input_value() == "draft kept across toggle"

    # 7b: expand + Escape
    _visible_toggle(page).click()
    page.wait_for_timeout(300)
    expect(_visible_toggle(page)).to_have_attribute("aria-pressed", "true")

    # 8: Sessions dialog above overlay; Esc closes only dialog
    page.get_by_role("button", name="Sessions").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible()
    db = _box(dialog)
    cx, cy = db["x"] + db["width"] / 2, db["y"] + db["height"] / 2
    assert _hit_inside(page, cx, cy, "document.querySelector('[role=\"dialog\"]')"), (
        "dialog hidden behind overlay"
    )
    page.screenshot(path=str(evidence_dir / "F0g-8-dialog.png"))
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    page.wait_for_timeout(300)
    expect(_visible_toggle(page)).to_have_attribute("aria-pressed", "true")

    # Esc (focus on page body) collapses
    _composer(page).focus()
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    expect(_visible_toggle(page)).to_have_attribute("aria-pressed", "false")
    after_esc = _box(_chat_card(page))
    assert abs(after_esc["width"] - normal["width"]) <= 5, (normal, after_esc)
    assert _composer(page).input_value() == "draft kept across toggle"
    # clear draft (not persisted anyway)
    _composer(page).fill("")

    out["console"] = errs
    _save(evidence_dir, "desktop", out)
    assert not errs, errs
    page.context.close()


# ---------------------------------------------------------------- 9 mobile
def test_f0g_mobile_expand(browser: Browser, evidence_dir):
    page = _new_page(browser, MOBILE)
    errs = _console(page)
    _open(page)
    chat_tab = page.get_by_role("tab", name="Chat")
    expect(chat_tab).to_have_attribute("aria-selected", "true")
    toggle = _visible_toggle(page)
    expect(toggle).to_be_visible()
    toggle.click()
    page.wait_for_timeout(400)
    wrapper = page.evaluate(
        f"(() => {{ const w = {CHAT_WRAPPER_JS}; if (!w) return null;"
        " const r = w.getBoundingClientRect();"
        " return {x: r.x, y: r.y, w: r.width, h: r.height}; })()"
    )
    assert wrapper and wrapper["w"] >= 0.95 * MOBILE["width"], wrapper
    assert wrapper["h"] >= 0.95 * MOBILE["height"], wrapper
    tb = _box(chat_tab)
    assert _hit_inside(
        page, tb["x"] + tb["width"] / 2, tb["y"] + tb["height"] / 2, CHAT_WRAPPER_JS
    ), "tabs still on top"
    page.screenshot(path=str(evidence_dir / "F0g-9-mobile-expanded.png"))
    _visible_toggle(page).click()
    page.wait_for_timeout(400)
    expect(page.get_by_role("tab", name="Chat")).to_have_attribute(
        "aria-selected", "true"
    )
    expect(_visible_toggle(page)).to_have_attribute("aria-pressed", "false")
    _save(evidence_dir, "mobile", {"wrapper": wrapper, "console": errs})
    assert not errs, errs
    page.context.close()


# ---------------------------------------------------------------- 10 source chat: no toggle
def test_f0g_source_chat_has_no_toggle(browser: Browser):
    page = _new_page(browser, DESKTOP)
    _open(page, f"/sources/{SRC}")
    expect(page.locator("textarea:visible").first).to_be_visible(timeout=30_000)
    assert page.locator(TOGGLE).count() == 0
    page.context.close()


# ---------------------------------------------------------------- 11 dark theme: opaque overlay
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_f0g_overlay_background_opaque(browser: Browser, scheme, evidence_dir):
    page = _new_page(browser, DESKTOP, scheme)
    _open(page)
    _visible_toggle(page).click()
    page.wait_for_timeout(400)
    info = page.evaluate(
        f"(() => {{ const w = {CHAT_WRAPPER_JS};"
        " return {bg: getComputedStyle(w).backgroundColor,"
        " body: getComputedStyle(document.body).backgroundColor,"
        " dark: document.documentElement.classList.contains('dark')}; })()"
    )
    page.screenshot(path=str(evidence_dir / f"F0g-11-{scheme}.png"))
    assert info["dark"] == (scheme == "dark"), info
    bg = info["bg"]
    assert bg not in ("rgba(0, 0, 0, 0)", "transparent"), info
    # no alpha < 1 (rgba(..., a) / color(... / a))
    assert "/ 0." not in bg and not (bg.startswith("rgba") and bg.endswith(", 0)")), (
        info
    )
    page.context.close()
