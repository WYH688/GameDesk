"""Real local console/noVNC smoke test. Requires optional playwright and host Chrome."""
import json
from pathlib import Path
import time

from playwright.sync_api import sync_playwright
from verify_conversation_ui import wait_for_canvas_pixels

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / 'data/integration'
ids = json.loads((OUT/'sessions.json').read_text())
errors = []
checks = []
with sync_playwright() as p:
    browser = p.chromium.launch(executable_path=r'C:\Program Files\Google\Chrome\Application\chrome.exe', headless=True)
    page = browser.new_page(viewport={'width':1600,'height':1050})
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.goto('http://127.0.0.1:8777', wait_until='networkidle')
    desktop_started = time.monotonic()
    page.locator('[data-session="'+ids['targets']+'"]').click()
    frame = page.frame_locator('#desktop-viewer')
    canvas = frame.locator('#noVNC_container canvas')
    pixels = wait_for_canvas_pixels(page, canvas)
    desktop_ready_after_seconds = round(time.monotonic() - desktop_started, 3)
    assert [pixels['width'], pixels['height']] == [1280,800], pixels
    checks.append('Real noVNC decoded a 1280x800 framebuffer')
    checks.append('Real game framebuffer contains varied opaque pixels before screenshots')
    src = page.locator('#desktop-viewer').get_attribute('src')
    assert 'view_only=1' in src
    checks.append('Viewing defaults to read only')
    assert page.locator('#session-name').inner_text() == 'targets live verification'
    checks.append('Real session and events displayed')
    page.screenshot(path=str(OUT/'console-live.png'), full_page=True)
    canvas.screenshot(path=str(OUT/'viewer-live.png'))
    assert not errors, errors
    browser.close()
report = {'checks':checks, 'page_errors':errors, 'desktop_pixels':pixels,
          'desktop_ready_after_seconds':desktop_ready_after_seconds}
(OUT/'ui-live-report.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
print(json.dumps(report))
