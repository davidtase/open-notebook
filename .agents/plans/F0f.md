# F0f — chat answer too slow per question

goal: notebook chat shows first words in few s and full answer ≥1.5x faster; same grounded answer.

## Findings (2026-10-12, read-only probes, no DB write)
User session `chat_session:hzav7xa73fptz8hucpl4` (notebook:xjbd3y66892e47ubv4yn "high energy", source:zucgy17nv5bwfw71ouj9 full content):
| turn | api.log provision → save | answer | user sees first word |
|---|---|---|---|
| Q1 "What is this paper about?" | 15:43:14.8 → 15:44:01.8 = **47.0 s** | 2553 ch ≈ 600 tok | at 47 s (no streaming) |
| Q2 "conclusions" | 15:47:34.7 → 15:48:10.4 = **35.6 s** | 2581 ch | at 35.6 s |

Where time goes:
| part | cost | note |
|---|---|---|
| POST /chat/context (build ctx) | 0.13-0.16 s | not problem |
| session/provision/DB | < 0.1 s | not problem |
| retrieval | 0 | notebook chat = no RAG, context stuffed in system prompt (F2-F4 later) |
| prefill | 25k tok @ ~2.8k tok/s ≈ 9 s turn 1; follow-up ~1 s (prefix cache hit 58-65 %) | context first in prompt → cache works |
| thinking | 0 | reasoning_tokens=0 by default (gemma4 template, thinking off unless `enable_thinking`). Not problem |
| **decode** | **~600 tok @ 15-18 tok/s ≈ 33-38 s = 75-80 % of time** | **main problem** |
| **no streaming** | user sees nothing until whole answer done | `/chat/execute` sync JSON; source chat SSE sends whole msg in 1 event (fake stream) |

Raw vLLM probe (scratch probe.py, stream, 300 out tok):
- prompt 35 tok: TTFT 0.87 s, decode 18.0 tok/s
- prompt 5k: TTFT 0.69 s, decode 18.1 tok/s
- prompt 20k: TTFT 3.63 s, decode 18.2 tok/s

Why decode slow: `ops/serve_llm.sh` uses `--enforce-eager` → torch.compile + HIP graphs OFF (llm.log: "Enforce eager set, disabling torch.compile and CUDAGraphs"). Gemma-4-26B-A4B = 4B active MoE; batch-1 decode in eager = Python/kernel-launch bound, not bandwidth bound (MI210 1.6 TB/s, ~8 GB active bf16 → theory >100 tok/s). Also llm.log: "Using default MoE config ... E=128,N=704,device_name=AMD_Instinct_MI210.json not found" (untuned Triton MoE). Attn = TRITON_ATTN (forced by heterogeneous head dim), `_cudagraph_support = ALWAYS` → HIP graphs allowed.
NOTES.md says "Keep --enforce-eager" — no reason recorded (F0 bring-up). Spike decides.

## Plan = 2 parts
A. Faster decode (ops only, no app code): HIP graphs (+ optional tuned MoE config).
B. Real token streaming for notebook chat (+ source chat for free): first words in ~1-10 s whatever decode speed.

## Steps
1. **Spike (executioner, ≤90 min, LLM down few min each try; check no worker job running first: `GET /api/commands/jobs` none running).** Scratch script = probe.py style (stream, `max_tokens 300`, prompts 35 / 5k / 20k tok, + greedy `temperature 0` fixed prompt "Summarize why the sky is blue in 5 bullet points" save text). Record per variant: decode tok/s, TTFT, startup time, `Available KV cache memory` + `GPU KV cache size` + `CUDAGraph memory` from llm.log, `ops/stack.sh gpu`.
   a. baseline (now): eager. Expect 18 tok/s, KV 7.48 GiB / 204,223 tok.
   b. `-cc.mode=none -cc.cudagraph_mode=FULL_DECODE_ONLY` instead of `--enforce-eager` (HIP graphs, no inductor → fast start, low risk on gfx90a).
   c. no `--enforce-eager`, no `-cc` (vLLM default: inductor compile + FULL_AND_PIECEWISE graphs). First start slow (compile, cached under ~/.cache/vllm).
   d. (optional, only if b/c ok, time-box 60 min, LLM stopped = time-swap) tune MoE: `/opt/venv/bin/python /app/vllm/benchmarks/kernels/benchmark_moe.py --model google/gemma-4-26B-A4B-it --tp-size 1 --tune --trust-remote-code --batch-size 1 2 4 8 16 32 64 128 256 512 1024 2048 4096`. `get_model_params` has no Gemma4 branch → scratch wrapper passes E/topk/intermediate/hidden from `config.get_text_config()` (expect E=128, N=704 in name). Output JSON → `ops/moe_configs/`, serve with `VLLM_TUNED_CONFIG_FOLDER=<repo>/ops/moe_configs`. Re-probe best of b/c with it. Keep only if decode +≥10 %.
   Pick: fastest variant where startup ok, greedy text coherent (same facts as baseline), KV cache ≥ 150k tok (≥ 2.3x concurrency @65k). Tie → b (simpler). All fail → keep eager, part B still ships.
   Also spike: (e) `curl -N` SSE through web port 3000 (Next rewrite) on existing source chat endpoint with scratch session → events arrive (not buffered). Delete scratch session after.
   (f) LangGraph `graph.stream(..., stream_mode="messages")` on `open_notebook/graphs/chat.py` graph in scratch script with in-memory checkpointer → >1 `AIMessageChunk` before end (proves Esperanto `to_langchain()` ChatOpenAI streams via callbacks while node calls `model.invoke`).
   Write 1 line result to LOG.md.
