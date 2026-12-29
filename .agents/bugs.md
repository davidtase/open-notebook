# Bugs (tester add, main session fix, tester verify). Format: skill feature-check.

B1 | F0 | sev:med | verified
  cause: doc said only 3000 needed; /config auto-detect gives browser <host>:5055 direct. AGENTS_SETUP.md now says forward both 3000 + 5055 (13000 alt keeps 5055).
  repro: AGENTS_SETUP.md:71 says "Only port 3000 is required; the UI proxies `/api` to the backend." Tunnel only `-L 3000:127.0.0.1:3000` (sim: playwright abort all browser req to :5055), open http://localhost:3000/settings/models.
  expect: UI loads data via 3000 only (as doc claims).
  got: "Unable to Connect to API Server". `GET /config` -> `{"apiUrl":"http://127.0.0.1:5055"}` (Host-derived `<host>:5055`, frontend/src/app/config/route.ts auto-detect) -> browser calls :5055 direct, never the /api rewrite. Full tunnel cmd (both -L) works; only the sentence is false.
  fix hint: doc only — drop "Only port 3000 is required…", say both 3000 + 5055 must be forwarded (and 13000 alt still needs 5055 free locally). No app code change.
  evidence: .agents/evidence/B1-config.txt, .agents/evidence/B1-only3000-unable-connect.png; test e2e/test_c1_ui.py::test_f0_b1_tunnel_doc_matches_api_path
  verify 2026-10-11: doc no "Only port 3000"; tunnel cmd + ssh config + 13000 alt all forward 5055. /config Host localhost:3000|13000 -> http://localhost:5055; CORS *. UI: both ports -> models page ok; 5055 blocked -> "Unable to Connect" (as doc warns); 13000->3000 fwd + 5055 -> ok. 2 runs pass. evidence: .agents/evidence/B1-verify-{both-ports,only3000,alt13000}.png; test e2e/test_b1_tunnel.py

B2 | C11 (upstream, not F0) | sev:low | open
  repro: fresh browser (no localStorage), no OPEN_NOTEBOOK_PASSWORD. Open http://127.0.0.1:3000/settings/models directly.
  expect: land on /settings/models.
  got: NAV /settings/models -> /login -> /notebooks. frontend/src/app/(dashboard)/layout.tsx:33 stores sessionStorage `redirectAfterLogin`, but frontend/src/components/auth/LoginForm.tsx:49 (no-auth path) does `router.push('/notebooks')` ignoring it. Second visit (auth-storage set) works.
  evidence: .agents/evidence/B2-deeplink.png; test e2e/test_c1_ui.py::test_b2_fresh_deep_link_models (xfail)

B3 | F0b | sev:med | verified
  cause: page only knew job while open (no job state in GET source), /api/embed always queued new job, embed_source DELETEd chunks before generating. Fix: Source.get_active_embed_command(); vectorize()+/api/embed return active job; GET /api/sources/{id} embed_command_id → UI resumes poll, button "Embedding..." disabled; old chunks deleted only after new inserted (insert fail → old kept).
  repro: source embedded (source:v4e42282fh9zk3gfhxum). Click Embed Content (or POST /api/embed) → job running. Reload page (or leave + come back) while job runs → Details tab.
  expect: page knows embed job running: button "Embedding..." disabled (or alert says in progress); no second job possible.
  got: "Content Not Embedded" alert + "Embed Content" button enabled (job command:twjrqxx0qcq1kxenhb6u status running, source embedded:false embedded_chunks:0). Click again → 2nd embed_source job queued (WORKER_MAX_TASKS=1 → queue blocked ~5 min per dup) = original F0b dup-job symptom, only guarded while page stays open. Also: embed_source DELETEs old chunks first (commands/embedding_commands.py "DELETE source_embedding" before generate) → re-embed of an embedded source makes it unsearchable for whole job (~5 min) and forever if job fails.
  fix hint: frontend: on load, if source.command_id / latest embed job for source is new|running → resume waitForCommand + keep button disabled. API: /api/embed reject (409) or return existing command_id if an embed_source job for item is new|running. Backend (upstream): delete old chunks after new ones generated, not before.
  evidence: .agents/evidence/B3-reload-midjob.png
  verify 2026-10-12: orphan command:ux69krw335flr0u6q3sd status failed ("stale"). UI (copy of HRV text, 88 chunks): dblclick Embed Content -> 1 job; reload / leave+return / 2nd tab -> "Embedding..." disabled, menu item disabled, no "Embed Content"; POST /api/embed mid-job -> same command_id; resumed poll -> "Content embedded" toast, 88 chunks, embed_command_id null. Re-embed HRV (API): embedded_chunks never < 88, vector search hit every sample, new chunk ids disjoint from old, final 88. F0b regression subset 10/10 pass. New issues found: B4 (high), B5 (low), B6 (low).
  evidence: .agents/evidence/B3-verify-{reload,return,tab2,done}.png; tests e2e/test_b3_embed_dedupe.py (b3_1, b3_3), e2e/test_b3_embed_dedupe_ui.py

