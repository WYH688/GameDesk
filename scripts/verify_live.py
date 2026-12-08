"""Opt-in live verification; creates two managed desktops and uses bounded model calls.

Run from the project root after starting the console: python scripts/verify_live.py provision
Other commands: inspect, start, status. No credentials are written to reports.
"""
import argparse
import ctypes
import json
from pathlib import Path
import subprocess
import sys
import time

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from game_desktop.desktop import DesktopClient

OUT = ROOT / 'data' / 'integration'
OUT.mkdir(parents=True, exist_ok=True)
API = httpx.Client(base_url='http://127.0.0.1:8777', timeout=35, trust_env=False)
API.headers['X-Control-Token'] = API.get('/api/control').json()['token']


def post(path, body=None):
    response = API.post(path, json={} if body is None else body)
    response.raise_for_status()
    return response.json()


def ids():
    return json.loads((OUT / 'sessions.json').read_text())


def desktop(sid):
    result = subprocess.run(['docker', 'inspect', 'vga-' + sid], capture_output=True, text=True, check=True)
    info = json.loads(result.stdout)[0]
    env = dict(v.split('=', 1) for v in info['Config']['Env'] if '=' in v)
    port = info['NetworkSettings']['Ports']['8000/tcp'][0]['HostPort']
    return DesktopClient({'api_url': 'http://127.0.0.1:' + port, 'token': env['VGA_DRIVER_TOKEN']})


def save(name, value):
    (OUT / (name + '.json')).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def provision():
    result = {}
    for kind, goal in [
        ('targets', 'Read the game rules. Start the game, then click targets 1 to 5 in order. Stop when visible evidence confirms victory.'),
        ('2048', 'Read the game rules. Use arrow keys to play 2048. Aim for a 32 tile, then stop when visible evidence shows it.'),
    ]:
        data = post('/api/sessions', {'url': f'http://127.0.0.1:8777/demos/{kind}/', 'name': kind + ' live verification', 'goal': goal})
        result[kind] = data['id']
    save('sessions', result)
    for kind, sid in result.items():
        for _ in range(100):
            data = API.get('/api/sessions/' + sid).json()
            if data['state'] != 'creating':
                break
            time.sleep(1)
        print(kind, sid, data['state'], data.get('error', ''), flush=True)
        if data['state'] != 'ready':
            raise RuntimeError('Desktop provisioning failed')
        obs = desktop(sid).observe()
        save(kind + '-initial', {k: v for k, v in obs.items() if k != 'png_base64'})
        (OUT / (kind + '-initial.png')).write_bytes(desktop(sid).screenshot())


def inspect():
    sessions = ids()
    b = desktop(sessions['2048'])
    data = post('/api/sessions', {
        'url': 'http://127.0.0.1:8777/demos/targets/',
        'name': 'temporary desktop-isolation verification',
        'goal': 'Check that this temporary desktop receives its own mouse input.',
    })
    sid = data['id']
    class Point(ctypes.Structure):
        _fields_ = [('x', ctypes.c_long), ('y', ctypes.c_long)]
    def host_cursor():
        p = Point()
        ctypes.windll.user32.GetCursorPos(ctypes.byref(p))
        return [p.x, p.y]
    try:
        for _ in range(90):
            state = API.get('/api/sessions/' + sid).json()
            if state['state'] != 'creating':
                break
            time.sleep(1)
        if state['state'] != 'ready':
            raise RuntimeError('Temporary isolation desktop failed: ' + state.get('error', 'unknown error'))
        a = desktop(sid)
        before_host = host_cursor()
        before_b = b.observe()
        before_a = a.observe()
        start = next(e for e in before_a['elements'] if e['tag'] == 'button' and e['text'].strip() == '\u5f00\u59cb\u6e38\u620f')
        a.actions([{'type': 'click', 'x': start['x'] + start['width']//2, 'y': start['y'] + start['height']//2}])
        after_host = host_cursor()
        after_a, after_b = a.observe(), b.observe()
        checks = {
            'temporary_desktop': sid,
            'host_cursor_before': before_host, 'host_cursor_after': after_host,
            'host_cursor_unchanged': before_host == after_host,
            'desktop_a_changed': before_a['text'] != after_a['text'],
            'desktop_b_text_unchanged': before_b['text'] == after_b['text'],
            'desktop_b_pixels_unchanged': before_b['png_base64'] == after_b['png_base64'],
            'separate_game_urls': after_a['url'] != after_b['url'],
            'driver_requires_auth': httpx.get(a.api_url + '/observe', trust_env=False).status_code == 401,
        }
        save('isolation', checks)
        print(json.dumps(checks), flush=True)
        assert all(v for k, v in checks.items() if k != 'temporary_desktop' and (not k.startswith('host_cursor_') or k == 'host_cursor_unchanged'))
    finally:
        API.delete('/api/sessions/' + sid).raise_for_status()


def start():
    for kind, sid in ids().items():
        data = post(f'/api/sessions/{sid}/start', {'max_steps': 12 if kind == 'targets' else 16, 'max_calls': 12 if kind == 'targets' else 16, 'max_seconds': 300})
        print(kind, data['state'], flush=True)


def status():
    for kind, sid in ids().items():
        data = API.get('/api/sessions/' + sid).json()
        public = {k: v for k, v in data.items() if k != 'viewer_url'}
        save(kind + '-session', public)
        obs = desktop(sid).observe()
        save(kind + '-observation', {k: v for k, v in obs.items() if k != 'png_base64'})
        (OUT / (kind + '-latest.png')).write_bytes(desktop(sid).screenshot())
        print(kind, data['state'], data['steps'], data['calls'], data['outcome'], data['error'], flush=True)
        for event in data['events'][-3:]:
            print(event['kind'], json.dumps(event['payload'], ensure_ascii=True)[:1000], flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['provision', 'inspect', 'start', 'status'])
    globals()[parser.parse_args().command]()
