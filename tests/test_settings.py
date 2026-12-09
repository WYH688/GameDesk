import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from game_desktop.settings import SettingsStore, protect_api_key


DEFAULT_BUDGET = {'max_steps': 30, 'max_calls': 30, 'max_seconds': 300}
DEFAULT_CONFIG = {
    'base_url': 'https://api.example.test/v1',
    'model': 'test-model',
    'vision': True,
    'request_timeout': 90,
}


def make_store(tmp_path, config=None, environ=None, protector=None):
    config_path = tmp_path / 'config.json'
    config_path.write_text(json.dumps(DEFAULT_CONFIG if config is None else config), encoding='utf-8')
    return SettingsStore(
        config_path, tmp_path / '.secrets' / 'api-key.dpapi',
        protector=protector or (lambda value: 'fake-encrypted-text'),
        environ={} if environ is None else environ,
    )


def test_public_is_an_allowlist_and_never_exposes_unrelated_secrets(tmp_path):
    store = make_store(tmp_path, {**DEFAULT_CONFIG, 'api_key': 'unrelated-secret',
                                 'private': {'password': 'nested-secret'}})
    result = store.replace_api_key('replacement-secret')

    assert result == store.public()
    assert set(result) == {
        *DEFAULT_CONFIG, 'json_mode', 'max_retries', 'default_budget', 'sources', 'read_only',
        'has_api_key', 'api_key_source', 'key_read_only',
    }
    assert result['default_budget'] == DEFAULT_BUDGET
    assert result['has_api_key'] is True
    assert result['api_key_source'] == 'dpapi'
    assert result['key_read_only'] is False
    assert all(value not in repr(result) for value in (
        'unrelated-secret', 'nested-secret', 'replacement-secret', 'fake-encrypted-text'))
    assert 'api_key' not in result['read_only']
    assert store.runtime_config()['api_key'] == 'replacement-secret'


def test_environment_precedence_sources_and_read_only_fields(tmp_path):
    env = {'OPENAI_BASE_URL': 'https://override.test/v1', 'OPENAI_MODEL': 'override-model',
           'OPENAI_API_KEY': 'environment-secret', 'VGA_API_KEY_SOURCE': 'environment'}
    store = make_store(tmp_path, environ=env)
    result = store.public()

    assert result['base_url'] == env['OPENAI_BASE_URL']
    assert result['model'] == env['OPENAI_MODEL']
    assert result['sources']['base_url'] == 'environment'
    assert result['sources']['vision'] == 'config'
    assert result['sources']['default_budget'] == 'default'
    assert result['read_only']['base_url'] is True
    assert result['read_only']['model'] is True
    assert result['read_only']['vision'] is False
    assert result['json_mode'] is True
    assert result['sources']['json_mode'] == 'default'
    assert result['read_only']['json_mode'] is False
    assert result['api_key_source'] == 'environment'
    assert result['key_read_only'] is True
    for field in ('base_url', 'model'):
        with pytest.raises(ValueError, match='environment'):
            store.update({field: 'https://changed.test' if field == 'base_url' else 'changed'})
    for operation in (lambda: store.replace_api_key('replacement-secret'), store.clear_api_key):
        with pytest.raises(ValueError, match='environment'):
            operation()
    assert not (tmp_path / '.secrets').exists()


@pytest.mark.parametrize(('key', 'source', 'expected'), [
    ('launcher-secret', 'dpapi', 'dpapi'),
    ('caller-secret', '', 'environment'),
    ('caller-secret', 'unexpected', 'environment'),
    ('', 'dpapi', 'none'),
])
def test_key_source_requires_an_active_key(tmp_path, key, source, expected):
    store = make_store(tmp_path, environ={'OPENAI_API_KEY': key, 'VGA_API_KEY_SOURCE': source})
    assert store.public()['api_key_source'] == expected
    assert store.public()['has_api_key'] is bool(key)


