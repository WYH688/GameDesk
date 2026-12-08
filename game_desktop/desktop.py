"""Authenticated HTTP client. All graphical input happens inside the desktop."""

import httpx


class DesktopClient:
    def __init__(self, handle):
        self.api_url = handle["api_url"].rstrip("/")
        self.headers = {"Authorization": f"Bearer {handle['token']}"}

    def _request(self, method, path, **kwargs):
        with httpx.Client(timeout=30, trust_env=False) as client:
            response = client.request(method, self.api_url + path, headers=self.headers, **kwargs)
            response.raise_for_status()
            return response

    def observe(self):
        return self._request("GET", "/observe").json()

    def navigate(self, url):
        return self._request("POST", "/navigate", json={"url": url}).json()

    def actions(self, actions):
        payload = [action.model_dump(exclude_none=True) if hasattr(action, "model_dump") else action for action in actions]
        return self._request("POST", "/actions", json={"actions": payload}).json()

    def release_all(self):
        return self._request("POST", "/release").json()

    def screenshot(self):
        return self._request("GET", "/screenshot.png").content