B4 | F0b (regression from B3 fix) | sev:high | verified
  cause: surreal-commands worker never reclaims 'running' jobs after restart -> dead job counted as active forever. Fix: worker start (commands/worker_startup.py, via `--import-modules commands`) marks embed_source 'running' jobs failed ("Worker restarted while this job was running. Embed again.") before taking jobs; API process skips it (argv check).
  repro: text source, embed off. ops/stack.sh down embed (keeps job retrying). POST /api/embed -> job running. ops/stack.sh restart worker (SIGTERM, = normal restart after code change; also crash/OOM). ops/stack.sh up embed. Wait 90 s. GET job, GET source, POST /api/embed again.
  expect: dead job closed (failed / re-queued) or new embed allowed; source usable.
  got: job command:2hmldghvr6bopyobh7gl stays "running" forever (surreal-commands worker only picks status='new' on start, surreal_commands/core/worker.py:111; never reclaims 'running'). GET /api/sources/{id} embed_command_id = dead id -> UI "Embedding..." disabled forever; re-POST /api/embed returns the dead id ("Source embedding job submitted", command_id command:2hmldghvr6bopyobh7gl) -> no new job. Source can never be embedded from UI/API; cancel endpoint is a stub (api/command_service.py), only manual DB edit escapes. Before fix user could at least click again.
  why high: permanent lockout per source, no user escape, trigger = any worker restart mid-embed (embed job ~5 min, restarts routine).
  fix hint: don't trust 'running' blindly. Options: (a) worker start (or API lifespan) marks embed_source 'running' jobs failed ("worker restarted") since WORKER_MAX_TASKS jobs in flight die with the worker; (b) get_active_embed_command ignores jobs older than a cap (command.created/updated are null in DB -> use result.execution_metadata.started_at or add own timestamp); (c) real cancel endpoint + UI "cancel" when stuck. Test: e2e/test_b3_embed_dedupe.py::test_b3_4_worker_restart_mid_job_unlocks_source (xfail strict -> remove marker when fixed). Tester closed own orphan by UPDATE status failed.
  evidence: .agents/evidence/B4-worker-restart.txt
  verify 2026-10-12: e2e/test_b4_b6_verify.py::test_b4_2 pass (A running + B queued, restart worker -> A failed "Worker restarted while this job was running. Embed again.", B kept -> completed; source A embed_command_id null, UI "Embed Content" enabled, no "Embedding..."; re-embed A new job completed). test_b4_3 pass (API restart leaves running job, job completes). test_b3_4 pass (no xfail). Evidence .agents/evidence/B4-verify.txt, B4-verify-unlocked.png.
  note (not blocking): cleanup only embed_source; other commands (process_source, podcast) left 'running' by dead worker still stay running forever (pre-existing). Assumes one worker process: 2nd worker start would fail live jobs of 1st.

B5 | F0b | sev:low | verified
  cause: check-then-submit not atomic. Fix: Source.submit_embed_job() = per-loop asyncio.Lock around check+submit, used by vectorize() + /api/embed async path; rebuild_embeddings skips sources with active embed job.
  repro: text source, embed svc down (keeps job alive). 8 parallel POST /api/embed {item_id, item_type:"source"} (async_processing false and true both).
  expect: 1 embed_source job, all 8 responses same command_id.
  got: 5/10 runs >1 job, e.g. {command:dqbvgep1gjpuaol9gwdm running, command:hbtvat7eaudiltp9sbko new}; one run >=4 jobs. Check-then-submit not atomic (Source.vectorize + api/routers/embedding.py async path: get_active_embed_command() then submit_command()). UI dblclick ok (1 job) — only parallel clients (2 tabs, scripts). Also rebuild_embeddings path (commands/embedding_commands.py:716) submits embed_source without the check. Impact: duplicate ~5 min job blocks queue (WORKER_MAX_TASKS=1); no data damage.
  fix hint: per-source asyncio.Lock in API process around check+submit (single api process), or unique DB guard; rebuild skip sources with active job.
  evidence: .agents/evidence/B5-parallel-embed-race.txt; test e2e/test_b3_embed_dedupe.py::test_b3_2_parallel_posts_one_job (xfail non-strict)
  verify 2026-10-12: test_b5_2 x3 rounds (12 parallel POST, mixed async false/true, 2 sources) -> 1 job + 1 command_id per source, 3/3 pass. test_b3_2[False,True] (8 parallel, no xfail) 2/2 pass. 5/5 runs clean (was 5/10 dup).

B6 | F0b (embed svc lock) | sev:low | verified
  cause: embed server one plain lock per whole 16-text request. Fix: ops/embed_server.py PriorityLock + micro-batches (EMBED_MICRO_BATCH=4); <=2-text requests jump queue. Measured mid-job search 3.9-9.9 s (was 25-79 s), idle 0.56 s, 88-chunk job 230 s.
  repro: POST /api/embed HRV source (88 chunks). 20 s later time POST /api/search {"query":"heart rate variability egocentric video","type":"vector",...} x3.
  expect: search ~1 s (idle 0.6 s).
  got: 25.5 s, 78.9 s, 56.1 s while job runs; 0.61 s after. ops/embed_server.py global lock -> query embedding waits behind 16-text batch encodes. Same for chat/ask retrieval during any embed job (risk of frontend/http timeouts).
  fix hint: query-priority (small requests jump queue), smaller job batch, or separate lock/thread budget for 1-text requests.
  evidence: .agents/evidence/B6-search-latency-during-embed.txt
  verify 2026-10-12: latency part PASS (test_b6_search_latency_during_embed): idle 0.88/0.61 s, during job 8.5/4.78/5.45/8.3/11.77 s all hit HRV (was 25-79 s), after 0.63/0.7 s, 88-chunk job completed. Evidence .agents/evidence/B6-verify.txt.
  reopen: fix starves big requests. test_b6_small_requests_do_not_starve_big FAIL: `httpx.ReadTimeout: timed out` (e2e/test_b4_b6_verify.py:273, 16-text POST, timeout 300 s) while 4 threads loop 1-text POST /v1/embeddings.
    repro (scratchpad starve.py, same as test): 16 x 1100ch alone 14.2 s; with 1 small-query client 14.2 s ok; with 2 clients TIMEOUT >120 s (small n=800, max 0.40 s); with 4 clients TIMEOUT >120 s.
    cause: ops/embed_server.py PriorityLock.hold: low waits `while self._busy or (not high and self._waiting_high)` -> strict priority; with >=2 concurrent small callers there is always a high waiter, low (job micro-batch) never gets lock. Embed job blocked as long as query traffic continues (2 tabs chat/search, ask fan-out, scripts) -> app embed client timeout -> job retry/fail.
    expect: 16-text request finishes in bounded time (< max(60 s, 3x alone)) under continuous small traffic; small still faster than before fix.
    fix hint: bounded priority — after N (e.g. 2-4) consecutive high grants, give next turn to a waiting low; or FIFO ticket with high allowed to skip at most one low micro-batch; or aging (low waiting > X s becomes high).
  evidence: .agents/evidence/B6-starvation-repro.txt; test e2e/test_b4_b6_verify.py::test_b6_small_requests_do_not_starve_big
  fix round 3: strict priority starved low. PriorityLock now bounded: after EMBED_HIGH_BURST (3) high grants in a row, waiting low slice gets next turn (ops/embed_server.py, ops/env.sh). Executioner run: starve test 16-text alone 14.0 s, under 4x spam 14.9 s (small max 7.7 s); latency test during 8.4/5.2/5.4/7.8/10.6 s all hit, job completed. Both test_b6_* pass.
  verify round 3 2026-10-12: PASS. embed svc pid started 02:11:31 after ops/embed_server.py edit 02:11:26 (env EMBED_HIGH_BURST=3, MICRO_BATCH=4). test_b6_small_requests_do_not_starve_big PASS: 16-text alone 14.0 s, under 4x spam 14.9 s. test_b6_search_latency_during_embed PASS: idle 1.11/0.63 s, during 8.39/5.06/5.52/7.9/10.66 s all hit HRV, after 0.64/0.71 s, job command:pnluqu8ubiv5w8a0i4ds completed, HRV 88 chunks. Break e2e/test_b6_break.py::test_b6_break_two_big_under_spam PASS (2x16-text alone 28.5 s, under 8x spam 33.3/24.8 s). Smoke 24/24 (test_c1_stack, test_f0b_2/2b/2c/7, UI test_f0b_5 + test_f0b_6_8). Side effects split out: B7, B8.
  evidence: .agents/evidence/B6-verify.txt, B6-verify-starvation.txt, B6-break-two-big.txt

