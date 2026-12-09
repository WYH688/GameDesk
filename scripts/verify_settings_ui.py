"""Exercise the real console UI with every API request intercepted in Chromium.

No live settings, secrets, sessions, models, or writes are used. Run with
.venv\\Scripts\\python.exe scripts\\verify_settings_ui.py --phase red
for the initial creation-budget regression, or without arguments for all checks.
"""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit
import uuid

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / 'data' / 'integration'
CHROME = r'C:\Program Files\Google\Chrome\Application\chrome.exe'
DEFAULT_BUDGET = {'max_steps': 47, 'max_calls': 23, 'max_seconds': 211}


def public_settings():
    fields = ('base_url', 'model', 'vision', 'json_mode', 'request_timeout', 'max_retries', 'default_budget')
    return {
        'base_url': 'https://fixture.example/v1', 'model': 'fixture-model',
        'vision': True, 'json_mode': True, 'request_timeout': 37, 'max_retries': 3,
        'default_budget': deepcopy(DEFAULT_BUDGET),
        'sources': {name: 'config' for name in fields},
        'read_only': {name: False for name in fields},
        'has_api_key': True, 'api_key_source': 'dpapi', 'key_read_only': False,
    }


def session_fixture(sid='fixture-a', **extra):
    value = {
        'id': sid, 'game_id': sid + '-game', 'name': 'Sandbox ' + sid,
        'url': 'https://example.com/game', 'state': 'creating',
        'goal': 'Sandbox verification only', 'events': [], 'viewer_url': '',
        'budget': {'max_steps': 61, 'max_calls': 31, 'max_seconds': 271},
        'active_budget': {'max_steps': 13, 'max_calls': 7, 'max_seconds': 89},
        'steps': 3, 'calls': 2, 'elapsed_seconds': 11,
    }
    value.update(extra)
    return value


class Sandbox:
    def __init__(self, page, report, settings=None, sessions=None):
        self.page, self.report = page, report
        self.settings = deepcopy(settings or public_settings())
        self.sessions = {item['id']: deepcopy(item) for item in (sessions or [])}
        self.history = []
        self.pending = []
        self.plans = {}
        self.health = {'ok': True, 'model_configured': True}
        page.route('**/api/**', self.route)
        page.on('pageerror', lambda error: report['page_errors'].append(str(error)))

    def plan(self, method, path, *, hold=False, status=200, payload=None):
        self.plans.setdefault((method, path), []).append({
            'hold': hold, 'status': status, 'payload': deepcopy(payload),
        })

    def release(self, index=0, payload=None, status=None):
        route, plan, normal = self.pending.pop(index)
        route.fulfill(status=status or plan['status'], json=deepcopy(
            payload if payload is not None else plan['payload'] if plan['payload'] is not None else normal))

    def wait_pending(self, count=1):
        self.page.wait_for_function('() => true')
        for _ in range(60):
            if len(self.pending) >= count:
                return
            self.page.wait_for_timeout(50)
        raise AssertionError('Expected intercepted delayed response was not requested')

    def matching(self, method, path):
        return [item for item in self.history if item[0:2] == (method, path)]

    def route(self, route):
        request = route.request
        method, path = request.method, urlsplit(request.url).path
        body = request.post_data_json if request.post_data else None
        self.history.append((method, path, body, request.post_data))
        queue = self.plans.get((method, path), [])
        plan = queue.pop(0) if queue else {'status': 200, 'payload': None, 'hold': False}
        persist = 200 <= plan['status'] < 300 or plan['status'] == 503
        payload = None
        allowed = True
        if method == 'GET':
            if path == '/api/control':
                payload = {'token': 'sandbox-control-token'}
            elif path == '/api/health':
                payload = deepcopy(self.health)
            elif path == '/api/settings':
                payload = deepcopy(self.settings)
            elif path == '/api/sessions':
                payload = list(deepcopy(self.sessions).values())
            elif path.startswith('/api/sessions/'):
                pieces = path.split('/')
                sid = pieces[3]
                if len(pieces) == 4 and sid in self.sessions:
                    payload = deepcopy(self.sessions[sid])
                elif len(pieces) == 5 and pieces[4] == 'messages':
                    payload = []
                elif len(pieces) == 5 and pieces[4] == 'memory':
                    payload = []
                elif len(pieces) == 5 and pieces[4] == 'screenshot':
                    route.fulfill(status=200, content_type='image/svg+xml',
                                  body='<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="800"><rect width="1280" height="800" fill="#1d2924"/></svg>')
                    return
                else:
                    allowed = False
            else:
                allowed = False
        elif method == 'PATCH' and path == '/api/settings':
            if persist:
                self.settings.update(deepcopy(body))
                for field in body:
                    self.settings['sources'][field] = 'config'
            payload = deepcopy(self.settings)
        elif method in ('PUT', 'DELETE') and path == '/api/settings/api-key':
            if persist:
                self.settings.update(has_api_key=method == 'PUT',
                                     api_key_source='dpapi' if method == 'PUT' else 'none')
            payload = deepcopy(self.settings)
        elif method == 'POST' and path == '/api/sessions':
            item = session_fixture('fixture-created', budget=deepcopy(body.get('budget', self.settings['default_budget'])))
            self.sessions[item['id']] = item
            payload = deepcopy(item)
        elif method == 'PATCH' and path.startswith('/api/sessions/') and path.endswith('/budget'):
            sid = path.split('/')[3]
            if sid in self.sessions:
                if persist:
                    self.sessions[sid]['budget'] = deepcopy(body)
                payload = deepcopy(self.sessions[sid])
            else:
                allowed = False
        elif method == 'POST' and path.startswith('/api/sessions/') and path.rsplit('/', 1)[-1] in ('start', 'resume'):
            payload = deepcopy(self.sessions[path.split('/')[3]])
        else:
            allowed = False
        if not allowed:
            key = 'unexpected_reads' if method == 'GET' else 'blocked_writes'
            self.report[key].append(method + ' ' + path)
            route.fulfill(status=405, json={'detail': 'Unexpected sandbox request blocked'})
            return
        if plan['hold']:
            self.pending.append((route, plan, payload))
        else:
            route.fulfill(status=plan['status'], json=plan['payload'] if plan['payload'] is not None else payload)