def test_snapshot_environment_and_never_resurrect_launcher_key(tmp_path):
    env = {'OPENAI_API_KEY': 'old-launcher-secret', 'VGA_API_KEY_SOURCE': 'dpapi',
           'OPENAI_MODEL': 'initial-model'}
    store = make_store(tmp_path, environ=env)
    env['OPENAI_API_KEY'] = 'changed-outside-secret'
    env['OPENAI_MODEL'] = 'changed-outside-model'
    assert store.runtime_config()['api_key'] == 'old-launcher-secret'
    assert store.public()['model'] == 'initial-model'

    store.replace_api_key('new-secret')
    assert store.runtime_config()['api_key'] == 'new-secret'
    store.clear_api_key()
    assert store.runtime_config()['api_key'] == ''
    assert store.public()['api_key_source'] == 'none'
    assert store.public()['has_api_key'] is False
    assert env['OPENAI_API_KEY'] == 'changed-outside-secret'


def test_updates_validate_normalize_and_preserve_unrelated_json(tmp_path):
    unrelated = {'token': 'must-stay-private', 'future': {'nested': [1, 2]}}
    store = make_store(tmp_path, {**DEFAULT_CONFIG, **unrelated})
    result = store.update({'base_url': ' https://new.test/v1 ', 'model': ' new-model ',
                           'vision': False, 'request_timeout': 12.5,
                           'default_budget': {'max_steps': 4, 'max_calls': 3, 'max_seconds': 20}})

    assert result['base_url'] == 'https://new.test/v1'
    assert result['model'] == 'new-model'
    assert result['vision'] is False
    assert result['request_timeout'] == 12.5
    assert result['default_budget']['max_steps'] == 4
    saved = json.loads((tmp_path / 'config.json').read_text(encoding='utf-8'))
    assert all(saved[field] == value for field, value in unrelated.items())
    assert 'new-secret' not in repr(saved)
    assert result['sources']['default_budget'] == 'config'


@pytest.mark.parametrize('values', [
    {'api_key': 'secret-input'}, {'unknown-secret': 'secret-input'},
    {'base_url': 'file:///secret-input'}, {'base_url': 'https://user:secret-input@test/'},
    {'base_url': 123}, {'model': ''}, {'model': '  '}, {'model': False},
    {'vision': 'true'}, {'vision': 1}, {'request_timeout': False},
    {'json_mode': 'secret-input'}, {'json_mode': 1}, {'json_mode': None},
    {'request_timeout': 0}, {'request_timeout': -1}, {'request_timeout': 601},
    {'request_timeout': float('nan')}, {'request_timeout': float('inf')},
    {'max_retries': True}, {'max_retries': False}, {'max_retries': -1},
    {'max_retries': 11}, {'max_retries': 3.0}, {'max_retries': 1.5},
    {'max_retries': 'secret-input'}, {'max_retries': None},
    {'default_budget': {'max_steps': 0}}, {'default_budget': {'max_calls': True}},
    {'default_budget': {'max_seconds': 3601}}, {'default_budget': {'api_key': 'secret-input'}},
])
def test_invalid_updates_preserve_config_bytes_and_use_safe_errors(tmp_path, values):
    store = make_store(tmp_path)
    before = (tmp_path / 'config.json').read_bytes()
    old = store.public()
    with pytest.raises(ValueError) as error:
        store.update(values)
    assert 'secret-input' not in str(error.value)
    assert (tmp_path / 'config.json').read_bytes() == before
    assert store.public() == old


def test_invalid_update_type_is_safe(tmp_path):
    store = make_store(tmp_path)
    with pytest.raises(ValueError):
        store.update(['secret-input'])


def test_default_values_when_config_is_absent(tmp_path):
    store = SettingsStore(tmp_path / 'config.json', tmp_path / '.secrets' / 'api-key.dpapi', environ={})
    public = store.public()
    assert public['base_url'] == 'https://api.openai.com/v1'
    assert public['model'] == 'gpt-4.1'
    assert public['vision'] is True
    assert public['json_mode'] is True
    assert public['request_timeout'] == 45
    assert public['max_retries'] == 3
    assert public['default_budget'] == DEFAULT_BUDGET
    assert set(public['sources'].values()) == {'default'}


