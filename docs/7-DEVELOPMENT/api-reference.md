# API Reference

Everything the UI does goes through the REST API, so anything you can do in the app you can also script.

**The live OpenAPI schema is the reference.** The running API serves it, generated from the code, so it is always current:

- Swagger UI: `http://localhost:5055/docs` (try requests in the browser)
- ReDoc: `http://localhost:5055/redoc`
- Raw schema: `http://localhost:5055/openapi.json` (for client generators)

This page covers what the schema doesn't tell you: the prefix, auth, async jobs, streaming and errors. It deliberately doesn't list every endpoint.

## Base URL and prefix

All application endpoints are under **`/api`** (every router is mounted with `prefix="/api"` in `api/main.py`). The API listens on port 5055.

- Direct: `http://localhost:5055/api/notebooks`
- Through the frontend: the Next.js server proxies `/api/*` to the API, so `http://localhost:3000/api/notebooks` (or port 8502 in the Docker image) works too.

Outside `/api`: `GET /health` returns `{"status": "healthy"}`, and `GET /` returns a short status message.

## Authentication

If `OPEN_NOTEBOOK_PASSWORD` (or `OPEN_NOTEBOOK_PASSWORD_FILE`) is set, every request needs:

```
Authorization: Bearer <password>
```

```bash
curl http://localhost:5055/api/notebooks -H "Authorization: Bearer $OPEN_NOTEBOOK_PASSWORD"
```

- If no password is set, auth is disabled and all requests pass.
- These paths never need auth: `/`, `/health`, `/docs`, `/redoc`, `/openapi.json`, `/api/auth/status`, `/api/config`. `OPTIONS` (CORS preflight) requests also pass.
- A missing, malformed or wrong header returns `401`.
- Non-ASCII passwords are supported; send them UTF-8 encoded.

This is a single shared password (`api/auth.py`), not user accounts. See [security.md](security.md).

## Resource map

Use `/docs` for request and response shapes. This map shows where things are:

| Area | Paths |
|---|---|
| Notebooks | `/api/notebooks`, `/api/notebooks/{id}/sources/{source_id}` (link/unlink), `/api/recently-viewed` |
| Sources | `/api/sources` (multipart create with optional file upload), `/api/sources/json`, `/api/sources/{id}/status`, `/api/sources/{id}/retry`, `/api/sources/{id}/insights`, `/api/sources/{id}/download` |
| Notes, insights | `/api/notes`, `/api/insights/{id}`, `/api/insights/{id}/save-as-note` |
| Chat | `/api/chat/sessions`, `/api/chat/execute` (sync), `/api/chat/execute/stream` (SSE), `/api/chat/context`; source chat under `/api/sources/{id}/chat/sessions` |
| Search and Ask | `/api/search`, `/api/search/chunks` (passages), `/api/search/citations/verify`, `/api/search/ask` (streaming), `/api/search/ask/simple` |
| Transformations | `/api/transformations`, `/api/transformations/execute`, `/api/transformations/default-prompt` |
| Models and providers | `/api/models`, `/api/models/defaults`, `/api/models/sync`, `/api/models/auto-assign`, `/api/providers` |
| Credentials | `/api/credentials`, `/api/credentials/{id}/test`, `/api/credentials/{id}/discover`, `/api/credentials/{id}/register-models`, `/api/credentials/migrate-*` |
| Podcasts | `/api/podcasts/generate`, `/api/podcasts/episodes`, `/api/episode-profiles`, `/api/speaker-profiles` |
| Background jobs | `/api/commands/jobs`, `/api/commands/jobs/{job_id}` |
| Embeddings | `/api/embed`, `/api/embeddings/rebuild` |
| Settings and config | `/api/settings`, `/api/config`, `/api/capabilities`, `/api/languages`, `/api/auth/status` |

## Async operations

