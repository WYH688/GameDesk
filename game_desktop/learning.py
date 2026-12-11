"""Persist gameplay transitions and lessons supported by later trials."""

import base64
import binascii
from contextlib import contextmanager
from datetime import datetime, timezone
from itertools import islice
import json
from pathlib import Path
import re
import sqlite3

from pydantic import ValidationError

from .schemas import Action


_MAX_PNG_BYTES = 8 * 1024 * 1024
_MAX_LIST_ROWS = 100
_EVIDENCE_SUMMARY_LENGTH = 400
_EXPERIENCE_FIELDS = (
    'id, session_id, content, applicable_when, status, supports, contradictions, source_transition_id'
)
_EXPERIENCES_WITH_EVIDENCE = f'''
    SELECT {_EXPERIENCE_FIELDS}, coalesce((
        SELECT substr(json_extract(source.review, '$.evidence'),1,{_EVIDENCE_SUMMARY_LENGTH})
        FROM learning_transitions source WHERE source.id=experience.source_transition_id
          AND json_extract(source.review, '$.closed') IS NULL
    ),'') AS evidence
    FROM learning_experience_status experience
'''
_TRANSITION_SUMMARY_FIELDS = 'id, expected_result, execution_status, reviewable, review, created_at'
# Only owners can use their candidates and disputed lessons. Sharing is opt-in.
_ACCESSIBLE = '''
    game_id=? AND status != 'revoked' AND
    (session_id=? OR (? != '' AND learning_scope=? AND status='verified'))
'''
_SCHEMA = '''
    CREATE TABLE IF NOT EXISTS learning_transitions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL, game_id TEXT NOT NULL, learning_scope TEXT NOT NULL,
        generation INTEGER,
        before_observation TEXT NOT NULL, after_observation TEXT NOT NULL,
        before_png BLOB NOT NULL, after_png BLOB NOT NULL,
        reviewable INTEGER NOT NULL, actions TEXT NOT NULL,
        expected_result TEXT NOT NULL, execution_status TEXT NOT NULL,
        review TEXT, created_at TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS learning_transitions_session
        ON learning_transitions(session_id, id DESC);
    CREATE TABLE IF NOT EXISTS learning_experiences (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL, game_id TEXT NOT NULL, learning_scope TEXT NOT NULL,
        content TEXT NOT NULL, applicable_when TEXT NOT NULL,
        source_transition_id INTEGER NOT NULL
            REFERENCES learning_transitions(id) ON DELETE CASCADE,
        revoked INTEGER NOT NULL DEFAULT 0,
        UNIQUE(session_id, game_id, learning_scope, content, applicable_when)
    );
    CREATE INDEX IF NOT EXISTS learning_experiences_scope
        ON learning_experiences(game_id, learning_scope, id DESC);
    CREATE INDEX IF NOT EXISTS learning_experiences_source
        ON learning_experiences(source_transition_id);
    CREATE TABLE IF NOT EXISTS learning_trials (
        transition_id INTEGER NOT NULL REFERENCES learning_transitions(id) ON DELETE CASCADE,
        experience_id INTEGER NOT NULL REFERENCES learning_experiences(id) ON DELETE CASCADE,
        verdict TEXT,
        PRIMARY KEY (transition_id, experience_id)
    );
    CREATE INDEX IF NOT EXISTS learning_trials_experience
        ON learning_trials(experience_id, verdict);
    CREATE VIEW IF NOT EXISTS learning_experience_status AS
        SELECT *, CASE
            WHEN revoked THEN 'revoked'
            WHEN contradictions > 0 THEN 'disputed'
            WHEN supports >= 2 THEN 'verified'
            ELSE 'candidate'
        END AS status
        FROM (
            SELECT e.*, (
                SELECT count(*) FROM learning_trials t
                WHERE t.experience_id=e.id AND t.verdict='supported'
            ) AS supports, (
                SELECT count(*) FROM learning_trials t
                WHERE t.experience_id=e.id AND t.verdict='contradicted'
            ) AS contradictions
            FROM learning_experiences e
        );
'''
_IMAGE_DATA_URL = re.compile(r'''data:image/[^\s"'<>]+''', re.IGNORECASE)


def _text(value, limit):
    if not isinstance(value, str):
        return ''
    return _IMAGE_DATA_URL.sub('[image omitted]', value[:limit]).strip()


def _bounded_fields(value, *, depth=2):
    if isinstance(value, dict) and depth > 0:
        return {
            key[:80]: _bounded_fields(item, depth=depth - 1)
            for key, item in islice(value.items(), 16)
            if isinstance(key, str) and key != 'png_base64'
        }
    if isinstance(value, str):
        return _text(value, 300)
    if isinstance(value, (bool, int, float)) and -1e12 <= value <= 1e12:
        return value
    return None


