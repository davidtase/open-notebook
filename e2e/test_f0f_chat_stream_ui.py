"""F0f UI: notebook chat answer streams in the bubble; auto-create session path;
source chat panel streams. Headless chrome.

Run: uv run --with pytest-playwright --with httpx pytest e2e/test_f0f_chat_stream_ui.py -q -s --browser-channel chrome
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import pytest
from conftest import WEB
from playwright.sync_api import Page, expect

NB = "notebook:xjbd3y66892e47ubv4yn"
SRC = "source:zucgy17nv5bwfw71ouj9"
USER_SESSION = "chat_session:hzav7xa73fptz8hucpl4"
FACT = "BLUE HERON-7429"
TINY = (
    "Tester fixture note. The secret project codename is BLUE HERON-7429. "
    "The project started in the town of Quillbridge in 2019 and studies migratory birds."
)
IGNORE_CONSOLE = ("Download the React DevTools", "[Fast Refresh]", "[HMR]")

# rows in chat scroll area: [{"type": "human"|"ai"|"typing", "text": ...}]
ROWS_JS = """
() => {
  const area = document.querySelector('[data-slot="scroll-area-viewport"]') ? null : null;
  const out = [];
  document.querySelectorAll('div.flex.gap-3.justify-end, div.flex.gap-3.justify-start').forEach(r => {
    const bubble = r.querySelector('.rounded-lg.px-4.py-2');
    if (!bubble) return;
    let type = r.classList.contains('justify-end') ? 'human' : 'ai';
    if (type === 'ai' && bubble.querySelector('.animate-spin') && !bubble.innerText.trim()) type = 'typing';
    out.push({type, text: bubble.innerText.trim()});
  });
  return out;
}
"""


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


def _open(page: Page, path: str) -> None:
    page.goto(WEB, wait_until="networkidle")  # settle auth state first (B2)
    page.goto(f"{WEB}{path}", wait_until="networkidle")
    expect(_input(page)).to_be_enabled(timeout=30_000)
    page.wait_for_timeout(1500)


def _input(page: Page):
    return page.get_by_placeholder(re.compile("Ask anything about your sources"))


def _send_btn(page: Page):
    return _input(page).locator("xpath=following-sibling::button[1]")


def _ask_and_sample(page: Page, q: str, timeout: float = 120) -> list[dict]:
    """Type, send, sample chat rows every 200 ms until input enabled again."""
    inp = _input(page)
    inp.fill(q)
    t0 = time.monotonic()
    _send_btn(page).click()
    samples: list[dict] = []
    seen_disabled = False
    while time.monotonic() - t0 < timeout:
        rows = page.evaluate(ROWS_JS)
        disabled = inp.is_disabled()
        btn_disabled = _send_btn(page).is_disabled()
        seen_disabled |= disabled
        samples.append(
            {
                "t": round(time.monotonic() - t0, 2),
                "rows": rows,
                "input_disabled": disabled,
                "btn_disabled": btn_disabled,
            }
        )
        if seen_disabled and not disabled:
            break
        page.wait_for_timeout(200)
    return samples


def _analyze(samples: list[dict], q: str) -> dict:
    ai_lens = []
    flicker = []
    for s in samples:
        rows = s["rows"]
        has_q = any(r["type"] == "human" and r["text"] == q for r in rows)
        if s["input_disabled"] and not has_q:
            flicker.append(s["t"])
        ai = [r for r in rows if r["type"] == "ai"]
        if s["input_disabled"] and ai and rows[-1]["type"] == "ai" and has_q:
            ai_lens.append((s["t"], len(rows[-1]["text"])))
    distinct = sorted({n for _, n in ai_lens})
    # small shrink = markdown re-render (closing ** / citation -> [n]); big = text lost
    shrink = [(a, b) for a, b in zip(ai_lens, ai_lens[1:]) if b[1] < a[1] - 40]
    busy = [s for s in samples if s["input_disabled"]]
    return {
        "n_samples": len(samples),
        "busy_s": round(busy[-1]["t"] - busy[0]["t"], 2) if busy else 0,
        "first_ai_text_s": ai_lens[0][0] if ai_lens else None,
        "ai_len_steps": len(distinct),
        "ai_len_first_last": (ai_lens[0], ai_lens[-1]) if ai_lens else None,
        "question_missing_while_busy_at": flicker[:10],
        "ai_text_shrunk": shrink[:5],
        "btn_enabled_while_busy": [s["t"] for s in busy if not s["btn_disabled"]][:5],
        "final_rows": [(r["type"], r["text"][:80]) for r in samples[-1]["rows"]],
    }


def _save(evidence_dir: Path, name: str, data) -> None:
    (evidence_dir / f"F0f-{name}.txt").write_text(
        json.dumps(data, indent=2, default=str)
    )


# ---------------------------------------------------------------- 10 notebook chat streams (user notebook, scratch session)
def test_f0f_10_notebook_chat_streams(page: Page, api, evidence_dir):
    r = api.post(
        "/api/chat/sessions", json={"notebook_id": NB, "title": "tester-f0f ui"}
    )
    r.raise_for_status()
    sid = r.json()["id"]
    errs = _console(page)
    try:
        _open(page, f"/notebooks/{NB}")
        q = "What is this paper about?"
        samples = _ask_and_sample(page, q)
        page.screenshot(path=str(evidence_dir / "F0f-10-end.png"))
        a = _analyze(samples, q)
        # screenshot mid stream is taken from samples data (text growth)
        msgs = api.get(f"/api/chat/sessions/{sid}").json()["messages"]
        page.reload(wait_until="networkidle")
        page.wait_for_timeout(2500)
        rows_after = page.evaluate(ROWS_JS)
        page.screenshot(path=str(evidence_dir / "F0f-10-reload.png"))
        _save(
            evidence_dir,
            "10-ui",
            {
                "analysis": a,
                "saved": [m["type"] for m in msgs],
                "after_reload": rows_after,
                "console": errs,
            },
        )
        print(json.dumps(a, indent=1, default=str)[:1500])
        assert [m["type"] for m in msgs] == ["human", "ai"], msgs
        assert a["ai_len_steps"] >= 5, a
        assert not a["question_missing_while_busy_at"], a
        assert not a["ai_text_shrunk"], a
        assert not a["btn_enabled_while_busy"], a
        assert [r["type"] for r in rows_after] == ["human", "ai"], rows_after
        assert len(rows_after[1]["text"]) > 100
        assert not errs, errs
    finally:
        api.delete(f"/api/chat/sessions/{sid}")


# ---------------------------------------------------------------- auto-create session path (first message, no session)
@pytest.fixture
def tiny_notebook(api):
    r = api.post(
        "/api/notebooks",
        json={"name": f"f0f-auto-{int(time.time())}", "description": "tester"},
    )
    r.raise_for_status()
    nb = r.json()["id"]
    s = api.post(
        "/api/sources",
        data={
            "type": "text",
            "content": TINY,
            "title": "f0f tiny fact",
            "notebooks": json.dumps([nb]),
            "embed": "false",
            "async_processing": "false",
        },
    )
    assert s.status_code == 200, s.text
    src = s.json()["id"]
    yield nb
    for ses in api.get("/api/chat/sessions", params={"notebook_id": nb}).json():
        api.delete(f"/api/chat/sessions/{ses['id']}")
    api.delete(f"/api/sources/{src}")
    api.delete(f"/api/notebooks/{nb}")


def test_f0f_auto_create_session_first_message(
    page: Page, api, tiny_notebook, evidence_dir
):
    nb = tiny_notebook
    assert api.get("/api/chat/sessions", params={"notebook_id": nb}).json() == []
    errs = _console(page)
    reqs: list[tuple[float, str, str]] = []
    t_start = time.monotonic()
    page.on(
        "request",
        lambda r: reqs.append((round(time.monotonic() - t_start, 2), r.method, r.url))
        if "/api/chat" in r.url
        else None,
    )
    _open(page, f"/notebooks/{nb}")
    q = "What is the secret project codename? Answer briefly and cite the source."
    t_send = time.monotonic() - t_start
    samples = _ask_and_sample(page, q)
    page.screenshot(path=str(evidence_dir / "F0f-auto-end.png"))
    a = _analyze(samples, q)
    sessions = api.get("/api/chat/sessions", params={"notebook_id": nb}).json()
    msgs = (
        api.get(f"/api/chat/sessions/{sessions[0]['id']}").json()["messages"]
        if sessions
        else []
    )
    # GET of the new session fired while stream was running = guard exercised
    gets_during = [
        x
        for x in reqs
        if x[1] == "GET"
        and re.search(r"/api/chat/sessions/chat_session", x[2])
        and x[0] > t_send
    ]
    page.reload(wait_until="networkidle")
    page.wait_for_timeout(2500)
    rows_after = page.evaluate(ROWS_JS)
    _save(
        evidence_dir,
        "auto-create",
        {
            "analysis": a,
            "sessions": sessions,
            "msgs": msgs,
            "chat_reqs": reqs,
            "session_gets_after_send": gets_during,
            "after_reload": rows_after,
            "console": errs,
            "samples_head": samples[:15],
        },
    )
    print(json.dumps(a, indent=1, default=str)[:1500])
    assert len(sessions) == 1, sessions
    assert [m["type"] for m in msgs] == ["human", "ai"], msgs
    assert not a["question_missing_while_busy_at"], a
    assert not a["ai_text_shrunk"], a
    assert a["ai_len_steps"] >= 2, a
    final = a["final_rows"]
    assert [t for t, _ in final] == ["human", "ai"], final
    assert "7429" in msgs[1]["content"], msgs[1]["content"]
    assert [r["type"] for r in rows_after] == ["human", "ai"], rows_after
    assert not errs, errs


# ---------------------------------------------------------------- break: second message right after auto-create (no reload)
def test_f0f_auto_create_then_second_message(
    page: Page, api, tiny_notebook, evidence_dir
):
    nb = tiny_notebook
    errs = _console(page)
    _open(page, f"/notebooks/{nb}")
    q1 = "What is the secret project codename?"
    s1 = _ask_and_sample(page, q1)
    q2 = "In which town did the project start?"
    s2 = _ask_and_sample(page, q2)
    a2 = _analyze(s2, q2)
    sessions = api.get("/api/chat/sessions", params={"notebook_id": nb}).json()
    msgs = api.get(f"/api/chat/sessions/{sessions[0]['id']}").json()["messages"]
    _save(
        evidence_dir,
        "auto-create-2nd",
        {
            "a1": _analyze(s1, q1),
            "a2": a2,
            "sessions": sessions,
            "msgs": msgs,
            "console": errs,
        },
    )
    assert len(sessions) == 1, sessions
    assert [m["type"] for m in msgs] == ["human", "ai", "human", "ai"], msgs
    assert [t for t, _ in a2["final_rows"]] == ["human", "ai", "human", "ai"], a2
    assert not a2["question_missing_while_busy_at"], a2
    assert "quillbridge" in msgs[3]["content"].lower(), msgs[3]["content"]
    assert not errs, errs


# ---------------------------------------------------------------- 11 source chat panel streams
def test_f0f_11_source_chat_panel_streams(page: Page, api, evidence_dir):
    before = {s["id"] for s in api.get(f"/api/sources/{SRC}/chat/sessions").json()}
    errs = _console(page)
    try:
        _open(page, f"/sources/{SRC}")
        q = "In three sentences, what is this source about?"
        samples = _ask_and_sample(page, q)
        a = _analyze(samples, q)
        page.screenshot(path=str(evidence_dir / "F0f-11-source-end.png"))
        _save(evidence_dir, "11-source-ui", {"analysis": a, "console": errs})
        print(json.dumps(a, indent=1, default=str)[:1200])
        assert a["ai_len_steps"] >= 5, a
        assert not a["question_missing_while_busy_at"], a
        assert not a["ai_text_shrunk"], a
        assert [t for t, _ in a["final_rows"]][-2:] == ["human", "ai"], a
        assert not errs, errs
    finally:
        for s in api.get(f"/api/sources/{SRC}/chat/sessions").json():
            if s["id"] not in before:
                api.delete(f"/api/sources/{SRC}/chat/sessions/{s['id']}")


# ---------------------------------------------------------------- break: switch session while answer streams
@pytest.mark.xfail(
    reason="B12: switched session view shows other session's stream until done",
    strict=True,
)
def test_f0f_break_switch_session_mid_stream(
    page: Page, api, tiny_notebook, evidence_dir
):
    """User opens Sessions and picks other session while answer streams.
    Expect: view shows picked session (its own messages), not the streaming one."""
    nb = tiny_notebook
    other = api.post(
        "/api/chat/sessions", json={"notebook_id": nb, "title": "f0f other B"}
    ).json()["id"]
    time.sleep(1.1)
    cur = api.post(
        "/api/chat/sessions", json={"notebook_id": nb, "title": "f0f current A"}
    ).json()["id"]
    errs = _console(page)
    _open(page, f"/notebooks/{nb}")
    q = "Write a 400 word story about the secret project and its codename."
    _input(page).fill(q)
    _send_btn(page).click()
    t0 = time.monotonic()
    # wait first AI text
    while time.monotonic() - t0 < 60:
        rows = page.evaluate(ROWS_JS)
        if rows and rows[-1]["type"] == "ai" and len(rows[-1]["text"]) > 20:
            break
        page.wait_for_timeout(150)
    t_first = time.monotonic() - t0
    page.get_by_role("button", name="Sessions").click()
    page.get_by_text("f0f other B").click()
    t_switch = time.monotonic() - t0
    mid: list[dict] = []
    shot = False
    while time.monotonic() - t0 < 120:
        rows = page.evaluate(ROWS_JS)
        busy = _input(page).is_disabled()
        mid.append(
            {
                "t": round(time.monotonic() - t0, 2),
                "busy": busy,
                "rows": [(r["type"], len(r["text"])) for r in rows],
            }
        )
        if busy and rows and not shot and time.monotonic() - t0 > t_switch + 1.0:
            page.screenshot(path=str(evidence_dir / "F0f-break-switch-mid.png"))
            shot = True
        if not busy and time.monotonic() - t0 > t_switch + 1:
            break
        page.wait_for_timeout(300)
    page.wait_for_timeout(1500)
    end_rows = page.evaluate(ROWS_JS)
    page.screenshot(path=str(evidence_dir / "F0f-break-switch-end.png"))
    ma = api.get(f"/api/chat/sessions/{cur}").json()["messages"]
    mb = api.get(f"/api/chat/sessions/{other}").json()["messages"]
    busy_after_switch = [m for m in mid if m["busy"] and m["t"] > t_switch + 1.0]
    leaked = [m for m in busy_after_switch if m["rows"]]
    _save(
        evidence_dir,
        "break-switch",
        {
            "t_first": t_first,
            "t_switch": t_switch,
            "mid": mid,
            "end_rows": end_rows,
            "A": [m["type"] for m in ma],
            "B": mb,
            "console": errs,
        },
    )
    assert [m["type"] for m in ma] == ["human", "ai"], ma
    assert mb == [], mb
    assert end_rows == [], end_rows  # after stream ends, B view must be empty
    assert not leaked, f"session A stream shown in session B view: {leaked[:3]}"
