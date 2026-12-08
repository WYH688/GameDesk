"""Chromium observations and navigation with a fixed, read-only DOM query."""

import json
import time

import httpx
import websocket


OBSERVE_SCRIPT = r"""
(() => {
  const visible = e => {
    const r = e.getBoundingClientRect();
    const s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden'
      && r.bottom > 0 && r.right > 0 && r.top < innerHeight && r.left < innerWidth;
  };
  const elements = Array.from(document.querySelectorAll('a,button,input,select,textarea,[role="button"],canvas'))
    .filter(visible).slice(0,100).map(e => {
      const r = e.getBoundingClientRect();
      return {tag:e.tagName.toLowerCase(), text:(e.innerText || e.getAttribute('aria-label') || e.placeholder || '').slice(0,160),
        type:e.type || '', x:Math.round(r.x), y:Math.round(r.y), width:Math.round(r.width), height:Math.round(r.height)};
    });
  return {url:location.href, title:document.title, text:(document.body?.innerText || '').slice(0,18000), elements,
    links:Array.from(document.querySelectorAll('a[href]')).filter(visible).slice(0,40)
      .map(a => ({text:(a.innerText || a.title || '').slice(0,160),url:a.href}))};
})()
"""


class Browser:
    def __init__(self, endpoint="http://127.0.0.1:9222"):
        self.endpoint = endpoint

    def _page(self):
        with httpx.Client(timeout=5, trust_env=False) as client:
            response = client.get(self.endpoint + "/json")
            response.raise_for_status()
            pages = [page for page in response.json() if page.get("type") == "page"]
        if not pages:
            raise RuntimeError("Chromium has no available page")
        if len(pages) > 1:
            for page in pages:
                try:
                    result = self._exchange(page, "Runtime.evaluate", {"expression": "document.hasFocus()", "returnByValue": True})
                    if result.get("result", {}).get("value"):
                        return page
                except (RuntimeError, websocket.WebSocketException):
                    continue
        return pages[0]

    def command(self, method, params=None):
        return self._exchange(self._page(), method, params)

    @staticmethod
    def _exchange(page, method, params=None):
        socket = websocket.create_connection(page["webSocketDebuggerUrl"], timeout=10, suppress_origin=True)
        try:
            socket.send(json.dumps({"id": 1, "method": method, "params": params or {}}))
            while True:
                message = json.loads(socket.recv())
                if message.get("id") == 1:
                    if "error" in message:
                        raise RuntimeError(message["error"].get("message", "Chromium command failed"))
                    return message.get("result", {})
        finally:
            socket.close()

    def observe(self):
        result = self.command("Runtime.evaluate", {"expression": OBSERVE_SCRIPT, "returnByValue": True})
        if "exceptionDetails" in result:
            raise RuntimeError("Chromium could not read the visible page")
        return result["result"]["value"]

    def navigate(self, url):
        result = self.command("Page.navigate", {"url": url})
        if result.get("errorText"):
            raise RuntimeError(result["errorText"])
        time.sleep(0.2)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                ready = self.command("Runtime.evaluate", {"expression": "document.readyState", "returnByValue": True})
                if ready.get("result", {}).get("value") in {"interactive", "complete"}:
                    return {"url": self.observe()["url"]}
            except (RuntimeError, KeyError, websocket.WebSocketException):
                pass
            time.sleep(0.1)
        return {"url": url, "loading": True}
