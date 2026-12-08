# Responses API Migration Implementation Plan

> **For agentic workers:** Follow the project TDD workflow. Steps use checkbox (`- [ ]`) syntax. This workspace has no Git metadata; do not initialize Git, create branches, or commit.

**Goal:** Migrate GameDesk model decisions from Chat Completions to OpenAI Responses API.

**Architecture:** Keep the planner entry points and trace callbacks. Build a Responses request using `instructions`, `input_text`, optional `input_image`, JSON output format, and output token limits; parse top-level `output_text` or standard output message content. Preserve session trace storage and error classifications.

**Tech Stack:** Python, httpx, Pydantic, pytest.

---

## File map

- `game_desktop/planner.py`: Responses endpoint, request body, and output extraction.
- `tests/test_planner.py`: MockTransport request and response regressions.
- `README.md`, `docs/architecture.md`, `docs/validation.md`: endpoint contract and observed validation.
- `docs/superpowers/specs/2026-12-07-responses-api-design.md`: approved migration contract.

## Task 1: Responses planner request and response parsing

1. Add failing MockTransport tests for `POST {base_url}/responses`, `instructions`, user `input_text`, optional `input_image`, `text.format.type=json_object`, and `max_output_tokens`.
2. Update success and failure mocks to use Responses API output. Cover both the top-level `output_text` convenience field and extraction from `output[].content[]` entries of type `output_text`.
3. Confirm RED, implement the smallest request/parser change, then run planner and manager tests. Keep raw response persistence before parsing, credential redaction, and 3xx HTTP-error behavior intact.

## Task 2: Documentation and integration verification

1. Update API-root guidance to say a host-only URL automatically uses `/v1/responses`, a root ending in `/v1` uses `/v1/responses`, and custom proxy prefixes receive `/responses`; explicitly distinguish it from `/models`.
2. Run the full pytest suite, JavaScript syntax check, Python compilation, and `scripts/verify_model_traces_ui.py`.
3. Record exact results in validation docs. Do not alter API keys, make production model calls, or silently fall back to Chat Completions.
