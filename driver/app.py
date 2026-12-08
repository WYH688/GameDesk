"""Token-protected screenshot, observation and input routes inside each container."""

import base64
import io
import os
import secrets
import subprocess
import threading
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, Header, HTTPException, Response
from pydantic import BaseModel, Field

from driver.inputs import InputExecutor
from game_desktop.schemas import Action, validate_batch


class Navigation(BaseModel):
    url: str = Field(max_length=4096)


class ActionBatch(BaseModel):
    actions: list[Action] = Field(max_length=20)


class Services:
    def __init__(self):
        import pyautogui
        from driver.cdp import Browser

        pyautogui.FAILSAFE = False
        pyautogui.PAUSE = 0
        self.mouse = pyautogui
        self.browser = Browser()
        self.inputs = InputExecutor(pyautogui, navigate=self.browser.navigate, paste=self._paste)

    def _paste(self, text):
        subprocess.run(["xclip", "-selection", "clipboard"], input=text.encode("utf-8"), check=True, timeout=3)
        self.mouse.hotkey("ctrl", "v")

    def screenshot(self):
        import mss
        from PIL import Image

        with mss.mss() as capture:
            shot = capture.grab(capture.monitors[0])
            image = Image.frombytes("RGB", shot.size, shot.rgb)
        output = io.BytesIO()
        image.save(output, format="PNG")
        return output.getvalue()


def create_app(services=None, token=None):
    application = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    expected = token if token is not None else os.environ.get("VGA_DRIVER_TOKEN", "")
    service_lock = threading.Lock()
    service_instance = services

    def authorize(authorization: str = Header(default="")):
        if not expected:
            raise HTTPException(503, "Driver token is not configured")
        if not secrets.compare_digest(authorization.encode("utf-8"), f"Bearer {expected}".encode("utf-8")):
            raise HTTPException(401, "Invalid desktop token")

    def get_services():
        nonlocal service_instance
        with service_lock:
            if service_instance is None:
                service_instance = Services()
        return service_instance

    @application.get("/health", dependencies=[Depends(authorize)])
    def health():
        service = get_services()
        service.browser._page()
        width, height = service.mouse.size()
        return {"ready": True, "width": width, "height": height}

    @application.get("/screenshot.png", dependencies=[Depends(authorize)])
    def screenshot():
        service = get_services()
        with service.inputs.lock:
            return Response(service.screenshot(), media_type="image/png", headers={"Cache-Control": "no-store"})

    @application.get("/observe", dependencies=[Depends(authorize)])
    def observe():
        service = get_services()
        with service.inputs.lock:
            width, height = service.mouse.size()
            observation = {"width": width, "height": height, "png_base64": base64.b64encode(service.screenshot()).decode("ascii")}
            try:
                observation.update(service.browser.observe())
            except Exception as exc:
                observation.update({"url": "", "title": "", "text": "", "elements": [], "links": [], "browser_error": type(exc).__name__})
            return observation

    @application.post("/navigate", dependencies=[Depends(authorize)])
    def navigate(request: Navigation):
        parsed = urlsplit(request.url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise HTTPException(422, "Navigation requires an HTTP or HTTPS URL")
        service = get_services()
        with service.inputs.lock:
            return service.browser.navigate(request.url)

    @application.post("/actions", dependencies=[Depends(authorize)])
    def actions(request: ActionBatch):
        try:
            validated = validate_batch(request.actions)
            return get_services().inputs.execute([action.model_dump(exclude_none=True) for action in validated])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @application.post("/release", dependencies=[Depends(authorize)])
    def release():
        get_services().inputs.release_all()
        return {"released": True}

    return application


app = create_app()