B7 | F0b (embed svc lock, side effect of B6 fix) | sev:low | open
  cause: ops/embed_server.py PriorityLock is not FIFO among high (<=2-text) callers. Since round 3, highs must wait during a low turn, so several pile up. Then notify_all + fresh arrivals (which check _may_enter without waiting) race, and one small caller can lose round after round.
  repro: 4 threads loop POST /v1/embeddings {"input":"query heart"}; meanwhile one 48 x 1100ch request (~45 s). Record per-client latency (scratch tail.py = e2e/test_b6_break.py::test_b7_small_callers_fair_during_big).
  expect: each small waits <= ~2 rounds (HIGH_BURST smalls + one 4-text slice ~3.8 s) -> < 10 s; clients served about equally.
  got: 1 client max 3.74 s, 2 clients max 3.86 s (ok). 4 clients: client 3 n=3 waits 8.87/16.04/24.87 s while others n=12-15; rerun client 2 n=5 max 15.21 s. 8 clients + 2 bigs: small p95 23-25 s, max 25-29 s (B6 pre-fix search 25-79 s). Starve test evidence: 4 clients small max 15.23 s = whole 16-text duration.
  why low: needs >=3-4 concurrent query callers during an embed job (single-user app; ask fan-out / multi-tab). Bounded in practice by job length, not starvation forever, but no hard bound.
  fix hint: FIFO ticket for highs (deque of waiter tokens, grant head), and fresh arrivals queue behind existing waiters (no barging when _waiting_* > 0).
  evidence: .agents/evidence/B7-small-unfair.txt, B7-verify.txt; test e2e/test_b6_break.py::test_b7_small_callers_fair_during_big (xfail strict -> remove marker when fixed)

B8 | F0b (embed svc) | sev:low | open
  cause: ops/embed_server.py endpoints are sync `def` -> run in anyio threadpool (default 40). /health and /v1/models share pool with embed calls blocked in PriorityLock.hold -> pool full -> health waits.
  repro: 48 threads loop 1-/2-text POST /v1/embeddings + one 16-text request; time GET /health + GET /v1/models every 2 s.
  expect: health+models < 5 s (ops/stack.sh status uses `curl -sf -m 5`).
  got: first probe 19.65 s (rerun 19.3 s), later 2.3-4.4 s; small p50 10.4 s max 51 s. stack.sh status would show embed HEALTH fail under load.
  why low: 48 concurrent embed clients is unrealistic for single-user app; no data loss.
  fix hint: make /health and /v1/models `async def` (no pool thread), or run encode via own bounded executor / raise anyio limiter.
  evidence: .agents/evidence/B8-verify.txt; test e2e/test_b6_break.py::test_b8_health_answers_under_pool_saturation (xfail strict)

B9 | F0d (side, pre-existing upstream) | sev:low | open
  repro: POST /api/sources link https://arxiv.org/pdf/2610.00088 embed false sync; SELECT updated; GET /api/sources/{id}; SELECT updated.
  expect: plain GET does not change source.updated (list sort by updated stable).
  got: updated 03:51:02.357 -> 03:51:05.314 after one GET. api/routers/sources.py:105 _stamp_source_view `UPDATE $source_id SET last_viewed_at = time::now();` + migrations/1.surrealql:14 `DEFINE FIELD updated ON source ... VALUE time::now()` -> every view rewrites updated. source:ac4isz34prb6ftb9pak3 updated 03:14:41 -> 03:31:06 from one tester GET.
  fix hint: stamp via separate table/relation, or make updated VALUE keep $before.updated when only last_viewed_at changes.
  evidence: .agents/evidence/B9-B10-repro.txt; test e2e/test_f0d_side.py::test_b9_get_source_does_not_bump_updated (xfail strict)

B10 | F0d (side) | sev:low | open
  repro: POST /api/sources type=link url=https://arxiv.org/pdf/2610.00088 (no title).
  expect: title = PDF title or URL basename ("2610.00088").
  got: title 'tmpjzvnm5do.00088' (content-core temp file name); same for user source:ac4isz34prb6ftb9pak3 'tmpzadxwcsk.00088'. Search results show "Dense Summary - tmpzadxwcsk.00088".
  evidence: .agents/evidence/B9-B10-repro.txt; test e2e/test_f0d_side.py::test_b10_pdf_link_title_not_temp_name (xfail strict)

