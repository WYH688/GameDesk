"""Verify sidebar conversation deletion against isolated, intercepted APIs.

Only local static assets are served. Sessions, deletions, screenshots, and all
API responses are fixtures; no game, model, application service, or database is
used. The pending-delete case also exercises polling and selection changes.
"""
import argparse
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import time
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / 'data' / 'integration'
CHROME = r'C:\Program Files\Google\Chrome\Application\chrome.exe'
TOKEN = 'session-delete-fixture-token'


@contextmanager
def static_server():
    class StaticHandler(SimpleHTTPRequestHandler):
        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0),
                                 partial(StaticHandler, directory=str(ROOT / 'game_desktop')))
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}'
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--chrome', default=CHROME)
    parser.add_argument('--phase', choices=('red', 'green', 'verified'), default='verified')
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    prefix = f'session-delete-ui-{args.phase}'
    report = {'checks': [], 'page_errors': [], 'unexpected_requests': [],
              'delete_requests': [], 'confirmation_messages': []}
    budget = {'max_steps': 30, 'max_calls': 30, 'max_seconds': 300}
    sessions = [{
        'id': sid, 'game_id': 'fixture-' + sid, 'name': name,
        'url': f'https://example.com/{sid}', 'state': state,
        'goal': 'Fixture only', 'viewer_url': '', 'events': [],
        'steps': 0, 'calls': 0, 'elapsed_seconds': 0, 'budget': dict(budget),
        'outcome': '', 'error': '',
    } for sid, name, state in (
        ('a', '当前游戏', 'ready'), ('b', '中国象棋2 <测试>', 'error'),
        ('c', '准备中的游戏', 'creating'), ('d', '保留的游戏', 'ready'),
    )]
    pending = {}
    sessions[1]['error'] = 'Model API request failed (ReadTimeout)'
    behavior = {'b': 'error', 'a': 'delay'}
    observed = {'session_reads': 0}
    list_reads = {'delay_next': False}
    detail_reads = {'delay_next': ''}
    page = None

    def check(condition, description):
        assert condition, description
        report['checks'].append(description)

    def settle(predicate, description):
        deadline = time.monotonic() + 5
        while not predicate():
            assert time.monotonic() < deadline, description
            page.wait_for_timeout(10)

    with static_server() as origin, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.chrome, headless=True)
        try:
            page = browser.new_page(viewport={'width': 1600, 'height': 1050})
            page.set_default_timeout(5000)
            page.on('pageerror', lambda error: report['page_errors'].append(str(error)))

            def fixture(route):
                request = route.request
                parsed = urlsplit(request.url)
                path, method = parsed.path, request.method
                if parsed.hostname == 'fonts.googleapis.com' and method == 'GET':
                    route.fulfill(content_type='text/css', body='')
                    return
                if request.url.startswith(origin + '/') and method == 'GET' and path in (
                    '/static/index.html', '/static/app.js', '/static/app.css',
                ):
                    route.continue_()
                    return
                if method == 'GET':
                    reads = {
                        '/api/control': {'token': TOKEN},
                        '/api/health': {'ok': True, 'model_configured': True},
                        '/api/sessions': sessions,
                    }
                    if path == '/api/sessions':
                        observed['session_reads'] += 1
                        if list_reads['delay_next']:
                            list_reads['delay_next'] = False
                            pending['list'] = (route, json.loads(json.dumps(sessions)))
                            return
                    for session in sessions:
                        base = '/api/sessions/' + session['id']
                        reads.update({base: session, base + '/messages': [], base + '/memory': []})
                    if detail_reads['delay_next'] and path == '/api/sessions/' + detail_reads['delay_next']:
                        detail_reads['delay_next'] = ''
                        pending['detail'] = route
                        return
                    if path in reads:
                        route.fulfill(json=reads[path])
                        return
                    if path.endswith('/screenshot'):
                        route.fulfill(content_type='image/svg+xml', body=(
                            '<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="800">'
                            '<rect width="1280" height="800" fill="#edf1e8"/></svg>'
                        ))
                        return
                if method == 'DELETE' and path.startswith('/api/sessions/'):
                    assert request.headers.get('x-control-token') == TOKEN, 'Deletion needs control token'
                    sid = path.removeprefix('/api/sessions/')
                    assert '/' not in sid, 'Deletion must use the existing session endpoint'
                    report['delete_requests'].append(sid)
                    if behavior.get(sid) == 'error':
                        route.fulfill(status=409, json={'detail': 'Fixture worker is still stopping'})
                    elif behavior.get(sid) == 'delay':
                        pending[sid] = route
                    else:
                        sessions[:] = [session for session in sessions if session['id'] != sid]
                        route.fulfill(json={'deleted': True})
                    return
                report['unexpected_requests'].append(f'{method} {request.url}')
                route.abort('blockedbyclient')

            page.route('**/*', fixture)
            page.goto(origin + '/static/index.html', wait_until='networkidle')
            expect(page.locator('#session-name')).to_have_text('当前游戏')
            delete_b = page.locator('[data-session-delete="b"]')
            expect(delete_b).to_be_visible(timeout=1500 if args.phase == 'red' else 5000)
            expect(delete_b).to_have_attribute('aria-label', '删除「中国象棋2 <测试>」')
            check(delete_b.locator('xpath=..').locator('[data-session="b"]').count() == 1,
                  'Each sidebar row has separate sibling selection and deletion buttons')
            check(page.locator('button button').count() == 0, 'Sidebar has no nested buttons')
            expect(page.locator('[data-session-delete="c"]')).to_be_disabled()
            report['checks'].append('Creating conversations cannot be deleted from the list')

            # Check multiple rows before deleting fixtures. A single remaining
            # row cannot expose flex-shrinking wrappers and overlapping buttons.
            page.set_viewport_size({'width': 390, 'height': 844})
            mobile_rows = page.locator('.session-row').evaluate_all('''(rows) => rows.map(row => {
                const rect = element => {
                    const bounds = element.getBoundingClientRect();
                    return {left: bounds.left, right: bounds.right, width: bounds.width};
                };
                const select = row.querySelector('[data-session]');
                return {row: rect(row), select: rect(select),
                    remove: rect(row.querySelector('[data-session-delete]')),
                    title: rect(select.querySelector('.session-item-title span:last-child')),
                    subtitle: rect(select.querySelector('small')),
                    paddingRight: parseFloat(getComputedStyle(select).paddingRight)};
            })''')
            report['mobile_rows'] = mobile_rows
            check(len(mobile_rows) == 4 and all(row['row']['width'] >= row['select']['width'] - .5
                  for row in mobile_rows), 'At 390px each of four row wrappers contains its selection button')
            check(all(current['select']['right'] <= following['select']['left']
                      for current, following in zip(mobile_rows, mobile_rows[1:])),
                  'At 390px neighboring conversation selection buttons do not overlap')
            check(all(row['paddingRight'] >= 65 and
                      row['title']['right'] <= row['remove']['left'] - 2 and
                      row['subtitle']['right'] <= row['remove']['left'] - 2
                      for row in mobile_rows),
                  'At 390px every row reserves room so title and subtitle do not reach the delete button')
            page.locator('[data-session-delete="d"]').scroll_into_view_if_needed()
            check(page.locator('#session-list').evaluate('''list => {
                const bounds = list.getBoundingClientRect();
                const remove = list.querySelector('[data-session-delete="d"]').getBoundingClientRect();
                const select = list.querySelector('[data-session="d"]').getBoundingClientRect();
                const removeTarget = document.elementFromPoint((remove.left + remove.right) / 2,
                    (remove.top + remove.bottom) / 2)?.closest('[data-session-delete]');
                const selectTarget = document.elementFromPoint(select.left + 20,
                    (select.top + select.bottom) / 2)?.closest('[data-session]');
                return list.scrollLeft > 0 && remove.left >= bounds.left && remove.right <= bounds.right
                    && removeTarget?.dataset.sessionDelete === 'd' && selectTarget?.dataset.session === 'd';
            }'''), 'At 390px horizontal scrolling reaches the final row with separate selection and delete targets')
            check(page.evaluate('document.documentElement.scrollWidth <= innerWidth'),
                  'At 390px four conversations remain inside the page width')
            page.screenshot(path=str(OUT / f'{prefix}-mobile-list.png'), full_page=True)
            page.set_viewport_size({'width': 1600, 'height': 1050})

            page.locator('[data-session="b"]').click()
            expect(page.locator('#session-error')).to_be_visible()
            expect(page.locator('#session-error')).to_contain_text('ReadTimeout')
            expect(page.locator('#session-error')).to_contain_text('超时')
            expect(page.locator('#session-error')).to_contain_text('开始 Agent')
            report['checks'].append('ReadTimeout displays an actionable Chinese explanation with the restart control')
            page.locator('[data-session="a"]').click()
            expect(page.locator('#session-name')).to_have_text('当前游戏')

            # Cancellation must not issue DELETE or select the target row.
            def dismiss(dialog):
                report['confirmation_messages'].append(dialog.message)
                dialog.dismiss()

            page.once('dialog', dismiss)
            delete_b.click()
            expect(page.locator('#session-name')).to_have_text('当前游戏')
            check(not report['delete_requests'], 'Cancel keeps the row and current selection without a mutation')
            check('中国象棋2 <测试>' in report['confirmation_messages'][-1],
                  'Confirmation identifies the exact conversation, including literal markup-like text')
            check(all(word in report['confirmation_messages'][-1] for word in ('桌面', '消息', '记忆', '无法撤销')),
                  'Confirmation explains desktop and conversation-data removal is permanent')

            # A backend rejection keeps data visible and permits a later retry.
            page.once('dialog', lambda dialog: dialog.accept())
            delete_b.click()
            expect(page.locator('#notice')).to_contain_text('Fixture worker is still stopping')
            expect(delete_b).to_be_enabled()
            expect(page.locator('#session-name')).to_have_text('当前游戏')
            check(report['delete_requests'] == ['b'], 'A rejected deletion issues one request and retains the row')

            # Deleting another conversation must preserve selected content/draft.
            page.locator('#conversation-input').fill('保留当前未发送内容')
            behavior.pop('b')
            page.once('dialog', lambda dialog: dialog.accept())
            delete_b.click()
            expect(delete_b).to_have_count(0)
            expect(page.locator('#session-count')).to_have_text('3')
            expect(page.locator('#session-name')).to_have_text('当前游戏')
            expect(page.locator('#conversation-input')).to_have_value('保留当前未发送内容')
            check(report['delete_requests'] == ['b', 'b'],
                  'Deleting an unselected conversation preserves the active conversation and its draft')

            # Start via the existing toolbar and hold DELETE while list polling
            # rebuilds the row; both controls must share a per-session guard.
            page.once('dialog', lambda dialog: dialog.accept())
            page.locator('#delete-session').click()
            page.wait_for_function('document.querySelector("[data-session-delete=\\"a\\"]").disabled')
            expect(page.locator('#delete-session')).to_be_disabled()
            expect(page.locator('[data-session-delete="a"]')).to_be_disabled()
            check('a' in pending, 'Toolbar deletion reaches the same pending session endpoint')
            sessions[0]['state'] = 'stopped'
            previous_reads = observed['session_reads']
            page.locator('#refresh-all').click()
            expect(page.locator('[data-session="a"]')).to_contain_text('已停止')
            check(observed['session_reads'] > previous_reads, 'Normal refresh repaints the list during pending deletion')
            expect(page.locator('[data-session-delete="a"]')).to_be_disabled()
            expect(page.locator('#delete-session')).to_be_disabled()
            page.locator('[data-session-delete="a"]').dispatch_event('click')
            check(report['delete_requests'].count('a') == 1, 'Pending deletion cannot be submitted twice after list refresh')

            page.locator('[data-session="d"]').click()
            expect(page.locator('#session-name')).to_have_text('保留的游戏')
            page.locator('#conversation-input').fill('删除完成时保留这个草稿')
            # A refresh may already be in flight when DELETE succeeds. Return
            # its pre-delete list late to ensure it cannot resurrect the row.
            list_reads['delay_next'] = True
            page.locator('#refresh-all').click()
            settle(lambda: 'list' in pending, 'Could not capture a pre-delete session-list request')
            sessions[:] = [session for session in sessions if session['id'] != 'a']
            pending.pop('a').fulfill(json={'deleted': True})
            expect(page.locator('[data-session="a"]')).to_have_count(0)
            expect(page.locator('#session-count')).to_have_text('2')
            expect(page.locator('#session-name')).to_have_text('保留的游戏')
            expect(page.locator('#conversation-input')).to_have_value('删除完成时保留这个草稿')
            check(report['delete_requests'].count('a') == 1,
                  'Finishing a delete after a selection change preserves the new selection and draft')
            stale_route, stale_sessions = pending.pop('list')
            with page.expect_event('requestfinished', lambda request: request.url == origin + '/api/sessions'):
                stale_route.fulfill(json=stale_sessions)
            page.wait_for_timeout(100)
            expect(page.locator('[data-session="a"]')).to_have_count(0)
            expect(page.locator('#session-count')).to_have_text('2')
            expect(page.locator('#session-name')).to_have_text('保留的游戏')
            expect(page.locator('#conversation-input')).to_have_value('删除完成时保留这个草稿')
            report['checks'].append('A session list fetched before deletion cannot restore the deleted row or change selection')

            # A currently selected conversation falls back to the remaining row.
            # Its previous detail GET can still fail after that successful
            # deletion; this no longer describes the current service status.
            detail_reads['delay_next'] = 'd'
            page.locator('#refresh-all').click()
            settle(lambda: 'detail' in pending, 'Could not capture a pre-delete conversation detail request')
            expect(page.locator('#runtime-status')).to_contain_text('本地运行环境已连接')
            page.once('dialog', lambda dialog: dialog.accept())
            page.locator('[data-session-delete="d"]').click()
            expect(page.locator('[data-session="d"]')).to_have_count(0)
            expect(page.locator('#session-name')).to_have_text('准备中的游戏')
            expect(page.locator('#session-count')).to_have_text('1')
            report['checks'].append('Deleting the selected conversation selects the remaining conversation')
            with page.expect_event('requestfinished', lambda request: request.url == origin + '/api/sessions/d'):
                pending.pop('detail').fulfill(status=404, json={'detail': 'Session was deleted'})
            page.wait_for_timeout(100)
            expect(page.locator('#runtime-status')).to_contain_text('本地运行环境已连接')
            expect(page.locator('#session-name')).to_have_text('准备中的游戏')
            report['checks'].append('A pre-delete detail GET returning 404 does not mark the service disconnected')

            sessions[0]['state'] = 'ready'
            page.locator('#refresh-all').click()
            expect(page.locator('[data-session-delete="c"]')).to_be_enabled()
            page.screenshot(path=str(OUT / f'{prefix}.png'), full_page=True)
            for width, height in ((820, 1050), (390, 844)):
                page.set_viewport_size({'width': width, 'height': height})
                expect(page.locator('[data-session-delete="c"]')).to_be_visible()
                check(page.evaluate('document.documentElement.scrollWidth <= innerWidth'),
                      f'{width}px list keeps its delete control without horizontal overflow')

            page.once('dialog', lambda dialog: dialog.accept())
            page.locator('[data-session-delete="c"]').click()
            expect(page.locator('#session-count')).to_have_text('0')
            expect(page.locator('#welcome')).to_be_visible()
            expect(page.locator('#session-workspace')).to_be_hidden()
            expect(page.locator('#inspector')).to_be_hidden()
            check(page.evaluate('localStorage.getItem("game-desk-session")') == '',
                  'Deleting the last conversation clears selection and shows the welcome page')
            check(report['delete_requests'] == ['b', 'b', 'a', 'd', 'c'],
                  'Only intended fixture session deletions were sent')
            check(not report['unexpected_requests'], 'All network traffic used static assets or intercepted fixtures')
            check(not report['page_errors'], 'Browser emitted no page errors')
            report['passed'] = True
        except Exception as error:
            report.update(passed=False, failure=str(error))
            if page and not page.is_closed():
                page.screenshot(path=str(OUT / f'{prefix}-failure.png'), full_page=True)
            raise
        finally:
            browser.close()
            (OUT / f'{prefix}-report.json').write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
            print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
