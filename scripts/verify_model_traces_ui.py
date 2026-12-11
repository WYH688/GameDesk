"""Verify full Agent trace review with every API request fulfilled by fixtures."""
import argparse
import base64
import json
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / 'data' / 'integration'
CHROME = r'C:\Program Files\Google\Chrome\Application\chrome.exe'
PNG = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/pN8AAAAASUVORK5CYII='
)
PNG_DATA_URL = 'data:image/png;base64,' + base64.b64encode(PNG).decode('ascii')


class Sandbox:
    def __init__(self, page, report):
        self.page, self.report = page, report
        self.sessions = {
            sid: {
                'id': sid,
                'name': f'Game {sid}',
                'url': 'https://example.test/fixture',
                'goal': 'Fixture goal',
                'state': 'creating',
                'events': [{
                    'kind': 'observation',
                    'created_at': '2026-12-07T10:00:00+00:00',
                    'payload': {'summary': f'Existing event for {sid}'},
                }],
                'viewer_url': '',
            }
            for sid in ('A', 'B')
        }
        self.request_json = {
            'model': 'fixture-model',
            'messages': [{'role': 'user', 'content': 'fixture request body'}],
            'temperature': 0,
        }
        self.success_raw = '{"message":"<img src=x onerror=\\"window.__traceXss=1\\"> <script>window.__traceXss=2</script>"}'
        self.invalid_raw = '{"actions": [broken-json]}'
        self.long_text = 'full-payload-' * 1600 + 'END-OF-FULL-PAYLOAD'
        self.summaries = {
            'A': [
                self.summary(11, 'A', 'invalid_decision', '2026-12-07T10:01:00+00:00', 'Response did not match the decision schema'),
                self.summary(10, 'A', 'success', '2026-12-07T10:00:00+00:00', None),
            ],
            'B': [self.summary(20, 'B', 'success', '2026-12-07T10:02:00+00:00', None)],
        }
        self.details = {
            10: {
                **self.summary(10, 'A', 'success', '2026-12-07T10:00:00+00:00', None),
                'request_json': self.request_json,
                'response_body': self.success_raw,
                'completed_at': '2026-12-07T10:00:01+00:00',
            },
            11: {
                **self.summary(11, 'A', 'invalid_decision', '2026-12-07T10:01:00+00:00', 'Response did not match the decision schema'),
                'request_json': {**self.request_json, 'messages': [{'role': 'user', 'content': 'invalid fixture request'}]},
                'response_body': self.invalid_raw,
                'completed_at': '2026-12-07T10:01:01+00:00',
            },
            20: {
                **self.summary(20, 'B', 'success', '2026-12-07T10:02:00+00:00', None),
                'request_json': {**self.request_json, 'messages': [{'role': 'user', 'content': 'B-only request'}]},
                'response_body': 'B-only raw response',
                'completed_at': '2026-12-07T10:02:01+00:00',
            },
        }
        self.history = []
        self.pending = []
        self.hold_paths = []
        self.failed_screenshots = set()
        page.route('**/api/**', self.route)
        page.on('pageerror', lambda error: report['page_errors'].append(str(error)))

    @staticmethod
    def summary(trace_id, sid, status, created_at, error):
        return {
            'id': trace_id,
            'session_id': sid,
            'model': 'fixture-model',
            'status': status,
            'created_at': created_at,
            'completed_at': None if status == 'pending' else created_at,
            'endpoint': 'https://fixture.test/v1/responses',
            'http_status': None if status in ('pending', 'network_error') else 200,
            'error': error,
        }

    def calls(self, method=None, suffix=None):
        return [
            item for item in self.history
            if (method is None or item['method'] == method)
            and (suffix is None or item['path'].endswith(suffix))
        ]

    def hold_next(self, path):
        self.hold_paths.append(path)

    def wait_pending(self, path):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if any(item['path'] == path for item in self.pending):
                return
            self.page.wait_for_timeout(25)
        raise AssertionError(f'Expected delayed fixture request: {path}')

    def release(self, path):
        index = next((i for i, item in enumerate(self.pending) if item['path'] == path), None)
        assert index is not None, f'No delayed request to release: {path}'
        item = self.pending.pop(index)
        if 'body' in item:
            item['route'].fulfill(status=item['status'], body=item['body'], content_type='image/png')
        else:
            item['route'].fulfill(status=item['status'], json=item['payload'])

    def route(self, route):
        request = route.request
        method = request.method
        path = urlsplit(request.url).path
        item = {'method': method, 'path': path, 'resource_type': request.resource_type}
        self.history.append(item)

        if method != 'GET':
            self.report['writes_blocked'].append(item)
            route.fulfill(status=405, json={'detail': 'Fixture blocks API writes'})
            return

        pieces = path.strip('/').split('/')
        payload, status = None, 200
        if path == '/api/control':
            payload = {'token': 'model-trace-fixture-token'}
        elif path == '/api/health':
            payload = {'ok': True, 'model_configured': False}
        elif path == '/api/sessions':
            payload = list(self.sessions.values())
        elif len(pieces) == 3 and pieces[:2] == ['api', 'sessions'] and pieces[2] in self.sessions:
            payload = self.sessions[pieces[2]]
        elif len(pieces) == 4 and pieces[:2] == ['api', 'sessions'] and pieces[2] in self.sessions:
            sid, resource = pieces[2], pieces[3]
            if resource == 'messages':
                payload = []
            elif resource == 'memory':
                payload = []
            elif resource == 'traces':
                payload = {'traces': self.summaries[sid]}
            else:
                self.report['unexpected_api'].append(item)
                status, payload = 404, {'detail': 'Unexpected fixture API'}
        elif len(pieces) == 5 and pieces[:2] == ['api', 'sessions'] and pieces[2] in self.sessions and pieces[3] == 'traces':
            sid, trace_id = pieces[2], int(pieces[4])
            if self.details.get(trace_id, {}).get('session_id') != sid:
                status, payload = 404, {'detail': 'Unknown fixture trace'}
            else:
                payload = self.details[trace_id]
        elif len(pieces) == 6 and pieces[:2] == ['api', 'sessions'] and pieces[2] in self.sessions and pieces[3] == 'traces' and pieces[5] == 'screenshot':
            sid, trace_id = pieces[2], int(pieces[4])
            if self.details.get(trace_id, {}).get('session_id') != sid:
                status, payload = 404, {'detail': 'Unknown fixture trace'}
            else:
                if path in self.failed_screenshots and request.resource_type == 'fetch':
                    route.fulfill(status=503, json={'detail': 'Fixture screenshot unavailable'})
                    return
                if path in self.hold_paths and request.resource_type == 'fetch':
                    self.hold_paths.remove(path)
                    self.pending.append({'route': route, 'path': path, 'status': 200, 'body': PNG})
                    return
                route.fulfill(status=200, body=PNG, content_type='image/png')
                return
        else:
            self.report['unexpected_api'].append(item)
            status, payload = 404, {'detail': 'Unexpected fixture API'}

        if path in self.hold_paths:
            self.hold_paths.remove(path)
            snapshot = json.loads(json.dumps(payload))
            self.pending.append({'route': route, 'path': path, 'status': status, 'payload': snapshot})
            return
        route.fulfill(status=status, json=payload)