B11 | F0d (side, delete during jobs) | sev:med | open
  repro: POST /api/sources link arxiv 2610.00088, embed true, async, transformations [Dense Summary]. Poll /status until completed (~58 s; embed_source running, embed_insight new). DELETE /api/sources/{id} -> 200. Wait jobs done.
  expect: no source_embedding / source_insight rows for deleted source; jobs cancel or skip deleted source.
  got: jobs all `completed`; `SELECT count() FROM source_embedding WHERE source=source:bvx44v7lr8kacswm849t` -> 24, source_insight 1 (source row gone). Ghost insights rank TOP in vector search: POST /api/search "golden ratio extreme Kerr-Newman black hole" -> top 3 = source_insight:* parent_id None title "Dense Summary - " (sim 0.76/0.75/0.75) above the real source. User likely hits this exactly in F0d case: card "stuck" -> user deletes it.
  fix hint: embed_source/create_insight/embed_insight re-check source exists before writing (and after encode, before insert), drop rows if gone; delete_source also cancels/marks active jobs and deletes chunks/insights after they finish; search filter rows whose source missing.
  note: 3 older 1-chunk orphans (source:ik5kuw2fmesbhwm2sj0k, lyjy18r72ljwkgej32vi, pc0t8cesbj0e3gcqc7ys) not tester rows, left in DB. Tester own orphans deleted.
  evidence: .agents/evidence/B11-delete-midjob-orphans.txt; test e2e/test_f0d_side.py::test_b11_delete_during_jobs_leaves_no_orphans (xfail strict, ~90 s)

B12 | F0f (notebook chat stream) | sev:low | open
  repro: notebook with 2 chat sessions A (current) + B (empty). Send long question in A ("Write a 400 word story ..."). After first AI words show, click Sessions -> pick B.
  expect: chat panel shows B (empty) right away; A answer keeps saving in background.
  got: panel keeps showing A question + A growing answer under B for whole stream (t 2.1 s -> 8.8 s, ai len 256 -> 2166 ch), input stays disabled; B messages appear only after A stream complete. Data ok (A saved human+ai, B empty). Cause: frontend/src/lib/hooks/use-notebook-chat.ts effect `if (currentSession?.messages && !sendingRef.current)` skips B's messages while sendingRef true, and stream callbacks `setMessages` into whatever session is shown. Before F0f (sync) B showed at once during wait. Same class: "New session" in Sessions dialog mid-stream (not tested).
  fix hint: track the streaming session id (ref); only skip effect / apply deltas when currentSessionId === streaming session id; on switch show switched session's messages (and maybe keep input enabled for B).
  evidence: .agents/evidence/F0f-break-switch.txt, .agents/evidence/F0f-break-switch-mid.png; test e2e/test_f0f_chat_stream_ui.py::test_f0f_break_switch_session_mid_stream (xfail strict)

B13 | F0g (chat expand) | sev:low | open
  repro: desktop 1440x900, open notebook:xjbd3y66892e47ubv4yn, click chat expand toggle (chat fills window). Focus toggle, press Tab repeatedly.
  expect: keyboard focus stays inside expanded chat overlay (it covers the page like a modal; nothing behind is visible).
  got: after ~30 Tabs focus leaves overlay into hidden elements behind it: NEXTJS-PORTAL, sidebar BUTTON (x 203), "New" button, "Sources"/"Notebooks"/"Ask and Search"/"Podcasts"/"Models" nav links (x 12). 30 of 60 Tab stops land behind overlay; Enter there acts on invisible controls (e.g. navigates away).
  fix hint: while chatExpanded mark siblings of the overlay `inert` (sidebar + sources/notes columns + notebook header), or focus-trap the wrapper (e.g. Radix FocusScope, already a dep via Dialog). Restore on collapse.
  evidence: .agents/evidence/F0g-break-focus.txt, .agents/evidence/F0g-break-focus.png; test e2e/test_f0g_break.py::test_f0g_tab_focus_stays_in_overlay (xfail strict)

B14 | F2 (chat search passages) | sev:low | verified
  re-verify (tester 2026-12-29): test_f2_break.py::test_b14_search_citation_plain_format pass (4 Q, bad_cites [] each, .agents/evidence/F2-b14-cites.txt); vitest source-references `[source:x, passage 25, 60]` / `#33` 4 pass; UI 8+ live answers, no `passage \d` / `#\d+]` / `[P\d` text (F4-ui-log.txt, F4-brk-*.json).
  verify (tester 2026-10-13): e2e/test_f2_break.py::test_b14_search_citation_plain_format pass (4 Q, 0 bad cites, no xfail); vitest legacy `[source:x, passage 25, 60]` / `[source:x#33]` one chip; old pre-F4 session chat_session:hzav7xa73fptz8hucpl4 renders identical to pre-F4 UI (git HEAD frontend on :3100), e2e/test_f4_old_session_ui.py.
  fix (F4): cause = prompt showed `(passage {order})` per chunk -> model copied it into cites. Passages now `[P1..Pn]` labels (no order/ids), quote-first [n] cites; source-references.tsx swallows legacy `, passage N` / `#N` (old saved msgs). Test e2e/test_f2_break.py::test_b14_search_citation_plain_format no longer xfail.
  repro: POST /api/chat/context {notebook_id: notebook:xjbd3y66892e47ubv4yn, context_config: {sources: {source:zucgy17nv5bwfw71ouj9: "search"}}} -> new session -> POST /api/chat/execute/stream "What are the conclusions of the experiment?" (also "What is this paper about?").
  expect: plan check 6: answer cites `[source:zucgy17nv5bwfw71ouj9]`.
  got: ~half of answers cite `[source:zucgy17nv5bwfw71ouj9, passage 33]`, `[source:zucgy17nv5bwfw71ouj9, passage 25, 60]` only (0 plain cites). UI renders chip + stray text `[1, passage 34]`. Chip still opens source. Cause: prompts/chat/system.jinja passages shown as `(passage {order})` (format_passages) -> model copies label into citation. Full-content mode never does this.
  fix hint: prompt line "cite only as [source:xxx], never add passage numbers" and/or drop "(passage N)" label (or render as plain separator); or make source-references.tsx swallow ", passage N" inside the bracket.
  evidence: .agents/evidence/F2-cite-format.txt, .agents/evidence/F2-cite-passage-render.txt, .agents/evidence/F2-cite-passage-render.png, .agents/evidence/F2-b14-cites.txt; test e2e/test_f2_break.py::test_b14_search_citation_plain_format (xfail strict, 4 Q; model nondeterministic)

