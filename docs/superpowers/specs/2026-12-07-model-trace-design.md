# Model request and reply traces

Date: 2026-12-07

## Problem

GameDesk currently records observations and parsed decisions as activity events, but it does not retain the model request or raw response. If a response cannot be parsed or validated, the activity log only shows a generic error. Users therefore cannot reconstruct what the model saw or why a call failed.

## Goals

- Persist one trace for every model call attempt, including successful, malformed, rejected, and transport-failed calls.
- Preserve the complete model request body and original PNG screenshot so the input can be reviewed later.
- Preserve the raw model response body and a useful parsing, HTTP, or transport failure reason.
- Display traces in the current conversation's Activity panel and make large details load only when opened.
- Keep trace data private to its immutable session and delete it with that session.
- Never persist the API key or `Authorization` header.

## User-approved retention and screenshot scope

The user selected full request and screenshot retention, and selected retaining all traces until the conversation is deleted. This can grow the local SQLite database in proportion to screenshot size and call count. The UI will state the retention behavior. Screenshots and request context may contain sensitive game content; they remain in the local GameDesk database.

## Design

Add a `model_traces` SQLite table keyed by an autoincrement trace ID and owning `session_id`, with creation/completion timestamps, model name, status, endpoint, request JSON, screenshot PNG bytes, HTTP status, raw response text, and a safe parse/transport error summary. Add an index on `(session_id, id DESC)`. Session deletion removes its traces in the same storage transaction as its other session-owned records. No automatic expiry or cross-session reuse is introduced.

The trace stores the exact JSON request body apart from the screenshot data URL, which is stored once as PNG bytes in a separate BLOB column to avoid duplicating a large base64 image in SQLite. The detail API and UI present the JSON request together with the stored screenshot as one request. Persist request content and safe endpoint metadata only; never persist authorization headers or API keys. Redact secret-like endpoint query parameters before retaining an endpoint. Preserve the response body as returned by the model endpoint, including non-2xx response text when available.

Create the trace row before issuing the network request, with a pending status. Finalize it with response status and raw body before parsing the response. Mark HTTP, transport, JSON, and schema-validation failures distinctly and include a concise actionable error, so a process interruption still leaves a visible pending trace and a malformed decision retains the evidence that caused the error. A successful trace links to the normal `decision` event by call order/time; the existing activity event stream remains intact.

Expose session-scoped endpoints to list trace summaries and load one trace's detail and screenshot. Unknown sessions and trace IDs belonging to another session return 404. The Activity panel lists model calls in chronological order; opening a call lazily loads its request JSON, PNG preview, raw response, status, and parse/transport error. Existing observation, decision, and error events remain available alongside the new trace view.

Integrate trace lifecycle at the planner's outbound HTTP boundary, where the actual request and raw response are both available. The session manager supplies the session-scoped persistence callbacks for each invocation. Do not change the configured model, budget, retries, or decision/action semantics. Model traces are diagnostic records and are never added to planner memories or sent into later model prompts.

## Data safety and errors

- Store no request headers, bearer tokens, or API-key values.
- Keep request, screenshot, response, and error data within the owning session.
- Scope all read and image routes by both session ID and trace ID.
- Keep raw activity events and messages unchanged; traces supplement them.
- If persistence fails before a request, fail the call without sending it. If completion persistence fails after the model replied, report a local trace-storage error without exposing credentials; the raw reply may not be recoverable in that exceptional disk-failure case.
- Never call a real model as part of automated verification.

## Verification

Use temporary SQLite databases and mock HTTP transports to verify complete request-body capture, single-copy PNG storage, raw successful and malformed responses, HTTP error bodies, transport failures, and safe error summaries. Verify that the API key does not appear in stored traces or API responses, that trace IDs cannot cross session boundaries, and that deleting one session removes only its traces. Browser fixtures will verify chronological trace listing, lazy detail/image loading, raw request/reply presentation, invalid-response diagnostics, and literal safe rendering. Run focused tests, the full test suite, JavaScript syntax checks, and affected browser checks without making real model calls or changing production credentials.

## Alternatives considered

1. Put full request and response data in the existing `events` table. Rejected because event payloads are capped at 200,000 characters and screenshots commonly exceed that limit.
2. Write one file per trace. Rejected because it creates a second lifecycle and access-control boundary and makes session deletion, backup, and integrity more complex.
3. Use a dedicated SQLite trace table with a separate PNG BLOB. Selected because session ownership and deletion remain within the existing data store while avoiding base64 duplication.
