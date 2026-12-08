# GameDesk completed-run instruction waiting design

Date: 2026-12-08
Status: Design approved; implementation, independent review, 343-test regression, isolated real-game acceptance and source upload complete. The original service was restarted with the final parser fix and its two idle sessions recovered successfully. Versioned source packaging follows these checks.

## Problem

After a normal run ends, `SessionManager._run()` records its result, changes the session to `completed`, and exits. The conversation composer continues to accept messages, but `SessionManager.add_message()` only stores them in the queue. Since completed sessions do not automatically restart, later user instructions remain unprocessed unless the user manually starts another run.

## Goals

- Keep a game session available after a normal run ends and clearly show that GameDesk is waiting for instructions.
- Automatically start a fresh-budget run when a user sends a message to a waiting session.
- Keep the session's original goal and include the new message with existing bounded conversation context for the planner.
- Make waiting idle: no model requests or desktop actions occur until a user message arrives.
- Preserve the final outcome, episode, and completed event for each run.
- Avoid losing a message that arrives during the previous worker's finalization.
- Preserve waiting state when the desktop session is recovered after service restart.

## State and interaction

Introduce a persisted `waiting` session state. A run that ends normally because the planner reports `won`, `lost`, or `done`, or because the run budget is exhausted, records its existing result and transitions to `waiting`. The session keeps its outcome and the normal completed event and episode. A planner/runtime error remains `error`; explicit stop remains `stopped`; pause and manual-control behavior remain unchanged.

When the user submits a message while a session is waiting, the manager first persists the user message using the existing queued-message lifecycle, then starts a new run with the session's current configured budget. That run resets its step, call, and elapsed counters as a fresh run, leaves `goal` unchanged, and passes queued messages and bounded conversation history to the planner through the existing `messages` parameter. Messages sent during a run continue to be consumed at the next planning boundary as before.

The UI labels the new state “等待指令”. The conversation composer remains available, and the Stop control is available to end waiting. Sending a message automatically resumes GameDesk; there is no extra start click. After the user stops a waiting session, messages remain queued and do not restart it automatically. Existing result and activity records remain visible.

## Manager lifecycle and race handling

`add_message()` must decide whether to dispatch while holding the manager lock so message persistence and the waiting-state check cannot be interleaved inconsistently. If the session is waiting and no worker is active, it starts a fresh run immediately using the current planner and budget.

A message can arrive after the last planning cycle has claimed messages but before the completing worker has released the desktop. In this case, `add_message()` queues the instruction and leaves dispatch to the worker finalizer. After requeuing any unaccepted claimed messages, freezing the run clock, and releasing desktop input, the finalizer clears its own worker reference under the manager lock and checks the generation, waiting state and newer queued user messages. If eligible, it starts the next generation. If the message arrives after that check, it sees the cleared worker reference and starts the run itself. The generation and state checks prevent auto-restart after stop, pause, manual takeover, or error.

Each run captures the latest conversation message ID before starting its worker and advances this boundary to the maximum ID of every claimed message, including rows excluded from bounded context. Only queued user messages newer than this boundary trigger finalizer handoff. Requeued expired guidance and context overflow therefore cannot start an endless series of fresh budgets; they wait for a newly submitted message or an explicit start. A message arriving during an observation that expires before any claim remains newer than the boundary and triggers exactly one fresh run.

This preserves the existing single-action-executor guarantee: a new generation starts only after the old generation has completed desktop cleanup. Each generation keeps its planner snapshot and its own budget, as existing fresh starts do.

## Recovery

When an available desktop is recovered, `waiting` remains `waiting`; no run starts solely because the service restarted. A subsequently submitted message starts a fresh run. Queued messages already present at recovery stay queued until a new message or an explicit start action triggers processing; recovery itself performs no model calls.

## Errors and compatibility

- If no planner is configured, the submitted message is accepted and remains queued while the session stays waiting. The session displays a configuration error; the API must not report message submission failure after it has already persisted the message.
- Invalid decisions and planner failures retain the existing error behavior and message requeue rules.
- Existing explicit start, pause, resume, stop, and manual-control routes remain available with their current meanings. Starting manually from `waiting` may start a fresh run without requiring a chat message.
- The original goal remains authoritative; follow-up messages provide additional guidance under that goal.

## Verification

1. A terminal planner outcome and budget exhaustion both leave the session in `waiting`, persist the result, and produce an idle worker with no additional planner calls.
2. Sending a message to a waiting session starts a fresh-budget run; the planner receives the original goal and the message, counters reset, and the message reaches its normal processed state after an accepted decision.
3. A message arriving during completion finalization is dispatched exactly once after desktop cleanup, with no overlapping desktop access.
4. Messages added to stopped, paused, manual, or error sessions do not automatically start a run.
5. A waiting session recovers to `waiting`; recovery does not invoke the planner, and a subsequent message starts a run.
6. The UI renders the waiting label and leaves the conversation composer usable.
7. Run the full Python test suite and JavaScript syntax validation.