B15 | F2 (chat search passages) | sev:low | open
  repro: POST /api/chat/execute/stream {session_id: <scratch>, message: "Hi", context: {sources: [], notes: [], search_sources: 5}}. Same with search_sources: "source:zucgy17nv5bwfw71ouj9" (string).
  expect: 422 (or ignored), never 500.
  got: int -> 500 `{"detail":"Error executing chat: 'int' object is not iterable"}`. String -> 200 but iterated per char (`[str(i) for i in ...]` in _prepare_chat_turn), silently ignored, no retrieval.
  fix hint: api/routers/chat.py _prepare_chat_turn: accept only list[str] for search_sources (else 422 or ignore with warning); maybe a pydantic model for context.
  evidence: .agents/evidence/F2-break-bad-payload.txt; test e2e/test_f2_break.py::test_bad_search_sources_payload (xfail strict)

B16 | F2 (search/chunks + rerank endpoint) | sev:low | open
  repro: POST /api/search/chunks {query: "particle " x 3000 (20k ch), notebook_id: notebook:xjbd3y66892e47ubv4yn, mode: "vector"}. Also POST 127.0.0.1:8002/v1/rerank {query: 100k ch, documents: [100k ch]}.
  expect: query capped/cut (chat already cuts to 300 ch) or 422; embed lock not held long.
  got: search 200 after 14.2 s (timings vector 13775 ms, holds embed CPU lock); rerank 200 after 5.46 s, embed RSS 916 MB -> 5521 MB and stays. No max length on query (api/models.py) or rerank input (ops/embed_server.py).
  fix hint: max_length on SearchChunksRequest.query (e.g. 2000) or cut like _retrieval_query; embed_server /v1/rerank cap query/doc chars + docs count before tokenizing.
  evidence: .agents/evidence/f2/search_chunks_edges.txt, .agents/evidence/F2-b16-long-query.txt; test e2e/test_f2_break.py::test_b16_long_query_bounded (xfail strict)

B17 | F2 (retrieval latency under embed load) | sev:low | open
  repro: 2 parallel loops POST 127.0.0.1:8002/v1/embeddings 16 texts x 1100 ch (= a source embedding). Meanwhile POST /api/search/chunks {query: "What are the conclusions of the experiment?", notebook_id: notebook:xjbd3y66892e47ubv4yn} (chat path auto).
  expect: plan risk: retrieval waits <= 1 embed slice (~2 s) -> TTFT +2 s.
  got: idle p50 1.2 s; loaded p50 6.2 s, max 6.7 s (timings vector ~2900 ms + rerank ~3250 ms: query embed and rerank each wait one slice, sequential). Chat TTFT under embedding ~8 s. Still < full-content prefill, answers fine.
  fix hint: rerank call reuse the same high-priority slot right after vector (one wait), or embed_server lets high-prio rerank preempt between micro-batches; or skip rerank (vector) when lock wait > X.
  evidence: .agents/evidence/F2-rerank-under-embed-load.txt, .agents/evidence/F2-b17-load.txt; test e2e/test_f2_break.py::test_b17_retrieval_under_embed_load (xfail strict)

