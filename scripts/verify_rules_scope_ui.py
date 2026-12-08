"""Verify conversation rules using intercepted APIs only; never call live APIs."""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / 'data' / 'integration'
CHROME = r'C:\Program Files\Google\Chrome\Application\chrome.exe'


class Sandbox:
    def __init__(self, page, report):
        self.page, self.report = page, report
        self.sessions = {sid: {
            'id': sid, 'game_id': 'same-url-metadata', 'name': 'Game ' + sid,
            'url': 'https://example.com/same-game', 'goal': 'Fixture only',
            'state': 'creating', 'events': [], 'viewer_url': '',
            'rules_text': 'DELETED CREATION RULE MUST NEVER RETURN',
        } for sid in ('A', 'B')}
        self.sessions['A']['memory_scope_notice'] = '旧的共享记忆已归档，不会自动导入。'
        self.rows = {
            'A': [self.row(101, 'A', 'Only A rule')],
            'B': [self.row(201, 'B', 'Only B rule')],
        }
        self.history, self.plans, self.pending = [], {}, []
        self.next_id = 300
        page.route('**/api/**', self.route)
        page.on('pageerror', lambda error: report['page_errors'].append(str(error)))

    @staticmethod
    def row(mid, sid, content, kind='rules'):
        return {'id': mid, 'session_id': sid, 'kind': kind, 'content': content,
                'source': 'user', 'created_at': '2026-12-06T00:00:00+00:00'}

    def plan(self, method, path, *, hold=False, status=200, payload=None):
        self.plans.setdefault((method, path), []).append(
            {'hold': hold, 'status': status, 'payload': payload})

    def wait_pending(self):
        for _ in range(100):
            if self.pending:
                return
            self.page.wait_for_timeout(30)
        raise AssertionError('Expected delayed fixture request')

    def release(self):
        route, plan, payload = self.pending.pop(0)
        route.fulfill(status=plan['status'], json=plan['payload'] if plan['payload'] is not None else payload)

    def route(self, route):
        request = route.request
        method, path = request.method, urlsplit(request.url).path
        body = request.post_data_json if request.post_data else None
        self.history.append((method, path, deepcopy(body)))
        plans = self.plans.get((method, path), [])
        plan = plans.pop(0) if plans else {'hold': False, 'status': 200, 'payload': None}
        payload, allowed = None, True
        pieces = path.strip('/').split('/')
        sid = pieces[2] if len(pieces) >= 3 and pieces[:2] == ['api', 'sessions'] else None
        if method == 'GET' and path == '/api/control':
            payload = {'token': 'rules-fixture-token'}
        elif method == 'GET' and path == '/api/health':
            payload = {'ok': True, 'model_configured': False}
        elif method == 'GET' and path == '/api/sessions':
            payload = list(deepcopy(self.sessions).values())
        elif sid in self.sessions and method == 'GET' and len(pieces) == 3:
            payload = {**deepcopy(self.sessions[sid]), 'memories': deepcopy(self.rows[sid])}
        elif sid in self.sessions and method == 'GET' and pieces[3:] == ['messages']:
            payload = []
        elif sid in self.sessions and pieces[3:4] == ['memory']:
            rows = self.rows[sid]
            if method == 'GET' and len(pieces) == 4:
                payload = deepcopy(rows)
            elif method == 'POST' and len(pieces) == 4 and body.get('kind') in ('rules', 'note'):
                self.next_id += 1
                item = self.row(self.next_id, sid, body['content'], body['kind'])
                if plan['status'] < 300:
                    rows.insert(0, item)
                    if body['kind'] in ('rule', 'rules'):
                        self.sessions[sid].pop('memory_scope_notice', None)
                payload = {'id': item['id']}
            elif method in ('PATCH', 'DELETE') and len(pieces) == 5:
                row = next((row for row in rows if row['id'] == int(pieces[4])), None)
                if row is None:
                    plan['status'], payload = 404, {'detail': 'Unknown memory'}
                elif method == 'PATCH':
                    row['content'] = body['content']
                    payload = deepcopy(row)
                else:
                    rows.remove(row)
                    plan['status'], payload = 204, None
            else:
                allowed = False
        else:
            allowed = False
        if not allowed:
            self.report['unexpected_api'].append(method + ' ' + path)
            route.fulfill(status=405, json={'detail': 'Unspecified fixture API blocked'})
        elif plan['hold']:
            self.pending.append((route, plan, payload))
        elif plan['status'] == 204:
            route.fulfill(status=204)
        else:
            route.fulfill(status=plan['status'], json=plan['payload'] if plan['payload'] is not None else payload)


