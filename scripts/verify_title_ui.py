"""Verify supported unbroken session names fit narrow console layouts.

All API responses are intercepted fixtures. No live session, model, settings,
or memory requests reach the service.
"""
import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / 'data/integration'
CHROME = r'C:\Program Files\Google\Chrome\Application\chrome.exe'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', default='http://127.0.0.1:8777')
    parser.add_argument('--chrome', default=CHROME)
    parser.add_argument('--phase', choices=('red', 'green', 'verified'), default='verified')
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    prefix = f'title-ui-{args.phase}'
    name = 'GameRun' + 'A' * 100
    session = {
        'id': 'title-layout-fixture', 'game_id': 'title-layout-game',
        'name': name, 'url': 'https://example.com/game', 'state': 'creating',
        'goal': 'Read-only layout fixture', 'events': [], 'viewer_url': '',
    }
    checks, errors, metrics, blocked_writes, unexpected_reads = [], [], [], [], []
    report = {'checks': checks, 'page_errors': errors, 'metrics': metrics,
              'blocked_writes': blocked_writes, 'unexpected_reads': unexpected_reads,
              'fixture_name_length': len(name), 'screenshot': f'{prefix}.png'}
    browser = page = None

    def check(condition, description):
        assert condition, description
        checks.append(description)

    def fixture(route):
        request = route.request
        path = urlsplit(request.url).path
        if request.method != 'GET':
            blocked_writes.append(f'{request.method} {path}')
            route.fulfill(status=405, json={'detail': 'Writes disabled in layout fixture'})
            return
        payloads = {
            '/api/control': {'token': 'layout-fixture-token'},
            '/api/health': {'ok': True, 'model_configured': False},
            '/api/sessions': [session],
            f'/api/sessions/{session["id"]}': session,
            f'/api/sessions/{session["id"]}/messages': [],
            f'/api/sessions/{session["id"]}/memory': [],
        }
        if path not in payloads:
            unexpected_reads.append(path)
            route.fulfill(status=404, json={'detail': 'Unexpected fixture read'})
            return
        route.fulfill(json=payloads[path])

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=args.chrome, headless=True)
            page = browser.new_page(viewport={'width': 390, 'height': 844})
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.route('**/api/**', fixture)
            page.goto(args.base_url, wait_until='networkidle')
            page.wait_for_function('(name) => document.querySelector("#session-name").textContent === name', arg=name)
            for width, height in ((390, 844), (820, 1050), (1600, 1050)):
                page.set_viewport_size({'width': width, 'height': height})
                measurement = page.locator('#session-name').evaluate('''(title) => ({
                    viewport: innerWidth,
                    page_width: document.documentElement.scrollWidth,
                    title_width: title.getBoundingClientRect().width,
                    title_client_width: title.clientWidth,
                    title_scroll_width: title.scrollWidth,
                    title_height: title.getBoundingClientRect().height,
                    line_height: Number.parseFloat(getComputedStyle(title).lineHeight),
                    tools_right: document.querySelector('.view-tools').getBoundingClientRect().right,
                })''')
                metrics.append(measurement)
                if width == 390:
                    page.screenshot(path=str(OUT / f'{prefix}.png'), full_page=True)
                check(measurement['page_width'] <= width,
                      f'{width}px layout has no horizontal page overflow for a 107-character unbroken name: {measurement}')
                check(measurement['title_scroll_width'] <= measurement['title_client_width'] + 1,
                      f'{width}px title displays the full name without horizontal clipping')
                check(measurement['tools_right'] <= width,
                      f'{width}px layout keeps the desktop view tools inside the viewport')
                if width == 390:
                    check(measurement['title_height'] > measurement['line_height'] * 2,
                          '390px layout wraps the supported long name across visible lines')
            check(not blocked_writes and not unexpected_reads,
                  'Fixture used only intercepted read API responses and attempted no writes')
            check(not errors, 'Browser emitted no page errors')
            report['passed'] = True
            browser.close()
            browser = None
    except Exception as error:
        report['passed'] = False
        report['failure'] = str(error)
        raise
    finally:
        (OUT / f'{prefix}-report.json').write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
