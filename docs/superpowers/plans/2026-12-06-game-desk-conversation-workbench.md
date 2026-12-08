# Game Desk Conversation Workbench Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Turn Game Desk into a game-first, per-session conversation workbench with queued natural-language guidance and secure global game/model settings.

**Architecture:** Keep the existing FastAPI and static HTML/CSS/JavaScript application. Add persistent per-session messages to SQLite, pass queued guidance into the session manager’s validated planner cycle, persist per-session budgets, and add a settings store that preserves environment-variable precedence and DPAPI-protected API keys. The UI presents a left session list, a large central game desktop, and a right message stream with retained context/activity views.

**Tech Stack:** Python 3.12, FastAPI, Pydantic 2, SQLite, static JavaScript/CSS/HTML, Windows PowerShell DPAPI, pytest, optional Playwright smoke checks.

---

## File map

| File | Responsibility |
| --- | --- |
| `game_desktop/memory.py` | SQLite message table, message queue transactions, per-session deletion |
| `game_desktop/schemas.py` | `RunBudget`, session creation budget, message request validation |
| `game_desktop/manager.py` | Per-run planner snapshots, message claim/resolve, per-session budget persistence |
| `game_desktop/planner.py` | Pass bounded conversation context to the model without changing action validation |
| `game_desktop/settings.py` | Settings validation, public settings view, atomic JSON persistence, DPAPI protector |
| `game_desktop/server.py` | Message and settings APIs, effective configuration, planner refresh |
| `start.ps1` | Preserve and expose whether the active API key came from environment or DPAPI |
| `config.json` | Persist non-secret model settings and new-session budget defaults |
| `game_desktop/static/index.html` | Game-first workbench, chat composer, context/activity views, settings form |
| `game_desktop/static/app.js` | Load/render conversations, send messages, poll status, edit settings |
| `game_desktop/static/app.css` | Responsive three-column layout and message/status styling |
| `tests/test_memory.py` | Message persistence, ordering, queue state, deletion and isolation |
| `tests/test_schemas.py` | Budget and message payload validation |
| `tests/test_manager.py` | Message scheduling, pause/failure recovery, planner snapshot and budget behavior |
| `tests/test_settings.py` | Public settings, atomic updates, DPAPI integration boundary and secret redaction |
| `tests/test_server.py` | Authenticated message/settings API contracts |
| `tests/test_planner.py` | Bounded conversation context in model requests |
| `scripts/verify_conversation_ui.py` | Optional real-browser check for the workbench and composer |
| `README.md` | Updated setup, settings, message, budget and verification instructions |

## Task 1: Persist per-session conversation messages

**Files:**
- Modify: `game_desktop/memory.py`
- Test: `tests/test_memory.py`

- [x] **Step 1: Write message-store tests**

Add tests using a temporary `MemoryStore` database:

```python
def test_conversation_messages_persist_and_stay_session_scoped(tmp_path):
    store = MemoryStore(tmp_path / 'memory.db')
    first = store.add_conversation_message('s1', 'user', 'Look at the upper row')
    store.add_conversation_message('s2', 'user', 'Click the blue target')

    reopened = MemoryStore(tmp_path / 'memory.db')
    assert reopened.conversation_messages('s1') == [first]
    assert reopened.conversation_messages('s2')[0]['content'] == 'Click the blue target'
```

Also test that `claim_pending_messages('s1')` changes only that session’s queued user messages to `processing`, that `finish_messages(ids, 'processed')` resolves them, that requeueing preserves an error, and that deleting a session removes its messages without deleting game memories.

- [x] **Step 2: Run the focused tests and confirm they fail**

Run: `.\.venv\Scripts\python.exe -m pytest tests\test_memory.py -q`
Expected: FAIL because the conversation methods and table do not exist.

- [x] **Step 3: Add the SQLite table and transactional methods**

Create a `conversation_messages` table with an integer ID, session ID, role, content, status, error, JSON metadata and timestamp. Add an index on `(session_id, id)` and another on `(session_id, status, role, id)`. Add `MemoryStore.add_conversation_message(session_id, role, content, *, status='queued', metadata=None)` returning the inserted row; `conversation_messages(session_id, limit=100)` returning ascending rows; `claim_pending_messages(session_id)` atomically claiming queued user rows; and `finish_messages(message_ids, status, error='')` updating only the supplied rows.

