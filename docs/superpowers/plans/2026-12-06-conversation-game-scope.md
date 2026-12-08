# Conversation Game Scope Implementation Plan

> **For agentic workers:** Use subagent-driven-development, independent specification review then code-quality review, and checkbox tracking. No Git metadata exists; do not initialize Git or create branches/worktrees.

**Goal:** Make every conversation's rules and task memories exclusive to its game.

**Architecture:** Add session-scoped storage and API routes; route all active manager/planner/UI memory access by session ID. Keep old URL memories archived. Continue the approved three-column workbench.

**Tech Stack:** SQLite, Python/FastAPI/Pydantic, static JavaScript/CSS/HTML, pytest and Playwright/Chrome.

## Task 1: Backend storage and ownership

Files: `game_desktop/memory.py`, `manager.py`, `planner.py`, `server.py`; tests `test_memory.py`, `test_manager.py`, `test_planner.py`, `test_server.py`.

- [x] Write failing tests for same-URL sessions with distinct supplied/fetched/model rules and notes, scoped CRUD, reopen/recovery, delete isolation and legacy archive exclusion. Example: create A and B with the same URL, add `Only A` to A, assert it is absent from B details and B planner memories; updating A's memory ID through B returns 404.
- [x] Run `.\.venv\Scripts\python.exe -m pytest tests/test_memory.py tests/test_manager.py tests/test_server.py -q` and observe relevant failures.
- [x] Add `session_memories(id,session_id,kind,content,source,created_at)` with `UNIQUE(session_id,kind,content,source)` and index `(session_id,id DESC)`. Provide `add_session_memory(sid,kind,content,source='user') -> int`, `recall_session(sid,query='',limit=12) -> list[dict]`, `update_session_memory(sid,id,content) -> dict|None` and `delete_session_memory(sid,id) -> bool`. Reuse existing validation/ranking/bounds. Initialize a per-session marker without importing legacy rows; expose a persistent brief notice for legacy sessions when needed. Delete only the target session's scoped records and episodes.
- [x] Route manager creation text, rule fetches, model rules/strategies, episodes and recall through scoped storage. Expose scoped records in session details. Add GET/POST `/api/sessions/{sid}/memory`, PATCH/DELETE `/api/sessions/{sid}/memory/{memory_id}` with session existence checks and existing write protection. Retire old game-memory routes with 410. Preserve planner signatures and all queue/budget/settings behavior. Project past decision knowledge, completed summaries, legacy episode summaries and assistant progress so edited/deleted knowledge cannot return through planner context; retain raw activity records for the UI.
- [x] Run focused tests; independent spec then quality review and fixes until approved.

## Task 2: Explicit game rules and scoped UI

Files: `game_desktop/static/index.html`, `app.js`, `app.css`; `tests/test_rules_ui.py`; `scripts/verify_rules_scope_ui.py`; adapt memory routes in existing `scripts/verify_*.py` only where used. May run alongside Task 1 on disjoint owned files; do not edit its tests/source.

- [x] Write a meaningful fixture browser regression for two sessions at the same URL: separate rule lists, rule creation via POST `{kind:'rules',content}`, edit/delete via scoped memory controls, no deleted-initial-rule resurrection, separate drafts, polling/focus, errors, delayed-save switching, safe text and responsive layout. Observe RED before implementation.
- [x] Add a labeled rule form under “目标与规则” with max 20000 characters, current-dialog scope text, save/error feedback. Use `/api/sessions/${sessionId}/memory` for all memory reads and writes. Render rules only from stored memories. Preserve drafts by session, pending/selection generations and newer edits during save. Change cross-session sharing promises to current-conversation scope; retain existing tab/control IDs.
- [x] Adapt existing browser fixtures and live/memory verification scripts from game-memory routes to session-memory routes, retaining their no-production-settings/model protections. Run Node syntax, new fixture browser verifier and affected settings/memory tests. Diagnose the memory polling verifier networkidle timeout as a held noVNC resource, wait on UI/session/memory readiness instead and verify all 18 checks. Independent spec then quality review and fixes until approved.

## Task 3: Final integration and docs

Files: `README.md`, `docs/architecture.md`, `docs/validation.md`, `scripts/verify_conversation_scope_live.py`, this plan.

- [x] Document one conversation = one game, current-conversation rules/notes/strategy scope, persistence within the same conversation, new session memory routes, retired routes and legacy archival behavior. Preserve exact budget/model/key semantics.
- [x] Run the full `.\.venv\Scripts\python.exe -m pytest -q`, Node syntax and affected browser checks after code stabilizes. Restart the root-owned normal launcher so the live UI uses new backend routes; do not call models or read credentials. Inspect an actual screenshot and health, verify no temporary sessions remain.
- [x] Record observed counts and report paths, complete independent final integration review, and mark this plan complete.
