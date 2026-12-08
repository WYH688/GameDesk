"""Verify noVNC switches from live read-only viewing to real manual input."""
import json
from pathlib import Path
import sys
import time

import httpx
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_live import desktop

OUT = ROOT / 'data/integration'
OUT.mkdir(parents=True, exist_ok=True)
api = httpx.Client(base_url='http://127.0.0.1:8777', trust_env=False, timeout=20)
api.headers['X-Control-Token'] = api.get('/api/control').json()['token']
created = api.post('/api/sessions', json={
    'url':'http://127.0.0.1:8777/demos/targets/',
    'name':'temporary manual-control verification',
    'goal':'Manual-control smoke test only.',
})
created.raise_for_status()
sid = created.json()['id']
errors = []
checks = []
try:
    for _ in range(90):
        session = api.get('/api/sessions/'+sid).json()
        if session['state'] != 'creating':
            break
        time.sleep(1)
    assert session['state'] == 'ready', session.get('error')
    client = desktop(sid)
    before = client.observe()
    assert '開始遊戲' in before['text'] or '开始游戏' in before['text']
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=r'C:\Program Files\Google\Chrome\Application\chrome.exe', headless=True)
        page = browser.new_page(viewport={'width':1600,'height':1050})
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto('http://127.0.0.1:8777', wait_until='networkidle')
        page.locator(f'[data-session="{sid}"]').click()
        frame = page.frame_locator('#desktop-viewer')
        canvas = frame.locator('#noVNC_container canvas')
        canvas.wait_for(state='visible', timeout=30000)
        assert 'view_only=1' in page.locator('#desktop-viewer').get_attribute('src')
        checks.append('Fresh noVNC viewer starts read only')
        page.locator('#manual-control').click()
        page.wait_for_function("document.querySelector('#desktop-viewer').src.includes('view_only=0')", timeout=10000)
        canvas = page.frame_locator('#desktop-viewer').locator('#noVNC_container canvas')
        canvas.wait_for(state='visible', timeout=30000)
        box = canvas.bounding_box()
        # The button is centered at 50% x and about 44% y of the 1280x800 desktop.
        canvas.click(position={'x':box['width']*0.5,'y':box['height']*0.4425})
        for _ in range(40):
            after = client.observe()
            if '游戏进行中' in after['text'] or '遊戲進行中' in after['text'] or '下一个目标 1' in after['text'] or '下一個目標 1' in after['text']:
                break
            time.sleep(.25)
        assert after['text'] != before['text'], 'Manual viewer input did not change the virtual game'
        assert any(marker in after['text'] for marker in ['游戏进行中','遊戲進行中','下一个目标 1','下一個目標 1']), after['text'][:800]
        checks.append('Manual noVNC mouse click reached only the temporary virtual game')
        page.screenshot(path=str(OUT/'manual-live.png'), full_page=True)
        assert not errors, errors
        browser.close()
    (OUT/'manual-live-report.json').write_text(json.dumps({'checks':checks,'page_errors':errors},ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'checks':checks,'page_errors':errors},ensure_ascii=False))
finally:
    api.delete('/api/sessions/'+sid)