def run(page, sandbox, report):
    page.add_init_script('localStorage.setItem("game-desk-session", "A");')
    page.goto(report['base_url'], wait_until='domcontentloaded')
    page.locator('[data-session="A"].active').wait_for(state='visible')
    page.locator('#tab-conversation').wait_for(state='visible')
    assert not sandbox.calls(suffix='/traces'), 'Trace summaries loaded before Activity was selected'
    assert not sandbox.calls(suffix='/screenshot'), 'A trace screenshot loaded before a trace was expanded'

    page.locator('#tab-events').click()
    assert page.locator('#trace-list').count() == 1, 'Activity panel has no model trace list control'
    page.locator('[data-trace-id="10"]').wait_for(state='visible')
    page.locator('[data-trace-id="11"]').wait_for(state='visible')
    ids = page.locator('[data-trace-id]').evaluate_all('(buttons) => buttons.map(button => Number(button.dataset.traceId))')
    assert ids == [10, 11], f'Trace summaries are not chronological: {ids}'
    assert page.locator('#event-list').get_by_text('Existing event for A').count() == 1
    assert page.locator('#trace-retention').is_visible()
    assert '本机' in page.locator('#trace-retention').inner_text()
    assert '删除此对话' in page.locator('#trace-retention').inner_text()
    assert not sandbox.calls(suffix='/10') and not sandbox.calls(suffix='/11')
    assert not sandbox.calls(suffix='/screenshot')
    report['checks'].append('Activity keeps existing events and lists traces chronologically without fetching detail or images')

    success_path = '/api/sessions/A/traces/10'
    invalid_path = '/api/sessions/A/traces/11'
    sandbox.hold_next(success_path)
    page.locator('[data-trace-id="10"]').click()
    sandbox.wait_pending(success_path)
    page.locator('[data-trace-id="11"]').click()
    page.locator('#trace-response').wait_for(state='visible')
    page.wait_for_function('(expected) => document.querySelector("#trace-response").textContent === expected', arg=sandbox.invalid_raw)
    assert page.locator('#trace-response').text_content() == sandbox.invalid_raw
    assert page.locator('#trace-status').inner_text().strip().lower().find('invalid_decision') >= 0
    assert page.locator('#trace-error').inner_text().strip() == 'Response did not match the decision schema'
    assert page.locator('#trace-request').inner_text() == json.dumps(
        sandbox.details[11]['request_json'], ensure_ascii=False, indent=2)
    assert any(item['path'] == invalid_path for item in sandbox.history)
    assert any(item['path'] == invalid_path + '/screenshot' for item in sandbox.history)
    assert not any(item['path'] == success_path + '/screenshot' for item in sandbox.history), \
        'The stale successful trace loaded its screenshot after selection changed'
    sandbox.release(success_path)
    page.wait_for_timeout(100)
    assert page.locator('#trace-response').text_content() == sandbox.invalid_raw, 'Stale trace selection replaced the current detail'
    report['checks'].append('A delayed detail reply cannot replace the trace currently selected')

    page.locator('[data-trace-id="10"]').click()
    page.locator('#trace-response').wait_for(state='visible')
    page.wait_for_function('(expected) => document.querySelector("#trace-response").textContent === expected', arg=sandbox.success_raw)
    assert page.locator('#trace-status').inner_text().strip().lower().find('success') >= 0
    assert '200' in page.locator('#trace-status').inner_text()
    assert '2026-12-07T10:00:00+00:00' in page.locator('#trace-status').inner_text()
    assert page.locator('#trace-response').text_content() == sandbox.success_raw
    assert page.locator('#trace-request').inner_text() == json.dumps(
        sandbox.request_json, ensure_ascii=False, indent=2)
    assert page.locator('#trace-error').is_hidden() or page.locator('#trace-error').inner_text().strip() == ''
    assert page.locator('#trace-screenshot').get_attribute('src').endswith(success_path + '/screenshot')
    assert page.locator('#trace-response img, #trace-response script').count() == 0
    assert page.evaluate('window.__traceXss === undefined')
    report['checks'].append('Successful trace shows request JSON, PNG, status and exact raw response as literal text')

    # New calls and a selected in-flight call must update through ordinary polling.
    pending_path = '/api/sessions/A/traces/12'
    pending = sandbox.summary(12, 'A', 'pending', '2026-12-07T10:03:00+00:00', None)
    full_request = {
        **sandbox.request_json,
        'input': [{'role': 'user', 'content': [
            {'type': 'input_text', 'text': sandbox.long_text},
            {'type': 'input_image', 'image_url': '[image data stored separately]'},
            {'type': 'image_url', 'image_url': {'url': '[image data stored separately]'}},
        ]}],
        'literal_marker': '[image data stored separately]',
    }
    sandbox.summaries['A'].append(pending)
    sandbox.details[12] = {**pending, 'request_json': full_request, 'response_body': None}
    page.locator('[data-trace-id="12"]').wait_for(state='visible', timeout=6500)
    page.locator('[data-trace-id="12"]').click()
    page.wait_for_function('() => document.querySelector("#trace-request").textContent.includes("END-OF-FULL-PAYLOAD")')
    assert page.locator('#trace-request').text_content() == json.dumps(full_request, ensure_ascii=False, indent=2)
    assert page.locator('#trace-response').text_content() == ''
    assert '等待' in page.locator('#trace-response-state').inner_text()
    assert not page.locator('#trace-include-image').is_checked()
    page.locator('#trace-include-image').check()
    page.wait_for_function('(expected) => JSON.parse(document.querySelector("#trace-request").textContent).input[0].content[1].image_url === expected', arg=PNG_DATA_URL)
    restored = json.loads(page.locator('#trace-request').text_content())
    assert restored['input'][0]['content'][1]['image_url'] == PNG_DATA_URL
    assert restored['input'][0]['content'][2]['image_url']['url'] == PNG_DATA_URL
    assert restored['literal_marker'] == '[image data stored separately]'
    assert restored['input'][0]['content'][0]['text'] == sandbox.long_text
    assert sandbox.details[12]['request_json'] == full_request, 'Showing image data mutated the stored request fixture'
    page.locator('#trace-include-image').uncheck()
    assert page.locator('#trace-request').text_content() == json.dumps(full_request, ensure_ascii=False, indent=2)
    report['checks'].append('Full request text is untruncated; optional PNG Base64 restores exact bytes only in image fields')

    completed = {**pending, 'status': 'success', 'http_status': 200, 'completed_at': '2026-12-07T10:03:04+00:00'}
    completed_raw = sandbox.long_text + '\n{"unparsed": <raw response>}'
    sandbox.summaries['A'][-1] = completed
    sandbox.details[12] = {**completed, 'request_json': full_request, 'response_body': completed_raw}
    page.wait_for_function('(expected) => document.querySelector("#trace-response").textContent === expected', arg=completed_raw, timeout=6500)
    assert page.locator('[data-trace-id="12"]').get_attribute('aria-expanded') == 'true'
    assert '2026-12-07T10:03:04+00:00' in page.locator('#trace-metadata').inner_text()
    assert 'https://fixture.test/v1/responses' in page.locator('#trace-metadata').inner_text()
    assert page.locator('#trace-response-state').is_hidden()
    detail_count = len(sandbox.calls(suffix='/12'))
    summary_count = len(sandbox.calls(suffix='/traces'))
    page.locator('[data-trace-id="12"]').focus()
    deadline = time.monotonic() + 6
    while len(sandbox.calls(suffix='/traces')) == summary_count and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    assert len(sandbox.calls(suffix='/traces')) > summary_count
    page.wait_for_timeout(100)
    assert len(sandbox.calls(suffix='/12')) == detail_count, 'Unchanged selected detail refetched on every poll'
    assert page.locator('[data-trace-id="12"]').evaluate('(button) => button === document.activeElement'), \
        'An ordinary trace poll removed keyboard focus from the selected summary'
    report['checks'].append('New calls appear live and the selected pending call completes without collapse or redundant detail fetches')

    screenshot_path = pending_path + '/screenshot'
    sandbox.failed_screenshots.add(screenshot_path)
    page.locator('#trace-include-image').check()
    page.wait_for_function('() => document.querySelector("#trace-image-state").textContent.includes("失败")')
    assert page.locator('#trace-response').text_content() == completed_raw
    assert page.locator('#trace-request').text_content() == json.dumps(full_request, ensure_ascii=False, indent=2)
    sandbox.failed_screenshots.remove(screenshot_path)
    page.locator('#trace-include-image').uncheck()
    sandbox.hold_next(screenshot_path)
    page.locator('#trace-include-image').check()
    sandbox.wait_pending(screenshot_path)
    page.locator('[data-trace-id="11"]').click()
    sandbox.release(screenshot_path)
    page.wait_for_timeout(100)
    assert not page.locator('#trace-include-image').is_checked()
    assert page.locator('#trace-response').text_content() == sandbox.invalid_raw
    assert PNG_DATA_URL not in page.locator('#trace-request').text_content()
    report['checks'].append('Failed or delayed image expansion preserves raw response and cannot cross trace selection')

    network = sandbox.summary(13, 'A', 'network_error', '2026-12-07T10:04:00+00:00', 'Model API request failed (ReadTimeout)')
    sandbox.summaries['A'].append(network)
    sandbox.details[13] = {**network, 'request_json': sandbox.request_json, 'response_body': ''}
    page.locator('[data-trace-id="13"]').wait_for(state='visible', timeout=6500)
    page.locator('[data-trace-id="13"]').click()
    page.wait_for_function('() => document.querySelector("#trace-status").textContent.includes("network_error")')
    assert '未收到' in page.locator('#trace-response-state').inner_text()
    assert page.locator('#trace-error').inner_text() == network['error']
    assert page.locator('#trace-response').text_content() == ''
    report['checks'].append('Network failures explicitly explain missing raw responses and preserve their diagnostic error')

    # A completing summary invalidates even a detail GET that is still in flight.
    race_path = '/api/sessions/A/traces/14'
    racing = sandbox.summary(14, 'A', 'pending', '2026-12-07T10:05:00+00:00', None)
    sandbox.summaries['A'].append(racing)
    sandbox.details[14] = {**racing, 'request_json': sandbox.request_json, 'response_body': ''}
    page.locator('[data-trace-id="14"]').wait_for(state='visible', timeout=6500)
    sandbox.hold_next(race_path)
    page.locator('[data-trace-id="14"]').click()
    sandbox.wait_pending(race_path)
    received = {**racing, 'status': 'response_received', 'http_status': 200, 'completed_at': '2026-12-07T10:05:02+00:00'}
    sandbox.summaries['A'][-1] = received
    sandbox.details[14] = {**received, 'request_json': sandbox.request_json, 'response_body': 'Fresh race response'}
    page.wait_for_function('() => document.querySelector("#trace-response").textContent === "Fresh race response"', timeout=6500)
    sandbox.release(race_path)
    page.wait_for_timeout(100)
    assert page.locator('#trace-response').text_content() == 'Fresh race response'
    final = {**received, 'status': 'invalid_decision', 'error': 'Decision validation failed'}
    sandbox.summaries['A'][-1] = final
    sandbox.details[14] = {**final, 'request_json': sandbox.request_json, 'response_body': 'Fresh race response'}
    page.wait_for_function('() => document.querySelector("#trace-status").textContent.includes("invalid_decision")', timeout=6500)
    assert page.locator('#trace-error').inner_text() == 'Decision validation failed'
    report['checks'].append('Summary changes supersede stale in-flight detail and refresh response_received to final validation status')

    page.locator('[data-trace-id="14"]').click()  # Collapse before preserving an unchanged list signature.
    sandbox.hold_next('/api/sessions/B/traces')
    page.locator('[data-session="B"]').click()
    sandbox.wait_pending('/api/sessions/B/traces')
    page.locator('[data-session="A"]').click()
    page.locator('[data-session="A"].active').wait_for(state='visible')
    page.locator('[data-trace-id="14"]').wait_for(state='visible')
    sandbox.release('/api/sessions/B/traces')
    page.wait_for_timeout(100)
    assert page.locator('[data-trace-id="20"]').count() == 0
    assert page.locator('[data-trace-id="14"]').is_visible()
    report['checks'].append('Rapid A to B to A selection restores the unchanged A list and ignores the delayed B summary')

    # Leaving and reopening the tab must not accept its earlier delayed detail.
    sandbox.hold_next('/api/sessions/A/traces/11')
    page.locator('[data-panel="conversation"]').click()
    page.locator('[data-session="B"]').click()
    page.locator('[data-session="B"].active').wait_for(state='visible')
    page.locator('[data-session="A"]').click()
    page.locator('[data-session="A"].active').wait_for(state='visible')
    page.locator('#tab-events').click()
    page.locator('[data-trace-id="11"]').wait_for(state='visible')
    page.locator('[data-trace-id="11"]').click()
    sandbox.wait_pending('/api/sessions/A/traces/11')
    page.locator('[data-panel="memory"]').click()
    page.locator('#tab-events').click()
    page.wait_for_function('(expected) => document.querySelector("#trace-response").textContent === expected', arg=sandbox.invalid_raw)
    sandbox.release('/api/sessions/A/traces/11')
    page.wait_for_timeout(100)
    assert page.locator('#trace-response').text_content() == sandbox.invalid_raw
    report['checks'].append('Reopening the trace tab ignores the earlier delayed detail and reloads the selected call')

    page.locator('[data-panel="conversation"]').click()
    before = len(sandbox.calls(suffix='/traces'))
    page.locator('[data-panel="memory"]').click()
    page.wait_for_timeout(2200)
    assert len(sandbox.calls(suffix='/traces')) == before, 'Trace summaries loaded outside Activity'
    page.locator('#tab-events').click()
    page.locator('[data-trace-id="11"]').wait_for(state='visible')

    page.locator('[data-session="B"]').click()
    page.locator('[data-session="B"].active').wait_for(state='visible')
    page.locator('[data-trace-id="20"]').wait_for(state='visible')
    b_detail = '/api/sessions/B/traces/20'
    sandbox.hold_next(b_detail)
    page.locator('[data-trace-id="20"]').click()
    sandbox.wait_pending(b_detail)
    page.locator('[data-session="A"]').click()
    page.locator('[data-session="A"].active').wait_for(state='visible')
    page.locator('[data-trace-id="10"]').wait_for(state='visible')
    sandbox.release(b_detail)
    page.wait_for_timeout(100)
    assert page.locator('#trace-list').inner_text().find('B-only') < 0
    assert page.locator('#trace-response').inner_text().find('B-only raw response') < 0
    report['checks'].append('Switching conversations ignores a delayed detail reply owned by the previous session')

    page.locator('[data-trace-id="10"]').click()
    page.locator('#trace-response').wait_for(state='visible')
    page.wait_for_function('(expected) => document.querySelector("#trace-response").textContent === expected', arg=sandbox.success_raw)
    for width, height in ((1600, 1050), (820, 1050), (390, 844)):
        page.set_viewport_size({'width': width, 'height': height})
        page.locator('#trace-list').scroll_into_view_if_needed()
        metric = page.locator('#panel-events').evaluate('''(panel) => {
            const list = panel.querySelector('#trace-list');
            const detail = panel.querySelector('#trace-detail');
            return {
                width: innerWidth,
                panelWidth: panel.clientWidth,
                panelScrollWidth: panel.scrollWidth,
                listWidth: list.clientWidth,
                listScrollWidth: list.scrollWidth,
                detailWidth: detail.clientWidth,
                detailScrollWidth: detail.scrollWidth,
            };
        }''')
        report['metrics'].append(metric)
        assert metric['listScrollWidth'] <= metric['listWidth'] + 1
        assert metric['detailScrollWidth'] <= metric['detailWidth'] + 1
    report['checks'].append('Trace cards and detail remain within desktop, tablet and mobile Activity widths')

    assert not report['writes_blocked'], report['writes_blocked']
    assert not report['unexpected_api'], report['unexpected_api']
    assert not report['page_errors'], report['page_errors']
    assert not sandbox.pending, 'Unexpected delayed API requests remain pending'
    report['checks'].append('All API traffic was intercepted; fixture made no writes and produced no unexpected API or page errors')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', default='http://127.0.0.1:8777')
    parser.add_argument('--chrome', default=CHROME)
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    report = {
        'base_url': args.base_url,
        'checks': [],
        'page_errors': [],
        'unexpected_api': [],
        'writes_blocked': [],
        'requests': [],
        'metrics': [],
        'api_interception': 'All /api/** requests are fulfilled by local fixtures',
    }
    browser = page = playwright = sandbox = None
    try:
        playwright = sync_playwright().start()
        browser = playwright.chromium.launch(executable_path=args.chrome, headless=True)
        page = browser.new_page(viewport={'width': 1600, 'height': 1050})
        page.set_default_timeout(5000)
        sandbox = Sandbox(page, report)
        run(page, sandbox, report)
        report['requests'] = sandbox.history
        report['passed'] = True
    except Exception as error:
        report['passed'] = False
        report['failure'] = str(error)
        if page:
            try:
                report['ui_at_failure'] = page.evaluate('''() => ({
                    selected_session: localStorage.getItem('game-desk-session'),
                    active_panel: document.querySelector('[data-panel].active')?.dataset.panel,
                    trace_list_present: Boolean(document.querySelector('#trace-list')),
                    event_count: document.querySelectorAll('#event-list .event-item').length,
                })''')
            except Exception as diagnostic_error:
                report['diagnostic_error'] = str(diagnostic_error)
    finally:
        if sandbox:
            for item in list(sandbox.pending):
                try:
                    sandbox.release(item['path'])
                except Exception:
                    pass
        if browser:
            browser.close()
        if playwright:
            playwright.stop()
        if sandbox:
            report['requests'] = sandbox.history
            report['pending_requests'] = [item['path'] for item in sandbox.pending]
        OUT.joinpath('model-traces-ui-report.json').write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report.get('passed') else 1


if __name__ == '__main__':
    sys.exit(main())
