# Virtual Game Agent Implementation Plan
> For agentic workers: use subagent-driven-development for independent modules and review integration against the design.
**Goal:** Deliver a viewable isolated desktop game agent with persistent rules and memory.
**Architecture:** Local FastAPI controller, one Docker X11 desktop per session, validated visual model planner, SQLite memories.
**Tech Stack:** Python, FastAPI, Pydantic, httpx, SQLite, Docker, Xvfb, Chromium, noVNC.

- [x] Establish Docker engine and source/config inventory; do not modify existing demos or expose secrets.
- [x] Write and run tests for Action/Decision validation, persistent memory, model response parsing, host runtime port/resource confinement.
- [x] Implement schemas.py, memory.py, planner.py and verify their tests.
- [x] Implement runtime.py, desktop.py, driver/app.py, driver/start.py and Dockerfile. Run driver contract tests and build the image.
- [x] Write manager tests for pause-during-planning, stop, budget, memory reuse. Implement manager.py with injected runtime/planner and persistent event log.
- [x] Implement localhost server.py routes with control token, standalone UI and demo routes; verify API controls and no secret disclosure.
- [x] Add setup/start scripts and README, keeping API secret only in environment/DPAPI.
- [x] Start the real desktop and controller; verify screenshot, keyboard, mouse and noVNC.
- [x] Run two simultaneous desktops, verify host input stays separate and memory survives new sessions.
- [x] Exercise real model on mouse and keyboard games, inspect the live UI, fix issues and run regression tests.
- [x] Write validation evidence and audit the original requirements.

Commands: `.\.venv\Scripts\python.exe -m pytest -q`; `docker build --tag virtual-game-agent:local .`; `.start.ps1`.

Final evidence: 49 tests pass; both demo types were operated by the configured model in separate live desktops; 2048 reached the 32-tile goal; the target game won with zero errors; noVNC viewing/manual input, host-pointer isolation, cross-session memory recall, memory editing/deletion, and controller restart recovery were exercised. Details and limits are in `../validation.md`.
File contracts and acceptance requirements are in ../specs/2026-12-05-virtual-game-agent-design.md.

