import pytest

from driver.inputs import InputExecutor


class FakeMouse:
    KEYBOARD_KEYS = ["left", "right", "a", "ctrl", "shift"]

    def __init__(self):
        self.calls = []

    def size(self):
        return 1280, 800

    def keyDown(self, key):
        self.calls.append(("down", key))

    def keyUp(self, key):
        self.calls.append(("up", key))

    def moveTo(self, x, y):
        self.calls.append(("move", x, y))

    def click(self, **kwargs):
        self.calls.append(("click", kwargs))

    def mouseUp(self, **kwargs):
        self.calls.append(("mouse_up", kwargs))


def test_hold_releases_keys_when_sleep_fails():
    mouse = FakeMouse()

    def fail(_):
        raise RuntimeError("interrupted")

    executor = InputExecutor(mouse, sleeper=fail)
    with pytest.raises(RuntimeError):
        executor.execute([{"type": "hold", "keys": ["left", "a"], "duration_ms": 200}])
    assert ("up", "left") in mouse.calls
    assert ("up", "a") in mouse.calls
    assert executor.held_keys == set()


def test_rejects_whole_batch_before_any_input():
    mouse = FakeMouse()
    executor = InputExecutor(mouse)
    with pytest.raises(ValueError, match="coordinates"):
        executor.execute([
            {"type": "click", "x": 100, "y": 100},
            {"type": "click", "x": 1280, "y": 100},
        ])
    assert mouse.calls == []


def test_batch_duration_is_bounded():
    executor = InputExecutor(FakeMouse())
    with pytest.raises(ValueError, match="5000"):
        executor.execute([{"type": "wait", "duration_ms": 2000}] * 3)


def test_unrecognized_key_is_rejected():
    executor = InputExecutor(FakeMouse())
    with pytest.raises(ValueError, match="key"):
        executor.execute([{"type": "press", "key": "not_a_key"}])


def test_http_routes_require_driver_token():
    from fastapi.testclient import TestClient
    from driver.app import create_app

    client = TestClient(create_app(token="test-secret"))
    assert client.get("/health").status_code == 401
    assert client.get("/observe").status_code == 401
    assert client.get("/screenshot.png").status_code == 401
    assert client.post("/actions", json={"actions": []}).status_code == 401
    assert client.post("/release").status_code == 401


def test_http_invalid_batch_has_no_partial_input():
    from types import SimpleNamespace
    from fastapi.testclient import TestClient
    from driver.app import create_app

    mouse = FakeMouse()
    services = SimpleNamespace(inputs=InputExecutor(mouse))
    client = TestClient(create_app(services=services, token="test-secret"))
    response = client.post("/actions", headers={"Authorization": "Bearer test-secret"}, json={"actions": [
        {"type": "click", "x": 100, "y": 100},
        {"type": "press", "key": "invalid"},
    ]})
    assert response.status_code == 422
    assert mouse.calls == []
