"""Verify the real conversation composer, isolation, and polling behavior.

Requires the local service and the two sessions from verify_live.py. Only one
queued instruction is added to an existing session; no Agent is started.
"""
import argparse
import json
from pathlib import Path
import time
import uuid

from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / 'data/integration'
CHROME = r'C:\Program Files\Google\Chrome\Application\chrome.exe'


def wait_for_canvas_pixels(page, canvas, *, timeout=30, minimum_colors=4):
    """Wait for a decoded image, since canvas dimensions precede painting."""
    canvas.wait_for(state='visible', timeout=timeout * 1000)
    deadline = time.monotonic() + timeout
    while True:
        pixels = canvas.evaluate('''(canvas) => {
          if (!canvas.width || !canvas.height) return {ready: false};
          const context = canvas.getContext('2d');
          if (!context) return {ready: false};
          const colors = new Set();
          let opaque = 0, low = 255, high = 0;
          for (let y = 0; y < 12; y++) {
            for (let x = 0; x < 16; x++) {
              const p = context.getImageData(
                Math.floor((x + 0.5) * canvas.width / 16),
                Math.floor((y + 0.5) * canvas.height / 12), 1, 1).data;
              if (p[3] > 240) {
                opaque++;
                colors.add(`${p[0]},${p[1]},${p[2]}`);
                const light = (p[0] + p[1] + p[2]) / 3;
                low = Math.min(low, light); high = Math.max(high, light);
              }
            }
          }
          return {width: canvas.width, height: canvas.height,
            opaque_samples: opaque, unique_colors: colors.size,
            luminance_range: high - low};
        }''')
        pixels['ready'] = (pixels.get('opaque_samples', 0) > 160
                           and pixels.get('unique_colors', 0) >= minimum_colors
                           and pixels.get('luminance_range', 0) > 40)
        if pixels['ready']:
            return pixels
        assert time.monotonic() < deadline, f'noVNC did not paint varied opaque pixels: {pixels}'
        page.wait_for_timeout(50)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', default='http://127.0.0.1:8777')
    parser.add_argument('--chrome', default=CHROME)
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    ids = json.loads((OUT / 'sessions.json').read_text(encoding='utf-8'))
    game, other = ids['2048'], ids['targets']
    marker = 'conversation-ui-' + uuid.uuid4().hex[:12]
    instruction = (
        f'{marker} 请保留此条为待处理指令。'
        '<img src=x onerror="window.__conversationXss=1">'
        '<script>window.__conversationXss=2</script> & literal text'
    )
    errors, checks = [], []
    report = {'checks': checks, 'assertions': checks, 'page_errors': errors,
              'session_id': game, 'other_session_id': other,
              'message_marker': marker, 'screenshot': 'conversation-ui.png'}
    page = browser = None
    started = time.monotonic()

    def check(condition, description):
        assert condition, description
        checks.append(description)

    def settle(predicate, description, timeout=12):
        deadline = time.monotonic() + timeout
        while not predicate():
            assert time.monotonic() < deadline, description
            page.wait_for_timeout(50)

    def select(session_id):
        page.locator(f'[data-session="{session_id}"]').click()
        page.wait_for_function(
            '(id) => document.querySelector("#session-id").textContent.includes(id)',
            arg=session_id,
        )

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=args.chrome, headless=True)
            page = browser.new_page(viewport={'width': 1600, 'height': 1050})
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.add_init_script(
                'localStorage.setItem("game-desk-session", ' + json.dumps(game) + ');'
            )
            page.goto(args.base_url, wait_until='networkidle')
            select(game)
            stream = page.locator('#conversation-messages')
            composer = page.locator('#conversation-input')
            stream.wait_for(state='visible')
            check(page.locator('[data-panel="conversation"]').get_attribute('aria-selected') == 'true',
                  'Conversation is the default selected tab')
            check(page.locator('#conversation-form').is_visible(), 'Real message composer is visible')
            stage = page.locator('.desktop-stage').bounding_box()
            rail = page.locator('#inspector').bounding_box()
            check(stage['width'] > rail['width'] and abs(stage['width'] / stage['height'] - 1.6) < 0.02,
                  'Live desktop is the largest work area and retains its 1.6 aspect ratio')

            # A fulfilled failure exercises the real composer recovery path
            # without adding a failed test instruction to persistent history.
            send_pattern = f'**/api/sessions/{game}/messages'
            failed_draft = marker + '-not-persisted-failure-draft'

            def fail_send(route):
                if route.request.method == 'POST':
                    route.fulfill(status=500, json={'detail': 'temporary verification send failure'})
                else:
                    route.continue_()

            page.route(send_pattern, fail_send)
            composer.fill(failed_draft)
            page.locator('#conversation-form button[type="submit"]').click()
            page.locator('#conversation-error').wait_for(state='visible')
            check('temporary verification send failure' in page.locator('#conversation-error').inner_text(),
                  'Failed composer POST displays an inline actionable error')
            check(composer.input_value() == failed_draft,
                  'Failed composer POST restores the unsent draft')
            check(page.locator('#conversation-form button[type="submit"]').is_enabled(),
                  'Failed composer POST re-enables sending for retry')
            check(not any(row['content'] == failed_draft for row in page.request.get(
                args.base_url + f'/api/sessions/{game}/messages').json()),
                  'Intercepted failure creates no persistent conversation record')
            page.unroute(send_pattern, fail_send)

            # Hold the response from a real authenticated POST while the user
            # changes sessions. This exercises the response race, not a mock send.
            pending_send = {}

            def delay_send(route):
                if route.request.method != 'POST':
                    route.continue_()
                    return
                response = route.fetch()
                pending_send.update(route=route, response=response,
                                    payload=route.request.post_data_json)

            page.route(send_pattern, delay_send)
            composer.fill(instruction)
            page.locator('#conversation-form button[type="submit"]').click()
            settle(lambda: bool(pending_send), 'Real composer POST was not captured')
            check(pending_send['response'].status == 200, 'Composer POST is authenticated and accepted')
            check(pending_send['payload'] == {'content': instruction},
                  'Composer sends the literal instruction to the selected session')
            sent_message = pending_send['response'].json()
            report['message_id'] = sent_message['id']
            select(other)
            other_draft = marker + ' other-session unsent draft'
            composer.fill(other_draft)
            composer.focus()
            pending_send['route'].fulfill(response=pending_send['response'])
            page.unroute(send_pattern, delay_send)
            page.wait_for_timeout(250)
            check(composer.input_value() == other_draft,
                  'Late send response preserves the newly selected session draft')
            check(marker not in stream.inner_text(), 'Sent instruction never appears in the other session')

            select(game)
            stream.get_by_text(instruction, exact=True).wait_for()
            check(stream.locator('img, script').count() == 0,
                  'Markup-like conversation content creates no image or script nodes')
            check(page.evaluate('window.__conversationXss === undefined'),
                  'Markup-like instruction is displayed literally without execution')
            persisted = page.request.get(args.base_url + f'/api/sessions/{game}/messages').json()
            check(any(row['id'] == sent_message['id'] and row['content'] == instruction
                      and row['status'] == 'queued' for row in persisted),
                'Instruction remains queued without starting the Agent')

            game_draft = marker + ' first-session unsent draft'
            composer.fill(game_draft)
            composer.focus()
            # Let at least one complete normal polling cycle pass while typing.
            page.wait_for_timeout(2500)
            check(composer.input_value() == game_draft and composer.evaluate('(e) => e === document.activeElement'),
                  'Polling preserves composer text and keyboard focus')
            select(other)
            check(composer.input_value() == other_draft, 'Each session restores its own unsent draft')
            select(game)
            check(composer.input_value() == game_draft, 'Switching back restores the first session draft')

            # A selected-session GET may finish after a switch. Deliver an
            # unmistakable old payload to prove it cannot repaint the new rail.
            pending_get = {}
            stale_marker = marker + '-stale-response'

            def delay_old_get(route):
                if route.request.method != 'GET' or pending_get:
                    route.continue_()
                    return
                pending_get['route'] = route

            page.route(send_pattern, delay_old_get)
            settle(lambda: bool(pending_get), 'Polling message GET was not captured')
            select(other)
            pending_get['route'].fulfill(json=[{
                'id': 900001, 'session_id': game, 'role': 'assistant',
                'content': stale_marker, 'status': 'processed', 'error': '',
                'metadata': {}, 'created_at': '2026-12-06T00:00:00+00:00',
            }])
            page.unroute(send_pattern, delay_old_get)
            page.wait_for_timeout(250)
            check(stale_marker not in stream.inner_text(),
                  'Late polling response cannot repaint a different session conversation')
            check(composer.input_value() == other_draft,
                  'Late polling response cannot replace the other session draft')

            # A long intercepted history verifies scroll retention without
            # creating extra records in either real session.
            fixture = [{
                'id': 910000 + index, 'session_id': game,
                'role': 'assistant' if index % 2 else 'user',
                'content': f'{marker}-history-{index} ' + '历史消息用于验证阅读位置。' * 12,
                'status': ['queued', 'processing', 'processed'][index % 3],
                'error': 'temporary delivery error' if index == 39 else '',
                'metadata': {}, 'created_at': '2026-12-06T00:00:00+00:00',
            } for index in range(40)]

            def history(route):
                if route.request.method == 'GET':
                    route.fulfill(json=fixture)
                else:
                    route.continue_()

            page.route(send_pattern, history)
            select(game)
            stream.get_by_text(fixture[-1]['content'], exact=True).wait_for()
            check(stream.locator('[data-message-role="assistant"]').count() > 0 and
                  stream.locator('[data-message-role="user"]').count() > 0,
                  'User and assistant messages have distinct rendered roles')
            for status in ('queued', 'processing', 'processed'):
                check(stream.locator(f'[data-message-status="{status}"]').count() > 0,
                      f'{status} message status is represented')
            check('temporary delivery error' in stream.inner_text(),
                  'Message errors remain visible in the conversation')
            scroll_before = stream.evaluate('(e) => {e.scrollTop = Math.min(140, e.scrollHeight - e.clientHeight); return e.scrollTop;}')
            check(scroll_before > 0, 'Conversation history has its own scrollable reading area')
            page.wait_for_timeout(2500)
            check(abs(stream.evaluate('(e) => e.scrollTop') - scroll_before) < 3,
                  'Polling preserves the reader position when scrolled above the bottom')
            # A genuinely new row must also leave an existing reading position
            # alone, while the reader at the bottom follows incoming messages.
            fixture.append({**fixture[-1], 'id': 920000, 'content': marker + '-new-incoming'})
            stream.get_by_text(marker + '-new-incoming', exact=True).wait_for(timeout=10000)
            check(abs(stream.evaluate('(e) => e.scrollTop') - scroll_before) < 3,
                  'New incoming message does not pull a reader away from history')
            stream.evaluate('(e) => { e.scrollTop = e.scrollHeight; }')
            fixture.append({**fixture[-1], 'id': 920001, 'content': marker + '-follow-bottom'})
            stream.get_by_text(marker + '-follow-bottom', exact=True).wait_for(timeout=10000)
            check(stream.evaluate('(e) => e.scrollHeight - e.scrollTop - e.clientHeight') < 3,
                  'Incoming messages follow the bottom when the reader is already there')
            page.unroute(send_pattern, history)

            page.set_viewport_size({'width': 820, 'height': 1050})
            stage, rail = page.locator('.desktop-stage').bounding_box(), page.locator('#inspector').bounding_box()
            check(rail['y'] >= stage['y'] + stage['height'],
                  'At narrow width the conversation rail moves below the live desktop')
            check(page.evaluate('document.documentElement.scrollWidth <= innerWidth'),
                  'Narrow layout has no horizontal page overflow')
            page.set_viewport_size({'width': 390, 'height': 844})
            check(page.evaluate('document.documentElement.scrollWidth <= innerWidth'),
                  '390px mobile layout has no horizontal page overflow')
            check(page.locator('#conversation-form').is_visible(),
                  '390px mobile layout keeps the composer available below the desktop')
            page.set_viewport_size({'width': 1600, 'height': 1050})
            select(other)
            final_desktop_started = time.monotonic()
            select(game)
            stream.get_by_text(instruction, exact=True).wait_for()
            # A framebuffer size alone can be reported before noVNC has painted
            # anything. Require actual opaque, varied game pixels in the final
            # selected desktop before accepting its visual evidence.
            canvas = page.frame_locator('#desktop-viewer').locator('#noVNC_container canvas')
            pixels = wait_for_canvas_pixels(page, canvas, minimum_colors=8)
            report['desktop_pixels'] = pixels
            report['desktop_ready_after_seconds'] = round(time.monotonic() - final_desktop_started, 3)
            report['verification_elapsed_seconds'] = round(time.monotonic() - started, 3)
            check(True, 'Final noVNC canvas contains opaque varied game pixels, not an unpainted framebuffer')
            page.screenshot(path=str(OUT / 'conversation-ui.png'), full_page=True)
            check(not errors, 'Browser emitted no page errors')
            report['passed'] = True
            browser.close()
            browser = None
    except Exception as error:
        report['passed'] = False
        report['failure'] = str(error)
        if page and not page.is_closed():
            try:
                page.screenshot(path=str(OUT / 'conversation-ui-failure.png'), full_page=True)
            except Exception:
                pass
        raise
    finally:
        (OUT / 'conversation-ui-report.json').write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
