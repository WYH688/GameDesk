"""Persistent conversation memories and events, with archived URL memories."""

from contextlib import contextmanager
import base64
import binascii
import copy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .learning import LearningStore


_MODEL_TRACE_SECRET_QUERY_KEYS = {
    'apikey', 'xapikey', 'apitoken', 'key', 'token', 'accesstoken',
    'authorization', 'secret', 'signature',
    'clientsecret', 'accesskey', 'password', 'passwd', 'credential', 'credentials',
    'privatekey', 'sharedsecret', 'auth', 'authtoken', 'refreshtoken', 'idtoken', 'jwt',
}
_IMAGE_DATA_URL = re.compile(r'data:image/[^\s"\'<>]+', re.IGNORECASE)
_IMAGE_DATA_MARKER = '[image data stored separately]'
_MODEL_TRACE_URL = re.compile(r'https?://[^\s"\'<>]+', re.IGNORECASE)
_BEARER_CREDENTIAL = re.compile(r'\bBearer\s+[^\s,;]+', re.IGNORECASE)
_COMMON_SECRET_TOKEN = re.compile(r'(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]+', re.IGNORECASE)


def _normalize_model_trace_query_key(key):
    return re.sub(r'[^a-z0-9]', '', key.casefold())


def _redact_model_trace_endpoint(endpoint):
    parsed = urlsplit(str(endpoint))
    if not parsed.query:
        return str(endpoint)
    query = [
        (key, '[REDACTED]'
         if _normalize_model_trace_query_key(key) in _MODEL_TRACE_SECRET_QUERY_KEYS else value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
    ]
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), parsed.fragment))


def _redact_model_trace_error(error):
    error = str(error)
    error = _MODEL_TRACE_URL.sub(
        lambda match: _redact_model_trace_endpoint(match.group(0)), error
    )
    error = _BEARER_CREDENTIAL.sub('Bearer [REDACTED]', error)
    error = _COMMON_SECRET_TOKEN.sub('[REDACTED]', error)
    return error[:2000]