def budget_values(page, prefix):
    return {name: int(page.locator('#' + prefix + name.replace('_', '-')).input_value())
            for name in ('max_steps', 'max_calls', 'max_seconds')}


def fill_budget(page, prefix, values):
    for name, value in values.items():
        page.locator('#' + prefix + name.replace('_', '-')).fill(str(value))


def check(report, condition, description):
    if not condition:
        raise AssertionError(description)
    report['checks'].append(description)


def creation_defaults(page, sandbox, report):
    page.locator('#new-session').click()
    page.wait_for_load_state('networkidle')
    page.locator('#game-url').fill('https://example.com/sandbox')
    page.locator('#game-goal').fill('Sandbox creation budget check')
    page.locator('#create-submit').click()
    expect(page.locator('#create-dialog')).not_to_be_visible()
    payload = sandbox.matching('POST', '/api/sessions')[-1][2]
    check(report, payload.get('budget') == DEFAULT_BUDGET,
          'New desktop submission includes the global default budget')


def open_settings(page):
    page.locator('#open-settings').click()
    expect(page.locator('#settings-dialog')).to_be_visible()
    page.wait_for_load_state('networkidle')


def wait_settings(page, model='fixture-model'):
    expect(page.locator('#settings-model')).to_have_value(model)
    expect(page.locator('#settings-save')).to_be_enabled()


def wait_writes(page, sandbox, method, path, count):
    for _ in range(80):
        if len(sandbox.matching(method, path)) >= count:
            return
        page.wait_for_timeout(50)
    raise AssertionError('Expected sandbox write was not submitted: ' + method + ' ' + path)


def readonly(locator):
    return locator.is_disabled() or locator.get_attribute('readonly') is not None


def create_override(page, sandbox, report):
    page.locator('#new-session').click()
    page.wait_for_load_state('networkidle')
    check(report, budget_values(page, 'create-') == DEFAULT_BUDGET,
          'Create dialog displays the global default budget')
    overridden = {'max_steps': 19, 'max_calls': 9, 'max_seconds': 113}
    fill_budget(page, 'create-', overridden)
    page.locator('#game-url').fill('https://example.com/override')
    page.locator('#game-goal').fill('Sandbox override check')
    before = len(sandbox.matching('POST', '/api/sessions'))
    page.locator('#create-max-calls').fill('0')
    page.locator('#create-submit').click()
    page.wait_for_timeout(100)
    check(report, len(sandbox.matching('POST', '/api/sessions')) == before,
          'Invalid creation budget is rejected before a request')
    page.locator('#create-max-calls').fill('9')
    page.locator('#create-submit').click()
    expect(page.locator('#create-dialog')).not_to_be_visible()
    check(report, sandbox.matching('POST', '/api/sessions')[-1][2]['budget'] == overridden,
          'New desktop submission preserves explicit budget overrides')


