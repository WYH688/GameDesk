"""Verify settings through TestClient and real current-user Windows DPAPI.

Run with .venv\\Scripts\\python.exe scripts\\verify_settings_live.py. All mutable
fixtures live in TemporaryDirectory; no production server, config, credential,
or database is contacted. The launcher probe preserves start.ps1 except for its
server invocation, which runs this script's private bootstrap mode instead.
Only check names are emitted or written to the persistent report.
"""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
import io
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from game_desktop.manager import SessionManager
from game_desktop.memory import MemoryStore
from game_desktop.server import create_app
from game_desktop.settings import SettingsStore


class VerificationFailure(Exception):
    """Carry a safe check name, never a response or credential."""


class Checks:
    def __init__(self):
        self.passed = []

    def require(self, condition, name):
        if not condition:
            raise VerificationFailure(name)
        self.passed.append(name)


class NoDesktopRuntime:
    def doctor(self):
        return {'available': True}

    def create(self, *args, **kwargs):
        raise VerificationFailure('No desktop was started')


class NoNetworkPlanner:
    """Settings may rebuild a planner, but this verifier cannot call a model."""

    def __init__(self, **config):
        self.__dict__.update(config)

    def decide(self, *args, **kwargs):
        raise VerificationFailure('No model request was made')


def no_desktop(*args, **kwargs):
    raise VerificationFailure('No desktop client was started')


@contextmanager
def api_for(settings, database):
    manager = SessionManager(MemoryStore(database), NoDesktopRuntime(), None,
                             desktop_factory=no_desktop)
    with patch('game_desktop.server.ModelPlanner', NoNetworkPlanner):
        with TestClient(create_app(manager=manager, settings=settings)) as client:
            headers = {'X-Control-Token': client.get('/api/control').json()['token']}
            yield client, headers, manager


def public_is_safe(response, private_values):
    return all(value not in response.text for value in private_values)