def _replace_image_data_urls(value):
    if isinstance(value, dict):
        return {key: _replace_image_data_urls(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_replace_image_data_urls(item) for item in value]
    if isinstance(value, str):
        return _IMAGE_DATA_URL.sub(_IMAGE_DATA_MARKER, value)
    return value


def _indexed_request_images(request, screenshot_png):
    """Keep each Responses evidence frame distinct without inline image storage."""
    request = copy.deepcopy(request)
    images = []
    seen = {}
    messages = request.get('input', []) if isinstance(request, dict) else []
    for message in messages if isinstance(messages, list) else []:
        if not isinstance(message, dict) or not isinstance(message.get('content'), list):
            continue
        for item in message['content']:
            if not isinstance(item, dict) or item.get('type') != 'input_image':
                continue
            value = item.get('image_url')
            if not isinstance(value, str) or not value.startswith('data:image/'):
                continue
            # Invalid or oversized images cannot be reconstructed as the current frame.
            item['image_url'] = '[image data unavailable]'
            if len(value) > 12 * 1024 * 1024:
                continue
            match = re.fullmatch(r'data:(image/(?:png|jpeg|webp));base64,([A-Za-z0-9+/=]+)', value)
            if not match:
                continue
            try:
                raw = base64.b64decode(match[2], validate=True)
            except (ValueError, binascii.Error):
                continue
            if raw == screenshot_png:
                item['image_url'] = _IMAGE_DATA_MARKER
                continue
            key = (match[1], raw)
            if key not in seen:
                index = len(images) + 1
                seen[key] = index
                images.append((index, match[1], raw))
            item['image_url'] = '[image data stored separately:' + str(seen[key]) + ']'
    return request, images


def game_key(url: str) -> str:
    parsed = urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or '').lower()
    if ':' in host:
        host = '[' + host + ']'
    port = parsed.port
    if port and (scheme, port) not in (('http', 80), ('https', 443)):
        host += ':' + str(port)
    normalized = urlunsplit((scheme, host, parsed.path or '/', parsed.query, ''))
    return hashlib.sha256(normalized.encode('utf-8')).hexdigest()[:24]


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class MemoryStore:
    def __init__(self, path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as connection:
            connection.execute('PRAGMA journal_mode=WAL')
            connection.executescript('''
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY, game_id TEXT NOT NULL,
                    kind TEXT NOT NULL, content TEXT NOT NULL, source TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(game_id, kind, content, source)
                );
                CREATE INDEX IF NOT EXISTS memory_game ON memories(game_id, id DESC);
                CREATE TABLE IF NOT EXISTS session_memories (
                    id INTEGER PRIMARY KEY, session_id TEXT NOT NULL,
                    kind TEXT NOT NULL, content TEXT NOT NULL, source TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(session_id, kind, content, source)
                );
                CREATE INDEX IF NOT EXISTS memory_session ON session_memories(session_id, id DESC);
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY, payload TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, kind TEXT NOT NULL,
                    payload TEXT NOT NULL, created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS event_session ON events(session_id, id DESC);
                CREATE TABLE IF NOT EXISTS conversation_messages (
                    id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL,
                    content TEXT NOT NULL, status TEXT NOT NULL, error TEXT NOT NULL,
                    metadata TEXT NOT NULL, created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS conversation_session ON conversation_messages(session_id, id);
                CREATE INDEX IF NOT EXISTS conversation_pending ON conversation_messages(session_id, status, role, id);
                CREATE TABLE IF NOT EXISTS episodes (
                    id INTEGER PRIMARY KEY, game_id TEXT NOT NULL, session_id TEXT NOT NULL,
                    summary TEXT NOT NULL, outcome TEXT NOT NULL, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS model_traces (
                    id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, model TEXT NOT NULL,
                    endpoint TEXT NOT NULL, status TEXT NOT NULL, request_json TEXT NOT NULL,
                    screenshot_png BLOB NOT NULL, http_status INTEGER, response_body TEXT NOT NULL,
                    error TEXT NOT NULL, created_at TEXT NOT NULL, completed_at TEXT
                );
                CREATE TABLE IF NOT EXISTS model_trace_images (
                    trace_id INTEGER NOT NULL, image_index INTEGER NOT NULL,
                    media_type TEXT NOT NULL, image_bytes BLOB NOT NULL,
                    PRIMARY KEY(trace_id, image_index)
                );
                CREATE INDEX IF NOT EXISTS model_trace_session
                    ON model_traces(session_id, id DESC);
            ''')
            connection.execute(
                "UPDATE conversation_messages SET status='queued' "
                "WHERE role='user' AND status='processing'"
            )
        self.learning = LearningStore(path)

    @contextmanager
    def _connection(self):
        connection = sqlite3.connect(self.path, timeout=15)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                connection.execute('PRAGMA foreign_keys=ON')
                yield connection
        finally:
            connection.close()

    @staticmethod
    def _memory_content(content):
        content = str(content).strip()
        if not content:
            raise ValueError('Memory content is empty')
        if len(content) > 20000:
            raise ValueError('Memory content exceeds 20000 characters')
        return content

    def add_memory(self, game_id, kind, content, source='user') -> int:
        """Write the legacy URL archive; active conversations use add_session_memory."""
        content = self._memory_content(content)
        if not re.fullmatch(r'[a-z_]{1,32}', kind):
            raise ValueError('Invalid memory kind')
        source = str(source)[:2000]
        with self._connection() as connection:
            connection.execute(
                'INSERT OR IGNORE INTO memories(game_id,kind,content,source,created_at) VALUES(?,?,?,?,?)',
                (game_id, kind, content, source, now()),
            )
            row = connection.execute(
                'SELECT id FROM memories WHERE game_id=? AND kind=? AND content=? AND source=?',
                (game_id, kind, content, source),
            ).fetchone()
            return row['id']

    def update_memory(self, game_id, memory_id, content):
        content = self._memory_content(content)
        try:
            with self._connection() as connection:
                cursor = connection.execute(
                    'UPDATE memories SET content=? WHERE id=? AND game_id=?',
                    (content, memory_id, game_id),
                )
                if cursor.rowcount == 0:
                    return None
                row = connection.execute(
                    'SELECT * FROM memories WHERE id=? AND game_id=?', (memory_id, game_id)
                ).fetchone()
                return dict(row)
        except sqlite3.IntegrityError as exc:
            raise ValueError('An identical memory already exists') from exc

    def delete_memory(self, game_id, memory_id):
        with self._connection() as connection:
            cursor = connection.execute(
                'DELETE FROM memories WHERE id=? AND game_id=?', (memory_id, game_id)
            )
            return cursor.rowcount > 0

    def recall(self, game_id, query='', limit=12) -> list[dict]:
        """Read the legacy URL archive, never active planner or console context."""
        limit = max(1, min(int(limit), 100))
        with self._connection() as connection:
            rows = [dict(row) for row in connection.execute(
                'SELECT * FROM memories WHERE game_id=? ORDER BY id DESC LIMIT 250', (game_id,)
            )]
        return self._rank_memories(rows, query, limit)

    def has_legacy_memory(self, game_id):
        with self._connection() as connection:
            return connection.execute(
                'SELECT 1 FROM memories WHERE game_id=? LIMIT 1', (game_id,)
            ).fetchone() is not None

    def add_session_memory(self, session_id, kind, content, source='user') -> int:
        content = self._memory_content(content)
        if not re.fullmatch(r'[a-z_]{1,32}', kind):
            raise ValueError('Invalid memory kind')
        source = str(source)[:2000]
        with self._connection() as connection:
            connection.execute(
                'INSERT OR IGNORE INTO session_memories(session_id,kind,content,source,created_at) VALUES(?,?,?,?,?)',
                (session_id, kind, content, source, now()),
            )
            row = connection.execute(
                'SELECT id FROM session_memories WHERE session_id=? AND kind=? AND content=? AND source=?',
                (session_id, kind, content, source),
            ).fetchone()
            return row['id']

    def update_session_memory(self, session_id, memory_id, content) -> dict | None:
        content = self._memory_content(content)
        try:
            with self._connection() as connection:
                cursor = connection.execute(
                    'UPDATE session_memories SET content=? WHERE id=? AND session_id=?',
                    (content, memory_id, session_id),
                )
                if cursor.rowcount == 0:
                    return None
                row = connection.execute(
                    'SELECT * FROM session_memories WHERE id=? AND session_id=?', (memory_id, session_id)
                ).fetchone()
                return dict(row)
        except sqlite3.IntegrityError as exc:
            raise ValueError('An identical memory already exists') from exc

    def delete_session_memory(self, session_id, memory_id) -> bool:
        with self._connection() as connection:
            cursor = connection.execute(
                'DELETE FROM session_memories WHERE id=? AND session_id=?', (memory_id, session_id)
            )
            return cursor.rowcount > 0

    def recall_session(self, session_id, query='', limit=12, exclude_model_strategies=False) -> list[dict]:
        limit = max(1, min(int(limit), 100))
        filter_sql = " AND NOT (kind='strategy' AND source LIKE 'model:%')" if exclude_model_strategies else ''
        with self._connection() as connection:
            rows = [dict(row) for row in connection.execute(
                f'SELECT * FROM session_memories WHERE session_id=?{filter_sql} ORDER BY id DESC LIMIT 250',
                (session_id,),
            )]
        return self._rank_memories(rows, query, limit)

    @staticmethod
    def _rank_memories(rows, query, limit):
        words = set(re.findall(r'\w+', query.lower()))
        priority = {'rule': 3, 'rules': 3, 'note': 3, 'strategy': 2, 'episode': 1}
        rows.sort(key=lambda row: (
            sum(word in row['content'].lower() for word in words),
            priority.get(row['kind'], 0), row['id']
        ), reverse=True)
        result = []
        remaining = 24000
        for row in rows[:limit]:
            if remaining <= 0:
                break
            row['content'] = row['content'][:remaining]
            remaining -= len(row['content'])
            result.append(row)
        return result

    def save_session(self, session: dict):
        session_id = session['id']
        payload = json.dumps(session, ensure_ascii=False)
        with self._connection() as connection:
            connection.execute(
                'INSERT INTO sessions(id,payload,updated_at) VALUES(?,?,?) '
                'ON CONFLICT(id) DO UPDATE SET payload=excluded.payload,updated_at=excluded.updated_at',
                (session_id, payload, now()),
            )

    def get_session(self, session_id):
        with self._connection() as connection:
            row = connection.execute('SELECT payload FROM sessions WHERE id=?', (session_id,)).fetchone()
        return json.loads(row['payload']) if row else None

    def sessions(self):
        with self._connection() as connection:
            rows = connection.execute('SELECT payload FROM sessions ORDER BY updated_at DESC').fetchall()
        return [json.loads(row['payload']) for row in rows]

    def delete_session(self, session_id):
        with self._connection() as connection:
            self.learning.delete_session(connection, session_id)
            connection.execute('DELETE FROM events WHERE session_id=?', (session_id,))
            connection.execute('DELETE FROM conversation_messages WHERE session_id=?', (session_id,))
            connection.execute(
                'DELETE FROM model_trace_images WHERE trace_id IN (SELECT id FROM model_traces WHERE session_id=?)',
                (session_id,),
            )
            connection.execute('DELETE FROM model_traces WHERE session_id=?', (session_id,))
            connection.execute('DELETE FROM session_memories WHERE session_id=?', (session_id,))
            connection.execute('DELETE FROM episodes WHERE session_id=?', (session_id,))
            connection.execute('DELETE FROM sessions WHERE id=?', (session_id,))

    def add_model_trace(self, session_id, model, endpoint, request_json, screenshot_png) -> int:
        endpoint = _redact_model_trace_endpoint(endpoint)
        request_json, images = _indexed_request_images(request_json, bytes(screenshot_png))
        request_json = json.dumps(_replace_image_data_urls(request_json), ensure_ascii=False)
        with self._connection() as connection:
            cursor = connection.execute(
                'INSERT INTO model_traces'
                '(session_id,model,endpoint,status,request_json,screenshot_png,http_status,'
                'response_body,error,created_at,completed_at) '
                'VALUES(?,?,?,\'pending\',?,?,NULL,\'\',\'\',?,NULL)',
                (session_id, str(model), str(endpoint), request_json, bytes(screenshot_png), now()),
            )
            connection.executemany(
                'INSERT INTO model_trace_images(trace_id,image_index,media_type,image_bytes) VALUES(?,?,?,?)',
                [(cursor.lastrowid, index, media_type, raw) for index, media_type, raw in images],
            )
            return cursor.lastrowid

    def finish_model_trace(self, session_id, trace_id, status, http_status=None,
                           response_body='', error='') -> bool:
        with self._connection() as connection:
            cursor = connection.execute(
                'UPDATE model_traces SET status=?,http_status=?,response_body=?,error=?,completed_at=? '
                'WHERE session_id=? AND id=?',
                (str(status), http_status, str(response_body), _redact_model_trace_error(error),
                 now(), session_id, trace_id),
            )
            return cursor.rowcount > 0

    def list_model_traces(self, session_id) -> list[dict]:
        with self._connection() as connection:
            rows = connection.execute(
                'SELECT id,session_id,model,endpoint,status,http_status,error,created_at,completed_at '
                'FROM model_traces WHERE session_id=? ORDER BY id DESC',
                (session_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_model_trace(self, session_id, trace_id) -> dict | None:
        with self._connection() as connection:
            row = connection.execute(
                'SELECT * FROM model_traces WHERE session_id=? AND id=?',
                (session_id, trace_id),
            ).fetchone()
        if row is None:
            return None
        trace = dict(row)
        trace['request_json'] = json.loads(trace['request_json'])
        trace['screenshot_png'] = bytes(trace['screenshot_png'])
        with self._connection() as connection:
            trace['request_images'] = [
                {'index': row['image_index'], 'marker': '[image data stored separately:' + str(row['image_index']) + ']'}
                for row in connection.execute(
                    'SELECT image_index FROM model_trace_images WHERE trace_id=? ORDER BY image_index', (trace_id,),
                )
            ]
        return trace

    def get_model_trace_image(self, session_id, trace_id, image_index):
        with self._connection() as connection:
            row = connection.execute(
                'SELECT i.media_type,i.image_bytes FROM model_trace_images i '
                'JOIN model_traces t ON t.id=i.trace_id '
                'WHERE t.session_id=? AND t.id=? AND i.image_index=?',
                (session_id, trace_id, image_index),
            ).fetchone()
        return {'media_type': row['media_type'], 'image_bytes': bytes(row['image_bytes'])} if row else None

    @staticmethod
    def _validate_message_status(status):
        if not isinstance(status, str) or status not in {'queued', 'processing', 'processed'}:
            raise ValueError('Invalid conversation message status')

    @staticmethod
    def _conversation_message(row):
        message = dict(row)
        message['metadata'] = json.loads(message['metadata'])
        return message

    def add_conversation_message(self, session_id, role, content, *, status='queued', metadata=None):
        if not isinstance(role, str) or role not in {'user', 'assistant'}:
            raise ValueError('Invalid conversation message role')
        self._validate_message_status(status)
        metadata_json = json.dumps({} if metadata is None else metadata, ensure_ascii=False)
        with self._connection() as connection:
            cursor = connection.execute(
                'INSERT INTO conversation_messages'
                '(session_id,role,content,status,error,metadata,created_at) VALUES(?,?,?,?,?,?,?)',
                (session_id, role, str(content), status, '', metadata_json, now()),
            )
            row = connection.execute(
                'SELECT * FROM conversation_messages WHERE id=?', (cursor.lastrowid,)
            ).fetchone()
            return self._conversation_message(row)

    def conversation_messages(self, session_id, limit=100):
        limit = max(1, min(int(limit), 1000))
        with self._connection() as connection:
            rows = connection.execute(
                'SELECT * FROM (SELECT * FROM conversation_messages WHERE session_id=? ORDER BY id DESC LIMIT ?) ORDER BY id',
                (session_id, limit),
            ).fetchall()
        return [self._conversation_message(row) for row in rows]

    def claim_pending_messages(self, session_id):
        with self._connection() as connection:
            connection.execute('BEGIN IMMEDIATE')
            rows = connection.execute(
                "SELECT id FROM conversation_messages "
                "WHERE session_id=? AND role='user' AND status='queued' ORDER BY id",
                (session_id,),
            ).fetchall()
            message_ids = [row['id'] for row in rows]
            if not message_ids:
                return []
            placeholders = ','.join('?' for _ in message_ids)
            connection.execute(
                f"UPDATE conversation_messages SET status='processing' "
                f'WHERE id IN ({placeholders})',
                message_ids,
            )
            claimed = connection.execute(
                f'SELECT * FROM conversation_messages WHERE id IN ({placeholders}) ORDER BY id',
                message_ids,
            ).fetchall()
        return [self._conversation_message(row) for row in claimed]

    def has_queued_user_messages(self, session_id, *, after_id=0):
        with self._connection() as connection:
            return bool(connection.execute(
                "SELECT EXISTS(SELECT 1 FROM conversation_messages "
                "WHERE session_id=? AND role='user' AND status='queued' AND id>?)",
                (session_id, after_id),
            ).fetchone()[0])

    def finish_messages(self, message_ids, status, error=''):
        self._validate_message_status(status)
        message_ids = list(message_ids)
        if not message_ids:
            return 0
        placeholders = ','.join('?' for _ in message_ids)
        with self._connection() as connection:
            cursor = connection.execute(
                f'UPDATE conversation_messages SET status=?,error=? WHERE id IN ({placeholders})',
                (status, str(error), *message_ids),
            )
            return cursor.rowcount

    def event(self, session_id, kind, payload):
        payload_json = json.dumps(payload, ensure_ascii=False)
        if len(payload_json) > 200000:
            raise ValueError('Event payload exceeds 200000 characters')
        with self._connection() as connection:
            cursor = connection.execute(
                'INSERT INTO events(session_id,kind,payload,created_at) VALUES(?,?,?,?)',
                (session_id, kind, payload_json, now()),
            )
            return cursor.lastrowid

    def events(self, session_id, limit=100):
        limit = max(1, min(int(limit), 1000))
        with self._connection() as connection:
            rows = connection.execute(
                'SELECT * FROM events WHERE session_id=? ORDER BY id DESC LIMIT ?', (session_id, limit)
            ).fetchall()
        result = []
        for row in reversed(rows):
            event = dict(row)
            event['payload'] = json.loads(event['payload'])
            result.append(event)
        return result

    def add_episode(self, game_id, session_id, summary, outcome):
        """Preserve the legacy episode writer for archived compatibility callers."""
        summary = str(summary).strip()[:12000]
        with self._connection() as connection:
            connection.execute(
                'INSERT INTO episodes(game_id,session_id,summary,outcome,created_at) VALUES(?,?,?,?,?)',
                (game_id, session_id, summary, outcome, now()),
            )
            if summary:
                connection.execute(
                    'INSERT OR IGNORE INTO memories(game_id,kind,content,source,created_at) VALUES(?,?,?,?,?)',
                    (game_id, 'episode', summary, 'session:' + session_id, now()),
                )

    def add_session_episode(self, session_id, game_id, summary, outcome):
        summary = str(summary).strip()[:12000]
        with self._connection() as connection:
            connection.execute(
                'INSERT INTO episodes(game_id,session_id,summary,outcome,created_at) VALUES(?,?,?,?,?)',
                (game_id, session_id, summary, outcome, now()),
            )
            if summary:
                connection.execute(
                    'INSERT OR IGNORE INTO session_memories(session_id,kind,content,source,created_at) VALUES(?,?,?,?,?)',
                    (session_id, 'episode', summary, 'session:' + session_id, now()),
                )
