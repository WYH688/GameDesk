"""Validated settings and a write-only boundary for the current user's DPAPI key."""

from copy import deepcopy
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import threading
from collections.abc import Mapping

from .schemas import RunBudget, web_url


_DEFAULTS = {
    'base_url': 'https://api.openai.com/v1',
    'model': 'gpt-4.1',
    'vision': True,
    'json_mode': True,
    'request_timeout': 45,
    'max_retries': 3,
    'default_budget': RunBudget().model_dump(),
}
_ENV_FIELDS = {'base_url': 'OPENAI_BASE_URL', 'model': 'OPENAI_MODEL'}
_PROTECT_COMMAND = (
    "$ErrorActionPreference = 'Stop'; "
    '$secure = ConvertTo-SecureString -String $env:VGA_SETTINGS_KEY -AsPlainText -Force; '
    'try { ConvertFrom-SecureString -SecureString $secure } finally { $secure.Dispose() }'
)


def protect_api_key(value: str) -> str:
    """Protect a key without placing plaintext in command arguments or diagnostics."""
    # A PowerShell 7 parent can otherwise inject incompatible module paths
    # into Windows PowerShell when it is launched indirectly through Python.
    child_env = {name: value for name, value in os.environ.items()
                 if name.upper() != 'PSMODULEPATH'}
    child_env['VGA_SETTINGS_KEY'] = value
    try:
        result = subprocess.run(
            ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', _PROTECT_COMMAND],
            env=child_env, capture_output=True, text=True, timeout=30, check=False,
        )
        if result.returncode != 0 or not result.stdout.strip():
            raise RuntimeError()
        return result.stdout.strip()
    except Exception:
        raise RuntimeError('Unable to protect API key') from None


def _atomic_write(path: Path, text: str) -> None:
    """Replace a file only after a complete sibling file has been flushed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        descriptor, name = tempfile.mkstemp(prefix=f'.{path.name}.', suffix='.tmp', dir=path.parent)
        temporary = Path(name)
        with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def _validate_field(field, value):
    try:
        if field == 'base_url':
            if not isinstance(value, str):
                raise ValueError()
            return web_url(value)
        if field == 'model':
            if not isinstance(value, str) or not value.strip():
                raise ValueError()
            return value.strip()
        if field in ('vision', 'json_mode'):
            if not isinstance(value, bool):
                raise ValueError()
            return value
        if field == 'request_timeout':
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError()
            if not math.isfinite(value) or not 0 < value <= 600:
                raise ValueError()
            return value
        if field == 'max_retries':
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 10:
                raise ValueError()
            return value
        if field == 'default_budget':
            return RunBudget.model_validate(value).model_dump()
    except Exception:
        raise ValueError('Invalid settings value') from None
    raise ValueError('Unknown settings field')


class SettingsStore:
    """Keep public settings separate from the private active key snapshot.

    The launcher owns decryption. A key present in its initial environment is
    captured once; later writes and clears update this store's private state.
    """

    def __init__(self, config_path, secret_path, *, protector=protect_api_key, environ=None):
        self._config_path = Path(config_path)
        self._secret_path = Path(secret_path)
        self._disabled_path = self._secret_path.with_name('api-key.disabled')
        self._protector = protector
        self._environ = dict(os.environ if environ is None else environ)
        self._lock = threading.RLock()
        self._document = self._read_document()
        self._settings = self._effective_settings(self._document)
        key = self._environ.get('OPENAI_API_KEY', '')
        self._api_key = key if isinstance(key, str) and key.strip() else ''
        self._api_key_source = (
            'dpapi' if self._environ.get('VGA_API_KEY_SOURCE') == 'dpapi' else 'environment'
        ) if self._api_key else 'none'

    def _read_document(self):
        try:
            if not self._config_path.exists():
                return {}
            document = json.loads(self._config_path.read_text(encoding='utf-8-sig'))
            if not isinstance(document, dict):
                raise ValueError()
            return document
        except (ValueError, TypeError):
            raise ValueError('Invalid settings file') from None
        except OSError:
            raise RuntimeError('Unable to read settings') from None

    def _effective_settings(self, document):
        settings = {}
        for field, default in _DEFAULTS.items():
            value = document.get(field, deepcopy(default))
            variable = _ENV_FIELDS.get(field)
            if variable and self._environ.get(variable):
                value = self._environ[variable]
            settings[field] = _validate_field(field, value)
        return settings

    def public(self):
        """Return an allowlist containing no secret or encrypted key material."""
        with self._lock:
            sources = {}
            read_only = {}
            for field in _DEFAULTS:
                overridden = bool(self._environ.get(_ENV_FIELDS.get(field, '')))
                sources[field] = 'environment' if overridden else (
                    'config' if field in self._document else 'default')
                read_only[field] = overridden
            return {
                **deepcopy(self._settings),
                'sources': sources,
                'read_only': read_only,
                'has_api_key': bool(self._api_key),
                'api_key_source': self._api_key_source,
                'key_read_only': self._api_key_source == 'environment',
            }

    def runtime_config(self):
        """Return private planner inputs. Never serialize this in an API response."""
        with self._lock:
            return {**deepcopy(self._settings), 'api_key': self._api_key}

    def update(self, values):
        with self._lock:
            if not isinstance(values, Mapping):
                raise ValueError('Settings must be an object')
            normalized = {}
            for field, value in values.items():
                if field not in _DEFAULTS:
                    raise ValueError('Unknown settings field')
                if self._environ.get(_ENV_FIELDS.get(field, '')):
                    raise ValueError('Setting is controlled by the environment')
                normalized[field] = _validate_field(field, value)
            document = self._read_document()
            document.update(normalized)
            effective = self._effective_settings(document)
            try:
                text = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
                _atomic_write(self._config_path, text)
            except Exception:
                raise RuntimeError('Unable to save settings') from None
            self._document = document
            self._settings = effective
            return self.public()

    def _require_writable_key(self):
        if self._api_key_source == 'environment':
            raise ValueError('API key is controlled by the environment')

    def replace_api_key(self, value):
        with self._lock:
            self._require_writable_key()
            if not isinstance(value, str) or not value.strip():
                raise ValueError('A nonempty API key is required')
            value = value.strip()
            try:
                encrypted = self._protector(value)
                if not isinstance(encrypted, str) or not encrypted.strip():
                    raise ValueError()
                _atomic_write(self._secret_path, encrypted)
            except Exception:
                raise RuntimeError('Unable to save API key') from None
            self._api_key = value
            self._api_key_source = 'dpapi'
            # Own key takes precedence over this marker, so cleanup is best effort.
            try:
                self._disabled_path.unlink(missing_ok=True)
            except OSError:
                pass
            return self.public()

    def clear_api_key(self):
        with self._lock:
            self._require_writable_key()
            try:
                # Suppress legacy fallback before deleting our authoritative key.
                # If deletion fails, the own key still wins on the next launch.
                _atomic_write(self._disabled_path, 'disabled\n')
                self._secret_path.unlink(missing_ok=True)
            except Exception:
                raise RuntimeError('Unable to clear API key') from None
            self._api_key = ''
            self._api_key_source = 'none'
            return self.public()
