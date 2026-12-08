# Model request and reply traces Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking. This workspace has no Git metadata; do not initialize Git or create branches/worktrees.

**Goal:** Save each conversation's complete model request, screenshot, raw reply and failure details, and make them reviewable from GameDesk's Activity panel.

**Architecture:** Store session-owned trace metadata and request/reply text in SQLite, with the PNG screenshot stored once as a BLOB. The planner writes a pending record before sending a request and finalizes it with the raw response before parsing; the Activity panel loads summaries first and fetches a selected trace and screenshot on demand. Never store Authorization headers or API-key values, and delete traces with their owning session.

**Tech Stack:** Python, SQLite, FastAPI, Pydantic, vanilla JavaScript/CSS/HTML, pytest and Playwright/Chrome.

---

## File map

- `game_desktop/memory.py`: trace table, session-scoped persistence, listing, detail lookup and cascade deletion.
- `game_desktop/planner.py`: capture the exact safe model request, screenshot bytes, raw HTTP response and categorized parse/transport failures without changing `decide()` callers.
- `game_desktop/manager.py`: connect a planner invocation to the owning session's trace writer.
- `game_desktop/server.py`: session-owned summary/detail/screenshot endpoints with 404 ownership checks.
- `game_desktop/static/index.html`, `app.js`, `app.css`: model-call cards in the existing Activity tab; lazily render request, screenshot, raw response and failure details.
- `tests/test_memory.py`, `tests/test_planner.py`, `tests/test_manager.py`, `tests/test_server.py`: persistence, transport/parser, manager integration and route tests.
- `scripts/verify_model_traces_ui.py`: all-API-intercepted browser fixture for list, lazy detail, screenshot, errors and safe rendering.
- `README.md`, `docs/architecture.md`, `docs/validation.md`: explain trace retention, local screenshot storage, credentials exclusion, review UI and observed verification.

## Task 1: Session trace storage and API

**Files:** `game_desktop/memory.py`, `game_desktop/server.py`; tests `tests/test_memory.py`, `tests/test_server.py`.

- [x] **Step 1: Write failing storage tests.** Add tests proving that `add_model_trace(session_id, model, endpoint, request_json, screenshot_png)` creates a pending record; `finish_model_trace(session_id, trace_id, status, http_status, response_body, error)` persists final fields; list returns summaries without screenshot/response; detail returns the owning request and PNG; a second session cannot read or finish the trace; deleting one session removes only its traces.
- [x] **Step 2: Run the storage tests and observe the expected failure.** Run `\.\.venv\Scripts\python.exe -m pytest tests/test_memory.py -k model_trace -q`. It must fail because the trace methods/table do not yet exist.
- [x] **Step 3: Implement the trace schema and store methods.** Add `model_traces(id,session_id,model,endpoint,status,request_json,screenshot_png,http_status,response_body,error,created_at,completed_at)` with `(session_id,id DESC)` index. Parse stored `request_json` to structured JSON on detail reads, return `screenshot_png` as bytes only from detail lookup, keep response/screenshot out of list summaries, and delete rows in `delete_session()`'s existing transaction.
- [x] **Step 4: Add failing API ownership tests.** Create two sessions through `TestClient`, insert a trace for the first, and assert the first can list/read its details/image while the second session and unknown session/trace pairs receive 404. Assert list/detail JSON contains no screenshot bytes or Authorization data; verify screenshot route responds with `image/png`.
- [x] **Step 5: Implement the routes.** Add `GET /api/sessions/{sid}/traces`, `GET /api/sessions/{sid}/traces/{trace_id}`, and `GET /api/sessions/{sid}/traces/{trace_id}/screenshot`. Resolve each trace through both `sid` and `trace_id`; return summary rows for the list and exclude `screenshot_png` from JSON detail.
- [x] **Step 6: Verify storage and route tests.** Run `\.\.venv\Scripts\python.exe -m pytest tests/test_memory.py tests/test_server.py -q`; all tests must pass, including the existing session deletion and control-token regressions.
- [x] **Step 7: Independent spec review, then code-quality review.** Resolve findings before marking the task complete.

## Task 2: Capture planner requests and replies

**Files:** `game_desktop/planner.py`, `game_desktop/manager.py`; tests `tests/test_planner.py`, `tests/test_manager.py`.