Use a single SQLite transaction for claiming pending user messages. Accept only the states `queued`, `processing`, and `processed`; on startup reset abandoned `processing` user messages to `queued`. Extend `delete_session` to delete the matching messages and events in the same transaction, leaving game-level memories intact.

- [x] **Step 4: Run the focused tests and confirm they pass**

Run: `.\.venv\Scripts\python.exe -m pytest tests\test_memory.py -q`
Expected: PASS, including persistence across `MemoryStore` instances and session isolation.

## Task 2: Validate and persist each session’s run budget

**Files:**
- Modify: `game_desktop/schemas.py`
- Modify: `game_desktop/manager.py`
- Modify: `tests/test_schemas.py`
- Modify: `tests/test_manager.py`

- [x] **Step 1: Add budget contract tests**

Test that a session creation request accepts a `RunBudget`, defaults to `RunBudget()` when omitted, and rejects a budget outside the existing `RunBudget` limits. Add a manager test that the created session exposes the requested budget.

```python
from pydantic import ValidationError

def test_session_create_defaults_and_validates_budget():
    request = SessionCreate(url='https://game.test/', goal='Play')
    assert request.budget == RunBudget()
    with pytest.raises(ValidationError):
        SessionCreate(url='https://game.test/', goal='Play', budget={'max_calls': 0})
```

- [x] **Step 2: Run the focused tests and confirm they fail**

Run: `.\.venv\Scripts\python.exe -m pytest tests\test_schemas.py tests\test_manager.py -q`
Expected: FAIL because `SessionCreate` has no budget field and session creation always stores a fixed default.

- [x] **Step 3: Add a validated budget field and session update method**

Move `RunBudget` above `SessionCreate`, then add this field to `SessionCreate`:

```python
budget: RunBudget = Field(default_factory=RunBudget)
```

Store `request.budget.model_dump()` in `SessionManager.create`. Add `SessionManager.set_budget(sid, budget)` which persists the session budget; a running worker keeps the local budget object it captured at start, so an edit only affects the next start. Keep `start(sid, budget=None, continuing=False)` compatible with existing callers: a supplied budget updates the session’s saved budget and starts with that snapshot; omitting it uses the saved session budget. `resume` preserves the current budget and remaining counters.

- [x] **Step 4: Run the focused tests and confirm they pass**

Run: `.\.venv\Scripts\python.exe -m pytest tests\test_schemas.py tests\test_manager.py -q`
Expected: PASS, including existing budget exhaustion, resume and pause behavior.

## Task 3: Deliver guidance safely and snapshot planner settings per run

**Files:**
- Modify: `game_desktop/manager.py`
- Modify: `game_desktop/planner.py`
- Modify: `tests/test_manager.py`
- Modify: `tests/test_planner.py`

- [x] **Step 1: Add planner and message lifecycle tests**

Extend the fake `Planner.decide` to accept `messages=()` and record the received messages. Add tests that a message sent during a blocked model request is included in the next cycle, a model failure or pause returns claimed messages to `queued`, and separate sessions never exchange messages.

```python
def test_pausing_during_guidance_request_requeues_message(setup):
    manager, planner, sid = setup
    manager.store.add_conversation_message(sid, 'user', 'Keep the large tile in a corner')
    planner.gate.clear()
    manager.start(sid, RunBudget(max_seconds=10))
    assert planner.entered.wait(2)
    manager.pause(sid)
    planner.gate.set()
    until(lambda: not manager.is_busy(sid))
    assert manager.store.conversation_messages(sid)[0]['status'] == 'queued'
```

Add a snapshot test: start a run with planner A blocked, call `manager.update_planner(planner_b)`, unblock A and confirm the current generation only calls A; the next start uses B.

- [x] **Step 2: Run the new manager and planner tests and confirm they fail**

Run: `.\.venv\Scripts\python.exe -m pytest tests\test_manager.py tests\test_planner.py -q`
Expected: FAIL because the manager passes no conversation messages and does not capture a planner snapshot.

- [x] **Step 3: Capture one planner per generation and wire queued messages**

At `start`, capture `planner = self.planner` while holding the manager lock and pass it to the worker as an argument. Change the worker signature to `_run(self, entry, generation, planner)`. Add `update_planner(planner)` protected by the same lock. Extend the planner call contract to `decide(self, observation, goal, memories, history, messages=())`. At each decision boundary, atomically claim queued messages and pass the recent bounded conversation plus current pending messages as `messages`. Mark messages `processed` only after `Decision.model_validate` succeeds; requeue them on planner errors or when the generation is invalidated. Append a short assistant progress summary without displaying raw action JSON. Preserve the existing action lock, cancellation generation and `release_all()` cleanup.

