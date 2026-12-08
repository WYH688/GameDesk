# GameDesk API Connectivity Resilience Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Recover from transient TLS/connect failures before an HTTP request reaches the model service, retain safe transport diagnostics, and support providers that reject the Responses API JSON-format parameter or fail to apply top-level decision instructions.

**Architecture:** Retry only `httpx.ConnectError`, which is raised during connection establishment, with two short bounded backoffs; do not retry HTTP responses, timeouts, invalid JSON, or decision validation failures. Keep model traces free of API keys, bearer values, URL user-info, and query values while retaining the TLS/socket reason. Expose a persisted `json_mode` boolean, default true, so a provider that rejects `text.format` can be explicitly configured to omit `text` while retaining strict local decision validation. Send the unchanged decision contract in the first `input` message with role `developer`, followed by user task data and the optional image, rather than top-level `instructions`.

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
- [x] Integrate the waiting/connectivity implementation and activate the original service through `start.ps1`; verify health, model configuration and the two original idle sessions.
- [x] Run real targets verification after activation. Two requests returned HTTP 200 but ordinary Chinese instead of JSON, so no actions were executed; remove the temporary sessions and preserve this failed result separately from successful zero-action probes.

## Task 4: Deliver the decision contract as developer input

**Trigger and evidence:** In a controlled live probe, both the existing top-level `instructions` and a strengthened version with a full JSON example still produced ordinary Chinese. Keeping the same model, original prompt, user context and PNG, while moving only the contract to an `input` message with role `developer` and omitting top-level `instructions`, returned valid JSON with outcome `continue` and one click.

- [x] Add request-contract regression coverage for the default and `json_mode=false` payloads; verify the new assertions fail against the existing payload (2 failed).
- [x] Place `SYSTEM_PROMPT` in the first `input` message as `developer`/`input_text`, followed by the existing `user` task data and image. Keep Responses API, model, prompt, strict JSON/Decision/action validation and non-retry behavior unchanged.
- [x] Run the planner suite (56 passed) and full suite (329 passed, one existing Starlette/AnyIO warning, 54.39 seconds).
- [x] Commit and publish the request fix as `ff34248`, fast-forward local main and restart the original service normally; health and model configuration are true and the two original sessions are idle.
- [x] Complete new real targets and waiting/follow-up verification with the developer-message request and phase-aware extraction; record the isolated-service result separately from the controlled probes and production process activation.

The next real response was HTTP 200 with status `completed` and separate `commentary` and `final_answer` messages. The latter contained valid decision JSON; joining both messages made the old parser report `invalid_json`. Task 5 fixed this separate response compatibility issue before the final successful runtime verification.

## Task 5: Select the assistant final response by phase

- [x] Add regressions for commentary plus final JSON, including misleading or aggregated top-level `output_text`, split final content and commentary that itself looks like a valid action decision.
- [x] If any response message has non-null `phase`, extract text only from `role=assistant`, `phase=final_answer` messages; do not fall back to commentary or top-level text. Preserve the prior behavior when all messages omit phase or use `null`, including legacy messages without a role.
- [x] Retain strict errors for missing final output, non-assistant finals, invalid final JSON and invalid final decisions; preserve the raw response in the trace for diagnosis.
- [x] Record the final regression result: 343 full-suite tests passed, including 70 planner tests, with one existing Starlette/AnyIO warning; the latest documentation recheck took 29.96 seconds. Node syntax and diff whitespace checks passed.
- [x] Commit and publish phase extraction as `5a43fdb`; verify remote main resolves to `5a43fdb90f4647227541c36f83b81022d6e5eb61`.
- [x] Run isolated real targets plus waiting/follow-up verification on port 8778 with a fresh database: 3 steps/calls to visible victory, idle waiting, automatic one-call restart from guidance, idle Stop with queued guidance, temporary-session cleanup and production sessions unchanged.
- [x] After explicit restart authorization, restart the original service on port 8777 with `5a43fdb`; verify health, model configuration, Docker, both recovered idle sessions, preserved messages/memory/traces and readable screenshots without adding model calls or game actions.

## Final verification

- [x] Run `.\.venv\Scripts\python.exe -m pytest -q` and `node --check game_desktop\static\app.js`.
- [x] Inspect `git diff --check` and verify no live model call or API key was used by the tests.
- [x] Commit the transport fix with the waiting-state implementation as `4df88e7` and push `main`; confirm the remote commit.
- [x] Publish the follow-up developer-message fix as `ff34248`.
- [x] Finish response phase extraction, isolated runtime verification and final verification documentation.

## Execution notes

Tasks 1–3 were integrated and pushed as `4df88e7`; the original service was activated normally with `json_mode=false`. At that stage, planner passed 54 tests, settings/server passed 116 tests, and the full suite passed 327 tests in 53.23 seconds; integrated main also passed 327 tests in 30.84 seconds. JavaScript syntax passed, and the isolated UI fixture passed 31 checks with no page errors or unexpected requests. Automated tests use fixtures and MockTransport, with no live key or model request. Exact API-key replacement precedes whitespace normalization, and URL user information, query and fragments, including apostrophe-containing URLs, are removed from transport errors before their 300-character limit. A manager integration test confirms two connection failures followed by recovery remain one call and one trace.

Separate authenticated text and PNG-image ModelPlanner probes returned HTTP 200 and validated zero-action `done` decisions, but the first real targets runs returned non-JSON text. The controlled developer-message probe isolated a request-contract compatibility problem. Task 4 is implemented and published as `ff34248`; its planner suite passed 56 tests and full suite passed 329 tests in 54.39 seconds, with one existing Starlette/AnyIO warning. The original service restarted with this fix. The next live response included valid JSON in `final_answer`, but concatenating it with `commentary` exposed a parser compatibility issue. Task 5 is published as `5a43fdb`; the latest full regression passed 343 tests in 29.96 seconds, including 70 planner tests, with the same existing warning.

The final live report passed in 131.65 seconds using a separate service on port 8778 and a fresh database. The model won targets in 3 steps/3 calls; 11 idle samples over 3.16 seconds showed no new activity. Follow-up guidance automatically started a fresh budget, preserved the goal, reached the model and produced one restart click, then returned to waiting at its one-call budget. Stop left subsequent guidance queued; 11 samples over 3.21 seconds showed no new activity. The temporary session was deleted and production sessions were unchanged. This report did not restart the production process. The user subsequently authorized restarting port 8777 with the final parser commit; health, both recovered idle sessions, their messages/memory/traces and screenshots passed separate activation checks without model calls or game actions. Evidence and the earlier failures remain in `docs/validation.md`.