- [x] **Step 1: Write failing planner tests.** Use `httpx.MockTransport` and a temporary `MemoryStore` to verify a valid call saves its request JSON, exact decoded PNG bytes, raw response, HTTP status and `success` state. Add parameterized malformed-JSON and schema-invalid replies and assert the raw reply plus `invalid_json` or `invalid_decision` error is retained. Add HTTP-error and transport-error cases and assert their response/error details are retained. Assert neither request JSON nor stored endpoint contains the API key or Authorization header.
- [x] **Step 2: Run planner trace tests and observe the expected failure.** Run `\.\.venv\Scripts\python.exe -m pytest tests/test_planner.py -k trace -q`; it must fail because trace callbacks are not implemented.
- [x] **Step 3: Implement `ModelPlanner.decide_with_trace(...)` while preserving `decide(...)`.** Build the normal request body once. Before `client.post`, pass model, redacted endpoint, request JSON with a clear separate-screenshot marker, and decoded PNG bytes to a `trace_started` callback that returns a trace ID. Do not include HTTP headers in the saved record. Persist response status/body before JSON or Pydantic parsing, then finalize as `success`, `invalid_json`, `invalid_decision`, `http_error`, or `network_error`. Keep parse diagnostics concise and omit Pydantic input values.
- [x] **Step 4: Write a failing manager integration test.** Use a trace-capable fake planner that invokes the start/finish callbacks, run one session, and assert its trace is stored under that session; confirm a normal fake planner without the optional traced method continues to work unchanged.
- [x] **Step 5: Connect manager callbacks.** In `_run`, when the planner implements `decide_with_trace`, supply callbacks to `MemoryStore.add_model_trace` and `MemoryStore.finish_model_trace` scoped to `e.data['id']`; otherwise preserve the existing `decide(...)` path. Do not add trace records to memories or subsequent planner context.
- [x] **Step 6: Verify planner and manager tests.** Run `\.\.venv\Scripts\python.exe -m pytest tests/test_planner.py tests/test_manager.py -q`; all tests must pass with the existing queue, cancellation, budget and planner snapshot behavior intact.
- [x] **Step 7: Independent spec review, then code-quality review.** Resolve findings before marking the task complete.

## Task 3: Activity trace review UI

**Files:** `game_desktop/static/index.html`, `game_desktop/static/app.js`, `game_desktop/static/app.css`; create `scripts/verify_model_traces_ui.py`.

- [x] **Step 1: Write an intercepted browser verifier first.** Extend a new Playwright fixture with one session, two trace summaries (one success and one invalid response), a lazy detail response and a PNG response. Assert summaries appear chronologically; no detail or screenshot request happens before opening a trace; opening one loads the matching request, image, raw response, status and parser error; markup-like response text renders literally; switching sessions ignores stale detail replies; all `/api/**` writes are blocked and page errors/unexpected requests remain empty.
- [x] **Step 2: Run the new verifier and observe the expected failure.** Run `\.\.venv\Scripts\python.exe scripts/verify_model_traces_ui.py`; it must fail because the Activity panel has no trace controls.
- [x] **Step 3: Add trace review markup to the Activity tab.** Preserve the existing event list and tab IDs. Add a trace-list container, a selected-detail region, and a short retention note stating traces and screenshots remain locally until the conversation is deleted.
- [x] **Step 4: Implement session-safe, lazy trace loading.** Load only small summaries for the selected session when its Activity tab is active; fetch detail and screenshot only when a card is opened. Use the existing selection/detail generations to ignore stale replies. Render user/model text with `textContent` or the existing escaping helper, and display screenshots via the session-scoped PNG route.
- [x] **Step 5: Style trace cards and request/reply blocks.** Match the existing GameDesk palette and responsive Activity panel; constrain long JSON/raw responses to readable scroll areas and images to panel width.
- [x] **Step 6: Verify the browser fixture and syntax.** Run `\.\.venv\Scripts\python.exe scripts/verify_model_traces_ui.py`, then `node --check game_desktop\static\app.js`; require all fixture checks, zero page errors, and zero unexpected API calls.
- [x] **Step 7: Independent spec review, then code-quality review.** Resolve findings before marking the task complete.

## Task 4: Documentation and final integration

**Files:** `README.md`, `docs/architecture.md`, `docs/validation.md`, this plan.

- [x] **Step 1: Document the Activity workflow and retention.** Explain where to open requests, screenshots, raw replies and parser errors; state traces are stored locally, scoped to one conversation, retained until deletion, and never contain API keys.
- [x] **Step 2: Run the full test and syntax suite.** Run `\.\.venv\Scripts\python.exe -m pytest -q` and `node --check game_desktop\static\app.js`; record exact counts and warnings.
- [x] **Step 3: Run the intercepted trace browser verifier.** Run `\.\.venv\Scripts\python.exe scripts/verify_model_traces_ui.py` and record its report path. No real model calls or credential changes are allowed.
- [x] **Step 4: Inspect API and UI outputs.** Verify via temporary test data that a trace response has no Authorization/API key, request and screenshot are viewable, raw invalid reply is visible, foreign trace IDs return 404, and deleting the session removes all its traces. Check the responsive Activity UI at desktop and mobile widths.
- [x] **Step 5: Complete independent final integration review.** Compare implementation and evidence against `docs/superpowers/specs/2026-12-07-model-trace-design.md`; fix any gaps and rerun affected verification.
- [x] **Step 6: Mark completed plan steps and report results.** Do not commit or initialize Git in this workspace.