2. `ops/env.sh`: add `LLM_COMPILE_ARGS` default = spike winner (e.g. `-cc.mode=none -cc.cudagraph_mode=FULL_DECODE_ONLY`); value `--enforce-eager` = old behavior (1-var fallback). Comment with spike numbers. If 1d kept: `export VLLM_TUNED_CONFIG_FOLDER="${VLLM_TUNED_CONFIG_FOLDER:-$ROOT/ops/moe_configs}"` (repo path; env.sh knows dir via `$(dirname "${BASH_SOURCE[0]}")`).
3. `ops/serve_llm.sh`: replace hard `--enforce-eager` with `$LLM_COMPILE_ARGS` (word-split array). Echo it in start line.
4. `.claude/skills/stack/NOTES.md`: replace "Keep --enforce-eager." with result line (e.g. "HIP graphs FULL_DECODE_ONLY: decode X tok/s (eager 18); fallback LLM_COMPILE_ARGS=--enforce-eager"). `.claude/skills/local-llm/SKILL.md` GPU budget line: new KV GiB if changed.
5. `open_notebook/graphs/chat.py` `call_model_with_messages`: `model.invoke(payload, config=config)` (pass node config so LangGraph stream callbacks surely reach model). Nothing else. Same in `open_notebook/graphs/source_chat.py` line ~192.
6. `open_notebook/utils/graph_utils.py`: new sync `stream_chat_turn(graph, state, config, user_message, on_token: Callable[[str], None]) -> Any`: `for chunk, meta in graph.stream(input=state, config=config, stream_mode="messages")`: if `isinstance(chunk, AIMessageChunk)` and text (use `extract_text_content`) → `on_token(text)`. After loop return `graph.get_state(config).values`. Except → same `discard_unanswered_message` rollback as `invoke_chat_turn`, re-raise. Keep `invoke_chat_turn` (used by `/chat/execute`).
7. `api/routers/chat.py`:
   - extract shared prep from `execute_chat` into `async def _prepare_chat_turn(request) -> (full_session_id, session, state_values, user_message, model_override)` (notebook lookup, get_state, append HumanMessage). `execute_chat` uses it, behavior same.
   - new `POST /chat/execute/stream` (same `ExecuteChatRequest`), returns `StreamingResponse` text/event-stream, headers like source_chat (`Cache-Control: no-cache`, `X-Accel-Buffering: no`). Prep + `session.save()` before stream (404 still HTTP 404). Generator: `loop = asyncio.get_running_loop()`, `q = asyncio.Queue()`, `task = asyncio.create_task(asyncio.to_thread(stream_chat_turn, ..., on_token=lambda t: loop.call_soon_threadsafe(q.put_nowait, t)))`; yield `{"type":"ai_message","content":delta}` per item until task done + queue empty; then `{"type":"complete"}`. Exception → `{"type":"error","message":...}` (same classify as source_chat). Events = same schema as source chat SSE.
   - Client disconnect: thread keeps running to end, checkpoint saved (same as today).