def test_json_mode_false_persists_and_reloads_as_config(tmp_path):
    store = make_store(tmp_path)
    public = store.update({'json_mode': False})
    assert public['json_mode'] is False
    assert public['sources']['json_mode'] == 'config'
    assert public['read_only']['json_mode'] is False
    assert store.runtime_config()['json_mode'] is False
    assert json.loads((tmp_path / 'config.json').read_text())['json_mode'] is False
    restored = SettingsStore(tmp_path / 'config.json', tmp_path / 'secret', environ={})
    assert restored.public()['json_mode'] is False
    assert restored.runtime_config()['json_mode'] is False


def test_invalid_json_mode_config_uses_safe_error(tmp_path):
    with pytest.raises(ValueError, match='Invalid settings value') as error:
        make_store(tmp_path, {**DEFAULT_CONFIG, 'json_mode': 'secret-input'})
    assert 'secret-input' not in str(error.value)


@pytest.mark.parametrize('value', [0, 3, 10])
def test_max_retries_persists_and_reloads_as_config(tmp_path, value):
    store = make_store(tmp_path)
    assert store.public()['max_retries'] == 3
    assert store.public()['sources']['max_retries'] == 'default'
    public = store.update({'max_retries': value})
    assert public['max_retries'] == value
    assert public['sources']['max_retries'] == 'config'
    assert public['read_only']['max_retries'] is False
    assert store.runtime_config()['max_retries'] == value
    assert json.loads((tmp_path / 'config.json').read_text())['max_retries'] == value
    restored = SettingsStore(tmp_path / 'config.json', tmp_path / 'secret', environ={})
    assert restored.public()['max_retries'] == value
    assert restored.runtime_config()['max_retries'] == value


def test_invalid_max_retries_config_uses_safe_error(tmp_path):
    with pytest.raises(ValueError, match='Invalid settings value') as error:
        make_store(tmp_path, {**DEFAULT_CONFIG, 'max_retries': 'secret-input'})
    assert 'secret-input' not in str(error.value)


def test_public_runtime_and_update_input_are_defensive_copies(tmp_path):
    store = make_store(tmp_path)
    budget = {'max_steps': 5, 'max_calls': 6, 'max_seconds': 7}
    store.update({'default_budget': budget})
    budget['max_steps'] = 999
    result = store.public()
    result['default_budget']['max_steps'] = 888
    result['sources']['model'] = 'changed'
    result['read_only']['model'] = True
    runtime = store.runtime_config()
    runtime['default_budget']['max_steps'] = 777
    assert store.public()['default_budget']['max_steps'] == 5
    assert store.public()['sources']['model'] == 'config'
    assert store.public()['read_only']['model'] is False


def test_replacement_uses_protector_and_never_returns_or_logs_key(tmp_path, caplog, capsys):
    received = []
    store = make_store(tmp_path, protector=lambda key: received.append(key) or 'fake-ciphertext')
    result = store.replace_api_key('private-replacement')
    assert received == ['private-replacement']
    assert (tmp_path / '.secrets' / 'api-key.dpapi').read_text(encoding='utf-8') == 'fake-ciphertext'
    assert 'private-replacement' not in repr(result)
    assert 'private-replacement' not in caplog.text
    assert 'private-replacement' not in repr(capsys.readouterr())


@pytest.mark.parametrize('value', ['', '   ', None, 123])
def test_replacement_requires_a_nonempty_string(tmp_path, value):
    store = make_store(tmp_path)
    with pytest.raises(ValueError):
        store.replace_api_key(value)
    assert not (tmp_path / '.secrets').exists()


def test_atomic_replacements_are_sibling_files(tmp_path, monkeypatch):
    store = make_store(tmp_path)
    real_replace = os.replace
    replaced = []

    def record_replace(source, target):
        assert Path(source).parent == Path(target).parent
        assert Path(source) != Path(target)
        replaced.append(Path(target))
        real_replace(source, target)

    monkeypatch.setattr('game_desktop.settings.os.replace', record_replace)
    store.update({'model': 'updated'})
    store.replace_api_key('private-key')
    assert replaced == [tmp_path / 'config.json', tmp_path / '.secrets' / 'api-key.dpapi']
    assert not list(tmp_path.rglob('*.tmp'))