def run(page, sandbox, report):
    def check(description):
        report['checks'].append(description)

    def select(sid):
        page.locator(f'[data-session="{sid}"]').click()
        expect(page.locator('#session-name')).to_have_text('Game ' + sid)
        expect(page.locator('#session-workspace')).not_to_have_attribute('inert', '')

    def context():
        page.locator('#tab-context').click()

    def poll():
        before = len(sandbox.history)
        for _ in range(100):
            if any(method == 'GET' and path.endswith('/memory') for method, path, _ in sandbox.history[before:]):
                break
            page.wait_for_timeout(50)
        else:
            raise AssertionError('Periodic memory poll did not run')
        page.wait_for_timeout(150)

    context()
    expect(page.locator('#rules-form')).to_be_visible()
    expect(page.locator('#rules-content')).to_have_attribute('maxlength', '20000')
    expect(page.locator('#rules-list')).to_contain_text('Only A rule')
    expect(page.locator('#rules-list')).not_to_contain_text('Only B rule')
    expect(page.locator('#rules-list')).not_to_contain_text('DELETED CREATION RULE')
    expect(page.locator('#memory-scope-notice')).to_contain_text('旧的共享记忆已归档')
    check('Explicit scoped rules form renders stored rules and the archive notice only')

    draft = 'Draft A <img src=x onerror="window.__rulesXss=1">'
    page.locator('#rules-content').fill(draft)
    page.locator('#rules-content').evaluate('(e) => { window.__rulesEditor = e; e.setSelectionRange(2, 9); }')
    poll()
    assert page.locator('#rules-content').evaluate(
        '(e) => e === window.__rulesEditor && e.value === ' + json.dumps(draft) + ' && e === document.activeElement && e.selectionStart === 2 && e.selectionEnd === 9')
    select('B')
    expect(page.locator('#rules-content')).to_have_value('')
    expect(page.locator('#rules-list')).to_contain_text('Only B rule')
    expect(page.locator('#memory-scope-notice')).to_be_hidden()
    page.locator('#rules-content').fill('Draft B')
    select('A')
    expect(page.locator('#rules-content')).to_have_value(draft)
    check('Same-URL conversations have separate rules and drafts; polling preserves the editor and selection')

    sandbox.plan('POST', '/api/sessions/A/memory', status=500, payload={'detail': 'Fixture failure'})
    page.locator('#rules-save').click()
    expect(page.locator('#rules-error')).to_contain_text('Fixture failure')
    expect(page.locator('#rules-content')).to_have_value(draft)
    expect(page.locator('#rules-save')).to_be_enabled()
    page.locator('#rules-save').click()
    expect(page.locator('#rules-content')).to_have_value('')
    expect(page.locator('#rules-list')).to_contain_text(draft)
    expect(page.locator('#rules-status')).to_contain_text('已保存')
    assert page.locator('#rules-list img, #rules-list script').count() == 0
    assert page.evaluate('window.__rulesXss === undefined')
    check('Failed save retains its draft; retry saves literal safe text through the session route')

    page.locator('#rules-content').fill('Submitted rule before delayed refresh')
    sandbox.plan('POST', '/api/sessions/A/memory', hold=True)
    page.locator('#rules-save').click()
    sandbox.wait_pending()
    sandbox.plan('GET', '/api/sessions/A', hold=True)
    sandbox.release()
    sandbox.wait_pending()
    assert sandbox.pending[0][0].request.url.endswith('/api/sessions/A')
    select('B')
    expect(page.locator('#rules-content')).to_have_value('Draft B')
    sandbox.release()
    select('A')
    expect(page.locator('#rules-content')).to_have_value('')
    expect(page.locator('#rules-status')).to_contain_text('已保存')
    check('Switching during the post-save detail refresh cannot restore the submitted rule as a draft')

    page.locator('#tab-memory').click()
    card = page.locator('[data-memory-card="101"]')
    card.locator('[data-memory-edit]').click()
    card.locator('textarea').fill('Edited A rule')
    card.locator('button[type="submit"]').click()
    expect(card.locator('.memory-content')).to_have_text('Edited A rule')
    context()
    expect(page.locator('#rules-list')).to_contain_text('Edited A rule')
    page.locator('#tab-memory').click()
    page.once('dialog', lambda dialog: dialog.accept())
    card.locator('[data-memory-delete]').click()
    expect(card).to_have_count(0)
    context()
    expect(page.locator('#rules-list')).not_to_contain_text('Edited A rule')
    for row in list(sandbox.rows['A']):
        page.locator('#tab-memory').click()
        page.once('dialog', lambda dialog: dialog.accept())
        page.locator(f'[data-memory-delete="{row["id"]}"]').click()
        expect(page.locator(f'[data-memory-card="{row["id"]}"]')).to_have_count(0)
    context()
    poll()
    expect(page.locator('#rules-list .rule-item')).to_have_count(0)
    expect(page.locator('#rules-list')).not_to_contain_text('DELETED CREATION RULE')
    check('Memory controls edit/delete stored rules; deleting every rule never resurrects creation text')

    page.locator('#rules-content').fill('Submitted A rule')
    sandbox.plan('POST', '/api/sessions/A/memory', hold=True)
    page.locator('#rules-save').click()
    sandbox.wait_pending()
    expect(page.locator('#rules-save')).to_be_disabled()
    select('B')
    expect(page.locator('#rules-content')).to_have_value('Draft B')
    expect(page.locator('#rules-save')).to_be_enabled()
    select('A')
    expect(page.locator('#rules-save')).to_be_disabled()
    page.locator('#rules-content').fill('Newer A draft while saving')
    select('B')
    sandbox.release()
    expect(page.locator('#rules-content')).to_have_value('Draft B')
    expect(page.locator('#rules-status')).not_to_contain_text('已保存')
    select('A')
    expect(page.locator('#rules-content')).to_have_value('Newer A draft while saving')
    expect(page.locator('#rules-status')).to_contain_text('尚未保存')
    expect(page.locator('#rules-save')).to_be_enabled()
    check('Delayed save has per-session pending state and preserves newer edits without updating the other conversation')

    sandbox.plan('GET', '/api/sessions/A/memory', hold=True)
    page.locator('#refresh-all').click()
    sandbox.wait_pending()
    select('B')
    sandbox.release()
    expect(page.locator('#rules-list')).to_contain_text('Only B rule')
    expect(page.locator('#rules-list')).not_to_contain_text('Submitted A rule')
    check('A stale memory response cannot replace rules after switching conversations')

    context()
    for width, height in ((1600, 1050), (820, 1050), (390, 844)):
        page.set_viewport_size({'width': width, 'height': height})
        page.locator('#rules-content').scroll_into_view_if_needed()
        metric = page.locator('#rules-form').evaluate('''(form) => ({
            width: innerWidth, pageWidth: document.documentElement.scrollWidth,
            left: form.getBoundingClientRect().left, right: form.getBoundingClientRect().right,
            clientWidth: form.clientWidth, scrollWidth: form.scrollWidth,
        })''')
        report['metrics'].append(metric)
        assert metric['pageWidth'] <= width and metric['left'] >= 0 and metric['right'] <= width
        assert metric['scrollWidth'] <= metric['clientWidth'] + 1
        page.screenshot(path=str(OUT / f'rules-scope-ui-{width}.png'), full_page=True)
    check('Rules composer stays within desktop, tablet and mobile viewports')
    assert not report['unexpected_api'], report['unexpected_api']
    assert not report['page_errors'], report['page_errors']
    assert all('/api/games/' not in path for _, path, _ in sandbox.history)
    report['mutations'] = [row for row in sandbox.history if row[0] != 'GET']
    check('Every API read/write was intercepted; no game routes, real model, Docker or settings operations ran')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', default='http://127.0.0.1:8777')
    parser.add_argument('--chrome', default=CHROME)
    parser.add_argument('--phase', choices=('red', 'verified'), default='verified')
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    report = {'phase': args.phase, 'checks': [], 'page_errors': [], 'unexpected_api': [],
              'metrics': [], 'api_interception': 'All /api/** requests fulfilled locally'}
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=args.chrome, headless=True)
            page = browser.new_page(viewport={'width': 1600, 'height': 1050})
            page.set_default_timeout(5000)
            sandbox = Sandbox(page, report)
            page.add_init_script('localStorage.setItem("game-desk-session", "A")')
            try:
                page.goto(args.base_url, wait_until='networkidle')
                run(page, sandbox, report)
                report['passed'] = True
            finally:
                browser.close()
    except Exception as error:
        report['passed'], report['failure'] = False, str(error)
    (OUT / f'rules-scope-ui-{args.phase}-report.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=True))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