8. `api/routers/source_chat.py` `stream_source_chat_response`: use `stream_chat_turn` with same queue bridge → emit `ai_message` deltas (frontend `use-source-chat.ts` already appends deltas; no FE change). `context_indicators` + `complete` from returned state as now. Put queue bridge in one helper (`api/routers/_chat_shared.py` `async def sse_chat_turn(graph, state, config, user_message) -> AsyncGenerator[dict]`) used by both routers.
9. `frontend/src/lib/utils/sse.ts` (new): `async function readSseEvents(body: ReadableStream<Uint8Array>, onEvent: (e: any) => void)` = buffer/split/`data: ` parse loop now inline in `use-source-chat.ts`. `use-source-chat.ts` uses it (no behavior change).
10. `frontend/src/lib/api/chat.ts`: `sendMessageStream(data)` = fetch `/api/chat/execute/stream` POST with auth token, same as `source-chat.ts sendMessage`. Keep `sendMessage` (sync).
11. `frontend/src/lib/hooks/use-notebook-chat.ts` `sendMessage`: build context (same) → `sendMessageStream` → `readSseEvents`: first `ai_message` adds AI bubble, next append (copy source-chat logic); `error` → throw (existing catch removes temp msgs + toast; also remove partial AI bubble); `complete` → `refetchCurrentSession()` and `setMessages` from server (real ids, cleaned content). `isSending` stays true until complete (input disabled), typing indicator hidden once AI bubble has text (check `ChatColumn`/`ChatPanel` prop used; if indicator keyed only on `isSending`, add `isStreaming && lastMessage.type==='ai'` hide — small).
12. Tests:
   - `tests/test_chat_stream.py` (new): build tiny StateGraph like chat graph with `GenericFakeChatModel` (langchain-core, already dep) + `MemorySaver`; `stream_chat_turn` → on_token called >1 times, joined == final AI content; failing model → user message removed from checkpoint, exception raised. Router: FastAPI TestClient on `/api/chat/execute/stream` with patched graph/provision (follow `tests/test_chat_routers_characterization.py` patterns) → events ai_message×N, complete; unknown session → 404.
   - `frontend/src/lib/utils/sse.test.ts` (new, vitest): chunks split mid-line / mid-JSON → events right order; bad JSON skipped.
   - existing `test_chat_routers_characterization.py` still pass (execute unchanged).
13. Docs: `docs/7-DEVELOPMENT/architecture.md` graphs table: chat.py "streamed as SSE (`/chat/execute/stream`); `/chat/execute` sync kept"; source_chat "token streamed". CHANGELOG `## [Unreleased]` → existing `### Changed`: "Chat answers now stream word by word in notebook and source chat instead of appearing only when complete." No ADR (no structural change; same graph + checkpointer).
14. Restart `ops/stack.sh restart llm api web` (skill `stack`), then `ops/stack.sh wire` not needed (same served name). `uv run ruff check . && uv run ruff format --check . && uv run python -m mypy . && uv run pytest tests/`; in frontend `npm run lint && npm run test && npm run build`.

## Deps
None new. langgraph, langchain-core, langchain-openai, esperanto already in pyproject. `benchmark_moe.py` (vLLM, Apache-2.0) run as tool from `/app/vllm`, not vendored; only its output JSON (data) kept in `ops/moe_configs/` if step 1d wins.

## VRAM / RAM
- GPU1 now 63.4 GB used (vLLM ~63.3 GB: weights ~48 GiB + KV 7.48 GiB + act 0.5 GiB). HIP graphs live inside `LLM_GPU_UTIL 0.92` budget → KV shrinks by graph memory (expect 0.2-1 GiB for capture sizes ≤ 8-16 since `max_num_seqs 8`). Accept if KV ≥ 150k tok. No util change, no new GPU process. GPU0 untouched.
- MoE tune (1d): runs with LLM stopped (time-swap), ~1-3 GB VRAM for minutes, then LLM back.
- Streaming: no extra RAM (queue of small strings per request).
- Inductor (1c only): ~1-2 GB disk cache ~/.cache/vllm/torch_compile_cache, CPU compile at start.

