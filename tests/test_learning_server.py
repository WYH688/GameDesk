import base64

from fastapi.testclient import TestClient
import pytest

from game_desktop.manager import SessionManager
from game_desktop.memory import MemoryStore
from game_desktop.server import create_app
from test_manager import Desktop, Runtime


@pytest.fixture
def api(tmp_path):
    manager = SessionManager(MemoryStore(tmp_path/'api.db'), Runtime(), None, desktop_factory=Desktop)
    with TestClient(create_app(manager=manager)) as client:
        headers = {'X-Control-Token': client.get('/api/control').json()['token']}
        sessions = [client.post('/api/sessions', headers=headers, json={
            'url': 'https://game.test/', 'goal': 'Win', 'learning_scope': 'v1 / level1',
        }).json() for _ in range(2)]
        yield client, manager, headers, sessions


PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')

def record(manager, sid):
    return manager.store.learning.record_transition(
        sid, manager.get(sid)['game_id'], 'v1 / level1',
        before={'url': 'https://game.test/', 'text': 'Before', 'png_base64': base64.b64encode(PNG).decode()},
        after={'url': 'https://game.test/', 'text': 'After', 'png_base64': base64.b64encode(PNG).decode()},
        actions=[{'type': 'press', 'key': 'right'}], expected_result='Reach target',
        proposed_lesson='Try right near target', applicable_when='Player is left of target',
    )


def test_learning_list_is_small_and_evidence_is_loaded_on_demand(api):
    client, manager, headers, sessions = api
    sid = sessions[0]['id']
    tid = record(manager, sid)
    path = f'/api/sessions/{sid}/learning'
    response = client.get(path)
    assert response.status_code == 200
    data = response.json()
    assert data['learning_scope'] == 'v1 / level1'
    assert data['experiences'][0]['owned'] is True
    assert data['transitions'][0]['id'] == tid
    assert 'png_base64' not in response.text and 'cG5n' not in response.text
    detail = client.get(f'{path}/transitions/{tid}')
    assert detail.status_code == 200
    assert detail.json()['before']['text'] == 'Before'
    assert detail.json()['has_before_image'] is True
    assert client.get(f'{path}/transitions/{tid}/screenshots/before').content == PNG
    assert client.get(f'{path}/transitions/{tid}/screenshots/after').content == PNG


def test_learning_evidence_requires_owning_session(api):
    client, manager, headers, sessions = api
    tid = record(manager, sessions[0]['id'])
    path = f"/api/sessions/{sessions[1]['id']}/learning/transitions/{tid}"
    assert client.get(path).status_code == 404
    assert client.get(path + '/screenshots/before').status_code == 404
    assert client.get('/api/sessions/missing/learning').status_code == 404


def test_revoke_requires_control_token_and_owner(api):
    client, manager, headers, sessions = api
    sid, foreign = sessions[0]['id'], sessions[1]['id']
    record(manager, sid)
    eid = manager.store.learning.list_session(sid)['experiences'][0]['id']
    path = f'/api/sessions/{sid}/learning/experiences/{eid}'
    assert client.delete(path).status_code == 403
    assert client.delete(f'/api/sessions/{foreign}/learning/experiences/{eid}', headers=headers).status_code == 404
    assert client.delete(path, headers=headers).status_code == 204
    assert client.get(f'/api/sessions/{sid}/learning').json()['experiences'][0]['status'] == 'revoked'
    assert not manager.store.learning.recall(sid, manager.get(sid)['game_id'])
