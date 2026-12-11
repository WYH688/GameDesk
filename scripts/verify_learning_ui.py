"""Verify the learning workbench with static assets and intercepted API fixtures."""

import argparse
import base64
from contextlib import contextmanager
from copy import deepcopy
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import struct
from threading import Thread
from urllib.parse import urlsplit
import zlib

from playwright.sync_api import expect, sync_playwright


STATIC_ROOT = Path(__file__).resolve().parent.parent / "game_desktop"
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
TOKEN = "learning-fixture-token"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aPE0AAAAASUVORK5CYII="
)
LEGACY_IMAGE = "[image data stored separately]"


def color_png(red, green, blue):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">2I5B", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes([0, red, green, blue])))
        + chunk(b"IEND", b"")
    )


@contextmanager
def static_server():
    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(Handler, directory=STATIC_ROOT)
    )
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


def exercise(page, origin):
    budget = {"max_steps": 30, "max_calls": 30, "max_seconds": 300}
    sessions = [
        {"id": sid, "name": name, "state": "ready", "url": "https://example.com/game",
         "goal": "Fixture", "budget": budget, "steps": 0, "calls": 0}
        for sid, name in (("a", "甲桌面"), ("b", "乙桌面"))
    ]
    entry = {
        "id": 10, "session_id": "a", "content": "保留角落 <b>原样</b>",
        "applicable_when": "右下角被占用", "status": "candidate",
        "supports": 1, "contradictions": 0, "owned": True, "source_transition_id": 30,
    }
    shared = {
        **entry, "id": 20, "session_id": "other", "content": "相同分组的已验证经验",
        "status": "verified", "supports": 2, "owned": False,
    }
    transition = {
        "id": 30, "expected_result": "打开右侧入口", "execution_status": "executed",
        "created_at": "2026-12-11T06:18:43Z", "review": None,
    }
    interrupted = {
        **transition, "id": 29, "expected_result": "移动到回合起点",
        "execution_status": "interrupted",
    }
    no_evidence = {
        **transition, "id": 28, "expected_result": "观察结算页", "reviewable": False,
    }
    closed = {
        **transition, "id": 27, "expected_result": "查看背包", "reviewable": True,
        "review": {"result": "uncertain", "failure_kind": "unknown", "closed": True,
                   "evidence": "人工接管后无法归因"},
    }
    inactive_transitions = [interrupted, no_evidence, closed]
    learning = {
        "a": {"experiences": [entry, shared], "transitions": [transition, *inactive_transitions],
              "stats": {}, "learning_scope": "冬季版"},
        "b": {"experiences": [], "transitions": [], "stats": {}, "learning_scope": ""},
    }
    detail = {
        "before": {"title": "入口外", "url": sessions[0]["url"], "text": "门已关闭",
                   "width": 1280, "height": 800},
        "after": {"title": "右侧入口", "url": sessions[0]["url"], "text": "门已打开",
                  "width": 1280, "height": 800},
        "actions": [{"type": "click", "x": 100, "y": 100}],
        "has_before_image": True, "has_after_image": True,
    }
    trace_base = "/api/sessions/a/traces/40"
    trace = {
        "id": 40, "session_id": "a", "status": "success", "model": "fixture",
        "created_at": transition["created_at"], "http_status": 200,
    }
    request_images = [
        {"marker": f"[image data stored separately:{index}]", "index": index,
         "url": f"{trace_base}/images/{index}"}
        for index in (1, 2)
    ]
    markers = [LEGACY_IMAGE, *(image["marker"] for image in request_images)]
    payloads = [color_png(240, 0, 0), color_png(0, 240, 0), color_png(0, 0, 240)]
    trace_images = dict(zip([trace_base + "/screenshot", *(image["url"] for image in request_images)], payloads))
    trace_request = {
        "input": [{"role": "user", "content": [
            {"type": "input_text", "text": markers[-1]},
            *({"type": "input_image", "image_url": marker} for marker in markers),
            {"type": "input_image", "image_url": markers[1]},
        ]}],
    }
    trace_fetches = []
    unexpected, errors, mutations, creates, details, images, summaries = ([] for _ in range(7))
    delayed = {}
    controls = {"delay_summary": True, "delay_detail": False,
                "fail_b": True, "fail_revoke": True, "trace_image": "ok"}
    page.on("pageerror", lambda error: errors.append(str(error)))

    def learning_summary(sid):
        response = deepcopy(learning[sid])
        for item in response["transitions"]:
            if review := item["review"]:
                item["review"] = {key: review[key] for key in ("result", "failure_kind", "evidence", "closed")
                                  if key in review}
        return response

    def fixture(route):
        request = route.request
        parsed = urlsplit(request.url)
        path, method = parsed.path, request.method
        if parsed.hostname == "fonts.googleapis.com" and method == "GET":
            return route.fulfill(content_type="text/css", body="")
        if not request.url.startswith(origin + "/"):
            unexpected.append(request.url)
            return route.abort("blockedbyclient")
        if path in ("/static/index.html", "/static/app.js", "/static/app.css") and method == "GET":
            return route.continue_()
        if method == "GET":
            if path in ("/api/control", "/api/health", "/api/settings", "/api/sessions"):
                return route.fulfill(json={
                    "/api/control": {"token": TOKEN},
                    "/api/health": {"ok": True, "model_configured": True},
                    "/api/settings": {"default_budget": budget},
                    "/api/sessions": sessions,
                }[path])
            for session in sessions:
                sid = session["id"]
                prefix = f"/api/sessions/{sid}"
                if path == prefix:
                    return route.fulfill(json=session)
                if path in (prefix + "/memory", prefix + "/messages"):
                    return route.fulfill(json=[])
                if path == prefix + "/screenshot":
                    return route.fulfill(content_type="image/png", body=PNG)
                if path == prefix + "/traces":
                    return route.fulfill(json={"traces": [trace] if sid == "a" else []})
                if path == prefix + "/learning":
                    summaries.append(sid)
                    if sid == "b" and controls["fail_b"]:
                        return route.fulfill(status=503, json={"detail": "Synthetic failure"})
                    if sid == "a" and controls["delay_summary"]:
                        controls["delay_summary"] = False
                        delayed["summary"] = (route, learning_summary(sid))
                        return
                    return route.fulfill(json=learning_summary(sid))
            if path == trace_base:
                return route.fulfill(json={
                    **trace, "request_json": trace_request, "request_images": request_images,
                    "response_body": "{}",
                })
            if path in trace_images:
                if path == request_images[1]["url"]:
                    trace_fetches.append(path)
                    if controls["trace_image"] == "fail":
                        return route.fulfill(status=404)
                    if controls["trace_image"] == "delay":
                        delayed["trace_image"] = route
                        return
                return route.fulfill(content_type="image/png", body=trace_images[path])
            for inactive in inactive_transitions:
                if path == f"/api/sessions/a/learning/transitions/{inactive['id']}":
                    details.append(path)
                    return route.fulfill(json={
                        **inactive, "before": {}, "after": {}, "actions": [],
                        "has_before_image": False, "has_after_image": False,
                    })
            if path == "/api/sessions/a/learning/transitions/30":
                details.append(path)
                if controls["delay_detail"]:
                    controls["delay_detail"] = False
                    delayed["detail"] = (route, {**deepcopy(transition), **detail})
                    return
                return route.fulfill(json={**transition, **detail})
            if path in (
                "/api/sessions/a/learning/transitions/30/screenshots/before",
                "/api/sessions/a/learning/transitions/30/screenshots/after",
            ):
                images.append(path)
                return route.fulfill(content_type="image/png", body=PNG)
        if method == "DELETE" and path == "/api/sessions/a/learning/experiences/10":
            mutations.append(request.headers.get("x-control-token"))
            if controls["fail_revoke"]:
                return route.fulfill(status=409, json={"detail": "Synthetic conflict"})
            entry["status"] = "revoked"
            return route.fulfill(status=204)
        if method == "POST" and path == "/api/sessions":
            creates.append(request.post_data_json)
            return route.fulfill(status=400, json={"detail": "Fixture saved request only"})
        unexpected.append(f"{method} {request.url}")
        route.abort("blockedbyclient")

    page.route("**/*", fixture)
    page.goto(origin + "/static/index.html", wait_until="networkidle")
    expect(page.locator("#session-name")).to_have_text("甲桌面")
    assert not summaries, "Learning requests wait for the tab to open"
    page.get_by_role("tab", name="学习记录").click(timeout=1800)
    panel = page.get_by_role("tabpanel", name="学习记录")
    expect(panel.get_by_text("正在加载学习记录…")).to_be_visible()
    for _ in range(60):
        if "summary" in delayed:
            break
        page.wait_for_timeout(50)
    route, payload = delayed.pop("summary")
    route.fulfill(json=payload)
    own = panel.get_by_role("listitem").filter(has_text="保留角落")
    other = panel.get_by_role("listitem").filter(has_text=shared["content"])
    expect(own).to_contain_text("候选")
    expect(own).to_contain_text("支持 1")
    expect(own).to_contain_text("反例 0")
    expect(own).to_contain_text("右下角被占用")
    expect(own).to_contain_text("<b>原样</b>")
    expect(own.locator("b")).to_have_count(0)
    expect(other).to_contain_text("已验证")
    expect(other.get_by_role("button", name="停用")).to_have_count(0)
    expect(panel.get_by_text("冬季版", exact=False)).to_be_visible()
    expect(panel.get_by_text("打开右侧入口", exact=False)).to_be_visible()
    expect(panel.get_by_text("待评估", exact=False)).to_be_visible()
    assert not details and not images, "Transition evidence is requested on demand"

    active_transition = panel.get_by_role("listitem").filter(has_text="打开右侧入口")
    expand = active_transition.get_by_role("button", name="查看证据")
    expand.click()
    evidence = panel.get_by_role("region", name="行动证据")
    expect(evidence.get_by_text("门已关闭")).to_be_visible()
    expect(evidence.get_by_text("门已打开")).to_be_visible()
    expect(evidence.get_by_role("img")).to_have_count(2)
    page.wait_for_function(
        "() => [...document.querySelectorAll('#learning-detail img')].every(img => img.naturalWidth > 0)"
    )
    assert len(images) == 2, images
    transition["review"] = {
        "result": "failure", "failure_kind": "strategy", "evidence": "入口打开后触发陷阱",
        "lesson": "进入前先排查陷阱", "applicable_when": "入口有陷阱提示",
    }
    entry["status"] = "disputed"
    entry["contradictions"] = 1
    expect(evidence.get_by_text("入口打开后触发陷阱")).to_be_visible()
    expect(evidence.get_by_text("进入前先排查陷阱")).to_be_visible()
    expect(panel.get_by_text("策略", exact=False).first).to_be_visible()
    expect(own).to_contain_text("有反例")
    assert len(images) == 2, "A review update should preserve existing screenshots"
    own.get_by_role("button", name="停用").click()
    expect(panel.get_by_text("停用经验失败，请重试。")).to_be_visible()
    expect(own.get_by_role("button", name="停用")).to_be_enabled()
    controls["fail_revoke"] = False
    own.get_by_role("button", name="停用").click()
    expect(own).to_contain_text("已停用")
    expect(own.get_by_role("button", name="停用")).to_have_count(0)
    assert mutations == [TOKEN, TOKEN], mutations

    interrupted_row = panel.get_by_role("listitem").filter(has_text="移动到回合起点")
    expect(interrupted_row).to_contain_text("无法评估")
    interrupted_row.get_by_role("button", name="查看证据").click()
    expect(evidence.get_by_text("暂无截图")).to_have_count(2)
    expect(evidence.get_by_role("img")).to_have_count(0)
    assert len(images) == 2, "Missing screenshot data should not cause image requests"

    no_evidence_row = panel.get_by_role("listitem").filter(has_text=no_evidence["expected_result"])
    expect(no_evidence_row).to_contain_text("已执行")
    expect(no_evidence_row).to_contain_text("无法评估")
    no_evidence_row.get_by_role("button", name="查看证据").click()
    expect(evidence.get_by_text("无法评估", exact=True)).to_be_visible()
    expect(evidence.get_by_text("模型评估", exact=True)).to_have_count(0)

    closed_row = panel.get_by_role("listitem").filter(has_text=closed["expected_result"])
    expect(closed_row).to_contain_text("未评估（已关闭）")
    closed_row.get_by_role("button", name="查看证据").click()
    expect(evidence.get_by_text("未评估（已关闭）", exact=True)).to_be_visible()
    expect(evidence.get_by_text("系统关闭原因", exact=True)).to_be_visible()
    expect(evidence.get_by_text(closed["review"]["evidence"], exact=True)).to_be_visible()
    expect(evidence.get_by_text("模型评估", exact=True)).to_have_count(0)
    controls["delay_detail"] = True
    evidence.get_by_role("button", name="收起").click()
    expand.click()
    expect(evidence.get_by_text("正在加载行动证据")).to_be_visible()
    controls["delay_summary"] = True
    for _ in range(60):
        if set(delayed) == {"summary", "detail"}:
            break
        page.wait_for_timeout(50)
    assert set(delayed) == {"summary", "detail"}
    page.locator('[data-session="b"]').click()
    expect(panel.get_by_text("学习记录加载失败", exact=False)).to_be_visible()
    for route, payload in delayed.values():
        route.fulfill(json=payload)
    page.wait_for_timeout(100)
    expect(panel.get_by_text("学习记录加载失败", exact=False)).to_be_visible()
    expect(own).to_have_count(0)
    controls["fail_b"] = False
    expect(panel.get_by_text("暂无学习经验")).to_be_visible()
    expect(panel.get_by_text("暂无行动记录")).to_be_visible()
    expect(panel.get_by_text("仅当前对话", exact=False)).to_be_visible()
    expect(evidence).to_be_hidden()
    expect(own).to_have_count(0)

    page.locator('[data-session="a"]').click()
    page.get_by_role("tab", name="Agent 轨迹").click()
    page.locator('[data-trace-id="40"]').click()
    show_base64 = page.get_by_role("checkbox", name="显示图片 Base64")
    raw_trace = page.locator("#trace-request")
    trace_state = page.locator("#trace-image-state")
    expect(raw_trace).to_contain_text(markers[2])
    assert not trace_fetches, "Numbered trace images wait for explicit selection"
    show_base64.check()
    expect(trace_state).to_have_text("已显示完整图片 Base64。")
    rebuilt = json.loads(raw_trace.inner_text())["input"][0]["content"]
    data_urls = ["data:image/png;base64," + base64.b64encode(data).decode() for data in payloads]
    assert [part["image_url"] for part in rebuilt[1:]] == [*data_urls, data_urls[1]], rebuilt
    assert rebuilt[0]["text"] == markers[2], "Text that looks like an image marker must stay literal"
    assert trace_fetches == [request_images[1]["url"]], "Numbered image was fetched once"
    show_base64.uncheck()
    assert json.loads(raw_trace.inner_text()) == trace_request

    controls["trace_image"] = "fail"
    show_base64.check()
    expect(trace_state).to_contain_text("图片 Base64 加载失败")
    assert json.loads(raw_trace.inner_text()) == trace_request
    show_base64.uncheck()

    controls["trace_image"] = "delay"
    show_base64.check()
    expect(trace_state).to_have_text("正在加载图片 Base64…")
    wait_for_route(page, delayed, "trace_image")
    show_base64.uncheck()
    delayed.pop("trace_image").fulfill(content_type="image/png", body=payloads[2])
    page.wait_for_timeout(100)
    expect(trace_state).to_have_text("")
    assert json.loads(raw_trace.inner_text()) == trace_request

    show_base64.check()
    wait_for_route(page, delayed, "trace_image")
    page.locator('[data-session="b"]').click()
    expect(page.locator("#session-name")).to_have_text("乙桌面")
    delayed.pop("trace_image").fulfill(content_type="image/png", body=payloads[2])
    page.wait_for_timeout(100)
    expect(trace_state).to_have_text("")
    expect(raw_trace).to_have_text("")

    page.set_viewport_size({"width": 375, "height": 820})
    assert page.locator(".inspector-tabs").evaluate("(el) => el.scrollWidth <= el.clientWidth")
    page.locator("#new-session").click()
    scope = page.get_by_role("textbox", name="经验分组（版本 / 关卡）", exact=False)
    expect(scope).to_have_attribute("maxlength", "160")
    expect(page.get_by_text("留空仅当前对话；同网址、同分组可复用已验证经验。")).to_be_visible()
    page.locator("#game-url").fill("https://example.com/game")
    page.locator("#game-goal").fill("Browser fixture")
    scope.fill("  ")
    page.locator("#create-submit").click()
    expect(page.locator("#create-error")).to_be_visible()
    assert "learning_scope" not in creates[-1], creates
    scope.fill(" 冬季版 ")
    page.locator("#create-submit").click()
    expect(page.locator("#create-error")).to_be_visible()
    assert creates[-1]["learning_scope"] == "冬季版", creates
    assert not unexpected and not errors, (unexpected, errors)


def wait_for_route(page, delayed, key):
    for _ in range(60):
        if key in delayed:
            return
        page.wait_for_timeout(50)
    raise AssertionError(f"Fixture route was not delayed: {key}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", default=CHROME)
    args = parser.parse_args()
    with static_server() as origin, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.chrome, headless=True)
        try:
            exercise(browser.new_page(viewport={"width": 1440, "height": 1000}), origin)
        finally:
            browser.close()
    print("Learning UI passed against isolated API fixtures.")


if __name__ == "__main__":
    main()
