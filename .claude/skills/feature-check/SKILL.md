---
name: feature-check
description: Tester checklist of all app features, bug format, e2e runner, evidence rules. Use when verify features or fixes.
---
# Feature check (caveman)

Base: web http://127.0.0.1:3000, api http://127.0.0.1:5055/api (docs /docs).
E2E run: `uv run --with pytest-playwright --with httpx pytest e2e -q --browser-channel chrome`
API recipe: .claude/agents/smoke-e2e.md (read only part need).
Fixture: e2e/fixtures/ tiny (txt ~1 KB, pdf 1-2 page, mp3 ≤10 s, known facts inside). Make if missing.
Async job: poll command status, timeout 5 min (local LLM slow).
Judge AI answer by fixture fact (regex/contains), not vibe. Flaky → run 2x, mark flaky.

## Core (every run)
- C1 stack: all health ok; `/api/models/defaults` = local models
- C2 notebook: create, rename, delete
- C3 source: text, url, pdf, audio → processed + embedded (youtube if net)
- C4 search: vector + text hit fixture fact
- C5 chat: answer has fixture fact + citation; click citation open source
- C6 ask: search + synthesis answer ok
- C7 transformation → insight/note made
- C8 note: create, edit, delete
- C9 podcast short → audio file, duration > 0
- C10 settings/models page load, show local models
- C11 UI: main pages no console error; screenshot each