```python
planner = self.planner
entry.worker = threading.Thread(target=self._run, args=(entry, generation, planner), daemon=True)
```

- [x] **Step 4: Run the new manager and planner tests and confirm they pass**

Run: `.\.venv\Scripts\python.exe -m pytest tests\test_manager.py tests\test_planner.py -q`
Expected: PASS, with existing pause, stop and budget tests still passing.

## Task 4: Add settings persistence and the DPAPI boundary

**Files:**
- Create: `game_desktop/settings.py`
- Modify: `start.ps1`
- Modify: `config.json`
- Create: `tests/test_settings.py`

- [x] **Step 1: Write settings and secret-boundary tests**

Test that the public view returns model fields, default budget, `has_api_key` and `api_key_source` without any secret value; environment values override JSON/DPAPI values and are marked read-only; updates preserve unrelated JSON fields; invalid updates do not overwrite the last valid file; and a fake DPAPI protector receives a replacement key without it appearing in return values or captured logs.

```python
def test_public_settings_never_return_api_key(tmp_path):
    store = SettingsStore(tmp_path / 'config.json', tmp_path / '.secrets' / 'api-key.dpapi',
                          protector=lambda value: 'encrypted-test-value')
    store.replace_api_key('secret-test-value')
    public = store.public()
    assert 'secret-test-value' not in repr(public)
    assert public['has_api_key'] is True
```

- [x] **Step 2: Run the new settings tests and confirm they fail**

Run: `.\.venv\Scripts\python.exe -m pytest tests\test_settings.py -q`
Expected: FAIL because `game_desktop.settings` does not exist.

- [x] **Step 3: Implement settings storage with explicit source precedence**

Create `SettingsStore(config_path, secret_path, *, protector, environ)` with `public()`, `runtime_config()`, `update(values)`, `replace_api_key(value)` and `clear_api_key()`. `public()` returns ordinary fields, field-source metadata, `has_api_key` and `api_key_source`; `runtime_config()` is internal to Python and is never serialized to a response. Persist only non-secret model settings and `default_budget` to `config.json` using a temporary sibling file plus `os.replace`. Protect the key using Windows PowerShell `ConvertTo-SecureString -AsPlainText -Force | ConvertFrom-SecureString`; pass the plain key through the child process environment, never a command-line argument, and never log it. The PowerShell child performs:

```powershell
$secure = ConvertTo-SecureString -String $env:VGA_SETTINGS_KEY -AsPlainText -Force
ConvertFrom-SecureString -SecureString $secure
```

Expose only `has_api_key` and `api_key_source` in the public API view.

Update `start.ps1` to set and restore `VGA_API_KEY_SOURCE`: use `environment` when `OPENAI_API_KEY` was already provided by the caller, `dpapi` when the script loaded `.secrets/api-key.dpapi`, and `none` otherwise. Do not alter the existing key precedence. Add `default_budget` to `config.json` with the current 30-step, 30-call, 300-second defaults.

- [x] **Step 4: Run the new settings tests and confirm they pass**

Run: `.\.venv\Scripts\python.exe -m pytest tests\test_settings.py -q`
Expected: PASS; actual Windows DPAPI round-trip is checked later in the manual integration pass.

## Task 5: Expose authenticated message, budget and settings APIs

**Files:**
- Modify: `game_desktop/server.py`
- Modify: `game_desktop/manager.py`
- Modify: `game_desktop/settings.py`
- Modify: `tests/test_server.py`

- [x] **Step 1: Write API contract tests**

Test message GET/POST with and without the control token, unknown session IDs, blank/overlong message bodies, session message isolation, budget update persistence, settings GET redaction, settings PATCH validation, key PUT/DELETE and environment-source rejection.

```python
def test_message_post_requires_token_and_returns_queued_state(tmp_path):
    manager = SessionManager(MemoryStore(tmp_path / 'db'), Runtime(), Planner(), desktop_factory=Desktop)
    with TestClient(create_app(manager=manager)) as client:
        token = client.get('/api/control').json()['token']
        headers = {'X-Control-Token': token}
        session = client.post('/api/sessions', headers=headers,
                              json={'url': 'https://game.test/', 'goal': 'Play'}).json()
        path = f"/api/sessions/{session['id']}/messages"
        assert client.post(path, json={'content': 'Look left'}).status_code == 403
        response = client.post(path, headers=headers, json={'content': 'Look left'})
        assert response.status_code == 200
        assert response.json()['status'] == 'queued'
```