def environment_settings(page, sandbox, report):
    open_settings(page)
    expect(page.locator('#settings-model')).to_have_value(sandbox.settings['model'])
    for field in ('base-url', 'model'):
        check(report, readonly(page.locator('#settings-' + field)),
              'Environment ' + field + ' is not editable')
        expect(page.locator('#settings-source-' + field)).to_contain_text(re.compile('环境|environment', re.I))
    check(report, readonly(page.locator('#settings-api-key')),
          'Environment API key input is not editable')
    expect(page.locator('#settings-key-save')).to_be_disabled()
    expect(page.locator('#settings-key-clear')).to_be_disabled()
    expect(page.locator('#settings-api-key')).to_have_value('')
    expect(page.locator('#settings-key-source')).to_contain_text(re.compile('环境|environment', re.I))
    check(report, page.locator('#api-key-form').evaluate('(form) => !form.closest("#settings-form")'),
          'API key uses a separate non-nested form')
    page.locator('#settings-vision').uncheck()
    page.locator('#settings-timeout').fill('48.5')
    page.locator('#settings-max-retries').fill('5')
    defaults = {'max_steps': 51, 'max_calls': 27, 'max_seconds': 223}
    fill_budget(page, 'settings-', defaults)
    page.locator('#settings-save').click()
    wait_writes(page, sandbox, 'PATCH', '/api/settings', 1)
    expect(page.locator('#settings-save')).to_be_enabled()
    payload = sandbox.matching('PATCH', '/api/settings')[-1][2]
    check(report, payload == {'vision': False, 'json_mode': True, 'request_timeout': 48.5,
                              'max_retries': 5, 'default_budget': defaults},
          'Ordinary PATCH omits environment-controlled fields and all API key fields')
    check(report, not sandbox.matching('PUT', '/api/settings/api-key') and
          not sandbox.matching('DELETE', '/api/settings/api-key'),
          'Saving ordinary settings does not write or clear the API key')


def key_operations(page, sandbox, report, synthetic_key):
    open_settings(page)
    wait_settings(page)
    expect(page.locator('#settings-api-key')).to_have_value('')
    check(report, page.locator('#settings-api-key').get_attribute('type') == 'password',
          'API key is a blank password input, never prefilled')
    page.locator('#settings-model').fill('ordinary-model-edit')
    page.locator('#settings-api-key').fill(synthetic_key)
    page.locator('#settings-save').click()
    wait_writes(page, sandbox, 'PATCH', '/api/settings', 1)
    expect(page.locator('#settings-save')).to_be_enabled()
    check(report, 'api_key' not in sandbox.matching('PATCH', '/api/settings')[-1][2] and
          not sandbox.matching('PUT', '/api/settings/api-key'),
          'Typing a key does not include it in the ordinary settings submission')
    page.locator('#settings-api-key').fill(synthetic_key)
    page.locator('#settings-key-save').click()
    wait_writes(page, sandbox, 'PUT', '/api/settings/api-key', 1)
    expect(page.locator('#settings-key-save')).to_be_enabled()
    check(report, sandbox.matching('PUT', '/api/settings/api-key')[-1][2] == {'api_key': synthetic_key},
          'Dedicated key save submits only the runtime-generated key in PUT')
    expect(page.locator('#settings-api-key')).to_have_value('')
    expect(page.locator('#settings-key-source')).to_contain_text(re.compile('DPAPI|本地', re.I))
    page.locator('#settings-key-clear').click()
    wait_writes(page, sandbox, 'DELETE', '/api/settings/api-key', 1)
    expect(page.locator('#settings-key-save')).to_be_enabled()
    clear = sandbox.matching('DELETE', '/api/settings/api-key')[-1]
    check(report, clear[2] is None and clear[3] is None,
          'Dedicated key clear sends DELETE with no request body')
    expect(page.locator('#settings-api-key')).to_have_value('')
    expect(page.locator('#settings-key-status')).to_contain_text(re.compile('未|没有|none|not', re.I))
    sandbox.plan('PUT', '/api/settings/api-key', status=400,
                 payload={'detail': '<img src=x onerror=alert(1)>' + synthetic_key})
    page.locator('#settings-api-key').fill(synthetic_key)
    page.locator('#settings-key-save').click()
    wait_writes(page, sandbox, 'PUT', '/api/settings/api-key', 2)
    expect(page.locator('#settings-key-save')).to_be_enabled()
    expect(page.locator('#settings-key-feedback')).not_to_have_text('')
    check(report, synthetic_key not in page.locator('body').inner_text() and
          synthetic_key not in page.content() and
          '<img' not in page.locator('#settings-key-feedback').inner_text(),
          'Malicious key-error details cannot echo the key or inject markup')
    page.locator('#settings-api-key').fill('')
    page.locator('#close-settings').click()
    open_settings(page)
    expect(page.locator('#settings-api-key')).to_have_value('')
    check(report, True, 'Reopening settings never restores a submitted key')