def test_config_write_failure_keeps_file_and_runtime_unchanged(tmp_path, monkeypatch):
    store = make_store(tmp_path)
    before = (tmp_path / 'config.json').read_bytes()
    old = store.public()
    monkeypatch.setattr('game_desktop.settings.os.replace', lambda *args: (_ for _ in ()).throw(OSError('private-path')))
    with pytest.raises(RuntimeError) as error:
        store.update({'model': 'attempt'})
    assert 'private-path' not in str(error.value)
    assert (tmp_path / 'config.json').read_bytes() == before
    assert store.public() == old
    assert not list(tmp_path.rglob('*.tmp'))


@pytest.mark.parametrize('failure', ['protect', 'write'])
def test_replace_failure_preserves_ciphertext_runtime_and_marker(tmp_path, monkeypatch, failure):
    def protector(key):
        if failure == 'protect':
            raise RuntimeError(key)
        return 'new-ciphertext'

    store = make_store(tmp_path, protector=protector,
                       environ={'OPENAI_API_KEY': 'old-secret', 'VGA_API_KEY_SOURCE': 'dpapi'})
    secret = tmp_path / '.secrets' / 'api-key.dpapi'
    secret.parent.mkdir()
    secret.write_text('old-ciphertext', encoding='utf-8')
    marker = secret.with_name('api-key.disabled')
    marker.write_text('disabled', encoding='utf-8')
    if failure == 'write':
        monkeypatch.setattr('game_desktop.settings.os.replace', lambda *args: (_ for _ in ()).throw(OSError('new-secret')))
    with pytest.raises(RuntimeError) as error:
        store.replace_api_key('new-secret')
    assert 'new-secret' not in str(error.value)
    assert secret.read_text(encoding='utf-8') == 'old-ciphertext'
    assert marker.exists()
    assert store.runtime_config()['api_key'] == 'old-secret'
    assert store.public()['api_key_source'] == 'dpapi'


def test_clear_marks_legacy_fallback_disabled_without_deleting_sibling(tmp_path):
    store = make_store(tmp_path, environ={'OPENAI_API_KEY': 'legacy-secret', 'VGA_API_KEY_SOURCE': 'dpapi'})
    sibling = tmp_path.parent / (tmp_path.name + '-legacy.dpapi')
    sibling.write_text('legacy-ciphertext', encoding='utf-8')
    result = store.clear_api_key()
    assert (tmp_path / '.secrets' / 'api-key.disabled').exists()
    assert sibling.read_text(encoding='utf-8') == 'legacy-ciphertext'
    assert result['has_api_key'] is False
    assert result['api_key_source'] == 'none'


def test_clear_removes_own_file_and_is_idempotent(tmp_path):
    store = make_store(tmp_path)
    store.replace_api_key('old-secret')
    store.clear_api_key()
    store.clear_api_key()
    assert not (tmp_path / '.secrets' / 'api-key.dpapi').exists()
    assert (tmp_path / '.secrets' / 'api-key.disabled').exists()
    assert store.runtime_config()['api_key'] == ''


@pytest.mark.parametrize('failure', ['marker', 'unlink'])
def test_clear_failure_preserves_runtime_and_own_key(tmp_path, monkeypatch, failure):
    store = make_store(tmp_path)
    store.replace_api_key('old-secret')
    secret = tmp_path / '.secrets' / 'api-key.dpapi'
    marker = secret.with_name('api-key.disabled')
    if failure == 'marker':
        monkeypatch.setattr('game_desktop.settings.os.replace', lambda *args: (_ for _ in ()).throw(OSError('old-secret')))
    else:
        real_unlink = Path.unlink

        def fail_unlink(path, *args, **kwargs):
            if path == secret:
                raise OSError('old-secret')
            return real_unlink(path, *args, **kwargs)

        monkeypatch.setattr(Path, 'unlink', fail_unlink)
    with pytest.raises(RuntimeError) as error:
        store.clear_api_key()
    assert 'old-secret' not in str(error.value)
    assert secret.exists()
    assert marker.exists() is (failure == 'unlink')
    assert store.runtime_config()['api_key'] == 'old-secret'
    assert store.public()['api_key_source'] == 'dpapi'