def _bounded_records(records, limit):
    if not isinstance(records, (list, tuple)):
        return []
    return [_bounded_fields(record) for record in records[:limit] if isinstance(record, dict)]


def _actions(records):
    if not isinstance(records, (list, tuple)):
        return []
    actions = []
    for record in records[:20]:
        if not isinstance(record, dict):
            continue
        try:
            action = Action.model_validate(record)
        except ValidationError:
            continue
        actions.append(action.model_dump(exclude_unset=True, exclude_none=True))
    return actions


def _observation(value):
    if not isinstance(value, dict):
        return {}, b'', False
    metadata = {
        key: text
        for key, limit in (('url', 2000), ('title', 500), ('text', 6000), ('browser_error', 300))
        if (text := _text(value.get(key), limit))
    }
    if value.get('browser_error') is True:
        metadata['browser_error'] = True
    for key in ('width', 'height'):
        if type(value.get(key)) is int and 0 < value[key] <= 16384:
            metadata[key] = value[key]
    for key, limit in (('elements', 30), ('links', 15)):
        if records := [item for item in _bounded_records(value.get(key), limit) if item]:
            metadata[key] = records
    png = b''
    encoded = value.get('png_base64')
    if isinstance(encoded, str) and len(encoded) <= (_MAX_PNG_BYTES + 2) // 3 * 4:
        try:
            decoded = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            decoded = b''
        if decoded.startswith(b'\x89PNG\r\n\x1a\n') and len(decoded) <= _MAX_PNG_BYTES:
            png = decoded
    visible_elements = any(
        element.get('tag') or element.get('text') or (
            (element.get('width') or 0) > 0 and (element.get('height') or 0) > 0
        )
        for element in metadata.get('elements', ())
        if all(type(element.get(key)) in (int, float, type(None)) for key in ('width', 'height'))
    )
    usable = not metadata.get('browser_error') and bool(png or metadata.get('text') or visible_elements)
    return metadata, png, usable


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _valid_id(value):
    return type(value) is int and 0 < value <= 2**63 - 1


def _review_summary(row):
    summary = dict(row)
    summary['reviewable'] = bool(summary['reviewable'])
    assessment = json.loads(summary['review']) if summary['review'] else None
    summary['review'] = {
        'result': assessment['result'],
        'failure_kind': assessment['failure_kind'],
        'evidence': assessment['evidence'][:_EVIDENCE_SUMMARY_LENGTH],
        'closed': bool(assessment.get('closed')),
    } if assessment else None
    return summary