def settings_races(page, sandbox, report):
    open_settings(page)
    wait_settings(page)
    page.locator('#settings-model').fill('unsaved-reopen-draft')
    page.locator('#close-settings').click()
    late = deepcopy(sandbox.settings)
    late['model'] = 'late-server-value'
    sandbox.plan('GET', '/api/settings', hold=True, payload=late)
    page.locator('#open-settings').click()
    sandbox.wait_pending()
    expect(page.locator('#settings-model')).to_have_value('unsaved-reopen-draft')
    sandbox.release()
    expect(page.locator('#settings-save')).to_be_enabled()
    expect(page.locator('#settings-model')).to_have_value('unsaved-reopen-draft')
    check(report, True, 'Dirty settings survive close/reopen and a delayed settings GET')
    page.locator('#settings-reset').click()
    expect(page.locator('#settings-model')).to_have_value('late-server-value')
    check(report, True, 'Reset restores the latest saved settings snapshot')

    page.locator('#settings-model').fill('submitted-model')
    sandbox.plan('PATCH', '/api/settings', hold=True)
    page.locator('#settings-save').click()
    sandbox.wait_pending()
    expect(page.locator('#settings-save')).to_be_disabled()
    expect(page.locator('#settings-reset')).to_be_disabled()
    expect(page.locator('#settings-key-save')).to_be_disabled()
    expect(page.locator('#settings-key-clear')).to_be_disabled()
    expect(page.locator('#settings-model')).to_be_editable()
    page.locator('#settings-model').fill('newer-model-draft')
    sandbox.release()
    expect(page.locator('#settings-save')).to_be_enabled()
    expect(page.locator('#settings-model')).to_have_value('newer-model-draft')
    check(report, True, 'An earlier save response preserves model edits made while saving')
    page.locator('#settings-save').click()
    wait_writes(page, sandbox, 'PATCH', '/api/settings', 2)
    expect(page.locator('#settings-save')).to_be_enabled()
    check(report, sandbox.matching('PATCH', '/api/settings')[-1][2]['model'] == 'newer-model-draft',
          'A subsequent save submits the newer settings draft')

    page.locator('#close-settings').click()
    stale = deepcopy(sandbox.settings)
    stale['model'] = 'obsolete-get-model'
    sandbox.plan('GET', '/api/settings', hold=True, payload=stale)
    page.locator('#open-settings').click()
    sandbox.wait_pending()
    page.locator('#settings-model').fill('saved-after-get-started')
    page.locator('#settings-save').click()
    wait_writes(page, sandbox, 'PATCH', '/api/settings', 3)
    expect(page.locator('#settings-save')).to_be_enabled()
    sandbox.release()
    expect(page.locator('#settings-model')).to_have_value('saved-after-get-started')
    check(report, True, 'An older GET response cannot replace a newer settings save')


def settings_failures(page, sandbox, report):
    sandbox.plan('GET', '/api/settings', status=503,
                 payload={'detail': 'Settings unavailable in this sandbox'})
    open_settings(page)
    expect(page.locator('#settings-load-status')).not_to_have_text('')
    expect(page.locator('#settings-save')).to_be_disabled()
    check(report, True, 'An unavailable initial settings load prevents accidental saves')
    page.locator('#close-settings').click()
    open_settings(page)
    wait_settings(page)
    check(report, True, 'Reopening settings retries a failed settings load')
    before = len(sandbox.matching('GET', '/api/settings'))
    sandbox.plan('PATCH', '/api/settings', status=503, payload={
        'detail': 'Settings were saved, but the model could not initialize. New starts are disabled.'})
    sandbox.health['model_configured'] = False
    page.locator('#settings-model').fill('persisted-but-unavailable-model')
    page.locator('#settings-save').click()
    wait_writes(page, sandbox, 'PATCH', '/api/settings', 1)
    expect(page.locator('#settings-save')).to_be_enabled()
    expect(page.locator('#settings-feedback')).to_contain_text(re.compile('已保存|saved', re.I))
    expect(page.locator('#settings-feedback')).to_contain_text(re.compile('模型|model', re.I))
    check(report, len(sandbox.matching('GET', '/api/settings')) > before,
          'A saved-but-unavailable 503 response refreshes the persisted settings')
    expect(page.locator('#settings-model')).to_have_value('persisted-but-unavailable-model')
    check(report, True, 'Saved-but-unavailable feedback distinguishes persistence from model availability')