- [x] **Step 2: Run the focused API tests and confirm they fail**

Run: `.\.venv\Scripts\python.exe -m pytest tests\test_server.py -q`
Expected: FAIL because the new API routes and settings dependencies do not exist.

- [x] **Step 3: Add request models and routes**

Add `ConversationMessageCreate` to `game_desktop/schemas.py` with `content: str = Field(min_length=1, max_length=6000)`. Add `GET` and `POST /api/sessions/{sid}/messages`, `PATCH /api/sessions/{sid}/budget`, `GET/PATCH /api/settings`, `PUT /api/settings/api-key` and `DELETE /api/settings/api-key`. Keep all writes behind the existing middleware token. Configure `load_manager` through `SettingsStore`; when settings change, construct a new `ModelPlanner` from `runtime_config()` and call `manager.update_planner()` so only new generations use it. For DPAPI replacement, update the running process’s in-memory key for future generations; for DPAPI clear, remove it from that process. Never permit either operation while `OPENAI_API_KEY` source is `environment`. Reject edits to environment-overridden model fields.

- [x] **Step 4: Run the focused API tests and confirm they pass**

Run: `.\.venv\Scripts\python.exe -m pytest tests\test_server.py -q`
Expected: PASS, including current origin/host/token tests.

## Task 6: Build the game-first conversation workbench

**Files:**
- Modify: `game_desktop/static/index.html`
- Modify: `game_desktop/static/app.js`
- Modify: `game_desktop/static/app.css`
- Modify: `tests/test_server.py`
- Create: `scripts/verify_conversation_ui.py`

- [x] **Step 1: Add UI contract checks**

Extend the static-console test to assert the HTML contains the conversation stream/composer, settings entry and retained context/activity tabs. Add a test that message text is rendered through the existing `escapeHtml` path, not inserted as raw markup.

- [x] **Step 2: Run the UI contract checks and confirm they fail**

Run: `.\.venv\Scripts\python.exe -m pytest tests\test_server.py::test_console_exposes_conversation_workbench -q`
Expected: FAIL because the workbench elements and client behavior do not exist.

- [x] **Step 3: Implement the game-first layout and message interactions**

In `index.html`, add stable element IDs `conversation-messages`, `conversation-form`, and `conversation-input`; keep the session rail and desktop viewer; make the desktop the largest central region; move conversation messages and composer into a right rail; move existing context/goal/rules/memory/activity content into secondary tabs. In `app.js`, add `loadMessages(sessionId)`, `sendMessage(sessionId, content)` and safe `renderMessages(messages)`; use `api()` for control-token handling, refresh messages after sends and poll updates with the existing session loop. Render untrusted message content as text nodes:

```javascript
function renderMessage(message) {
  const article = document.createElement('article');
  article.className = `message message-${message.role}`;
  article.dataset.status = message.status;
  article.textContent = message.content;
  return article;
}
```

Display `queued`, `processing`, `processed` and error states. Preserve `sourceMarkup()` for safe rule-source links and open rule pages in a new tab with `rel="noopener noreferrer"`. Keep keyboard controls, noVNC read-only mode and manual takeover behavior unchanged. In `app.css`, add a responsive three-column grid that collapses the right rail beneath the desktop on narrow screens.

The browser smoke script must use a session ID from `data/integration/sessions.json`, open the selected game, send a unique text instruction through the composer, verify it appears in the right session only, check that markup-like content is rendered as text, and save `data/integration/conversation-ui-report.json` with browser errors and assertions.

- [x] **Step 4: Run the UI contract checks and confirm they pass**

Run: `.\.venv\Scripts\python.exe -m pytest tests\test_server.py::test_console_exposes_conversation_workbench -q`
Expected: PASS; the live Playwright smoke is run in Task 8.

## Task 7: Add global settings and per-session budget UI

**Files:**
- Modify: `game_desktop/static/index.html`
- Modify: `game_desktop/static/app.js`
- Modify: `game_desktop/static/app.css`
- Modify: `tests/test_server.py`

