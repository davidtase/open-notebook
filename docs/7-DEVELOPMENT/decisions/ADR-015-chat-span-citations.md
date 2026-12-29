# ADR-015: Chat answers on searched passages quote their sources (P labels, quote-first, best-effort verify)

- **Status**: Accepted
- **Date**: 2026-10
- **Related**: `open_notebook/utils/citations.py`, `open_notebook/utils/retrieval.py` (`label_passages`, `format_passages`), `prompts/chat/system.jinja`, `POST /api/search/citations/verify`, [ADR-014](ADR-014-chat-hybrid-retrieval.md)

## Context

With ADR-014, notebook chat answers from ~8 retrieved passages per turn. Citations stayed at source level (`[source:x]`): the user could open the paper but not see which sentence supported a claim. The prompt also showed each passage as `(passage 33) …`, and the model copied that into its citations (`[source:x, passage 33]`, B14), leaving stray text in the UI.

The goal: every claim points at a short quote that really is in the source, shown on hover and highlighted in the document on click, with a local model (Gemma 26B on vLLM).

## Decision

1. **Per-turn passage labels.** `label_passages(chunks)` gives this turn's passages short labels `P1..Pn` (sources in rank order of their best chunk, document order inside). `format_passages` renders `## Title [source:x]` then `[P1]` + the chunk text verbatim — no chunk ids or orders in the prompt. The same function maps labels back to chunks after the turn.
2. **Quote-first answer format** (only when `state["retrieved"]` is set): the model first writes
   ```
   <quotes>
   [1] P3 "exact words from passage P3"
   </quotes>
   ```
   then the answer, citing quotes as `[n]`. Prompt text in `prompts/chat/system.jinja` (`# ANSWER FORMAT`). Full-content mode, source chat and Ask keep `[source:x]`.
3. **Temperature 0.0 for search turns** (`OPEN_NOTEBOOK_CHAT_SEARCH_TEMPERATURE`; empty = provider default), passed through `provision_langchain_model(..., temperature=)`.
4. **Best-effort quote verification** after the turn (`build_citations`, CPU, < 1 ms): normalize (NFKC, quotes/dashes, soft hyphens, line-break hyphenation, whitespace, case) → exact substring → exact with whitespace dropped (PDF text often loses spaces between words) → `rapidfuzz` partial alignment ≥ `OPEN_NOTEBOOK_CITATION_FUZZY_MIN` (85) → `fuzzy`. Not in the cited passage → searched in the turn's other passages (`remapped`). Each match stores `verbatim` = the exact slice `content[start:end]` of the chunk, so hover text is always real source text. Unmatched quotes are kept and marked (`not_found`, `unknown_passage`), never hidden.
5. **Lenient body markers** (server `resolve_markers`, mirrored in `frontend/src/lib/utils/cited-answer.ts`): `[k]` → quote `n = k`; else the first quote whose ref is label `Pk` (the model wrote the label number); else unresolved and dropped from the rendering. `[P3]` in the body becomes the chip of the quote taken from passage P3, or is dropped when there is none; P labels are never shown.
6. **Storage without migration**: `MessageCitations` (quotes, cited passages copied by label, `marker_map`, `unresolved_markers`) is saved on the AI message as `additional_kwargs["citations"]` via `chat_graph.update_state` (same message id; content unchanged, so history keeps the raw answer). The stream sends a `citations` event before `complete`; `GET /chat/sessions/{id}` returns `citations` per message. Any failure → warning, no citations, chat unaffected.
7. **UI**: chips `[n]`, tooltip = verbatim (+ "Close match" / "Quote not found"), "Quotes (n)" list, click → source dialog with a "Cited passage" callout and the quote highlighted (CSS Custom Highlight API) and scrolled to in the document. While the quotes block streams the UI shows "Collecting quotes (n)".

## Evidence (local spikes, source zucg, 8 questions + 2 follow-ups)

| Run | Format | strict compliance | lenient compliance | verified (≥90) | verified (≥85) | visible TTFT p50 |
|---|---|---|---|---|---|---|
| Spike 1, T=1.0 | quote-first, ids `source:x#order` | 0.80 | — | 0.78 (0.81 remap) | — | 2.0 s |
| Spike 1, T=1.0 | inline quotes | 0.75 | — | 0.72 | — | 0.5 s |
| Re-spike, T=0.3 | quote-first, P labels | 0.70 | 1.00 | 0.756 | 0.829 | 1.8 s |
| Re-spike, T=0.0 | quote-first, P labels | 0.70 | **1.00** | **0.81** | **0.857** | 1.2 s |

Strict compliance = every body marker is a quote number. All re-spike misses were the model writing the label number as marker (`[7]` for P7) or citing `[P7]` in the body; the lenient rule resolves all of them (`.agents/plans/F4-spike/rescore3.py`). wrong-chunk matches at 85: 0. After shipping, with space-insensitive matching, 8 live turns: 27 quotes, 0.89 verified/fuzzy, lenient compliance 1.00, B14 symptoms 0.

## Rejected

- **Chunk ids as passage ids** (`source:x#33`): the model wrote the order as a marker (`[24][28]`) and leaked ids into the body (B14).
- **Inline quotes** (quote next to each sentence): lower compliance and verification, longer answers.
- **NLI check of each sentence** (claim supported by the quote?): on CPU, 48 pairs at 512 tokens took p95 7-18 s (DeBERTa-v3 xsmall/base, mDeBERTa); at 256 tokens xsmall was 3 s with 0.825 balanced accuracy. Too slow and too weak; no GPU room next to the chat model.
- **JSON-schema answers**: no token streaming of the answer.
- **Rewriting the stored answer** (strip the block): history must keep what the model wrote; metadata sits beside it.
- **Strict marker parsing only**: 0.70 compliance.

## Consequences

- The visible answer starts after the quotes block (~1-4 s at 74 tok/s); the UI shows "Collecting quotes".
- T=0 makes answers deterministic: "ask again" gives the same answer (raise the env to vary).
- History grows ~200-300 tokens per turn (the block). Labels are per turn; old answers stay renderable from their stored passage copies even after a re-embed changes chunk ids.
- The lenient rule can map `[k]` to the wrong quote when the model meant quote k but quote k is missing; the chip still shows real text from the same passage.
- Providers that ignore the format answer without a block: legacy rendering, `quotes: []`.
- Math/table quotes in PDF text may stay `not_found` (shown amber).