def creation_races(page, sandbox, report):
    sandbox.plan('GET', '/api/settings', hold=True)
    page.locator('#new-session').click()
    sandbox.wait_pending()
    expect(page.locator('#create-submit')).to_be_disabled()
    expect(page.locator('#create-reset-budget')).to_be_disabled()
    expect(page.locator('#create-max-steps')).to_be_editable()
    check(report, True, 'Creation waits for the first defaults load while allowing budget edits')
    draft = {'max_steps': 29, 'max_calls': 17, 'max_seconds': 151}
    fill_budget(page, 'create-', draft)
    page.locator('#game-url').fill('https://example.com/preserved-draft')
    page.locator('#game-goal').fill('Keep this creation draft')
    sandbox.release()
    page.wait_for_load_state('networkidle')
    expect(page.locator('#create-submit')).to_be_enabled()
    check(report, budget_values(page, 'create-') == draft,
          'A delayed global settings GET preserves an edited creation budget')
    page.locator('#close-create').click()
    open_settings(page)
    wait_settings(page)
    newer = {'max_steps': 83, 'max_calls': 43, 'max_seconds': 337}
    fill_budget(page, 'settings-', newer)
    page.locator('#settings-save').click()
    wait_writes(page, sandbox, 'PATCH', '/api/settings', 1)
    expect(page.locator('#settings-save')).to_be_enabled()
    page.locator('#close-settings').click()
    page.locator('#new-session').click()
    check(report, budget_values(page, 'create-') == draft,
          'Saving global defaults preserves an existing creation budget draft')
    expect(page.locator('#game-url')).to_have_value('https://example.com/preserved-draft')
    expect(page.locator('#game-goal')).to_have_value('Keep this creation draft')
    page.locator('#create-reset-budget').click()
    check(report, budget_values(page, 'create-') == newer,
          'Use-global-defaults explicitly replaces the creation budget with the latest saved values')


def settings_validation(page, sandbox, report):
    open_settings(page)
    wait_settings(page)
    for value, description in (('0', 'zero request timeout'), ('1e309', 'non-finite request timeout')):
        page.locator('#settings-timeout').fill(value)
        page.locator('#settings-save').click()
        page.wait_for_timeout(100)
        check(report, not sandbox.matching('PATCH', '/api/settings'),
              'Client rejects ' + description + ' before a settings write')
    page.locator('#settings-timeout').fill('37')
    for value in ('', '-1', '11', '1.5'):
        page.locator('#settings-max-retries').fill(value)
        page.locator('#settings-save').click()
        page.wait_for_timeout(100)
        check(report, not sandbox.matching('PATCH', '/api/settings'),
              'Client rejects invalid retry count ' + repr(value) + ' before a settings write')
    page.locator('#settings-max-retries').fill('3')
    page.locator('#settings-base-url').fill('https://user:pass@example.com/v1')
    page.locator('#settings-save').click()
    page.wait_for_timeout(100)
    check(report, not sandbox.matching('PATCH', '/api/settings'),
          'Client rejects API URLs containing credentials before a settings write')
    page.locator('#settings-base-url').fill('https://fixture.example/v1')
    page.locator('#settings-max-steps').fill('0')
    page.locator('#settings-save').click()
    page.wait_for_timeout(100)
    check(report, not sandbox.matching('PATCH', '/api/settings'),
          'Client rejects invalid global budget fields before a settings write')


def creation_load_failure(page, sandbox, report):
    sandbox.plan('GET', '/api/settings', status=503,
                 payload={'detail': 'private-server-diagnostics'})
    page.locator('#new-session').click()
    page.wait_for_load_state('networkidle')
    expect(page.locator('#create-error')).to_be_visible()
    check(report, 'private-server-diagnostics' not in page.locator('#create-error').inner_text(),
          'A creation-defaults load failure displays safe actionable feedback')
    expect(page.locator('#create-submit')).to_be_enabled()
    expect(page.locator('#create-max-steps')).to_be_editable()
    page.locator('#close-create').click()
    page.locator('#new-session').click()
    page.wait_for_load_state('networkidle')
    check(report, budget_values(page, 'create-') == DEFAULT_BUDGET,
          'Reopening creation retries failed defaults and fills untouched budget fields')


