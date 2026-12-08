"""Verify live session-memory ownership with temporary records and no model runs."""
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid

import httpx


ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / 'data/integration'


def fingerprint(rows):
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode()).hexdigest()


def storage_snapshot():
    uri = (ROOT / 'data/memory.sqlite3').resolve().as_uri() + '?mode=ro'
    with sqlite3.connect(uri, uri=True) as connection:
        legacy = connection.execute(
            'SELECT id,game_id,kind,content,source,created_at FROM memories ORDER BY id'
        ).fetchall()
        scoped = connection.execute(
            'SELECT id,session_id,kind,content,source,created_at FROM session_memories ORDER BY id'
        ).fetchall()
    return {'legacy_memory_count': len(legacy), 'legacy_memory_sha256': fingerprint(legacy),
            'scoped_memory_count': len(scoped), 'scoped_memory_sha256': fingerprint(scoped)}


def main():
    baseline = json.loads((OUT / 'conversation-scope-baseline.json').read_text(encoding='utf-8'))
    checks, created = [], []
    with httpx.Client(base_url='http://127.0.0.1:8777', trust_env=False, timeout=20) as api:
        def check(condition, description):
            assert condition, description
            checks.append(description)

        health = api.get('/api/health').raise_for_status().json()
        sessions = api.get('/api/sessions').raise_for_status().json()
        check(health['ok'] and health['runtime']['available'], 'Live service and desktop runtime are healthy')
        check(sorted(s['id'] for s in sessions) == sorted(baseline['session_ids']),
              'Only the original two conversations remain')
        check(all(not s.get('busy') and s['state'] != 'running' for s in sessions),
              'Both original conversations are idle')
        before = storage_snapshot()
        check(all(before[key] == baseline[key] for key in ('legacy_memory_count', 'legacy_memory_sha256')),
              'All 14 legacy archive records match their original fingerprint')
        calls = {s['id']: s['calls'] for s in sessions}
        a, b = sorted(baseline['session_ids'])
        token = api.get('/api/control').raise_for_status().json()['token']
        headers = {'X-Control-Token': token}
        content = 'temporary conversation ownership verification ' + uuid.uuid4().hex
        try:
            response = api.post(f'/api/sessions/{a}/memory', headers=headers,
                                json={'kind': 'note', 'content': content})
            memory_id = response.raise_for_status().json()['id']
            created.append((a, memory_id))
            own = api.get(f'/api/sessions/{a}/memory').raise_for_status().json()
            other = api.get(f'/api/sessions/{b}/memory').raise_for_status().json()
            check(any(m['id'] == memory_id and m['session_id'] == a for m in own)
                  and all(m['id'] != memory_id for m in other),
                  'A temporary memory is visible only in its owning conversation')
            check(api.patch(f'/api/sessions/{b}/memory/{memory_id}', headers=headers,
                            json={'content': 'foreign change must fail'}).status_code == 404,
                  'Another conversation cannot edit the temporary memory')
            check(api.delete(f'/api/sessions/{b}/memory/{memory_id}', headers=headers).status_code == 404,
                  'Another conversation cannot delete the temporary memory')
            edited = api.patch(f'/api/sessions/{a}/memory/{memory_id}', headers=headers,
                               json={'content': content + ' edited'}).raise_for_status().json()
            check(edited['content'] == content + ' edited', 'The owning conversation can edit its memory')
            check(api.get('/api/games/legacy/memory').status_code == 410
                  and api.post('/api/games/legacy/memory', headers=headers,
                               json={'content': content}).status_code == 410,
                  'Legacy URL-memory reads and authenticated writes return 410')
            check(api.post('/api/games/legacy/memory', json={'content': content}).status_code == 403,
                  'Retired writes still require the control token')
        finally:
            for sid, memory_id in created:
                api.delete(f'/api/sessions/{sid}/memory/{memory_id}', headers=headers).raise_for_status()
        check(storage_snapshot() == before, 'All temporary records were removed and stored memories are unchanged')
        final = api.get('/api/sessions').raise_for_status().json()
        check({s['id']: s['calls'] for s in final} == calls and all(not s.get('busy') for s in final),
              'No model calls or new conversations were created')
    report = {'passed': True, 'checks': checks, 'health': health,
              'session_ids': sorted(baseline['session_ids']), 'storage': before,
              'temporary_records_removed': True, 'model_calls_added': 0}
    (OUT / 'conversation-scope-live-report.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