def test_replacement_succeeds_when_stale_marker_removal_fails(tmp_path, monkeypatch):
    store = make_store(tmp_path)
    store.clear_api_key()
    real_unlink = Path.unlink

    def fail_marker_unlink(path, *args, **kwargs):
        if path.name == 'api-key.disabled':
            raise OSError('marker locked')
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'unlink', fail_marker_unlink)
    store.replace_api_key('new-secret')
    assert store.runtime_config()['api_key'] == 'new-secret'
    assert store.public()['api_key_source'] == 'dpapi'
    assert (tmp_path / '.secrets' / 'api-key.dpapi').exists()
    assert (tmp_path / '.secrets' / 'api-key.disabled').exists()


def test_protector_passes_plaintext_only_through_child_environment(monkeypatch):
    monkeypatch.setenv('PSMODULEPATH', 'foreign-shell-module-path')
    received = {}

    def run(args, **kwargs):
        received.update(args=args, **kwargs)
        return subprocess.CompletedProcess(args, 0, stdout='fake-protected-text\r\n', stderr='')

    monkeypatch.setattr('game_desktop.settings.subprocess.run', run)
    assert protect_api_key('do-not-expose-secret') == 'fake-protected-text'
    assert 'do-not-expose-secret' not in repr(received['args'])
    assert received['env']['VGA_SETTINGS_KEY'] == 'do-not-expose-secret'
    assert not any(name.upper() == 'PSMODULEPATH' for name in received['env'])
    assert '-NoProfile' in received['args']
    assert '-NonInteractive' in received['args']
    command = received['args'][-1]
    assert '$env:VGA_SETTINGS_KEY' in command
    assert 'ConvertTo-SecureString' in command
    assert '-AsPlainText' in command
    assert 'ConvertFrom-SecureString' in command
    assert received.get('shell', False) is False
    assert received['capture_output'] is True


@pytest.mark.parametrize('failure', ['status', 'exception', 'empty'])
def test_protector_errors_are_generic_and_hide_child_output(monkeypatch, failure):
    def run(args, **kwargs):
        if failure == 'exception':
            raise OSError('do-not-expose-secret')
        return subprocess.CompletedProcess(args, 1 if failure == 'status' else 0,
                                           stdout='' if failure == 'empty' else 'do-not-expose-secret',
                                           stderr='do-not-expose-secret')

    monkeypatch.setattr('game_desktop.settings.subprocess.run', run)
    with pytest.raises(RuntimeError) as error:
        protect_api_key('do-not-expose-secret')
    assert 'do-not-expose-secret' not in str(error.value)
    assert error.value.__suppress_context__


POWERSHELL = shutil.which('powershell.exe') or shutil.which('pwsh')