def select_session(page, sid):
    page.locator('[data-session="' + sid + '"]').click()
    expect(page.locator('#session-name')).to_have_text('Sandbox ' + sid)


def session_budgets(page, sandbox, report):
    expect(page.locator('#session-name')).to_have_text('Sandbox fixture-a')
    page.locator('.budget-details summary').click()
    original = deepcopy(sandbox.sessions['fixture-a']['budget'])
    check(report, budget_values(page, '') == original,
          'Session editor loads the saved next-run budget')
    for locator, value in (('steps-metric', 13), ('calls-metric', 7), ('time-metric', 89)):
        expect(page.locator('#' + locator + ' small')).to_contain_text(str(value))
    check(report, True, 'Run metrics use the active round budget separately from saved editor values')
    saved = {'max_steps': 73, 'max_calls': 37, 'max_seconds': 313}
    fill_budget(page, '', saved)
    page.locator('#max-steps').fill('0')
    page.locator('#budget-save').click()
    page.wait_for_timeout(100)
    check(report, not sandbox.matching('PATCH', '/api/sessions/fixture-a/budget'),
          'Invalid session budget is rejected before a request')
    page.locator('#max-steps').fill('73')
    page.locator('#budget-save').click()
    wait_writes(page, sandbox, 'PATCH', '/api/sessions/fixture-a/budget', 1)
    expect(page.locator('#budget-save')).to_be_enabled()
    check(report, sandbox.matching('PATCH', '/api/sessions/fixture-a/budget')[-1][2] == saved,
          'Explicit session save PATCH contains exactly the three saved budget fields')
    expect(page.locator('#steps-metric small')).to_contain_text('13')
    check(report, True, 'Saving the next-run budget does not replace active-round metrics')

    page.locator('#max-steps').fill('91')
    page.locator('#max-steps').focus()
    page.locator('#max-steps').evaluate('(input) => window.__settingsTestBudgetNode = input')
    reads = len(sandbox.matching('GET', '/api/sessions/fixture-a'))
    for _ in range(60):
        page.wait_for_timeout(50)
        if len(sandbox.matching('GET', '/api/sessions/fixture-a')) > reads:
            break
    check(report, len(sandbox.matching('GET', '/api/sessions/fixture-a')) > reads,
          'The dirty-budget preservation check observed an actual automatic poll')
    expect(page.locator('#max-steps')).to_have_value('91')
    check(report, page.locator('#max-steps').evaluate(
        '(input) => input === window.__settingsTestBudgetNode && document.activeElement === input'),
        'Polling preserves the dirty session budget input node and keyboard focus')
    select_session(page, 'fixture-b')
    check(report, budget_values(page, '') == sandbox.sessions['fixture-b']['budget'],
          'Switching sessions displays that session saved budget')
    select_session(page, 'fixture-a')
    expect(page.locator('#max-steps')).to_have_value('91')
    expect(page.locator('#max-steps')).to_be_focused()
    check(report, True, 'Switching away and back preserves the session-specific dirty budget draft')

    path = '/api/sessions/fixture-a/budget'
    sandbox.plan('PATCH', path, hold=True)
    page.locator('#budget-save').click()
    sandbox.wait_pending()
    select_session(page, 'fixture-b')
    page.locator('#max-steps').fill('97')
    page.locator('#max-steps').focus()
    sandbox.release()
    expect(page.locator('#max-steps')).to_have_value('97')
    check(report, True, 'A delayed session A save cannot overwrite session B budget input')
    select_session(page, 'fixture-a')
    expect(page.locator('#max-steps')).to_have_value('91')
    page.locator('#max-steps').fill('101')
    sandbox.plan('PATCH', path, hold=True)
    page.locator('#budget-save').click()
    sandbox.wait_pending()
    page.locator('#max-steps').fill('111')
    select_session(page, 'fixture-b')
    select_session(page, 'fixture-a')
    expect(page.locator('#max-steps')).to_have_value('111')
    sandbox.release()
    expect(page.locator('#budget-save')).to_be_enabled()
    expect(page.locator('#max-steps')).to_have_value('111')
    check(report, True, 'A delayed session save preserves newer edits to the same session across selection changes')


