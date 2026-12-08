"""Exercise real console CRUD on an isolated temporary conversation-memory note."""
import json
from pathlib import Path
import time

import httpx
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / 'data/integration'
OUT.mkdir(parents=True, exist_ok=True)
sid = json.loads((OUT/'sessions.json').read_text())['2048']
api = httpx.Client(base_url='http://127.0.0.1:8777', trust_env=False, timeout=20)
token = api.get('/api/control').json()['token']
api.headers['X-Control-Token'] = token
session = api.get('/api/sessions/'+sid).json()
sentinel = '<img src=x onerror="window.__memoryXss=1"> temporary memory check'
created = api.post(f'/api/sessions/{sid}/memory', json={'kind':'note','content':sentinel})
created.raise_for_status()
memory_id = created.json()['id']
errors = []
checks = []
try:
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=r'C:\Program Files\Google\Chrome\Application\chrome.exe', headless=True)
        page = browser.new_page(viewport={'width':1600,'height':1050})
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto('http://127.0.0.1:8777', wait_until='networkidle')
        page.locator(f'[data-session="{sid}"]').click()
        page.locator('[data-panel="memory"]').click()
        card = page.locator(f'[data-memory-card="{memory_id}"]')
        card.wait_for(state='visible')
        assert card.locator('img').count() == 0
        assert page.evaluate('window.__memoryXss === undefined')
        checks.append('Memory content is rendered as text')
        card.locator('[data-memory-edit]').click()
        textarea = card.locator('textarea')
        textarea.fill('temporary memory check edited')
        card.locator('button[type="submit"]').click()
        page.get_by_text('temporary memory check edited', exact=True).wait_for()
        checks.append('Memory edit works in the real console')
        page.screenshot(path=str(OUT/'memory-edited.png'), full_page=True)
        page.once('dialog', lambda dialog: dialog.accept())
        page.locator(f'[data-memory-card="{memory_id}"] [data-memory-delete]').click()
        page.locator(f'[data-memory-card="{memory_id}"]').wait_for(state='detached')
        checks.append('Memory delete works in the real console')
        assert not errors, errors
        browser.close()
    assert all(item['id'] != memory_id for item in api.get(f'/api/sessions/{sid}/memory').json())
finally:
    api.delete(f'/api/sessions/{sid}/memory/{memory_id}')
(OUT/'memory-ui-report.json').write_text(json.dumps({'checks':checks,'page_errors':errors},ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps({'checks':checks,'page_errors':errors},ensure_ascii=False))
