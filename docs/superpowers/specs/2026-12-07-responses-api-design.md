# GameDesk Responses API migration

Date: 2026-12-07

## Goal

Use the OpenAI Responses API for every GameDesk model decision. The configured API root must be a provider's API root (for example `https://api.example.com/v1`); the planner appends `/responses`. For convenience, a host-only URL such as `https://api.example.com` maps to the standard `/v1/responses` path. A trailing standard `/v1/models` model-list path is normalized back to `/v1`; other custom proxy prefixes are preserved.

## Request contract

- Send `POST {base_url}/responses` with the existing bearer authorization header.
- Send `model`, `instructions` containing the current game-agent system prompt, and an `input` user message containing the serialized game context as `input_text`.
- When vision is enabled and a screenshot exists, add an `input_image` content item with its PNG data URL.
- Request JSON object output using the Responses API `text.format` JSON mode and cap generation with `max_output_tokens`.
- Keep existing context limits, rules, memory projection, decision schema, and game behavior unchanged.

## Response contract and traces

Read `output_text` when the provider returns the standard convenience field. For compatible servers that omit it, collect text from `output` message content items of type `output_text`. If no decision text is present, retain the full raw response and classify it as an invalid decision. Persist HTTP status and sanitized raw response before parsing, preserve current 2xx/3xx handling and error categories, and keep the request/screenshot trace lifecycle unchanged. Never add chat-completions fallback behavior.

## Validation

Use temporary SQLite databases and `httpx.MockTransport`; do not call a real model or read credentials. Verify exact endpoint and Responses request schema, image capture and redaction in the trace, both response-text extraction forms, malformed and invalid decisions, HTTP and transport errors, and all existing manager/server/session isolation tests. Update user-facing API-root guidance and architecture/validation docs.