def action_bodies(page, sandbox, report):
    expect(page.locator('#session-name')).to_have_text('Sandbox fixture-a')
    expect(page.locator('#start-agent')).to_be_enabled()
    page.locator('.budget-details summary').click()
    page.locator('#max-steps').fill('999')
    page.locator('#start-agent').click()
    wait_writes(page, sandbox, 'POST', '/api/sessions/fixture-a/start', 1)
    started = sandbox.matching('POST', '/api/sessions/fixture-a/start')[-1]
    check(report, started[2] is None and started[3] is None,
          'Start sends no body and does not implicitly save an edited session budget')
    open_settings(page)
    wait_settings(page)
    sandbox.health['model_configured'] = False
    page.locator('#settings-key-clear').click()
    wait_writes(page, sandbox, 'DELETE', '/api/settings/api-key', 1)
    expect(page.locator('#settings-key-save')).to_be_enabled()
    expect(page.locator('#runtime-status')).to_contain_text('模型待配置')
    page.locator('#close-settings').click()
    expect(page.locator('#start-agent')).to_be_disabled()
    check(report, True, 'Key clear disables new starts when health reports an unconfigured model')
    sandbox.sessions['fixture-a']['state'] = 'paused'
    page.locator('#refresh-all').click()
    expect(page.locator('#resume-agent')).to_be_visible()
    expect(page.locator('#resume-agent')).to_be_enabled()
    page.locator('#resume-agent').click()
    wait_writes(page, sandbox, 'POST', '/api/sessions/fixture-a/resume', 1)
    resumed = sandbox.matching('POST', '/api/sessions/fixture-a/resume')[-1]
    check(report, resumed[2] is None and resumed[3] is None,
          'Resume sends no body after key clear even when health reports an unconfigured model')
    check(report, not sandbox.matching('PATCH', '/api/sessions/fixture-a/budget'),
          'Start and Resume use server-saved budgets without an implicit budget PATCH')


def action_races(page, sandbox, report):
    sandbox.health['model_configured'] = False
    page.locator('#refresh-all').click()
    expect(page.locator('#session-name')).to_have_text('Sandbox fixture-a')
    sandbox.plan('POST', '/api/sessions/fixture-a/resume', hold=True)
    page.locator('#resume-agent').click()
    sandbox.wait_pending()
    expect(page.locator('#resume-agent')).to_be_disabled()
    select_session(page, 'fixture-b')
    expect(page.locator('#resume-agent')).to_be_enabled()
    check(report, True, 'A pending Resume request in session A does not disable Resume in session B')
    select_session(page, 'fixture-a')
    expect(page.locator('#resume-agent')).to_be_disabled()
    select_session(page, 'fixture-b')
    sandbox.release()
    expect(page.locator('#resume-agent')).to_be_enabled()
    check(report, True, 'A late action response preserves the selected session action controls')


def health_response_races(page, sandbox, report):
    open_settings(page)
    wait_settings(page)
    page.locator('#close-settings').click()
    sandbox.plan('GET', '/api/health', hold=True,
                 payload={'ok': True, 'model_configured': True})
    page.locator('#refresh-all').click()
    sandbox.wait_pending()
    page.locator('#open-settings').click()
    expect(page.locator('#settings-dialog')).to_be_visible()
    sandbox.health['model_configured'] = False
    page.locator('#settings-key-clear').click()
    wait_writes(page, sandbox, 'DELETE', '/api/settings/api-key', 1)
    expect(page.locator('#runtime-status')).to_contain_text('模型待配置')
    expect(page.locator('#start-agent')).to_be_disabled()
    sandbox.release()
    expect(page.locator('#runtime-status')).to_contain_text('模型待配置')
    expect(page.locator('#start-agent')).to_be_disabled()
    check(report, True, 'An old configured-health response cannot re-enable Start after a newer key clear')