Source processing, embedding and podcast generation run on the background worker (see [architecture.md](architecture.md#background-jobs)). The endpoint that starts them returns right away with a record and/or a job id:

- Creating a source with `async_processing=true` (the UI does this) saves it, submits a `process_source` job and returns at once; poll `GET /api/sources/{id}/status` until it is `completed` or `failed`. Without it (the default), the request waits until processing finishes.
- `POST /api/podcasts/generate` returns a job id; poll `GET /api/podcasts/jobs/{job_id}` or list `GET /api/podcasts/episodes`.
- Any job: `GET /api/commands/jobs/{job_id}`.

If the worker isn't running, jobs stay queued.

## Streaming

`POST /api/search/ask` and the source-chat message endpoint return Server-Sent Events (`text/event-stream`). Each event is a `data: {json}` line with a `type` field. For Ask, the types are `strategy`, `answer`, `final_answer`, `complete` and `error`.

```bash
curl -N http://localhost:5055/api/search/ask \
  -H "Authorization: Bearer $OPEN_NOTEBOOK_PASSWORD" \
  -H "Content-Type: application/json" \
  -d '{"question": "What are the main findings?", "strategy_model": "model:...", "answer_model": "model:...", "final_answer_model": "model:..."}'
```

Check `/docs` for the exact request fields.

Notebook chat (`POST /api/chat/execute/stream`) sends `ai_message` deltas, then `complete` or `error`. When the request context has `search_sources`, the first event is `retrieval`: `{"type": "retrieval", "mode_used": "hybrid_rerank" | "vector" | "bm25" | "none", "chunks": [{"id", "source_id", "order", "score"}], "timings_ms": {...}}`, plus `"fallback": "full content"` when nothing was found and the sources' full text was used instead. After the last `ai_message` of a turn with retrieved passages comes `citations`: `{"type": "citations", "message_id", "version", "quotes": [{"n", "label", "ref", "source_id", "chunk_id", "order", "quote", "verbatim", "start", "end", "score", "status", "remapped"}], "passages": {"P3": {"label", "chunk_id", "source_id", "source_title", "order", "content"}}, "marker_map": {"7": 2}, "unresolved_markers": [9], "body_offset", "timings_ms"}` ([ADR-015](decisions/ADR-015-chat-span-citations.md)). `status` is `verified` | `fuzzy` | `not_found` | `unknown_passage`; `verbatim == passages[label].content[start:end]`; `marker_map` maps each `[k]` in the answer body to a quote number. The same object is saved on the message: `GET /api/chat/sessions/{id}` and `/api/chat/execute` return `citations` per message (`null` for human messages and answers without passages). Clients should ignore event types they don't know.

## Chat context and passage search

`POST /api/chat/context` takes a status per source: `"not in context"`, `"insights"`, `"full content"` or `"search"`. A `"search"` source with embedded chunks is returned under `context.search_sources` (ids only, no text, not counted in `token_count`); one without chunks falls back to `"full content"`. Send that context to `/api/chat/execute/stream` and the API retrieves the passages most relevant to each question from those sources (only sources linked to the session's notebook) and adds them to the system prompt ([ADR-014](decisions/ADR-014-chat-hybrid-retrieval.md)).

`POST /api/search/chunks` exposes the same retrieval:

```bash
curl http://localhost:5055/api/search/chunks \
  -H "Content-Type: application/json" \
  -d '{"query": "what are the conclusions", "notebook_id": "notebook:...", "mode": "auto", "limit": 8}'
```

`notebook_id` and/or `source_ids` set the scope (one is required; both = intersection). `mode`: `auto` (the chat path: vector + BM25 candidates reranked when a reranker is configured, otherwise vector), `vector`, `bm25` or `hybrid` (RRF; reranked only with `"rerank": true`). `"rerank": false` turns the reranker off for `auto`. `limit` 1-50 (default 8), `candidates` 1-100 (default 20). Response: `{"results": [{"id", "source_id", "source_title", "order", "content", "score", "ranks"}], "timings_ms", "mode_used"}`. Empty query or no scope → 400.

`POST /api/search/citations/verify` runs the chat citation check on a given answer, without a model call (for tests and evaluation): `{"answer": "<quotes>\n[1] P1 \"...\"\n</quotes>\nBody [1].", "chunk_ids": ["source_embedding:..."]}` (answer ≤ 20,000 chars, 1-20 chunk ids, labelled `P1..Pn` in the given order). Returns the `MessageCitations` object above. Empty answer or no chunk found → 400.

## Errors

Errors return JSON with a `detail` message. Domain errors map to status codes in `api/main.py`:

| Status | Meaning (exception) |
|---|---|
| 400 | Invalid input (`InvalidInputError`) |
| 401 | Missing or wrong password, or a provider rejected the API key (`AuthenticationError`) |
| 404 | Record not found (`NotFoundError`) |
| 413 | Request body over `OPEN_NOTEBOOK_MAX_UPLOAD_SIZE_MB` (default 100) |
| 415 | Unsupported file type (`UnsupportedTypeException`) |
| 422 | Request validation failed, or a model or provider isn't configured (`ConfigurationError`) |
| 429 | Provider rate limit (`RateLimitError`) |
| 502 | Provider unreachable or failed (`NetworkError`, `ExternalServiceError`) |
| 500 | Anything else, including database failures (`DatabaseOperationError`; see [ADR-013](decisions/ADR-013-objectmodel-get-error-contract.md)) |

## Credential encryption migration

After upgrading to 1.15 or later, existing stored API keys can be rewritten into the new encryption format with one call (there is no UI button):

```bash
curl -X POST http://localhost:5055/api/credentials/migrate-encryption \
  -H "Authorization: Bearer $OPEN_NOTEBOOK_PASSWORD"
```

It is idempotent and only rewrites a key it can decrypt. **Back up the database first:** versions before 1.15 can't read the new format. Details: [credentials.md](credentials.md#migration-paths) and [ADR-009](decisions/ADR-009-pbkdf2-credential-encryption.md).