- [x] **Step 1: Add settings UI contract checks**

Assert the settings page contains game defaults, model endpoint/name/vision/timeout fields, a write-only API-key input, key-source status, and save feedback; assert no settings response field is named `api_key` or `secret`.

- [x] **Step 2: Run the settings UI checks and confirm they fail**

Run: `.\.venv\Scripts\python.exe -m pytest tests\test_server.py::test_console_exposes_global_settings -q`
Expected: FAIL because no settings controls are present.

- [x] **Step 3: Add settings forms and saved per-session budgets**

Add a settings view reachable from the top bar, with `game defaults` and `model` sections. Load values from `GET /api/settings`; disable and label fields whose source is an environment variable; send only ordinary values to `PATCH /api/settings`; send key replacement and clear through separate endpoints. Never prefill the API-key input. Show only “已设置/未设置” and the source. New-session budget fields load the global defaults and can be overridden before creation. The session workspace form loads that session’s saved budget and uses `PATCH /api/sessions/{sid}/budget`; Start omits the request body so the server uses the saved budget, and Resume keeps the current run’s remaining budget.

Add save/validation/error feedback using text nodes or escaped text. Do not interpolate any secret into HTML, status text, URL or console output.

- [x] **Step 4: Run the settings UI checks and confirm they pass**

Run: `.\.venv\Scripts\python.exe -m pytest tests\test_server.py::test_console_exposes_global_settings -q`
Expected: PASS.

## Task 8: Run regression and real-browser verification; update user documentation

**Files:**
- Modify: `README.md`
- Modify: `docs/validation.md`
- Verify: `tests/`
- Verify: `scripts/verify_conversation_ui.py`
- Verify: `scripts/verify_ui_live.py`
- Verify: `scripts/verify_memory_ui.py`
- Verify: `scripts/verify_manual_live.py`

- [x] **Step 1: Run the complete automated test suite**

Run: `.\.venv\Scripts\python.exe -m pytest -q`
Expected: PASS for schemas, store, manager, planner, API, runtime and driver tests.

- [x] **Step 2: Run the local browser checks**

With the local service running on `127.0.0.1:8777`, Docker available, and Playwright/Chrome installed, run:

```powershell
.\.venv\Scripts\python.exe scripts\verify_conversation_ui.py
.\.venv\Scripts\python.exe scripts\verify_ui_live.py
.\.venv\Scripts\python.exe scripts\verify_memory_ui.py
.\.venv\Scripts\python.exe scripts\verify_manual_live.py
```

Expected: each script reports its checks with no browser errors; the new script verifies a message stays with its session.

- [x] **Step 3: Verify settings and DPAPI manually**

Start the app with the normal `start.ps1` flow. Save a non-secret setting, replace the DPAPI key, restart, and confirm the value/key status persists. Confirm `GET /api/settings`, browser-visible state, application logs and error responses never contain the key. Repeat with an environment-provided key and confirm the UI marks it read-only and refuses DPAPI replacement/clear.

- [x] **Step 4: Update the README and validation record**

Document the new workbench layout, message queue behavior, per-session budget override, global defaults, model settings, environment-variable precedence, DPAPI key controls and commands above. Record actual test/smoke results in `docs/validation.md`; do not claim live success if Docker, model credentials or Chrome were unavailable.

## Execution notes

The approved design is documented in `docs/superpowers/specs/2026-12-06-game-desk-conversation-workbench-design.md`. This project directory currently has no `.git` metadata, so the plan omits commit commands and must not initialize a repository as part of implementation. Use the project’s existing `.venv` and run PowerShell commands from the project root.

Completed on 2026-12-06 using subagent implementation with independent specification and code-quality reviews; final backend and workbench integration reviews approved with no actionable findings. Final regression: 185 pytest tests passed with one existing Starlette/AnyIO deprecation warning; JavaScript syntax check passed. Browser checks passed for conversation (34), live desktop (4), memory maintenance (3), manual takeover (2), settings fixtures (14 scenarios / 61 checks), memory polling (18), and responsive long titles (12). Windows DPAPI, persistence and real-launcher behavior passed 31 checks using temporary configuration, a temporary database and synthetic keys; production settings and credentials were unchanged. The normal launcher was restarted with the final backend, and only the two original integration sessions remained, both idle. No new model runs were performed. Commands, exact artifact paths and verification boundaries are recorded in `docs/validation.md`.

