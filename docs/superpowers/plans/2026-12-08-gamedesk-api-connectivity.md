# GameDesk API Connectivity Resilience Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Recover from transient TLS/connect failures before an HTTP request reaches the model service, retain safe transport diagnostics, and support providers that reject the Responses API JSON-format parameter.

**Architecture:** Retry only `httpx.ConnectError`, which is raised during connection establishment, with two short bounded backoffs; do not retry HTTP responses, timeouts, invalid JSON, or decision validation failures. Keep model traces free of API keys, bearer values, URL user-info, and query values while retaining the TLS/socket reason. Expose a persisted `json_mode` boolean, default true, so a provider that rejects `text.format` can be explicitly configured to omit `text` while retaining strict local decision validation.

**Tech Stack:** Python 3.12, httpx, pytest, SQLite model-trace store.

---

## File map

| File | Responsibility |
| --- | --- |
| `game_desktop/planner.py` | Bounded ConnectError retries and credential-safe transport error detail |
| `tests/test_planner.py` | Retry count, success-after-retry, exhaustion, non-connect error and redaction behavior |
| `game_desktop/settings.py`, `game_desktop/server.py`, `config.example.json` | Validated and persisted `json_mode` setting passed to new planner snapshots |
| `game_desktop/static/index.html`, `game_desktop/static/app.js` | Global JSON-format checkbox and settings persistence |
| `tests/test_settings.py`, `tests/test_server.py` | Configuration validation, persistence and planner wiring |
| `README.md` | Explain transient connection retries and remaining proxy/service limits |

## Task 1: Retry transient connection-establishment failures

**Files:** `game_desktop/planner.py`, `tests/test_planner.py`

- [x] **Step 1: Write the failing recovery test.** Use `httpx.MockTransport` with a handler that raises `httpx.ConnectError('[SSL: UNEXPECTED_EOF_WHILE_READING]')` on its first call and returns a valid Responses API decision on the second. Patch `game_desktop.planner.time.sleep` to avoid wall-clock delays, call `decide_with_trace()`, and assert the decision is returned, the handler ran twice, and the trace finishes as `success` with HTTP 200.
- [x] **Step 2: Verify the test fails.** Run `.\.venv\Scripts\python.exe -m pytest tests\test_planner.py::test_connect_error_retries_until_model_response_succeeds -q`; expect `PlannerError` after the first ConnectError.
- [x] **Step 3: Add two bounded retries.** Add a private retry-delay tuple `(0.25, 0.75)` and wrap only `self.client.post(...)` in a loop. Retry only `httpx.ConnectError`; sleep between attempts; propagate the final exception after three total attempts. Keep one model trace per decision and call `finish_trace()` once, after the final response or exhausted failure. Do not retry `ConnectTimeout`, other `TimeoutException`s, HTTP status errors, JSON errors or validation errors.
- [x] **Step 4: Verify success-after-retry and non-retry behavior.** Run the new test plus existing planner HTTP/transport error tests; expect the ConnectError case to recover and HTTP 401/429 and malformed decisions to retain their existing one-attempt behavior.

## Task 2: Preserve useful transport diagnostics without credentials

**Files:** `game_desktop/planner.py`, `tests/test_planner.py`

- [x] **Step 1: Write the failing sanitization test.** Extend `test_model_trace_http_and_transport_errors_keep_safe_diagnostics` with a final `httpx.ConnectError` containing a TLS EOF reason, the configured fake API key, an Authorization bearer value, and a URL containing user-info/query credentials. Assert the final trace error contains the TLS reason but none of those credential strings or query values.
- [x] **Step 2: Verify the test fails.** Run `.\.venv\Scripts\python.exe -m pytest tests\test_planner.py::test_model_trace_transport_error_keeps_detail_without_secrets -q`; expect failure because current trace errors only store the exception class.
- [x] **Step 3: Add a narrow sanitizer.** Build transport diagnostic text from the exception class plus its safe message; replace the configured API key, redact Bearer/Basic values, strip URL user-info and query strings, and cap the resulting detail at 300 characters. Store the sanitized detail only in the model trace's `error`; keep the session-facing `PlannerError` generic.
- [x] **Step 4: Verify diagnostics and the full planner suite.** Run `tests/test_planner.py::test_model_trace_transport_error_keeps_detail_without_secrets` and `.\.venv\Scripts\python.exe -m pytest tests\test_planner.py -q`; require the TLS reason to remain visible while all credential assertions pass.

## Task 3: Configure Responses JSON-format compatibility

**Trigger and evidence:** Authenticated `/v1/models` returned 200 and listed configured `gpt-6-astra`. A minimal Responses request returned 200. The full GameDesk payload returned 400 `upstream_error`; keeping the identical payload and omitting only `text` returned 200. Both `text.format.type=json_object` and `json_schema` returned 400. This isolates a provider output-format compatibility issue separately from the transient TLS failure.

- [x] Add failing planner coverage for `json_mode=False`: omit the `text` field while preserving instructions and all other payload fields; valid JSON still parses, and malformed JSON or invalid decisions still fail. Keep default behavior requesting `json_object` and keep HTTP 400 at one attempt.
- [x] Add validated boolean `json_mode`, default true, to settings, example configuration and server planner construction; reject non-boolean values, persist/read the field and preserve the existing planner-snapshot boundary.
- [x] Add a global JSON-format checkbox with load/save and source behavior consistent with other ordinary settings. Explain that disabling the service output-format option retains local JSON and action validation.
- [x] Run focused planner/settings/server tests and settings UI verification, then set `json_mode=false` for the confirmed incompatible local provider without changing model or credentials.
- [x] Verify the complete authenticated ModelPlanner request, including an image, produces a validated decision. Record the result separately from isolated unit tests.
- [ ] Check the normal runtime after integration and original-service activation.

## Final verification

- [x] Run `.\.venv\Scripts\python.exe -m pytest -q` and `node --check game_desktop\static\app.js`.
- [ ] Inspect `git diff --check` and verify no live model call or API key was used by the tests.
- [ ] Commit the transport fix with the waiting-state implementation and push `main` after confirming the remote commit.

## Execution notes

Tasks 1–3 and automated verification are complete. The planner suite passed 54 tests; settings and server tests passed 116 tests; the full suite passed 327 tests in 53.23 seconds, with one existing Starlette/AnyIO warning. JavaScript syntax passed, and the isolated UI fixture passed 31 checks with no page errors or unexpected requests. Automated tests use fixtures and MockTransport, with no live key or model request. Exact API-key replacement precedes whitespace normalization, and URL user information, query and fragments, including apostrophe-containing URLs, are removed from transport errors before their 300-character limit. A manager integration test confirms two connection failures followed by recovery remain one call and one trace. Separate authenticated text and PNG-image ModelPlanner probes both returned HTTP 200, a successful trace and a locally validated `done` decision with zero actions under `json_mode=false`; the image was 55,598 bytes. These probes establish API request compatibility, not real-game success. Final full-diff review, Git integration/upload, original-service activation and real targets-game verification remain pending and are tracked in `docs/validation.md`.
