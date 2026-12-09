"""Verify waiting controls and JSON-mode settings using intercepted APIs.

Starts an ephemeral static file server. No application server, model, desktop,
or database is used, and unspecified network requests are blocked.
"""
import argparse
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / 'data' / 'integration'
CHROME = r'C:\Program Files\Google\Chrome\Application\chrome.exe'
SID = 'waiting-ui-fixture'
TOKEN = 'waiting-fixture-control-token'
SESSION_PATH = f'/api/sessions/{SID}'


@contextmanager
def static_server():
    class StaticHandler(SimpleHTTPRequestHandler):
        def log_message(self, *_args):
            pass

    handler = partial(StaticHandler, directory=str(ROOT / 'game_desktop'))
    server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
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
    prefix = f'waiting-ui-{args.phase}'
    report = {'checks': [], 'page_errors': [], 'unexpected_requests': [],
              'mutations': [], 'settings_mutations': [], 'screenshot': f'{prefix}.png'}
    session = {
        'id': SID, 'game_id': 'waiting-game', 'name': 'Waiting UI fixture',
        'url': 'https://example.com/game', 'state': 'waiting',
        'goal': 'Play the next level', 'viewer_url': '', 'events': [],
        'steps': 2, 'calls': 2, 'elapsed_seconds': 1,
        'budget': {'max_steps': 30, 'max_calls': 30, 'max_seconds': 300},
        'outcome': 'done', 'error': '',
    }
    settings_fields = ('base_url', 'model', 'vision', 'json_mode', 'request_timeout', 'max_retries', 'default_budget')
    settings = {
        'base_url': 'https://fixture.example/v1', 'model': 'fixture-model',
        'vision': True, 'json_mode': True, 'request_timeout': 45, 'max_retries': 3,
        'default_budget': dict(session['budget']),
        'sources': {field: 'default' for field in settings_fields},
        'read_only': {field: False for field in settings_fields},
        'has_api_key': True, 'api_key_source': 'dpapi', 'key_read_only': False,
    }
    messages = []
    page = None

    def check(condition, description):
        assert condition, description
        report['checks'].append(description)

    with static_server() as origin, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.chrome, headless=True)
        try:
            page = browser.new_page(viewport={'width': 1600, 'height': 1050})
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
                reads = {
                    '/api/control': {'token': TOKEN},
                    '/api/health': {'ok': True, 'model_configured': True},
                    '/api/settings': settings,
                    '/api/sessions': [session],
                    SESSION_PATH: session,
                    SESSION_PATH + '/messages': messages,
                    SESSION_PATH + '/memory': [],
                }
                if method == 'GET' and path in reads:
                    route.fulfill(json=reads[path])
                    return
                if (method == 'PATCH' and path == '/api/settings'
                        and request.headers.get('x-control-token') == TOKEN):
                    body = request.post_data_json
                    assert isinstance(body['json_mode'], bool), 'JSON-mode setting must be a boolean'
                    settings.update(body)
                    settings['sources'].update({field: 'config' for field in body})
                    report['settings_mutations'].append(body)
                    route.fulfill(json=settings)
                    return
                if method == 'GET' and path == SESSION_PATH + '/screenshot':
                    route.fulfill(content_type='image/svg+xml', body=(
                        '<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="800">'
                        '<rect width="1280" height="800" fill="#edf1e8"/>'
                        '<text x="60" y="100" font-size="30" fill="#687462">'
                        'Deterministic desktop fixture</text></svg>'
                    ))
                    return
                if method == 'POST' and request.headers.get('x-control-token') == TOKEN:
                    action = path.removeprefix(SESSION_PATH + '/')
                    body = request.post_data_json if request.post_data else None
                    if path == SESSION_PATH + '/messages':
                        row = {'id': len(messages) + 1, 'session_id': SID, 'role': 'user',
                               'content': body['content'], 'status': 'processing',
                               'error': '', 'metadata': {}, 'created_at': '2026-12-08T00:00:00Z'}
                        messages.append(row)
                        session.update(state='running', steps=0, calls=0, outcome='')
                        payload = row
                    elif path.startswith(SESSION_PATH + '/') and action in (
                        'start', 'pause', 'resume', 'stop', 'manual',
                    ):
                        session['state'] = {'start': 'running', 'resume': 'running',
                                            'pause': 'paused', 'stop': 'stopped',
                                            'manual': 'manual'}[action]
                        payload = session
                    else:
                        action = None
                    if action:
                        report['mutations'].append({'action': action, 'body': body})
                        route.fulfill(json=payload)
                        return
                report['unexpected_requests'].append(f'{method} {request.url}')
                route.abort('blockedbyclient')

            page.route('**/*', fixture)
            page.goto(origin + '/static/index.html', wait_until='networkidle')
            expect(page.locator('#session-name')).to_have_text(session['name'])

            controls = ('start-agent', 'pause-agent', 'resume-agent', 'stop-agent', 'manual-control')

            def visible_controls():
                return {control for control in controls if page.locator('#' + control).is_visible()}

            def assert_controls(state, label, expected):
                expect(page.locator('#session-state')).to_have_text(label)
                check(visible_controls() == set(expected),
                      f'{state} controls: expected {set(expected)}, got {visible_controls()}')
                for control in expected:
                    expect(page.locator('#' + control)).to_be_enabled()

            initial = {
                'label': page.locator('#session-state').inner_text(),
                'sidebar_label': '等待指令' in page.locator(f'[data-session="{SID}"]').inner_text(),
                'start': page.locator('#start-agent').is_visible(),
                'stop': page.locator('#stop-agent').is_visible(),
                'composer': page.locator('#conversation-input').is_editable(),
                'send': page.locator('#conversation-send').is_enabled(),
            }
            report['initial_waiting'] = initial
            check(initial == {'label': '等待指令', 'sidebar_label': True,
                              'start': True, 'stop': True, 'composer': True, 'send': True},
                  f'Waiting shows its Chinese label, Start, Stop, and usable composer: {initial}')
            assert_controls('waiting', '等待指令', ('start-agent', 'stop-agent', 'manual-control'))
            check(page.locator('#session-state').evaluate('''(label) => {
                const waiting = getComputedStyle(label).color;
                label.className = 'state-label';
                const normal = getComputedStyle(label).color;
                label.className = 'state-label waiting';
                return waiting !== normal;
            }'''), 'Waiting has a distinct rendered status color')

            composer = page.locator('#conversation-input')
            instruction = 'Continue with the next level'
            composer.fill(instruction)
            page.locator('#conversation-send').click()
            expect(page.locator('#conversation-messages')).to_contain_text(instruction)
            assert_controls('running after send', '运行中', ('pause-agent', 'stop-agent', 'manual-control'))
            check(report['mutations'] == [{'action': 'messages', 'body': {'content': instruction}}],
                  'Waiting composer sends the selected session instruction with the control token')
            expect(composer).to_have_value('')

            draft = 'Keep this follow-up draft'
            composer.fill(draft)
            composer.focus()
            messages[0]['status'] = 'processed'
            session.update(state='waiting', outcome='done', steps=1, calls=1)
            # The normal polling path must repaint the returning idle state.
            assert_controls('waiting after completion', '等待指令', ('start-agent', 'stop-agent', 'manual-control'))
            expect(page.locator('[data-message-status="processed"]')).to_contain_text(instruction)
            expect(composer).to_have_value(draft)
            expect(composer).to_be_focused()
            expect(page.locator('#conversation-send')).to_be_enabled()
            report['checks'].append('Polling completes waiting -> send -> running -> waiting and preserves draft/focus')

            page.locator('#stop-agent').click()
            assert_controls('stopped', '已停止', ('start-agent', 'manual-control'))
            page.locator('#start-agent').click()
            assert_controls('explicit start', '运行中', ('pause-agent', 'stop-agent', 'manual-control'))
            page.locator('#pause-agent').click()
            assert_controls('paused', '已暂停', ('resume-agent', 'stop-agent', 'manual-control'))
            page.locator('#resume-agent').click()
            assert_controls('resumed', '运行中', ('pause-agent', 'stop-agent', 'manual-control'))
            page.locator('#manual-control').click()
            assert_controls('manual', '人工接管', ('resume-agent', 'stop-agent'))
            expect(page.locator('#resume-agent')).to_have_text('▶ 交还 Agent')
            page.locator('#resume-agent').click()
            assert_controls('returned to agent', '运行中', ('pause-agent', 'stop-agent', 'manual-control'))
            check([entry['action'] for entry in report['mutations']] ==
                  ['messages', 'stop', 'start', 'pause', 'resume', 'manual', 'resume'],
                  'Stop, explicit Start, Pause, Resume, and manual handoff reach their existing APIs')

            for state, label in (('ready', '就绪'), ('completed', '已完成'), ('error', '发生错误')):
                session['state'] = state
                page.locator('#refresh-all').click()
                assert_controls(state, label, ('start-agent', 'manual-control'))
            session['state'] = 'creating'
            page.locator('#refresh-all').click()
            expect(page.locator('#session-state')).to_have_text('准备中')
            check(visible_controls() == {'start-agent', 'manual-control'}, 'Creating retains its existing controls')
            for control in ('start-agent', 'manual-control', 'delete-session'):
                expect(page.locator('#' + control)).to_be_disabled()
            report['checks'].append('Creating still disables Start, manual handoff, and deletion')

            session['state'] = 'waiting'
            page.locator('#refresh-all').click()
            expect(page.locator('#session-state')).to_have_text('等待指令')

            def open_settings():
                with page.expect_response(lambda response: response.url == origin + '/api/settings'
                                          and response.request.method == 'GET'):
                    page.locator('#open-settings').click()
                expect(page.locator('#settings-save')).to_be_enabled()

            json_mode = page.locator('#settings-json-mode')
            source = page.locator('#settings-source-json-mode')

            def save_json_mode(enabled):
                json_mode.set_checked(enabled)
                with page.expect_response(lambda response: response.url == origin + '/api/settings'
                                          and response.request.method == 'PATCH'):
                    page.locator('#settings-save').click()
                expect(page.locator('#settings-feedback')).to_contain_text('设置已保存')
                expect(page.locator('#settings-load-status')).to_contain_text('设置已读取')
                expect(page.locator('#settings-save')).to_be_enabled()
                expect(json_mode).to_be_checked(checked=enabled)
                expect(source).to_have_text('已保存配置')
                check(report['settings_mutations'][-1]['json_mode'] is enabled
                      and settings['json_mode'] is enabled,
                      f'JSON mode saves the boolean {enabled} and renders its saved source')

            open_settings()
            expect(json_mode).to_be_checked()
            expect(json_mode).to_be_enabled()
            expect(source).to_have_text('内置默认值')
            report['checks'].append('JSON mode defaults to a checked editable checkbox with default source')
            save_json_mode(False)

            json_mode.check()
            page.locator('#close-settings').click()
            open_settings()
            expect(json_mode).to_be_checked()
            check(settings['json_mode'] is False and len(report['settings_mutations']) == 1,
                  'Reopening settings preserves the unsaved JSON-mode draft without changing saved false')
            page.locator('#settings-reset').click()
            expect(json_mode).not_to_be_checked()
            report['checks'].append('Reset restores the saved false JSON-mode value')

            save_json_mode(True)
            json_mode.uncheck()
            page.locator('#settings-reset').click()
            expect(json_mode).to_be_checked()
            report['checks'].append('Reset restores the saved true JSON-mode value')
            save_json_mode(False)
            page.locator('#close-settings').click()
            page.reload(wait_until='networkidle')
            expect(page.locator('#session-state')).to_have_text('等待指令')
            open_settings()
            expect(json_mode).not_to_be_checked()
            expect(source).to_have_text('已保存配置')
            check([body['json_mode'] for body in report['settings_mutations']] == [False, True, False],
                  'A fresh page loads saved false JSON mode after false/true/false saves')
            page.screenshot(path=str(OUT / f'{prefix}-settings.png'), full_page=True)
            page.locator('#close-settings').click()
            page.screenshot(path=str(OUT / f'{prefix}.png'), full_page=True)
            for width, height in ((820, 1050), (390, 844)):
                page.set_viewport_size({'width': width, 'height': height})
                check(page.evaluate('document.documentElement.scrollWidth <= innerWidth'),
                      f'{width}px waiting layout has no horizontal overflow')
                for control in ('start-agent', 'stop-agent', 'conversation-input', 'conversation-send'):
                    expect(page.locator('#' + control)).to_be_visible()
            check(not report['unexpected_requests'], 'All network traffic used local assets or intercepted fixtures')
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