class LearningStore:
    def __init__(self, path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as connection:
            connection.executescript(_SCHEMA)

    @contextmanager
    def _connection(self, *, write=False):
        connection = sqlite3.connect(self.path, timeout=15)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                connection.execute('PRAGMA foreign_keys=ON')
                if write:
                    connection.execute('BEGIN IMMEDIATE')
                yield connection
        finally:
            connection.close()

    @staticmethod
    def _save_lesson(connection, transition_id, session_id, game_id, scope, lesson, applicable_when):
        if lesson:
            connection.execute(
                'INSERT INTO learning_experiences '
                '(session_id,game_id,learning_scope,content,applicable_when,source_transition_id) '
                'VALUES (?,?,?,?,?,?) ON CONFLICT(session_id,game_id,learning_scope,content,applicable_when) '
                'DO NOTHING',
                (session_id, game_id, scope, lesson, applicable_when, transition_id),
            )

    def record_transition(self, session_id, game_id, learning_scope, *, before, after, actions,
                          expected_result='', used_experience_ids=(), execution_status='executed',
                          proposed_lesson='', applicable_when='', generation=None) -> int:
        if execution_status not in ('executed', 'error', 'interrupted'):
            raise ValueError('Invalid transition execution status')
        scope = learning_scope if learning_scope.strip() else ''
        before, before_png, before_usable = _observation(before)
        after, after_png, after_usable = _observation(after)
        reviewable = execution_status == 'executed' and before_usable and after_usable
        actions = _actions(actions)
        applied_ids = {item for item in islice(used_experience_ids, 32) if _valid_id(item)}
        with self._connection(write=True) as connection:
            transition = connection.execute(
                '''INSERT INTO learning_transitions
                   (session_id, game_id, learning_scope, generation, before_observation,
                    after_observation, before_png, after_png, reviewable, actions, expected_result,
                    execution_status, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (session_id, game_id, scope, generation, _json(before), _json(after), before_png,
                 after_png, reviewable, _json(actions), _text(expected_result, 2000), execution_status,
                 datetime.now(timezone.utc).isoformat()),
            ).lastrowid
            if reviewable and actions and applied_ids:
                ids = ','.join('?' for _ in applied_ids)
                connection.execute(
                    'INSERT INTO learning_trials(transition_id, experience_id) '
                    f'SELECT ?,id FROM learning_experience_status WHERE {_ACCESSIBLE} '
                    f'AND id IN ({ids})',
                    (transition, game_id, session_id, scope, scope, *applied_ids),
                )
            if reviewable and actions:
                self._save_lesson(
                    connection, transition, session_id, game_id, scope,
                    _text(proposed_lesson, 2000), _text(applicable_when, 1000),
                )
            return transition

    def review_transition(self, session_id, transition_id, review: dict) -> dict | None:
        if not _valid_id(transition_id) or not isinstance(review, dict):
            return None
        review_transition_id = review.get('transition_id', transition_id)
        if not _valid_id(review_transition_id) or review_transition_id != transition_id:
            return None
        result = review.get('result')
        failure_kind = review.get('failure_kind', 'unknown')
        evidence = _text(review.get('evidence'), 2000)
        if (result not in ('success', 'failure', 'uncertain')
                or failure_kind not in ('strategy', 'execution', 'environment', 'unknown')
                or (result != 'uncertain' and not evidence)):
            return None
        lesson = _text(review.get('lesson'), 2000)
        applicable_when = _text(review.get('applicable_when'), 1000)
        assessment = {
            'result': result, 'failure_kind': failure_kind, 'evidence': evidence,
            'lesson': lesson, 'applicable_when': applicable_when,
        }
        feedback = review.get('feedback')
        with self._connection(write=True) as connection:
            transition = connection.execute(
                'SELECT game_id,learning_scope,actions FROM learning_transitions '
                'WHERE session_id=? AND id=? AND reviewable AND review IS NULL',
                (session_id, transition_id),
            ).fetchone()
            if transition is None:
                return None
            game_id, scope = transition['game_id'], transition['learning_scope']
            accepted = []
            verdict = None
            if result == 'success' and failure_kind in ('strategy', 'unknown'):
                verdict = 'supported'
            elif result == 'failure' and failure_kind == 'strategy':
                verdict = 'contradicted'
            if verdict and json.loads(transition['actions']):
                accepted = self._apply_feedback(
                    connection, transition_id, game_id, session_id, scope, feedback, verdict,
                )
                self._save_lesson(
                    connection, transition_id, session_id, game_id, scope, lesson, applicable_when,
                )
            connection.execute(
                'UPDATE learning_transitions SET review=? WHERE id=?',
                (_json(assessment), transition_id),
            )
        return {**assessment, 'feedback': accepted}

    def close_pending(self, session_id, reason) -> int:
        """Close reviewable transitions whose evidence can no longer be attributed."""
        review = {
            'result': 'uncertain', 'failure_kind': 'unknown', 'evidence': _text(reason, 2000),
            'lesson': '', 'applicable_when': '', 'closed': True,
        }
        with self._connection() as connection:
            return connection.execute(
                'UPDATE learning_transitions SET review=? '
                'WHERE session_id=? AND reviewable AND review IS NULL',
                (_json(review), session_id),
            ).rowcount

    @staticmethod
    def _apply_feedback(connection, transition, game_id, session_id, scope, feedback, verdict):
        if not isinstance(feedback, (list, tuple)):
            return []
        verdicts = {}
        for item in islice(feedback, 32):
            if not isinstance(item, dict):
                continue
            experience = item.get('experience_id')
            proposed = item.get('verdict')
            if _valid_id(experience) and proposed in ('supported', 'contradicted', 'uncertain'):
                # A conflicting duplicate is itself inconclusive.
                verdicts[experience] = proposed if verdicts.get(experience, proposed) == proposed else 'uncertain'
        eligible = connection.execute(
            f'SELECT id FROM learning_experience_status WHERE {_ACCESSIBLE} '
            'AND source_transition_id < ? '
            'AND id IN (SELECT experience_id FROM learning_trials WHERE transition_id=?)',
            (game_id, session_id, scope, scope, transition, transition),
        )
        accepted = [
            {'experience_id': row['id'], 'verdict': verdict}
            for row in eligible if verdicts.get(row['id']) == verdict
        ]
        connection.executemany(
            'UPDATE learning_trials SET verdict=? WHERE transition_id=? AND experience_id=?',
            [(item['verdict'], transition, item['experience_id']) for item in accepted],
        )
        return accepted

    def recall(self, session_id, game_id, learning_scope='', query='', limit=8) -> list[dict]:
        limit = max(1, min(int(limit), 12))
        scope = learning_scope if learning_scope.strip() else ''
        with self._connection() as connection:
            rows = [dict(row) for row in connection.execute(
                f'{_EXPERIENCES_WITH_EVIDENCE} WHERE {_ACCESSIBLE} ORDER BY id DESC LIMIT 250',
                (game_id, session_id, scope, scope),
            )]
        words = set(re.findall(r'\w+', _text(query, 4000).casefold()))
        priority = {'verified': 2, 'candidate': 1, 'disputed': 0}
        rows.sort(key=lambda row: (
            sum(word in (row['content'] + ' ' + row['applicable_when']).casefold() for word in words),
            priority[row['status']], row['id'],
        ), reverse=True)
        return rows[:limit]

    def get_applied_experiences(self, session_id, transition_id) -> list[dict]:
        """Return the experiences recorded as applied that are still accessible."""
        if not _valid_id(transition_id):
            return []
        with self._connection() as connection:
            connection.execute('BEGIN')
            transition = connection.execute(
                'SELECT game_id, learning_scope FROM learning_transitions WHERE session_id=? AND id=?',
                (session_id, transition_id),
            ).fetchone()
            if not transition:
                return []
            game_id, scope = transition['game_id'], transition['learning_scope']
            return [dict(row) for row in connection.execute(
                f'{_EXPERIENCES_WITH_EVIDENCE} WHERE {_ACCESSIBLE} '
                'AND id IN (SELECT experience_id FROM learning_trials WHERE transition_id=?) '
                'ORDER BY id DESC LIMIT 8',
                (game_id, session_id, scope, scope, transition_id),
            )]

    def list_session(self, session_id) -> dict:
        with self._connection() as connection:
            connection.execute('BEGIN')
            experiences = [dict(row) for row in connection.execute(
                f'SELECT {_EXPERIENCE_FIELDS} FROM learning_experience_status '
                'WHERE session_id=? ORDER BY id DESC LIMIT ?',
                (session_id, _MAX_LIST_ROWS),
            )]
            transitions = [_review_summary(row) for row in connection.execute(
                f'SELECT {_TRANSITION_SUMMARY_FIELDS} FROM learning_transitions '
                'WHERE session_id=? ORDER BY id DESC LIMIT ?',
                (session_id, _MAX_LIST_ROWS),
            )]
            stats = dict.fromkeys(('candidate', 'verified', 'disputed', 'revoked'), 0)
            stats.update(connection.execute(
                'SELECT status, count(*) FROM learning_experience_status WHERE session_id=? GROUP BY status',
                (session_id,),
            ))
            counts = connection.execute(
                'SELECT count(*) AS transitions, '
                "count(CASE WHEN review IS NOT NULL AND NOT coalesce(json_extract(review, '$.closed'),0) "
                'THEN 1 END) AS reviewed, '
                "count(CASE WHEN json_extract(review, '$.closed') THEN 1 END) AS closed, "
                'count(CASE WHEN reviewable AND review IS NULL THEN 1 END) AS pending '
                'FROM learning_transitions WHERE session_id=?',
                (session_id,),
            ).fetchone()
            stats.update(dict(counts))
        return {'experiences': experiences, 'transitions': transitions, 'stats': stats}

    def get_transition(self, session_id, transition_id) -> dict | None:
        if not _valid_id(transition_id):
            return None
        with self._connection() as connection:
            connection.execute('BEGIN')
            row = connection.execute(
                'SELECT * FROM learning_transitions WHERE session_id=? AND id=?',
                (session_id, transition_id),
            ).fetchone()
            if row is None:
                return None
            trials = connection.execute(
                'SELECT experience_id,verdict FROM learning_trials WHERE transition_id=? '
                'ORDER BY experience_id', (transition_id,),
            ).fetchall()
        detail = dict(row)
        detail['before'] = json.loads(detail.pop('before_observation'))
        detail['after'] = json.loads(detail.pop('after_observation'))
        detail['actions'] = json.loads(detail['actions'])
        detail['reviewable'] = bool(detail['reviewable'])
        detail['used_experience_ids'] = [trial['experience_id'] for trial in trials]
        detail['review'] = json.loads(detail['review']) if detail['review'] else None
        if detail['review'] is not None:
            detail['review']['feedback'] = [dict(trial) for trial in trials if trial['verdict'] is not None]
        return detail

    def revoke(self, session_id, experience_id) -> bool:
        if not _valid_id(experience_id):
            return False
        with self._connection() as connection:
            return connection.execute(
                'UPDATE learning_experiences SET revoked=1 WHERE session_id=? AND id=?',
                (session_id, experience_id),
            ).rowcount > 0

    @staticmethod
    def delete_session(connection, session_id):
        """Join the MemoryStore deletion transaction and cascade to lessons and votes."""
        connection.execute('DELETE FROM learning_transitions WHERE session_id=?', (session_id,))