def clean_child_environment():
    # Do not read any inherited credential variables, even to restore them.
    allowed = {'SYSTEMROOT', 'SYSTEMDRIVE', 'WINDIR', 'COMSPEC', 'PATH',
               'PATHEXT', 'TEMP', 'TMP', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA'}
    return {name: value for name, value in os.environ.items() if name.upper() in allowed}


def bootstrap_probe():
    """Run inside the launcher, with decrypted plaintext confined to memory."""
    checks = Checks()
    try:
        root = Path(os.environ['VGA_VERIFY_ROOT']).resolve()
        checks.require(root.name == 'virtual-game-agent' and
                       root.parent.name.startswith('vga-settings-live-') and
                       (root / '.settings-verifier').is_file(),
                       'Bootstrap used only its temporary fixture')
        expected_key = os.environ['VGA_VERIFY_EXPECTED_KEY']
        settings = SettingsStore(root / 'config.json', root / '.secrets/api-key.dpapi')
        checks.require(settings.runtime_config()['api_key'] == expected_key,
                       'Launcher DPAPI plaintext matched internally')
        with api_for(settings, root / 'bootstrap.sqlite3') as (client, _, manager):
            response = client.get('/api/settings')
            result = response.json()
            checks.require(response.status_code == 200 and
                           result['request_timeout'] == 73 and result['vision'] is False,
                           'Restarted TestClient API retained ordinary settings')
            checks.require(result['has_api_key'] is bool(expected_key) and
                           result['api_key_source'] == ('dpapi' if expected_key else 'none') and
                           result['key_read_only'] is False,
                           'Restarted TestClient API retained launcher key status')
            checks.require(not expected_key or public_is_safe(response, (expected_key,)),
                           'Restarted TestClient API exposed no plaintext')
            checks.require(manager.planner is None and not manager.list(),
                           'Bootstrap made no model request or desktop session')
        return {'checks': checks.passed, 'failed_checks': []}
    except VerificationFailure as error:
        return {'checks': checks.passed, 'failed_checks': [str(error)]}
    except Exception:
        return {'checks': checks.passed,
                'failed_checks': ['Bootstrap completed without unexpected errors']}


def probe_launcher(root, expected_key, private_values, checks, name):
    env = clean_child_environment()
    env.update({
        'VGA_VERIFY_ROOT': str(root),
        'VGA_VERIFY_EXPECTED_KEY': expected_key,
        'VGA_VERIFY_PYTHON': sys.executable,
        'VGA_VERIFY_SCRIPT': str(Path(__file__).resolve()),
    })
    # No plaintext appears in command arguments, child output, or diagnostics.
    result = subprocess.run(
        ['powershell.exe', '-NoProfile', '-NonInteractive', '-File', str(root / 'start.ps1')],
        env=env, capture_output=True, text=True, timeout=60, check=False,
    )
    checks.require(all(value not in result.stdout + result.stderr for value in private_values),
                   name + ': subprocess output contained no plaintext')
    reports = [line for line in result.stdout.splitlines() if line.startswith('{')]
    checks.require(result.returncode == 0 and len(reports) == 1,
                   name + ': instrumented launcher exited successfully')
    try:
        report = json.loads(reports[0])
    except (ValueError, IndexError):
        raise VerificationFailure(name + ': launcher returned safe check results') from None
    checks.require(report.get('failed_checks') == [] and len(report.get('checks', [])) == 6,
                   name + ': temporary SettingsStore and TestClient bootstrap passed')


def verify(checks, private_values):
    checks.require(os.name == 'nt' and shutil.which('powershell.exe') is not None,
                   'Actual Windows PowerShell DPAPI is available')
    # Clear only this verifier process's settings overrides by assignment. The
    # caller's environment is never changed or read for credential values.
    for variable in ('OPENAI_API_KEY', 'OPENAI_BASE_URL', 'OPENAI_MODEL', 'VGA_API_KEY_SOURCE'):
        os.environ[variable] = ''

    with tempfile.TemporaryDirectory(prefix='vga-settings-live-') as directory:
        fixture = Path(directory)
        root = fixture / 'virtual-game-agent'
        root.mkdir()
        (root / '.settings-verifier').touch()
        config, secret = root / 'config.json', root / '.secrets/api-key.dpapi'
        disabled = secret.with_name('api-key.disabled')
        legacy = fixture / 'web-game-player/.secrets/api-key.dpapi'
        settings = SettingsStore(config, secret, environ={})  # Default real DPAPI protector.
        first_key, replacement_key, environment_key = private_values

        launcher = (ROOT / 'start.ps1').read_bytes()
        original = b'& $gamePython -m game_desktop.server'
        substitute = b'& $env:VGA_VERIFY_PYTHON $env:VGA_VERIFY_SCRIPT --bootstrap'
        checks.require(launcher.count(original) == 1,
                       'Launcher probe replaced only the server invocation')
        (root / 'start.ps1').write_bytes(launcher.replace(original, substitute))
        temporary_python = root / '.venv/Scripts/python.exe'
        temporary_python.parent.mkdir(parents=True)
        shutil.copyfile(sys.executable, temporary_python)  # Satisfy unchanged setup guard.

        responses = []
        with api_for(settings, root / 'api.sqlite3') as (client, headers, manager):
            initial = client.get('/api/settings')
            responses.append(initial)
            checks.require(initial.status_code == 200 and not initial.json()['has_api_key'],
                           'Temporary TestClient API started without a credential')
            saved = client.patch('/api/settings', headers=headers,
                                 json={'request_timeout': 73, 'vision': False})
            responses.append(saved)
            checks.require(saved.status_code == 200 and
                           json.loads(config.read_text())['request_timeout'] == 73,
                           'TestClient API persisted ordinary settings to temporary config')
            first = client.put('/api/settings/api-key', headers=headers,
                               json={'api_key': first_key})
            responses.append(first)
            checks.require(first.status_code == 200 and secret.is_file(),
                           'TestClient API persisted a synthetic key with real DPAPI')
            first_ciphertext = secret.read_text()
            legacy.parent.mkdir(parents=True)
            legacy.write_text(first_ciphertext, encoding='utf-8')
            second = client.put('/api/settings/api-key', headers=headers,
                                json={'api_key': replacement_key})
            responses.append(second)
            checks.require(second.status_code == 200 and
                           second.json()['api_key_source'] == 'dpapi' and
                           manager.planner.api_key == replacement_key and
                           secret.read_text() != first_ciphertext,
                           'TestClient API replaced the key and refreshed private planner inputs')
            checks.require(all(value not in config.read_text() + secret.read_text()
                               for value in private_values),
                           'Temporary config and DPAPI storage contained no plaintext')
            for name, path, payload in (
                ('unknown private field', '/api/settings', {'api_key': replacement_key}),
                ('URL credentials', '/api/settings',
                 {'base_url': 'https://user:' + replacement_key + '@example.invalid'}),
                ('extra key field', '/api/settings/api-key',
                 {'api_key': replacement_key, 'extra': replacement_key}),
            ):
                response = client.request('PATCH' if path == '/api/settings' else 'PUT',
                                          path, headers=headers, json=payload)
                responses.append(response)
                checks.require(response.status_code == 422 and public_is_safe(response, private_values),
                               'Settings validation error omitted private input: ' + name)

            probe_launcher(root, replacement_key, private_values, checks, 'Own DPAPI key restart')
            cleared = client.delete('/api/settings/api-key', headers=headers)
            responses.append(cleared)
            checks.require(cleared.status_code == 200 and
                           not cleared.json()['has_api_key'] and
                           cleared.json()['api_key_source'] == 'none' and
                           manager.planner is None and not secret.exists() and disabled.is_file(),
                           'TestClient API clear removed temporary key and persisted suppression marker')
            probe_launcher(root, '', private_values, checks, 'Cleared key restart suppresses legacy fallback')

            # Positive control: the same synthetic sibling is actually usable
            # when the temporary suppression marker is absent.
            marker = disabled.read_bytes()
            disabled.unlink()
            try:
                probe_launcher(root, first_key, private_values, checks,
                               'Synthetic legacy fallback positive control')
            finally:
                disabled.write_bytes(marker)
            checks.require(not manager.list(), 'TestClient API verification created no desktop sessions')

        # Exercise an actual persistence error after real DPAPI protection,
        # using a temporary directory that cannot be replaced by a key file.
        blocked_secret = root / 'blocked/api-key.dpapi'
        blocked_secret.mkdir(parents=True)
        blocked = SettingsStore(root / 'blocked/config.json', blocked_secret, environ={})
        with api_for(blocked, root / 'blocked.sqlite3') as (client, headers, manager):
            response = client.put('/api/settings/api-key', headers=headers,
                                  json={'api_key': replacement_key})
            responses.append(response)
            checks.require(response.status_code == 500 and
                           response.json() == {'detail': 'Unable to update settings'} and
                           public_is_safe(response, private_values) and
                           not blocked.public()['has_api_key'] and manager.planner is None,
                           'Real DPAPI persistence failure returned a generic safe HTTP 500')

        locked = SettingsStore(config, secret, environ={
            'OPENAI_BASE_URL': 'https://override.example.invalid/v1',
            'OPENAI_MODEL': 'verification-environment-model',
            'OPENAI_API_KEY': environment_key,
            'VGA_API_KEY_SOURCE': 'environment',
        })
        before = {path: path.read_bytes() for path in (config, disabled, legacy)}
        with api_for(locked, root / 'environment.sqlite3') as (client, headers, manager):
            status = client.get('/api/settings')
            responses.append(status)
            public = status.json()
            checks.require(public['read_only']['base_url'] and public['read_only']['model'] and
                           public['key_read_only'] and public['api_key_source'] == 'environment' and
                           public['sources']['base_url'] == public['sources']['model'] == 'environment',
                           'Environment source marked base URL model and API key read only')
            for method, path, payload in (
                ('PATCH', '/api/settings', {'base_url': 'https://changed.example.invalid'}),
                ('PATCH', '/api/settings', {'model': 'changed-model'}),
                ('PUT', '/api/settings/api-key', {'api_key': replacement_key}),
                ('DELETE', '/api/settings/api-key', None),
            ):
                response = client.request(method, path, headers=headers, json=payload)
                responses.append(response)
                checks.require(response.status_code == 409 and public_is_safe(response, private_values),
                               'Environment override rejected mutation with safe HTTP 409: ' + method + ' ' +
                               ('base URL' if payload and 'base_url' in payload else
                                'model' if payload and 'model' in payload else 'API key'))
            checks.require(locked.public() == public and manager.planner is None and
                           all(path.read_bytes() == content for path, content in before.items()) and
                           not secret.exists(),
                           'Rejected environment mutations preserved temporary settings and files')
        checks.require(all(public_is_safe(response, private_values) for response in responses),
                       'All TestClient settings public and error responses omitted plaintext')
    checks.require(not fixture.exists(), 'All temporary config key launcher and database files were cleaned')


def main():
    captured = io.StringIO()
    with redirect_stdout(captured), redirect_stderr(captured):
        if sys.argv[1:] == ['--bootstrap']:
            report = bootstrap_probe()
        else:
            checks = Checks()
            private_values = tuple(secrets.token_urlsafe(48) for _ in range(3))
            handler = logging.StreamHandler(captured)
            logger = logging.getLogger()
            logger.addHandler(handler)
            failure = None
            try:
                verify(checks, private_values)
                checks.require(all(value not in captured.getvalue() for value in private_values),
                               'Verifier console and captured logs contained no plaintext')
            except VerificationFailure as error:
                failure = str(error)
            except Exception:
                failure = 'Settings integration verifier completed without unexpected errors'
            finally:
                logger.removeHandler(handler)
            report = {'checks': checks.passed, 'failed_checks': [failure] if failure else [],
                      'real_credentials_modified': False}
            serialized = json.dumps(report, indent=2) + '\n'
            if any(value in serialized for value in private_values):
                report = {'checks': [], 'failed_checks': ['Persistent report contained no plaintext'],
                          'real_credentials_modified': False}
            output = ROOT / 'data/integration/settings-live-report.json'
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(report))
    return 1 if report['failed_checks'] else 0


if __name__ == '__main__':
    sys.exit(main())
