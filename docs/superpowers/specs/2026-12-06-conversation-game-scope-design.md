# Conversation game scope

Date: 2026-12-06

## Requirement

Each conversation is one game. Its rules apply only to that conversation, including when another conversation uses exactly the same URL. This is the user's correction to the previous URL-based memory reuse design; implementation continues under the existing authorization to use subagents.

## Boundary

Persist all task memories (rules, notes, strategies and episodes) under the immutable session ID. Notes and model strategies can quote rules, so sharing those would bypass rule isolation. Pausing, continuing, starting another round, and restoring the same conversation preserve its memory. A new conversation starts with only its own supplied rules. Model settings and new-session budget defaults remain global.

An additive `session_memories` SQLite table keeps the existing content, kind, source, timestamp and deduplication semantics, keyed by `session_id`. Existing URL-keyed `memories` remain intact as a legacy archive and never enter active UI or planner recall. No automatic attribution or reconstruction from events: old rows cannot reliably identify an originating conversation and reconstruction could resurrect deleted rules. Existing sessions show a brief migration notice if legacy memories exist but no scoped memory has been initialized. Store a per-session initialization marker so deleting all current rules does not trigger import or a misleading notice later.

Keep normalized `game_id` as URL metadata for compatibility, not as the memory ownership key. Read, create, edit and delete memories through `/api/sessions/{sid}/memory`; unknown sessions and foreign memory IDs return 404. Existing write-token/origin enforcement applies. Retire `/api/games/{gid}/memory` CRUD with HTTP 410 and a clear migration message. Session deletion removes its scoped memories and session episodes, preserving other sessions and legacy archive rows.

## Rule flow and interface

Creation text, fetched rule pages and model-discovered rules write only to the owning session. Planner context reads only that session's scoped memories under existing ranking and size limits. Keep the existing planner function signature. Creating, editing or deleting a rule takes effect at the next planning boundary; an in-flight model request retains its captured context.

The existing “目标与规则” panel gains an explicit “本游戏规则” input and save feedback. Saving posts `kind=rules` to the current session memory route. Existing Memory controls edit and delete rules and notes. Rules render from stored records only; never restore a deleted rule from creation fields. Label the scope clearly: “仅用于当前对话的游戏”. Preserve per-session drafts, focus, polling behavior and stale-response protections. A failed save retains the draft; switching sessions during a save cannot clear or update the other session. Markup-like text remains literal.

## Verification

Use temporary databases and fake desktops/planners to verify same-URL isolation for supplied, fetched and model rules; notes and strategies; foreign-ID editing/deletion; persistence/recovery; session deletion; archived legacy data exclusion and old-route retirement. Run a browser verifier with all APIs intercepted for same-URL sessions, add/edit/delete rules, failed and delayed saves, draft switching, safe text and polling. Adapt existing verifiers to session memory routes. Run the full pytest suite, JavaScript syntax, new browser check and affected settings/memory regressions. Update README and validation evidence. Do not mutate production credentials or call a real model.

## Alternatives considered

Filtering only `kind=rules` retains leaks through notes and strategies. Replacing URL keys with synthetic game IDs conceals session ownership behind the old API. Explicit session storage and routes give a consistent boundary and preserve legacy data without guessing ownership.