def run_launcher(tmp_path, *, caller='', source='old-source', own='', legacy='', disabled=False,
                 expected='', fail_server=False):
    root = tmp_path / 'virtual-game-agent'
    root.mkdir()
    python = root / '.venv' / 'Scripts' / 'python.exe'
    python.parent.mkdir(parents=True)
    python.touch()
    secrets = root / '.secrets'
    secrets.mkdir()
    if disabled:
        (secrets / 'api-key.disabled').touch()
    legacy_path = tmp_path / 'web-game-player' / '.secrets'
    legacy_path.mkdir(parents=True)
    script = (Path(__file__).resolve().parents[1] / 'start.ps1').read_text(encoding='utf-8')
    invoke = '& $gamePython -m game_desktop.server; $gameExit = $LASTEXITCODE'
    replacement = "$script:Observed = @{source=$env:VGA_API_KEY_SOURCE; key_matches=($env:OPENAI_API_KEY -ceq $env:VGA_TEST_EXPECTED); port=$env:VGA_PORT}; "
    replacement += "throw 'fake server failure'" if fail_server else '$gameExit = 0'
    assert invoke in script
    script = script.replace(invoke, replacement).replace('exit $gameExit', '$script:ObservedExit = $gameExit')
    (root / 'start.ps1').write_text(script, encoding='utf-8')
    harness = tmp_path / 'harness.ps1'
    harness.write_text(r'''
$ErrorActionPreference = 'Stop'
$env:OPENAI_API_KEY = $env:VGA_TEST_CALLER
$env:VGA_API_KEY_SOURCE = $env:VGA_TEST_SOURCE
$env:VGA_PORT = 'old-port'
foreach ($entry in @(@('VGA_TEST_OWN','virtual-game-agent'), @('VGA_TEST_LEGACY','web-game-player'))) {
    $fake = [Environment]::GetEnvironmentVariable($entry[0])
    if ($fake) {
        $secure = ConvertTo-SecureString -String $fake -AsPlainText -Force
        $target = Join-Path $PSScriptRoot ($entry[1] + '\.secrets\api-key.dpapi')
        ConvertFrom-SecureString -SecureString $secure | Set-Content -LiteralPath $target
        $secure.Dispose()
    }
}
$failed = $false
try { . (Join-Path $PSScriptRoot 'virtual-game-agent\start.ps1') -Port 9123 }
catch { $failed = $true }
@{observed=$script:Observed; failed=$failed;
  restored_key=($env:OPENAI_API_KEY -ceq $env:VGA_TEST_CALLER);
  restored_source=($env:VGA_API_KEY_SOURCE -ceq $env:VGA_TEST_SOURCE);
  restored_port=($env:VGA_PORT -ceq 'old-port')} | ConvertTo-Json -Compress
''', encoding='utf-8')
    env = {name: value for name, value in os.environ.items() if name.upper() != 'PSMODULEPATH'}
    env.update(VGA_TEST_CALLER=caller, VGA_TEST_SOURCE=source, VGA_TEST_OWN=own,
               VGA_TEST_LEGACY=legacy, VGA_TEST_EXPECTED=expected)
    result = subprocess.run([POWERSHELL, '-NoProfile', '-NonInteractive', '-File', str(harness)],
                            env=env, capture_output=True, text=True, check=True)
    return json.loads(result.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(not POWERSHELL, reason='Windows launcher requires PowerShell')
@pytest.mark.parametrize(('caller', 'source', 'own', 'legacy', 'disabled', 'expected', 'expected_source'), [
    ('caller-fake', 'dpapi', 'own-fake', 'legacy-fake', True, 'caller-fake', 'environment'),
    ('', 'old-source', 'own-fake', 'legacy-fake', True, 'own-fake', 'dpapi'),
    ('', 'old-source', '', 'legacy-fake', False, 'legacy-fake', 'dpapi'),
    ('', 'dpapi', '', 'legacy-fake', True, '', 'none'),
    ('', 'dpapi', '', '', False, '', 'none'),
])
def test_launcher_precedence_source_and_restoration(tmp_path, caller, source, own, legacy,
                                                   disabled, expected, expected_source):
    result = run_launcher(tmp_path, caller=caller, source=source, own=own, legacy=legacy,
                          disabled=disabled, expected=expected)
    assert result['observed'] == {'source': expected_source, 'key_matches': True, 'port': '9123'}
    assert result['restored_key'] and result['restored_source'] and result['restored_port']
    assert result['failed'] is False


@pytest.mark.skipif(not POWERSHELL, reason='Windows launcher requires PowerShell')
def test_launcher_restores_environment_when_server_launch_fails(tmp_path):
    result = run_launcher(tmp_path, own='own-fake', expected='own-fake', fail_server=True)
    assert result['observed']['source'] == 'dpapi'
    assert result['failed'] is True
    assert result['restored_key'] and result['restored_source'] and result['restored_port']