## Checks (tester)
Fixture: notebook:xjbd3y66892e47ubv4yn ("high energy"), source:zucgy17nv5bwfw71ouj9 (insights 1075 tok, full content 24,918 tok). Make own scratch chat sessions, delete after (`DELETE /api/chat/sessions/{id}`). Baseline: Q1 47.0 s / Q2 35.6 s total, first visible word = total; raw decode 18 tok/s.
1. Raw LLM speed: scratch stream probe (`POST http://127.0.0.1:8011/v1/chat/completions`, stream, max_tokens 300, prompt ~35 tok) → decode ≥ 30 tok/s (baseline 18.0). Prompt 20k tok → TTFT ≤ 4 s (baseline 3.6), decode ≥ 30 tok/s.
2. `ops/stack.sh gpu` → only GPU1 grows/used by vLLM, total ≤ 64 GB, GPU0 baseline unchanged. llm.log `GPU KV cache size` ≥ 150,000 tokens. `grep -c "Enforce eager set" .run/llm.log` from new start = 0 (unless fallback chosen, then logged in LOG.md).
3. Stream API: create session (`POST /api/chat/sessions` {notebook_id}), build context (`POST /api/chat/context` with source "full content"), then `curl -N -XPOST http://127.0.0.1:5055/api/chat/execute/stream -d '{session_id, message:"What is this paper about?", context}'` with timestamps per line → ≥ 20 `data: {"type":"ai_message",...}` events spread over time, last `{"type":"complete"}`. First ai_message ≤ 12 s (turn 1, 25k prefill); total ≤ 31 s (≥ 1.5x faster than 47.0 s).
4. Same session follow-up "What are the conclusions of the experiment?" → first ai_message ≤ 3 s, total ≤ 24 s (baseline 35.6 s).
5. Same as 3 via web port: `curl -N -XPOST http://127.0.0.1:3000/api/chat/execute/stream ...` → events arrive incrementally (first event long before complete), not one burst at end.
6. After stream: `GET /api/chat/sessions/{id}` → messages = human, ai, human, ai; ai content == concatenated deltas (after cleaning); no duplicate human message.
7. Grounded: answer to Q1 names paper topic "Scaling Collider Event Generation with Residual-Quantized Tokens" (or same topic) and cites `[source:zucgy17nv5bwfw71ouj9]` or `[insight:...]` id that exists in notebook.
8. Error path: stream with `model_override` = bogus model id → `{"type":"error",...}` event, then `GET` session shows no dangling human message for that turn.
9. Sync endpoint unchanged: `POST /api/chat/execute` same body → 200 JSON messages (old clients).
10. UI (headless browser, http://localhost:3000): open notebook "high energy", ask Q1 → AI bubble text appears and grows before answer done (screenshot at ~5 s and at end differ); after done reload page → same messages. Send button disabled while streaming.
11. Source chat UI/API: `POST /api/sources/source:zucgy17nv5bwfw71ouj9/chat/sessions/{sid}/messages` → many `ai_message` delta events, then `context_indicators`, `complete`; source chat panel shows text growing.
12. `uv run pytest tests/` green incl. new `tests/test_chat_stream.py`; ruff + format + mypy clean; frontend `npm run lint && npm run test && npm run build` green incl. `sse.test.ts`.
13. CHANGELOG has entry under existing `### Changed` in `## [Unreleased]` (no duplicate section).

## Risks
- HIP graphs / inductor on gfx90a + Gemma4 (heterogeneous head dims, TRITON_ATTN) may crash, hang at capture, or give garbage → spike greedy text compare; 1-var fallback `LLM_COMPILE_ARGS=--enforce-eager`. Part B ships anyway.
- Graph memory eats KV → fewer tokens / concurrency; limit via KV ≥ 150k rule (can add `-cc.max_cudagraph_capture_size=8`).
- Inductor compile first start several minutes; stack.sh up timeout may trip → raise wait for llm or pick variant b.
- MoE tuner has no Gemma4 branch → wrapper; tuning long → time-box, optional.
- LangGraph "messages" stream needs model callbacks; if Esperanto/ChatOpenAI does not stream under invoke → fallback in node: `for chunk in model.stream(payload, config=config)` and merge chunks (spike 1f decides).
- Next.js rewrite proxy may buffer SSE → check 5; if buffered, frontend fetch direct to API URL (as config `API_URL`) like other clients, or `compress: false` in next.config. Source chat would share same issue (already "streams" one event, so unnoticed today).
- Partial answer on error/disconnect: UI drops partial bubble; checkpoint saved only on success (rollback same as today).
- First turn with full-content 25k-tok context still ~9 s prefill before first word; real fix = RAG (F2) or prefix warm-up on context change (not in scope; note for backlog).
- `Notebook` object pickled into checkpoint (langgraph warning "Deserializing unregistered type ... Notebook") — not speed, not in scope; mention to orchestrator.
