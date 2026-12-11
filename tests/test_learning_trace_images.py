import base64
from fastapi.testclient import TestClient
from game_desktop.manager import SessionManager
from game_desktop.memory import MemoryStore
from game_desktop.server import create_app
from game_desktop.schemas import SessionCreate
from test_manager import Runtime, Desktop, until


def test_multiple_trace_images_retain_distinct_bytes_and_ownership(tmp_path):
    manager = SessionManager(MemoryStore(tmp_path/'db'), Runtime(), None, desktop_factory=Desktop)
    sid = manager.create(SessionCreate(url='https://game.test', goal='Win'))['id']
    other = manager.create(SessionCreate(url='https://game.test', goal='Win'))['id']
    until(lambda: not manager.is_busy(sid) and not manager.is_busy(other))
    frames = [b'current-png', b'before-png', b'after-png']
    request = {'input': [{'role': 'user', 'content': [
        {'type': 'input_image', 'image_url': 'data:image/png;base64,' + base64.b64encode(image).decode()}
        for image in frames
    ]}]}
    tid = manager.store.add_model_trace(sid, 'model', 'https://model.test', request, frames[0])
    with TestClient(create_app(manager=manager)) as client:
        path = f'/api/sessions/{sid}/traces/{tid}'
        detail = client.get(path).json()
        refs = detail['request_images']
        assert len(refs) == 2
        content = detail['request_json']['input'][0]['content']
        assert content[0]['image_url'] == '[image data stored separately]'
        assert content[1]['image_url'] == refs[0]['marker']
        assert content[2]['image_url'] == refs[1]['marker']
        assert refs[0]['marker'] != refs[1]['marker']
        assert client.get(refs[0]['url']).content == frames[1]
        assert client.get(refs[1]['url']).content == frames[2]
        assert client.get(f'/api/sessions/{other}/traces/{tid}/images/1').status_code == 404
        assert client.get(path + '/images/999').status_code == 404
        assert 'data:image' not in str(detail)
        manager.store.delete_session(sid)
        assert manager.store.get_model_trace_image(sid, tid, 1) is None