def layout(page, sandbox, report):
    open_settings(page)
    wait_settings(page)
    expect(page.locator('#settings-api-key')).to_have_value('')
    for width, height, name in ((1440, 1100, 'desktop'), (390, 844, 'mobile')):
        page.set_viewport_size({'width': width, 'height': height})
        page.locator('#settings-dialog').evaluate('(dialog) => { dialog.scrollTop = 0; }')
        metric = page.locator('#settings-dialog').evaluate('''(dialog) => ({
            viewport: innerWidth,
            page_width: document.documentElement.scrollWidth,
            dialog_left: dialog.getBoundingClientRect().left,
            dialog_right: dialog.getBoundingClientRect().right,
            dialog_client_width: dialog.clientWidth,
            dialog_scroll_width: dialog.scrollWidth,
            dialog_height: dialog.getBoundingClientRect().height,
            dialog_scroll_height: dialog.scrollHeight,
            inner_height: innerHeight,
        })''')
        report['metrics'].append(metric)
        check(report, metric['page_width'] <= width and metric['dialog_left'] >= 0 and
              metric['dialog_right'] <= width and
              metric['dialog_scroll_width'] <= metric['dialog_client_width'] + 1,
              name.capitalize() + ' settings dialog has no horizontal overflow')
        check(report, metric['dialog_height'] <= height,
              name.capitalize() + ' settings dialog stays within the viewport height')
        page.screenshot(path=str(OUT / ('settings-ui-' + name + '.png')), full_page=True)
    report['screenshots'] = ['settings-ui-desktop.png', 'settings-ui-mobile.png']
    page.locator('#settings-key-clear').scroll_into_view_if_needed()
    expect(page.locator('#settings-key-clear')).to_be_visible()
    expect(page.locator('#settings-key-save')).to_be_visible()
    check(report, True, 'Mobile settings content scrolls to the API key actions')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', default='http://127.0.0.1:8777')
    parser.add_argument('--chrome', default=CHROME)
    parser.add_argument('--phase', choices=('red', 'verified'), default='verified')
    parser.add_argument('--only', help='Run one named scenario into a separate debug report')
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    report = {'phase': args.phase, 'checks': [], 'page_errors': [],
              'blocked_writes': [], 'unexpected_reads': [], 'metrics': [],
              'api_interception': 'All /api/** reads and writes fulfilled locally'}
    synthetic_key = 'sandbox-' + uuid.uuid4().hex
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=args.chrome, headless=True)
            report['scenarios'] = []
            report['failures'] = []

            def scenario(name, callback, *, settings=None, sessions=None):
                if args.only and name != args.only:
                    return
                page = browser.new_page(viewport={'width': 1440, 'height': 1000})
                page.set_default_timeout(5000)
                sandbox = Sandbox(page, report, settings=settings, sessions=sessions)
                item = {'name': name, 'passed': False}
                report['scenarios'].append(item)
                try:
                    page.goto(args.base_url, wait_until='networkidle')
                    callback(page, sandbox, report)
                    item['passed'] = True
                except Exception as error:
                    item['failure'] = str(error).replace(synthetic_key, '[REDACTED]')
                    report['failures'].append(name + ': ' + item['failure'])
                finally:
                    while sandbox.pending:
                        sandbox.release()
                    page.wait_for_timeout(50)
                    page.close()

            scenario('creation-defaults', creation_defaults)
            if args.phase != 'red':
                scenario('creation-overrides-and-validation', create_override)
                controlled = public_settings()
                for field in ('base_url', 'model'):
                    controlled['sources'][field] = 'environment'
                    controlled['read_only'][field] = True
                controlled.update(api_key_source='environment', key_read_only=True)
                scenario('environment-controls', environment_settings, settings=controlled)
                scenario('separate-key-operations', lambda p, s, r: key_operations(p, s, r, synthetic_key))
                scenario('settings-response-races', settings_races)
                scenario('settings-unavailability-and-saved-503', settings_failures)
                scenario('creation-response-races', creation_races)
                scenario('creation-defaults-load-failure', creation_load_failure)
                scenario('settings-input-validation', settings_validation)
                scenario('session-budgets-and-response-races', session_budgets, sessions=[
                    session_fixture('fixture-a', state='paused'),
                    session_fixture('fixture-b', state='paused', budget={
                        'max_steps': 79, 'max_calls': 41, 'max_seconds': 331}),
                ])
                scenario('start-and-resume-body-boundary', action_bodies, sessions=[
                    session_fixture('fixture-a', state='ready')])
                scenario('session-action-response-races', action_races, sessions=[
                    session_fixture('fixture-a', state='paused'),
                    session_fixture('fixture-b', state='paused')])
                scenario('health-response-races', health_response_races, sessions=[
                    session_fixture('fixture-a', state='ready')])
                scenario('desktop-and-mobile-layout', layout)
            check(report, bool(report['scenarios']), 'At least one requested browser scenario ran')
            check(report, not report['page_errors'], 'Browser emitted no uncaught page errors')
            check(report, not report['blocked_writes'] and not report['unexpected_reads'],
                  'Every API request used an explicit sandbox fixture')
            browser.close()
        report['passed'] = not report['failures']
    except Exception as error:
        report['passed'] = False
        report['failure'] = str(error).replace(synthetic_key, '[REDACTED]')
    report = json.loads(json.dumps(report, ensure_ascii=False).replace(synthetic_key, '[REDACTED]'))
    report_path = OUT / ('settings-ui-debug-report.json' if args.only else
                         'settings-ui-red-report.json' if args.phase == 'red' else 'settings-ui-report.json')
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=True))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
