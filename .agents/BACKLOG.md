# Backlog (orchestrator own). Status: todo / doing / done / blocked
# Line: id | goal | status
#   check: how tester know done

F0 | stack local up: surreal, llm (Gemma 26B, 1 GPU), embed CPU, speech CPU, api, worker, web; models wired | done
  check: C1; user see UI at http://localhost:3000 via tunnel
F0b | user bug: add source via link to PDF → "Embed Content" button does nothing | done
  check: add PDF URL source, click Embed Content, embedding job runs, source shows embedded, search finds it
F0d | user bug: arxiv 2610.00088 embed/process >20 min, too slow. Find where time goes (extract, chunk count, embed CPU), speed up | done
  check: same paper fully processed + embedded in few min; search hits; no GPU OOM for Gemma
F0f | user bug: chat answer too slow per question. Profile where time goes (retrieval, prompt size, Gemma gen, thinking tokens, streaming), cut it. RAG (F2-F4) not built yet | done
  check: typical question first token + total time measured before/after; clear drop; answer still grounded
F0g | user bug: "Chat with Notebook" window not expandable (resize / fullscreen toggle) | done
  check: headless browser: expand control works, chat fills area, collapse restores
# PRIORITY (user order): F0f → F0g → F2 → F3(dropped) → F4 → F13(Haiku switch) → F14 → F15 → F16 → F0e → F0c → F1. Skip F1 baseline gate for RAG items.
F0e | B11 med: delete source mid-job leaves orphan chunks + ghost insights ranking top in vector search; clean 3 old orphans only with user ok. Low: B9 GET bumps updated, B10 PDF link title tmp*.00088 | todo
  check: e2e/test_f0d_side.py B9-B11 xfail markers removed and pass
F0c | embed_server polish: B15 low (search_sources int -> 500), B16 low (no query/rerank input cap), B17 low (retrieval under embed load 6s), B13 low (Tab focus escapes expanded chat, use inert or FocusScope), B12 low (chat panel shows old session while streaming, use-notebook-chat.ts), B7 small callers FIFO, B8 async /health (see bugs.md) | todo
  check: e2e/test_b6_break.py B7+B8 xfail markers removed and pass
F1 | baseline: tester run C1-C11, log bugs, fix until GREEN | todo
  check: C1-C11 GREEN
F2 | hybrid search: BM25 (SurrealDB full-text) + vector, RRF fuse, CPU reranker mmarco-mMiniLMv2 (Qwen3 too slow) wired into chat | done
  check: MRR/hit@1 beat vector-only on 50 Q, r@8 no regress; chat prompt <=8k tok; dead reranker -> vector fallback
F3 | contextual chunk prefix at index time by local Gemma (worker job, cached doc prompt) | dropped (spike: no gain, MRR .695 vs .701, vector MRR -0.044, chat decode 68->40 tok/s during job)
  check: chunks store prefix; search hit rate same or better on golden Q
F4 | span citations (also fix B14: model cites "[source:X, passage N]", stray text in UI): quote-first + chunk ids + fuzzy quote verify + CPU NLI check; chip hover = quote, click = highlight in source/PDF | done
  check: every verified quote found verbatim in source; unverified quotes marked amber; B14 gone (NLI dropped)
F4b | PDF page highlight for citations (needs PDF viewer + page map); F4 highlights text in Content tab only | todo
F5 | concept map per notebook by local Gemma (worker job) → markmap UI, node click → chat about node | todo
  check: map renders, nodes carry source ids, click opens chat with topic
F6 | study tools: briefing, study guide, FAQ, timeline, flashcards + quiz with FSRS — JSON schema, cited | todo
  check: each artifact made from fixture, cites sources, quiz scoring works
F7 | data tables: extract tables across sources, cell → citation, export CSV/XLSX | todo
  check: table from fixture pdf matches values, export opens
F8 | grounded code analysis: chat writes Python on notebook tables, run sandboxed (no docker/KVM → spike: Pyodide vs restricted subprocess), chart + provenance | todo
  check: "chart column X" makes chart with source caption; sandbox no network
F9 | podcast formats deep dive / brief / critique / debate, multi-language, local TTS | todo
  check: each format makes audio, script cites sources
F10 | slides PPTX + slide-video (TTS + ffmpeg) | todo
  check: pptx opens, mp4 plays, slides cite sources
F11 | interactive audio: user interrupt hosts, answer from notebook, resume | todo
  check: question mid-play → spoken grounded answer
F12 | deep research: SearXNG + crawl → candidate sources, user approve before add | todo
  check: query → list of sources, approved ones ingested

F13 | chat engine switch: button Local Gemma / Haiku 5.5 (default local, per-chat, remembered). Haiku via `claude -p --model haiku` CLI on box (subscription login, no key). Haiku turns use same RAG (F2 retrieval, P labels, F4 citations). User OK'd lifting RULES.md no-cloud-AI rule for this opt-in switch only (update RULES.md in item). Show hint: context leaves box | todo
  check: toggle works; Haiku turn grounded with same top-8 passages + citations; CLI missing or not logged in -> clear error + fallback local; default stays local

F14 | RAG v2 query side: Gemma query rewrite (follow-up -> standalone) + multi-query/HyDE, fuse via RRF, before rerank. Spike gate on 50 Q + new hard follow-up set | todo
  check: MRR/hit@1 beat F2 auto on 50 Q; added latency <=1.5 s; off-switch
F15 | RAG v2 context side: small-to-big (neighbour window) + global-question layer. Spike compares 3 candidates on 20 global/multi-source Q + 20 specific Q vs F2 baseline: (a) RAPTOR-style summary tree, (b) LightRAG-style entity/relation graph stored in SurrealDB (native graph, no lightrag pkg unless license+storage fit), (c) per-source summary only. Build only winner; indexing by worker job, must not starve chat | todo
  check: global Q better than F2 by judge rubric (Gemma + fixed answer key), specific Q no regress, index time per source measured, prompt <=8k tok
F16 | RAG v2 agentic: Gemma decides retrieve again / refine query / stop (max 3 hops) for multi-part questions | todo
  check: multi-hop Q set better than single-shot; hop cap; latency budget

F17 | user ask (now, before rest of F4): README update to match this fork (features done, local stack) + adopt way of work / best practices from github.com/davidtase/job-search-template (user chose it; My_resume private). Workflow only: rules layout, hooks, reviewer agents, check scripts, skills shape. No job-search content | done
  check: README claims + commands + links true vs repo; each adopted practice mapped to source file + has a use here; new hooks/scripts run, tested, and GPU hook still blocks; no F4 uncommitted work lost

# Out (1 GPU): image/video gen models together with Gemma. Only time-swap if ever.