## Feature (tester add 1 line after GREEN)
- F0 stack+tunnel: C1 + tunnel per AGENTS_SETUP.md (3000+5055, alt 13000) load models page; 3000-only shows "Unable to Connect" — e2e/test_c1_stack.py, e2e/test_c1_ui.py, e2e/test_b1_tunnel.py
- F0b embed: embed svc 16x1100ch < 60 s, threads < 200 under parallel load; Embed Content button "Embedding..." disabled → done toast, alert gone, "Already Embedded"; embed svc down → error toast names exception, button back; real arxiv link (https://arxiv.org/pdf/2608.18711) add via UI → embed → 88 chunks + vector hit — e2e/test_f0b_embed.py, e2e/test_f0b_embed_ui.py (fixture e2e/fixtures/make_tiny_pdf.py). Slow (~15 min total).
- F0b-prio embed svc bounded priority (B6): vector search < 15 s + hit during 88-chunk job; 16-text < max(60 s, 3x alone) under 4x 1-text spam; 2x16-text bounded under 8x spam — e2e/test_b4_b6_verify.py::test_b6_*, e2e/test_b6_break.py (B7/B8 xfail strict). ~10 min.
- F0d status poll: arxiv 2610.00088 link (Dense Summary + embed) from notebook page -> card done by itself <=15 s after process done, no reload; held status poll -> new poll <=20 s, card done; tab hidden 120 s -> polls continue, done on return; 503 storm 55 s -> recovers; Details "Embedded", Insights (1), 24 chunks, embed <=40 s; embed /health threads 32 — e2e/test_f0d_status_poll_ui.py (~10 min). Side B9/B10/B11 xfail strict e2e/test_f0d_side.py.
- F0f chat speed+stream: raw LLM decode >=30 tok/s (got 74.7 short / 58.1 @19k, TTFT 3.4 s), KV >=150k, no "Enforce eager set", only GPU1; `POST /api/chat/execute/stream` (5055 + 3000) many ai_message deltas then complete, "high energy" full-ctx Q1 first <=12 s total <=31 s, Q2 first <=3 s total <=24 s; saved msgs == deltas; cites real id; bogus model_override -> error event, no dangling human; unknown session 404; sync /chat/execute ok; source chat real deltas + context_indicators + complete; disconnect mid-stream -> turn saved once; API responsive during stream; 2 parallel sessions no cross; UI bubble grows, send disabled, reload same; auto-create session (first msg, no session) streams + 2nd msg ok — e2e/test_f0f_chat_stream.py, e2e/test_f0f_chat_stream_ui.py (~3 min). Scratch sessions deleted; user session hzav7xa73fptz8hucpl4 must stay unchanged. B12 xfail strict (switch session mid-stream).
- F0g chat expand: notebook chat header `[data-testid=chat-expand-toggle]` ("Expand chat"/"Exit full screen", aria-pressed) -> fixed overlay fills 1440x900 + 390x844, covers sidebar/sources/tabs; button or Esc restores (width ±5 px); Sessions dialog + model dialog>select + citation modal stay above, Esc peels one layer, chat stays expanded; composer draft + mid-stream answer survive 3 toggles (no shrink, saved human+ai); resize desktop<->mobile keeps state; reload = normal; light+dark opaque bg; source chat no toggle; 14 locales have keys — e2e/test_f0g_chat_expand_ui.py, e2e/test_f0g_break.py (~2 min, 1 scratch session deleted). B13 xfail strict (Tab focus escapes overlay).
- F2 chat search passages: embed /v1/rerank (M mmarco-mMiniLMv2-L12) top idx right <1 s, /health rerank_model, bad input 400/422; `POST /api/search/chunks` bm25/vector/hybrid/auto, scope = notebook ∩ source_ids (no foreign chunks), bad input 400/404/422; eval 50 Q auto(rerank) MRR 0.705 vs vector 0.625, hit1 31 vs 24, auto rerank:false == vector; `/chat/context` "search" -> search_sources, 0 tokens (full 24.9K); stream first event `retrieval` hybrid_rerank 8 chunks, first token ~2 s, prompt ~3.8k tok (full >=24k), follow-up ok, foreign search_sources dropped, search->full->search no stale passages, sync execute ok; rerank 503 -> `vector` + 1 warning; embed down -> `bm25`, no 5xx; M RSS +0.36 GB idle / +0.66 GB steady, GPU same; UI "Search passages" switch only with Full source, ON default, OFF -> ~25K tokens, persists reload, none in source chat — e2e/eval_f2_retrieval.py, e2e/test_f2_break.py, e2e/test_f2_search_toggle_ui.py, e2e/test_f2_fallback.py (E2E_F2_RESTART=1, restarts embed) (~10 min). B14-B17 xfail strict.
- F4 span citations (search mode): stream `retrieval`, `ai_message`>=20, `citations`, `complete`; answer `<quotes>` block, P labels per turn; every verified|fuzzy quote `verbatim == passages[label].content[start:end]` and in source full_text (8 turns 23 quotes, 0.957 verified|fuzzy, lenient compliance 0.875); verify endpoint `POST /api/search/citations/verify` statuses/remap/marker_map `{"1":1,"4":4,"2":2,"9":5}`, 400/422 edges, 8 parallel 50-quote calls /health <1 s; saved msg citations == SSE; T=0 Q1 twice identical; OFF -> legacy `[source:x]`, no citations; "Say hi" -> quotes []; visible TTFT p50 ~= retrieval+3 s (flaky, B28); UI: "Collecting quotes", chips `[n]`, tooltip == verbatim, "Quotes (n)", click -> Content tab callout `<mark>` == verbatim + CSS highlight in view, copy/note `Quotes:` list no P labels, reload keeps chips, 375 px dark no h-scroll; crafted `[Pk]` -> quote chip, `[7]` lenient -> `[2]`, quotes-only open, not_found amber, deleted source chip -> "no longer exists"; 2 sources + Spanish Q verified quotes, chips open right source — e2e/test_f4_citations.py, e2e/test_f4_citations_ui.py, e2e/test_f4_break.py, e2e/test_f4_break_ui.py, e2e/test_f4_crafted_ui.py, e2e/test_f4_multisource.py (scratch notebook, deleted), e2e/test_f4_old_session_ui.py (~15 min); tab switch keeps highlight, glued-space quote readable in tooltip/list/copy (callout exact), fuzzy shows source slice, callout mark == verbatim after U+1D465 chars (code-point offsets) ; highlight survives late load, 7 re-open combos, dialog re-renders (resize, menu, focus, embed refetch), full_text change (quote gone -> note); fuzzy slice snapped to words (<=20 ch/side, bounded on glued text) — e2e/test_f4_fixes_ui.py (scratch notebook, ~3 min). Setup privacy + placeholder legend: e2e/test_b25_setup_private.py.

## Bug format (append .agents/bugs.md)
```
B<n> | <feature id> | sev:high|med|low | open
  repro: steps
  expect: ...
  got: ... (exact error line)
  evidence: .agents/evidence/<file>
```
Status: open → fixed (main session) → verified (tester) | reopen.
