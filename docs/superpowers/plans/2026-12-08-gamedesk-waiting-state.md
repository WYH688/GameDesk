# GameDesk Waiting-for-Instructions Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Keep a GameDesk session idle after normal completion and automatically run a fresh-budget decision cycle when a user sends a follow-up instruction.

**Architecture:** Add a persisted `waiting` state for normal outcomes and budget exhaustion while retaining each run's completed event and episode. Dispatch messages submitted in `waiting` immediately, and let the prior worker's finalizer dispatch messages queued during completion only after desktop cleanup. Preserve the original goal and reuse the existing bounded conversation queue.

**Tech Stack:** Python 3.12, FastAPI, SQLite, Pydantic, pytest, static JavaScript/CSS.

---

## File map

| File | Responsibility |
| --- | --- |
| `game_desktop/manager.py` | Persist waiting state, dispatch on new messages, resolve finalizer race, preserve waiting on recovery |
| `game_desktop/memory.py` | Add a transactional/read-only check for queued user messages used by the finalizer |
| `game_desktop/static/app.js` | Render the waiting label and keep Start/Stop controls consistent |
| `game_desktop/static/app.css` | Give waiting status a distinct readable color |
| `tests/test_manager.py` | Completion, message dispatch, budget reset, recovery and race behavior |
| `tests/test_memory.py` | Queued-user-message existence query |
| `scripts/verify_waiting_ui.py` | Exercise waiting state using an isolated static server and intercepted APIs |
| `docs/architecture.md`, `README.md` | Document post-completion waiting and message-triggered runs |

## Task 1: Transition normal outcomes to an idle waiting state

**Files:** `game_desktop/manager.py`, `tests/test_manager.py`

- [x] **Step 1: Write a failing state assertion.** Change the budget completion test to assert the new state after the worker exits:

```python
manager.start(sid, RunBudget(max_steps=2, max_calls=1, max_seconds=10))
until(lambda: manager.get(sid)['state'] == 'waiting' and not manager.is_busy(sid))
session = manager.get(sid)
assert session['state'] == 'waiting'
assert session['outcome'] == 'budget'
assert any(event['kind'] == 'completed' for event in session['events'])
```

- [x] **Step 2: Verify the test fails against current behavior.** Run `.\.venv\Scripts\python.exe -m pytest tests\test_manager.py::test_budget_stops_calls_and_memory_reused -q`; expect failure because `_run()` stores `completed`.
- [x] **Step 3: Implement the state transition.** In `_run()`, keep the episode, summary, outcome, completed event and assistant result unchanged, but set `state='waiting'` for `won`, `lost`, `done`, and `budget`. Do not change the exception path (`error`) or `_interrupt()` states (`paused`, `manual`, `stopped`). Add `waiting` to `_restore()`'s states preserved when a desktop is recovered.
- [x] **Step 4: Update and run completion assertions.** Update manager tests that wait for a finished worker to expect `waiting`; leave tests that restore legacy `completed` records expecting `completed`. Run `.\.venv\Scripts\python.exe -m pytest tests\test_manager.py -q`; expect all manager tests to pass.

## Task 2: Start a fresh run when a waiting session receives a message

**Files:** `game_desktop/manager.py`, `tests/test_manager.py`

- [x] **Step 1: Write the failing follow-up test.** Use a deterministic planner sequence and assert the original goal and queued message reach the next decision:

```python
decisions = iter([
    Decision(actions=[Action(type='click', x=100, y=100)]),
    Decision(outcome='done'),
    Decision(outcome='done'),
])
received = []
def decide(observation, goal, memories, history, messages=()):
    received.append((goal, list(messages)))
    return next(decisions)

planner.decide = decide
manager.start(sid, RunBudget(max_steps=5, max_calls=5, max_seconds=10))
until(lambda: manager.get(sid)['state'] == 'waiting' and not manager.is_busy(sid))
assert manager.get(sid)['steps'] == 2
manager.add_message(sid, 'Look for another level')
until(lambda: manager.get(sid)['state'] == 'waiting' and not manager.is_busy(sid)
      and len(received) == 3)
assert received[-1][0] == 'Play'
assert any(row['content'] == 'Look for another level' for row in received[-1][1])
assert manager.get(sid)['calls'] == manager.get(sid)['steps'] == 1
```

- [x] **Step 2: Verify the test fails.** Run `.\.venv\Scripts\python.exe -m pytest tests\test_manager.py::test_waiting_message_starts_fresh_run_with_original_goal -q`; expect no third planner call because `add_message()` currently only persists the row.
- [x] **Step 3: Dispatch atomically from `add_message()`.** Persist the message under the manager lock. If state is `waiting` and no worker is alive, call the normal fresh-start path while still holding the reentrant manager lock. If no planner is configured, keep the message queued and the session waiting, set a useful session error, and still return the persisted message rather than reporting that it was not saved. Allow explicit `start()` from `waiting`; keep `resume()` restricted to `paused`/`manual`.
- [x] **Step 4: Verify the follow-up test and existing budget behavior.** Run `.\.venv\Scripts\python.exe -m pytest tests\test_manager.py::test_waiting_message_starts_fresh_run_with_original_goal -q` and `.\.venv\Scripts\python.exe -m pytest tests\test_manager.py -q`; expect fresh counters, unchanged goal, and a processed message after a valid decision.

## Task 3: Cover the completion-finalizer race and queued-message lookup

**Files:** `game_desktop/manager.py`, `game_desktop/memory.py`, `tests/test_manager.py`, `tests/test_memory.py`

