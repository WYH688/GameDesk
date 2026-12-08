"""Bounded X11 input executor, independent of the HTTP transport."""

import math
import threading
import time
from urllib.parse import urlsplit


ACTION_TYPES = {"click", "double_click", "move", "press", "hold", "type", "scroll", "wait", "navigate"}
ALIASES = {"arrowleft": "left", "arrowright": "right", "arrowup": "up", "arrowdown": "down", "control": "ctrl", "enter": "enter", "escape": "esc", "spacebar": "space"}


class InputExecutor:
    def __init__(self, mouse, navigate=None, paste=None, sleeper=time.sleep):
        self.mouse = mouse
        self.navigate = navigate
        self.paste = paste
        self.sleep = sleeper
        self.lock = threading.RLock()
        self.held_keys = set()

    def _keys(self, action):
        raw = action.get("keys") or ([action["key"]] if action.get("key") else [])
        if not isinstance(raw, list) or not raw or len(raw) > 8:
            raise ValueError("A key or up to eight keys is required")
        keys = [ALIASES.get(str(key).lower(), str(key).lower()) for key in raw]
        if any(key not in self.mouse.KEYBOARD_KEYS for key in keys):
            raise ValueError("Unsupported key")
        return keys

    def validate(self, actions):
        if not isinstance(actions, list) or len(actions) > 20:
            raise ValueError("An action batch must contain at most 20 actions")
        width, height = self.mouse.size()
        total_ms = 0
        for action in actions:
            kind = action.get("type")
            if kind not in ACTION_TYPES:
                raise ValueError("Unsupported action type")
            duration = action.get("duration_ms", 100)
            if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not math.isfinite(duration) or not 0 <= duration <= 2000:
                raise ValueError("Action duration must be between 0 and 2000 milliseconds")
            total_ms += duration
            if kind in {"click", "double_click", "move"}:
                x, y = action.get("x"), action.get("y")
                if type(x) is not int or type(y) is not int or not (0 <= x < width and 0 <= y < height):
                    raise ValueError("Action coordinates are outside the desktop")
            if kind in {"press", "hold"}:
                self._keys(action)
            if kind == "type" and (not isinstance(action.get("text"), str) or len(action["text"]) > 4000):
                raise ValueError("Typed text is limited to 4000 characters")
            if kind == "navigate":
                url = action.get("url", "")
                if len(url) > 4096 or urlsplit(url).scheme not in {"http", "https"}:
                    raise ValueError("Navigation requires an HTTP or HTTPS URL")
            if kind == "scroll":
                amount = action.get("amount", 0)
                if type(amount) is not int or abs(amount) > 20:
                    raise ValueError("Scroll amount must be an integer between -20 and 20")
        if total_ms > 5000:
            raise ValueError("Action batch duration exceeds 5000 milliseconds")

    def execute(self, actions):
        with self.lock:
            self.validate(actions)
            try:
                for action in actions:
                    self._execute_one(action)
            except BaseException:
                self.release_all()
                raise
        return {"executed": len(actions)}

    def _execute_one(self, action):
        kind = action["type"]
        duration = action.get("duration_ms", 100) / 1000
        if kind in {"click", "double_click", "move"}:
            self.mouse.moveTo(action["x"], action["y"])
            if kind != "move":
                self.mouse.click(clicks=2 if kind == "double_click" else 1, interval=0.08)
        elif kind in {"press", "hold"}:
            keys = self._keys(action)
            try:
                for key in keys:
                    self.mouse.keyDown(key)
                    self.held_keys.add(key)
                self.sleep(duration if kind == "hold" else min(duration, 0.05))
            finally:
                for key in reversed(keys):
                    self.mouse.keyUp(key)
                    self.held_keys.discard(key)
            return
        elif kind == "type":
            if self.paste is None:
                self.mouse.write(action["text"], interval=0.001)
            else:
                self.paste(action["text"])
        elif kind == "scroll":
            self.mouse.scroll(action.get("amount", 0))
        elif kind == "navigate":
            if self.navigate is None:
                raise ValueError("Navigation is unavailable")
            self.navigate(action["url"])
        self.sleep(duration)

    def release_all(self):
        with self.lock:
            for key in list(self.held_keys):
                try:
                    self.mouse.keyUp(key)
                finally:
                    self.held_keys.discard(key)
            for button in ("left", "middle", "right"):
                self.mouse.mouseUp(button=button)