B18 | F4 (citations verify) | sev:low | verified
  verify (tester 2026-12-29): repro 477-line 20 KB answer -> 200 in 0.13 s, 50 quotes kept, /health max 0.04 s (.agents/evidence/f4/F4-brk-b18-event-loop.json). Harder: 8 parallel calls, each 50 x 360-ch quotes x 20 chunks -> all 200/50 quotes, 7-12 s each, /health max 0.68 s p50 0.25 s (.agents/evidence/f4/verify/B18-parallel.json, e2e/test_f4_break.py::test_b18_parallel_heavy_verify_responsive). Info: loop not frozen, but GIL makes /health p50 7x slower under that load.
  cause: build_citations ran sync on event loop, chunk normalized per quote. Fix: asyncio.to_thread in api/routers/search.py + chat.py; MAX_QUOTES 50; normalize cached per chunk (open_notebook/utils/citations.py).
  repro: POST /api/search/citations/verify {answer: 20 KB `<quotes>` block, 477 fabricated lines `[n] P1 "<30 random ch>"`, chunk_ids: 20 zucg chunks}. Meanwhile GET /health every 0.2 s.
  expect: API stays responsive (/health < 1 s); verify CPU off the event loop.
  got: 200 after 6.89 s (timings_ms verify 6819); /health max 6.76 s (p50 0.037) -> whole API (other users' chat streams, polls) frozen ~7 s per request; 2 parallel requests = ~14 s. Cause: api/routers/search.py verify_citations calls build_citations sync inside async def; same in api/routers/chat.py _attach_citations (`citations = build_citations(content, retrieval.chunks)` on loop; live chat turns 25-50 ms, ok, but a long looping answer scales the same way). normalize_with_map(content) recomputed per quote x per chunk.
  fix hint: `await asyncio.to_thread(build_citations, ...)` in both places; cap quote lines (e.g. 50) before verify; normalize each chunk once per call (cache by chunk id).
  evidence: .agents/evidence/f4/F4-brk-b18-event-loop.json; test e2e/test_f4_break.py::test_b18_verify_does_not_block_api (xfail strict)

B19 | F4 (citations UI) | sev:low | verified
  verify (tester 2026-12-29): live 2/2 runs quotes-only answer (body '') -> quotes list open, 5 items visible (F4-brk-quotes-only.json, e2e/test_f4_break_ui.py); crafted quotes-only answer -> list open, 2 items (e2e/test_f4_crafted_ui.py, .agents/evidence/f4/verify/crafted-ui.json).
  cause: quotes list always closed by default. Fix: CitedAnswer opens QuotesList when body empty and turn done.
  repro: notebook:xjbd3y66892e47ubv4yn, Search passages ON, fresh session, ask "Give me only the exact quotes about the scaling law, nothing else." (also "List three verbatim quotes from the paper about codebook collapse. No commentary.").
  expect: the quotes the user asked for are visible as the answer.
  got: model answers with `<quotes>` block only, empty body (2/2 prompts). Bubble shows only a collapsed "Quotes (5)" toggle, no text (visible_text 'Quotes (5)', list hidden). User sees an empty answer until clicking the toggle.
  fix hint: CitedAnswer: when body is empty (after trim) and quotes exist, render QuotesList open by default (or render quotes as the body).
  evidence: .agents/evidence/f4/F4-brk-quotes-only.png, .agents/evidence/f4/F4-brk-quotes-only.json, .agents/evidence/f4/F4-break-quotes-only.json; test e2e/test_f4_break_ui.py::test_b19_quotes_only_answer_visible (xfail strict)

B20 | F4 (mixed search/full turns) | sev:low | verified
  verify (tester 2026-12-29): live 2/2 runs: raw full-mode answer still holds `[1, 2]` `[3, 4]` (prompt warning does not stop the model) but UI body shows 0 bare markers, copy/note strip too (F4-brk-mixed-mode.json). Crafted legacy answer after quote turn `[1, 2]` gone, legacy source chip kept (crafted-ui.json). Fix = UI strip only.
  cause: model copy [n] style from history. Fix: prompt warning when has_quote_history (graphs/chat.py, system.jinja) + UI stripBareMarkers on later legacy answers.
  repro: fresh session, Search passages ON: "What are the conclusions of the experiment?", then "And what limitations do they mention?"; then switch OFF (full content) and ask "Summarize your previous answer in two sentences."
  expect: full-content answer cites `[source:zucgy17nv5bwfw71ouj9]` (legacy chips) or no cites; no dangling markers.
  got: 5/5 runs answer copies the quote-first style from history: "... codebook collapse [1, 2]. ... [3, 4]." 0 `[source:` cites; no `<quotes>` block, no citations -> legacy path renders bare "[1, 2]" "[3, 4]" text pointing nowhere. (1 search turn + other full-mode follow-ups cite fine, 3/3.) Pre-F4 search answers used [source:x], so history did not teach this.
  fix hint: full-content prompt: repeat "cite as [source:id] only; [n] numbers from earlier answers are not valid here"; or keep markers resolvable by passing prior turn quotes; or legacy renderer strips bare `[n]` when message has no citations and session has quote-first history.
  evidence: .agents/evidence/f4/F4-brk-mixed-mode.png, .agents/evidence/f4/F4-brk-mixed-mode.json, .agents/evidence/f4/F4-break-mixed-mode-summary.json, .agents/evidence/f4/F4-break-mixed-mode.json; test e2e/test_f4_break_ui.py::test_b20_full_mode_after_search_no_bare_markers (xfail strict)

B21 | F4 (citations UI, plan check 9) | sev:low | verified
  verify (tester 2026-12-29): live fidelity Q 2/2 runs model wrote `[n]` (no `[Pk]`), p_labels [] (F4-brk-plabels.json). Crafted body `[P2]. [P1, P2]. [P5]` + code `[0, 1]` -> chips `[1]` `[2][1]`, `[P5]` dropped, no P label text, code kept; chip click mark == verbatim of P2 quote (crafted-ui.json, crafted-answers.png).
  cause: body [Pk] rendered as own chip with P label. Fix: passageQuoteMap -> chip of quote from Pk, else dropped (cited-answer.ts, CitedAnswer.tsx).
  repro: fresh session, Search passages ON, ask "How do they measure physical fidelity?" (T=0, 3/3 runs today; also follow-up "What scaling behaviour do they find?" in same session).
  expect: plan check 9: no `[P\d` text in rendered answers; chips numbered like the "Quotes (n)" list.
  got: model cites passages in body as `[P2][P7]`, `[P3]`, `[P5]` (marker_map {}); UI renders chips labelled "[P2]" "[P7]" "[P3]" "[P5]" "[P6]" -> internal per-turn labels visible, no match to Quotes list [1]..[4]. Rendered text: "...jet-level observables [P2][P7]. ..." Copy/note strips them (ok). API test checks pass because Q1 uses [n].
  fix hint: render `[Pk]` as chip of the first quote whose label is Pk (show its [n]), like the lenient rule; else neutral passage chip (e.g. source icon / "[src]") not the P label. Same in cited-answer.ts streaming path. Maybe prompt: "never write [P..] in the answer body".
  evidence: .agents/evidence/f4/F4-brk-plabels.png, .agents/evidence/f4/F4-brk-plabels.json, .agents/evidence/f4/F4-brk-lenient-0.png; test e2e/test_f4_break_ui.py::test_b21_no_internal_p_labels_rendered (xfail strict)

B22 | F17 (README fork block) | sev:low | verified
  verify (tester 2026-12-29): README.md:71 "Install vLLM with ROCm support first; the bootstrap script only checks that it is there" = ops/bootstrap.sh:13; "fills most of a 64 GB GPU" = LLM_GPU_UTIL 0.92 (ops/env.sh:16). AGENTS_SETUP.md sec 3 still silent on vLLM, README covers it before linking.
  cause: README had no prerequisite. Added vLLM ROCm + GPU size line before the code block.
  repro: read README.md "Run it locally" as new reader on fresh box; run `bash ops/bootstrap.sh`.
  expect: block says what box needs before bootstrap (ROCm + vLLM ROCm build already installed, e.g. vLLM ROCm container), since bootstrap does not install it.
  got: README says `bash ops/bootstrap.sh  # first time: tools, dependencies, .env`; ops/bootstrap.sh:13 only `have vllm || echo "WARN: vllm not on PATH (LLM service will fail)"`. No prerequisite line in README (nor AGENTS_SETUP.md section 3). New reader gets llm service fail after "first time" setup.
  fix hint: one line before the code block: "Needs a ROCm box with vLLM installed (e.g. the rocm/vllm image); bootstrap installs the rest."
  evidence: .agents/evidence/f17/F17-readme-reader.txt

B23 | F17 (README fork block) | sev:low | verified
  verify (tester 2026-12-29): README.md:57 "Everything outside this section is the upstream project's README, including the links above." Clear. check_md_links exit 0.
  cause: wording covered only text below the block. Now "Everything outside this section is upstream".
  repro: read README.md top to "## This fork".
  expect: reader can tell which parts are fork, which upstream.
  got: fork block says "The rest of this README, from "A private, multi-model…" on, is the upstream project's." But header ABOVE the block (README.md:18-53: upstream logo, "Join our Discord server for help", website, "Follow @lfnovo on X", zdoc.app translation links of lfnovo/open-notebook) is upstream too and sends fork users to upstream support/translations. Wording implies only text below is upstream.
  fix hint: say "Everything outside this section is the upstream project's (help and links there are for upstream Open Notebook)", or move fork block above the upstream header.
  evidence: .agents/evidence/f17/F17-readme-reader.txt

B24 | F17 (ops/check_repo.py) | sev:low | verified
  verify (tester 2026-12-29): e2e/test_f17_repo_checks.py 15 passed (test_b24_backlog_status_strict no xfail, both repros exit 1); regex probes: `| done wip`, `| done (x) wip`, `| done ` (trailing space), `|done`, `F5|x|todo` -> bad; `dropped (spike: a, b)` ok; main tree check_repo 8 ok.
  cause: status regex allowed trailing text, item filter needed space before pipe. Both strict now; test in e2e/test_f17_repo_checks.py, xfail removed.
  repro: throwaway copy; BACKLOG F5 line end `| done wip not really` -> check_repo exit 0. Second copy: `F5| concept ... | wip` (no space before pipe) -> exit 0.
  expect: both FAIL "BACKLOG format" (status must be exactly one of todo|doing|done|blocked|dropped, item line with id must be checked).
  got: exit=0 both. check_items regex `\| ({status})\b[^|]*$` lets any text after the status word; item filter `{letter}\d\w* \|` skips `F5|` lines silently (same for bugs.md `B<n>|`).
  fix hint: status `\| ({status})( \(.*\))?$` (keep `dropped (reason)`); item filter `^{letter}\d\w*\s*\|` and FAIL on ids not matching strict form.
  evidence: .agents/evidence/f17/F17-check-repo-neg.txt; test (not in tree yet, see tester report) test_f17_repo_checks.py::test_b24_backlog_status_strict (xfail strict)

B25 | F17 (README -> AGENTS_SETUP.md) | sev:low | verified
  verify (tester 2026-12-29): AGENTS_SETUP.md scp / ssh / ssh-config all `<jump-user>@<jump-host>`, `<port>`, `<user>@<host>`; tracked tree scan for the 5 old values (read from git history at test time, never written) -> 0 hits (.agents/evidence/f17/B25-tracked-hits.json). Was 1 hit: tester's own e2e/test_f17_repo_checks.py regex held old host/user words (also in HEAD) -> tester replaced with e2e/private_tokens.py (values from history). Test e2e/test_b25_setup_private.py. Readability gaps -> B29. History (HEAD, origin) still holds old values (user call, as noted).
  cause: owner's own setup note. User say fix: AGENTS_SETUP.md now <jump-user>@<jump-host>, <port>, <user>@<host>. Old commits still hold real values.
  repro: README fork block points "Setup details, GPU selection and troubleshooting: AGENTS_SETUP.md"; open it.
  expect: same rule as README (plan check 1): no private host or user name; generic `<user>@<host>` like README.
  got: AGENTS_SETUP.md:17,67-68,77-80 hold real jump host + user, SSH port and internal host name (already in HEAD and origin/main, pre-F17). README hides them, linked doc shows them. Section 0 (scp zip to owner host) only fits the owner's box.
  fix hint: user call (own repo). If public: placeholders `<jump>`, `<host>`, `<port>`; keep real values in untracked local note.
  evidence: .agents/evidence/f17/F17-readme-reader.txt

B26 | F4 (source dialog highlight) | sev:low | verified
  verify r3 (tester 2026-12-29): late source load (GET delayed 3 s) -> Content, highlight alive + in view; 7 re-open combos (same/other chip, left on Content/Insights/Details) 7/7 alive, text == verbatim; open dialog re-renders: resize, ... menu open/close, focus/visibility events, embed job + source refetch -> highlight alive; full_text change in open dialog: new header shows, highlight follows quote; quote removed -> doc updated, "could not be located" note, callout kept, no stale highlight. Earlier tab-switch checks still pass. e2e/test_f4_fixes_ui.py (4 pass, no xfail). evidence: .agents/evidence/f4/verify/B26-r3.json, B26-reclick.json, B26-r3-quote-gone.png
  cause 2: MarkdownRenderer makes new component types per render, so any dialog re-render replaced all text nodes and emptied the range (cached source = highlight set before other fetches end). Fix: document element memoized on its text (useMemo in SourceDetailContent.tsx).
  reopen (tester 2026-12-29): tab switch fixed: Insights<->Content 4x + Details->Content, highlight alive, in view, text == verbatim each time (e2e/test_f4_fixes_ui.py::test_f4_fixes_b26_b27_codepoints, crafted test_b26 pass). BUT every chip click after the first in a page load (same chip or other, left on Insights, Content or Details, all 7 combos): Content tab active, callout mark right, document highlight set then its range dies < 250 ms (CSS highlight text '', not in view), document at top, no "could not be located" note. Polled 12x250 ms: [ok, dead, dead, ...]. Looks like the Content document re-renders after the effect (cached source refetch?) while documentRoot/fullText stay same -> effect not re-run.
  evidence: .agents/evidence/f4/verify/B26-reclick.json, .agents/evidence/f4/verify/B26-reclick-second-open.png; test e2e/test_f4_fixes_ui.py::test_b26_reclick_highlight (xfail strict)
  cause: effect ran before tab content remounted, ref null. Fix: document root held in state, effect re-runs on mount (SourceDetailContent.tsx). Same file: callout offsets count code points (math italic chars moved the mark), vitest added.
  repro: notebook chat answer with a verified quote chip -> click chip -> source dialog Content tab: callout + document highlight in view (ok) -> click Insights tab -> click Content tab.
  expect: document highlight back + scrolled to it (or "could not be located" note).
  got: CSS.highlights.has('citation') false, document at top, no note; callout still shown ({"before": true, "after": false, "note": 0}). Highlight effect deps change but range never re-applied after TabsContent remount.
  evidence: .agents/evidence/f4/verify/B26-tab-switch.json, .agents/evidence/f4/verify/B26-after-tab.png, .agents/evidence/f4/verify/crafted-after-tab.png; test e2e/test_f4_crafted_ui.py::test_b26_highlight_survives_tab_switch (xfail strict)

B27 | F4 (citation tooltip text) | sev:low | verified
  verify (tester 2026-12-29): glued source sentence quoted with spaces -> tooltip, Quotes list, copy and saved note show model quote, glued slice absent; callout mark + document highlight = exact glued source (by design). Fuzzy quote (word changed) -> tooltip/list/copy show source slice + "Close match in the source". Exact quote unchanged. Live Q1 tooltip now "We apply discrete ..." (F4-ui-log.txt), callout exact. e2e/test_f4_fixes_ui.py, e2e/test_f4_crafted_ui.py::test_b27 (no xfail) pass. Info: readableQuote compares whitespace only, so tooltip can show model spacing not in source ("the rapist" vs "therapist" class); acceptable, same letters.
  cause: tooltip/list showed verbatim slice, PDF text has no spaces. Fix: readableQuote (cited-answer.ts) shows model quote when only whitespace differs, also copy/note. Callout + highlight keep exact source text.
  repro: Search passages ON, ask "What are the conclusions of the experiment?" -> hover chip [1] (live, every run at T=0); or crafted quote "We apply discrete autoregressive modeling ..." on zucg chunk.
  expect: readable quote in tooltip / callout.
  got: tooltip = "Weapplydiscreteautoregressivemodelingtoconditionalfull-eventsimulation,demonstratinghowresidual-quantized..." (source PDF text has no spaces there; space-insensitive match -> verified, verbatim slice shown). Model quote had spaces. Same glued text in callout `<mark>`. Exact by design, but first chip of the main demo answer is unreadable.
  fix hint: when verbatim differs from model quote only by whitespace, show model quote in tooltip (keep verbatim for offsets/highlight); or user call.
  evidence: .agents/evidence/F4-ui-tooltip.png, .agents/evidence/f4/verify/B27-glued-tooltip.json, .agents/evidence/f4/verify/B27-glued-tooltip.png; test e2e/test_f4_crafted_ui.py::test_b27_tooltip_readable_for_glued_source_text (xfail strict)

B28 | F4 (plan check 8 latency) | sev:low | open
  repro: uv run --with pytest-playwright --with httpx pytest e2e/test_f4_citations.py -k 6_7_8_11 (4 English Q, fresh sessions), 3 runs.
  expect: visible TTFT p50 <= retrieval p50 + 3 s.
  got: run1 4.71 > 4.50 FAIL; run2 4.15 <= 4.28; run3 4.18 <= 4.36. Flaky, margin 0.1-0.2 s. Q1 alone 6.75 s visible (5 quotes before body). citations lag p95 0.05 s ok.
  fix hint: info for main session: gate too tight for 4-5 quote blocks, or shorter quotes in prompt; user call.
  evidence: .agents/evidence/f4/verify/checks-6-7-8-11-run1.json, -run2.json, -run3.json

B29 | F17 (AGENTS_SETUP.md placeholders) | sev:low | verified
  verify (tester 2026-12-29): sec 0 points to sec 4 legend; sec 4 explains <user>/<host>/<port> (container SSH) and <jump-user>/<jump-host>, "No jump host: drop -J ... (and ProxyJump)"; browser side now `localhost:5055`, `<host>` one meaning. Commands unchanged, still placeholders; B25 scan 0 hits. e2e/test_b25_setup_private.py 4 pass (B29 no xfail).
  cause: placeholders without legend. Fix: AGENTS_SETUP.md sec 4 explains each, -J optional, browser side = localhost:5055.
  repro: read AGENTS_SETUP.md sec 0 + 4 as new reader.
  expect: placeholders explained once (what is <jump-host>, <host>, <port>; -J only if a jump host is needed), one meaning per placeholder.
  got: no legend for `<jump-user>@<jump-host>`, `<port>`, `<user>@<host>`; nothing says -J is optional (README uses no -J); sec 4 line 71 uses `<host>:5055` for the browser side while `<host>` = SSH target in the commands above.
  fix hint: 1 line under each block: "`<host>`/`<port>`: the machine running the container and its SSH port; `<jump-user>@<jump-host>`: your bastion, drop `-J ...` if none". Line 71 -> `localhost:5055`.
  evidence: AGENTS_SETUP.md:17,67-68,71,77-80; test e2e/test_b25_setup_private.py::test_b29_placeholders_explained (xfail strict)

B30 | F4 (fuzzy quote slice) | sev:low | verified
  verify (tester 2026-12-29): repro now "The reactor was commissioned in the town of Velmora in 2019 by engineer Ada Quint." (whole words + "."). verbatim == content[start:end] in all cases (4 crafted, 8 live turns 27 quotes 0 bad). Glued PDF text: growth capped, no run-over: zucg glued chunk fuzzy quotes grew +2/+10 and +16/+10 chars into glued neighbours ("Weapply...full-eventsimulation", "demonstratinghow...ofparticle"), i.e. up to 20 unquoted chars per side get highlighted there; cut >20 into a glued run -> no snap (direct _snap_to_words probe). Info for user, not a blocker. e2e/test_f4_fixes_ui.py::test_b30_fuzzy_slice_word_boundaries, ::test_b30_snap_bounded_on_glued_text pass.
  cause: rapidfuzz alignment window = quote length, cuts words. Fix: _snap_to_words in citations.py (max 20 chars, + end mark).
  repro: text source "... The reactor was commissioned in the town of Velmora in 2019 by engineer Ada Quint." -> POST /api/search/citations/verify quote `[3] P1 "The reactor was opened in the town of Velmora in 2019 by the engineer Ada Quint."`.
  expect: fuzzy verbatim = whole source words ("The reactor was commissioned ... Ada Quint.").
  got: status fuzzy, verbatim "e reactor was commissioned in the town of Velmora in 2019 by engineer Ada Quint" (starts mid-word, drops "Th" and "."). Shown in tooltip, Quotes list, copy/note ("Close match") and callout mark. Real source text, looks broken.
  fix hint: snap fuzzy [start,end] out to word boundaries (and trailing punctuation) before slicing.
  evidence: .agents/evidence/f4/verify/fixes-b26-b27-cp.json; test e2e/test_f4_fixes_ui.py::test_b30_fuzzy_slice_word_boundaries (xfail strict)