- [x] **Step 1: Write the failing store and race tests.** Add `MemoryStore.has_queued_user_messages(session_id, after_id=0)` and a test where a message is sent after the terminal decision but before desktop release finishes. The test must block a wrapped `_release()` after it releases the desktop, queue the message while the old worker is still alive, unblock release, and assert exactly one new planner call receives it.
- [x] **Step 2: Verify both fail.** Run `.\.venv\Scripts\python.exe -m pytest tests\test_memory.py::test_has_queued_user_messages tests\test_manager.py::test_waiting_message_during_finalizer_dispatches_after_release -q`; expect the store method to be missing and the terminal worker to leave the new message queued.
- [x] **Step 3: Implement the finalizer handoff.** In `finally`, finish/requeue claimed messages, freeze and save the run clock, release desktop input, then acquire `manager.lock`. Clear the current worker reference, then require the same generation, `waiting` state and queued user messages newer than the run's message-ID boundary before starting one fresh-budget generation. Capture the boundary before worker startup and advance it over all claimed rows, including context overflow. Do nothing when the state is stopped, paused, manual, or error; expired or omitted old guidance must not loop fresh budgets. The store query uses SQL `EXISTS` over `session_id`, `role='user'`, `status='queued'` and `id>after_id`.
- [x] **Step 4: Verify race and store behavior.** Run `tests/test_memory.py::test_has_queued_user_messages` and `tests/test_manager.py::test_waiting_message_during_finalizer_dispatches_after_release`, then `.\.venv\Scripts\python.exe -m pytest tests\test_memory.py tests\test_manager.py -q`; expect no stuck queued message and no overlapping desktop generation.

## Task 4: Recovery, non-dispatch states and interface

**Files:** `game_desktop/static/app.js`, `game_desktop/static/app.css`, `tests/test_manager.py`, `scripts/verify_waiting_ui.py`, `docs/architecture.md`, `README.md`

- [x] **Step 1: Add failing coverage.** Add a parameterized manager test proving a message added in `paused`, `manual`, `stopped`, or `error` does not start a worker. Add a recovery test proving a saved `waiting` session stays idle after restore and starts only after a new message. Add a dedicated UI fixture to render a session with `state='waiting'` and assert the Chinese waiting label, visible Stop control, and enabled composer.
- [x] **Step 2: Run the new tests and confirm the UI check fails.** Run `tests/test_manager.py::test_messages_do_not_auto_start_outside_waiting` and `tests/test_manager.py::test_waiting_state_recovers_idle_until_new_message`, then `.\.venv\Scripts\python.exe scripts\verify_waiting_ui.py --phase red`; expect the waiting label and Stop checks to fail before the UI change.
- [x] **Step 3: Render the waiting state.** Add `waiting: "等待指令"` to `stateNames`, show Stop for `waiting`, preserve the existing Start button for an explicit fresh run, and add a waiting status color. Keep the composer and polling behavior unchanged. Update the architecture state diagram and README's message-timing section to explain that a new message starts a fresh-budget run.
- [x] **Step 4: Verify focused behavior.** Run `tests/test_manager.py::test_messages_do_not_auto_start_outside_waiting` and `tests/test_manager.py::test_waiting_state_recovers_idle_until_new_message`, `.\.venv\Scripts\python.exe scripts\verify_waiting_ui.py`, and `node --check game_desktop\static\app.js`; require all checks to pass.

## Final verification

- [x] Run `.\.venv\Scripts\python.exe -m pytest -q` and require the full suite to pass.
- [x] Run `node --check game_desktop\static\app.js`.
- [x] Recheck `git diff --check` and inspect the final full diff.
- [x] Commit the implementation as `4df88e7` and push `main` to `origin` after remote verification.
- [x] Complete real-game waiting/follow-up verification after the separate developer-message and response-phase compatibility fixes; record the isolated-service result and production boundary in `docs/validation.md`.

## Execution notes

Implementation and automated verification were completed in `codex/gamedesk-waiting-connectivity` and integrated/pushed as `4df88e7`. The full suite passed 327 tests in 53.23 seconds, with one existing Starlette/AnyIO warning; integrated main also passed 327 tests in 30.84 seconds. The manager suite passed 77 tests, and JavaScript syntax passed. The dedicated `verify_waiting_ui.py` fixture passed 31 checks with no page errors or unexpected requests, without a production database, Docker or model. Manager regressions cover message arrival during the final request, release and an expiring first observation, Stop, restored waiting, unavailable planner, bounded context and old queued guidance. The finalizer requires messages newer than its watermark to avoid automatic budget loops. Graceful shutdown preserves idle waiting sessions and invalidates the worker generation before desktop release.

The original service was activated normally, but two initial targets runs returned non-JSON model text and were rejected before any game actions. A separate request compatibility fix now sends the same decision contract as Responses `developer` input; it is published as `ff34248` and was activated on local main. Its planner suite passed 56 tests and full suite passed 329 tests in 54.39 seconds with one existing warning. The next live response contained valid JSON in `final_answer`, but concatenating it with `commentary` exposed a response-phase parser issue. That fix is published as `5a43fdb`; the latest full suite passed 343 tests in 29.96 seconds, including 70 planner tests, with the same existing warning.

Final live verification passed on a separate service at port 8778 with a fresh database: targets won in 3 steps/3 calls and stayed idle in waiting; a new instruction automatically started a fresh one-call round and visibly restarted the game, then returned to waiting after budget exhaustion. Stop left a later message queued without activity. The temporary session was deleted, production sessions were unchanged, and this report did not restart the production process. After user authorization, the original service was separately restarted with `5a43fdb`; its health, two recovered idle sessions, messages/memory/traces and screenshots passed read-only checks with no new model calls or game actions. Complete evidence and prior failures are tracked in `docs/validation.md`; this validates the targets example and waiting behavior, not arbitrary-game success.
