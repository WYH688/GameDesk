"""Exercise memory reconciliation with intercepted data and no persistent writes."""
import argparse
import json
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / 'data/integration'
CHROME = r'C:\Program Files\Google\Chrome\Application\chrome.exe'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', default='http://127.0.0.1:8777')
    parser.add_argument('--chrome', default=CHROME)
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    sid = json.loads((OUT / 'sessions.json').read_text(encoding='utf-8'))['2048']
    rows = [{
        'id': 940001 + index, 'kind': 'note', 'content': f'fixture memory {label}',
        'source': 'fixture', 'created_at': '2026-12-06T00:00:00+00:00',
    } for index, label in enumerate('ABC')]
    checks, errors, mutations = [], [], []
    observed = {'reads': 0}
    requests, pending_requests = [], {}
    started = time.monotonic()
    report = {'checks': checks, 'page_errors': errors, 'intercepted_mutations': mutations,
              'requests': requests}
    browser = page = playwright = None

    def safe_request(request):
        url = urlsplit(request.url)
        return {'method': request.method, 'host': url.hostname, 'port': url.port,
                'path': url.path, 'resource_type': request.resource_type}

    def request_started(request):
        item = {**safe_request(request), 'started_ms': round((time.monotonic() - started) * 1000)}
        pending_requests[request] = item
        requests.append(item)

    def request_finished(request, outcome):
        item = pending_requests.pop(request, None)
        if item is not None:
            item.update(finished_ms=round((time.monotonic() - started) * 1000), outcome=outcome)

    def check(condition, description):
        checks.append({'description': description, 'passed': bool(condition)})

    try:
        playwright = sync_playwright().start()
        browser = playwright.chromium.launch(executable_path=args.chrome, headless=True)
        page = browser.new_page(viewport={'width': 1600, 'height': 1050})
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('request', request_started)
        page.on('requestfinished', lambda request: request_finished(request, 'finished'))
        page.on('requestfailed', lambda request: request_finished(request, 'failed'))
        session = page.request.get(args.base_url + f'/api/sessions/{sid}').json()
        memory_path = f"/api/sessions/{sid}/memory"
        original = page.request.get(args.base_url + memory_path).json()

        def intercept(route):
            path = urlsplit(route.request.url).path
            method = route.request.method
            if path == memory_path and method == 'GET':
                observed['reads'] += 1
                route.fulfill(json=rows)
            elif path.startswith(memory_path + '/') and method in ('DELETE', 'PATCH'):
                memory_id = int(path.rsplit('/', 1)[1])
                mutations.append({'method': method, 'id': memory_id})
                row = next(item for item in rows if item['id'] == memory_id)
                if method == 'DELETE':
                    rows.remove(row)
                    route.fulfill(status=204)
                else:
                    row.update(route.request.post_data_json)
                    route.fulfill(json=row)
            elif method not in ('GET', 'HEAD'):
                mutations.append({'method': method, 'unexpected_path': path})
                route.fulfill(status=405, json={'detail': 'verification blocks persistent writes'})
            else:
                route.continue_()

        page.route('**/api/**', intercept)
        page.add_init_script('localStorage.setItem("game-desk-session", ' + json.dumps(sid) + ');')
        page.goto(args.base_url, wait_until='domcontentloaded')
        page.locator(f'[data-session="{sid}"].active').wait_for(state='visible')
        page.locator('[data-panel="memory"]').click()
        a = page.locator('[data-memory-card="940001"]')
        b = page.locator('[data-memory-card="940002"]')
        c = page.locator('[data-memory-card="940003"]')
        a.wait_for(state='visible')

        def wait_count(count):
            page.wait_for_function(
                '(n) => document.querySelector("#memory-count").textContent === String(n)', arg=count)
            # Let the rest of the async load and rendering finish.
            page.wait_for_timeout(100)

        def poll():
            previous = observed['reads']
            deadline = time.monotonic() + 8
            while observed['reads'] <= previous:
                assert time.monotonic() < deadline, 'Memory refresh did not complete'
                page.wait_for_timeout(50)
            page.wait_for_timeout(100)

        a.locator('[data-memory-edit]').click()
        draft_a = 'unsaved draft A <img src=x onerror="window.__memoryXss=1">'
        editor_a = a.locator('textarea')
        editor_a.fill(draft_a)
        editor_a.evaluate('(e) => { window.__memoryEditorA = e; e.setSelectionRange(3, 9); }')
        rows[1]['content'] = 'fixture memory B updated by polling'
        rows[0]['source'] = 'https://example.com/updated-source'
        rows.append({**rows[0], 'id': 940004, 'content': 'fixture memory D added by polling'})
        wait_count(4)
        check(b.locator('.memory-content').inner_text() == rows[1]['content'],
              'Polling updates another memory while A is being edited')
        check(page.locator('[data-memory-card="940004"]').count() == 1,
              'Polling adds new memory cards while A is being edited')
        check(a.locator('.source a').count() == 1,
              'Polling updates edited-card source metadata without replacing its draft')
        check(editor_a.input_value() == draft_a and editor_a.evaluate(
            '(e) => e === window.__memoryEditorA && e === document.activeElement && e.selectionStart === 3 && e.selectionEnd === 9'),
              'Polling preserves the existing editor node, draft, focus and selection')

        page.once('dialog', lambda dialog: dialog.accept())
        b.locator('[data-memory-delete]').click()
        wait_count(3)
        page.wait_for_timeout(2200)
        check(b.count() == 0, 'Deleting B removes its card across polling while A remains edited')
        check(editor_a.input_value() == draft_a, 'Deleting B preserves A unsaved draft')

        c.locator('[data-memory-edit]').click()
        editor_c = c.locator('textarea')
        editor_c.fill('independent unsaved draft C')
        editor_c.evaluate('(e) => { window.__memoryEditorC = e; e.setSelectionRange(4, 10); }')
        rows[:] = [rows[1], rows[0], rows[2]]
        poll()
        check(page.locator('[data-memory-card]').evaluate_all(
            '(cards) => cards.map(card => Number(card.dataset.memoryCard))') == [940003, 940001, 940004],
              'Polling reconciles server memory order while individual editors remain open')
        check(editor_a.input_value() == draft_a and editor_c.input_value() == 'independent unsaved draft C',
              'Independent edit drafts survive reconciliation')
        check(editor_c.evaluate(
            '(e) => e === window.__memoryEditorC && e === document.activeElement && e.selectionStart === 4 && e.selectionEnd === 10'),
              'Reordered editor retains its original DOM node, focus and selection')

        page.once('dialog', lambda dialog: dialog.accept())
        c.locator('[data-memory-delete]').click()
        wait_count(2)
        check(c.count() == 0, 'Deleting the currently edited memory removes its editor and card')
        check(editor_a.input_value() == draft_a, 'Deleting an edited memory preserves the other editor draft')
        a.locator('button[type="submit"]').click()
        page.wait_for_timeout(300)
        check(a.locator('.memory-content').count() == 1 and a.locator('.memory-content').inner_text() == draft_a,
              'Saving the surviving editor restores its updated memory content')
        check(a.locator('img, script').count() == 0 and page.evaluate('window.__memoryXss === undefined'),
              'Reconciled and saved memory content remains literal safe text')

        if page.locator('[data-memory-card="940004"]').count():
            page.locator('[data-memory-card="940004"] [data-memory-edit]').click()
        rows[:] = []
        wait_count(0)
        check(page.locator('[data-memory-card], [data-memory-edit-form]').count() == 0,
              'Polling removes a deleted edited row when the memory list becomes empty')
        check(page.locator('#memory-list .empty-copy').count() == 1,
              'Empty memory list renders its explanatory placeholder')
        check(not any('unexpected_path' in item for item in mutations),
              'All attempted mutations were confined to the intercepted memory fixture')
        check(page.request.get(args.base_url + memory_path).json() == original,
              'Real stored game memories remain unchanged')
        check(not errors, 'Browser emitted no page errors')
        page.screenshot(path=str(OUT / 'memory-polling-ui.png'), full_page=True)
        report['passed'] = all(item['passed'] for item in checks)
        browser.close()
        browser = None
    except Exception as error:
        report['passed'] = False
        # Keep diagnostic URLs free of viewer credentials and query values.
        report['failure'] = re.sub(r'([a-z]+://)[^/\s@]+@', r'\1[REDACTED]@', str(error))
        report['pending_requests_at_failure'] = list(pending_requests.values())
        if page:
            try:
                report['ui_at_failure'] = page.evaluate('''() => ({
                    ready_state: document.readyState,
                    selected_session: localStorage.getItem('game-desk-session'),
                    fixture_cards: document.querySelectorAll('[data-memory-card="940001"]').length,
                    memory_count: document.querySelector('#memory-count')?.textContent,
                    viewer_present: Boolean(document.querySelector('#desktop-viewer')?.getAttribute('src')),
                })''')
                report['fixture_reads_at_failure'] = observed['reads']
            except Exception as diagnostic_error:
                report['diagnostic_error'] = str(diagnostic_error)
        raise
    finally:
        try:
            if browser:
                browser.close()
        except Exception as cleanup_error:
            report['browser_cleanup_error'] = str(cleanup_error)
        finally:
            if playwright:
                playwright.stop()
        (OUT / 'memory-polling-ui-report.json').write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps({
            'passed': report.get('passed', False),
            'checks': checks,
            'failure': report.get('failure'),
            'pending_requests_at_failure': report.get('pending_requests_at_failure', []),
            'intercepted_mutations': mutations,
        }, ensure_ascii=False))
    assert report['passed'], 'Memory reconciliation browser regressions failed; see report'


if __name__ == '__main__':
    main()
