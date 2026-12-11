"""Local control plane. No model or driver secrets are sent to the browser."""
from contextlib import asynccontextmanager
import os
from pathlib import Path
import secrets
import threading
import time
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, HTTPException, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from .manager import SessionManager
from .memory import MemoryStore
from .planner import ModelPlanner
from .runtime import DockerRuntime
from .schemas import Action, ConversationMessageCreate, RunBudget, SessionCreate
from .settings import SettingsStore

ROOT = Path(__file__).resolve().parent.parent
ASSETS = Path(__file__).resolve().parent


class MemoryCreate(BaseModel):
    kind: str = Field(default='note', pattern=r'^[a-z_]{1,32}$')
    content: str = Field(min_length=1, max_length=20000)


class MemoryEdit(BaseModel):
    content: str = Field(min_length=1, max_length=20000)


class ManualActions(BaseModel):
    actions: list[Action] = Field(max_length=20)


class ApiKeyCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')

    api_key: SecretStr

    @field_validator('api_key')
    @classmethod
    def nonempty_key(cls, value):
        key = value.get_secret_value().strip()
        if not key:
            raise ValueError('A nonempty API key is required')
        return SecretStr(key)


def planner_from_settings(settings):
    config = settings.runtime_config()
    return ModelPlanner(
        base_url=config['base_url'], model=config['model'], api_key=config['api_key'],
        timeout=config['request_timeout'], vision=config['vision'], json_mode=config['json_mode'],
    ) if config['api_key'] else None


def load_manager(settings=None):
    if settings is None:
        settings = SettingsStore(
            Path(os.environ.get('VGA_CONFIG', str(ROOT/'config.json'))),
            ROOT/'.secrets'/'api-key.dpapi',
        )
    data = Path(os.environ.get('VGA_DATA_DIR', str(ROOT/'data')))
    runtime = DockerRuntime(ROOT, image=os.environ.get('VGA_IMAGE', 'virtual-game-agent:local'))
    manager = SessionManager(MemoryStore(data/'memory.sqlite3'), runtime, planner_from_settings(settings))
    manager.settings = settings
    return manager


def create_app(manager=None, *, settings=None):
    if manager is None:
        manager = load_manager(settings=settings)
    # Injected managers retain their planner and never implicitly read real settings.
    if settings is None:
        settings = getattr(manager, 'settings', None)
    control_token = secrets.token_urlsafe(32)
    settings_lock = threading.RLock()
    runtime_status = {'checked_at':0, 'result':{'available':False, 'error':'Not checked'}}

    @asynccontextmanager
    async def lifespan(application):
        yield
        manager.shutdown()

    app = FastAPI(title='Game Desktop', lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.manager = manager
    app.state.settings = settings

    @app.middleware('http')
    async def local_control(request: Request, call_next):
        hostname = urlsplit('//'+request.headers.get('host', '')).hostname
        local = hostname in ('127.0.0.1', 'localhost', '::1', 'testserver')
        demo = hostname == 'host.docker.internal' and request.url.path.startswith('/demos/') and request.method in ('GET', 'HEAD')
        if not local and not demo:
            return JSONResponse({'detail': 'Local control host required'}, status_code=403)
        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            origin = request.headers.get('origin')
            expected_origin = request.url.scheme+'://'+request.headers.get('host', '')
            supplied = request.headers.get('x-control-token', '')
            if (origin and origin != expected_origin) or not secrets.compare_digest(supplied, control_token):
                return JSONResponse({'detail':'Same-origin control token required'}, status_code=403)
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        if request.url.path.startswith('/api/'):
            response.headers['Cache-Control'] = 'no-store'
        return response

    @app.exception_handler(KeyError)
    async def missing(request, exc):
        return JSONResponse({'detail':'Session not found'}, status_code=404)

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse({'detail':str(exc)}, status_code=409)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        if request.url.path == '/api/settings' or request.url.path.startswith('/api/settings/'):
            # Pydantic errors include raw input, including malformed or extra secrets.
            return JSONResponse({'detail': 'Invalid settings request'}, status_code=422)
        return await request_validation_exception_handler(request, exc)

    def require_settings():
        if settings is None:
            raise HTTPException(status_code=503, detail='Settings are unavailable')
        return settings

    def change_settings(operation):
        require_settings()
        # Keep persistence and planner publication in the same order for all writes.
        with settings_lock:
            try:
                public = operation()
            except ValueError:
                raise HTTPException(status_code=422, detail='Invalid settings request') from None
            except RuntimeError:
                raise HTTPException(status_code=500, detail='Unable to update settings') from None
            try:
                planner = planner_from_settings(settings)
            except Exception:
                # The saved values are authoritative. Never start with an older
                # planner if creating their replacement failed; active runs have
                # already captured their own planner.
                manager.update_planner(None)
                raise HTTPException(status_code=503, detail=(
                    'Settings were saved, but the model could not initialize. New starts are disabled.'
                )) from None
            manager.update_planner(planner)
            return public

    @app.get('/api/control')
    def control():
        return {'token': control_token}

    @app.get('/api/health')
    def health():
        if hasattr(manager.runtime, 'doctor') and time.monotonic() - runtime_status['checked_at'] > 15:
            runtime_status['result'] = manager.runtime.doctor()
            runtime_status['checked_at'] = time.monotonic()
        return {'ok':True, 'model_configured':bool(manager.planner),
                'model':getattr(manager.planner, 'model', 'test' if manager.planner else ''),
                'runtime':runtime_status['result']}

    @app.get('/api/diagnostics')
    def diagnostics():
        return manager.runtime.doctor()

    @app.get('/api/settings')
    def read_settings():
        return require_settings().public()

    @app.patch('/api/settings')
    def update_settings(values: dict):
        store = require_settings()

        def update():
            if any(store.public()['read_only'].get(field, False) for field in values):
                raise HTTPException(status_code=409, detail='Setting is controlled by the environment')
            return store.update(values)

        return change_settings(update)

    @app.put('/api/settings/api-key')
    def replace_api_key(request: ApiKeyCreate):
        store = require_settings()

        def replace():
            if store.public()['key_read_only']:
                raise HTTPException(status_code=409, detail='API key is controlled by the environment')
            return store.replace_api_key(request.api_key.get_secret_value())

        return change_settings(replace)

    @app.delete('/api/settings/api-key')
    def clear_api_key():
        store = require_settings()

        def clear():
            if store.public()['key_read_only']:
                raise HTTPException(status_code=409, detail='API key is controlled by the environment')
            return store.clear_api_key()

        return change_settings(clear)

    @app.get('/api/sessions')
    def sessions():
        manager.check_restored_desktops()
        return manager.list()

    @app.post('/api/sessions')
    def create(request: SessionCreate):
        if settings is not None and 'budget' not in request.model_fields_set:
            request = request.model_copy(update={
                'budget': RunBudget.model_validate(settings.public()['default_budget']),
            })
        return manager.create(request)

    @app.get('/api/sessions/{sid}')
    def session(sid: str):
        manager.check_restored_desktops(sid)
        return manager.get(sid)

    @app.get('/api/sessions/{sid}/learning')
    def learning_records(sid: str):
        with manager.lock:
            session = manager.get(sid, details=False)
            learning = manager.store.learning.list_session(sid)
            own = {row['id'] for row in learning['experiences']}
            shared = manager.store.learning.recall(
                sid, session['game_id'], session.get('learning_scope', ''), query=session['goal'], limit=8,
            )
            learning['experiences'] = [
                {**row, 'owned': row['session_id'] == sid}
                for row in [*learning['experiences'], *(row for row in shared if row['id'] not in own)]
            ]
            learning['learning_scope'] = session.get('learning_scope', '')
            return learning

    def owned_learning_transition(sid, transition_id):
        with manager.lock:
            manager.get(sid, details=False)
            transition = manager.store.learning.get_transition(sid, transition_id)
        if transition is None:
            raise HTTPException(404, 'Learning transition not found for this session')
        return transition

    @app.get('/api/sessions/{sid}/learning/transitions/{transition_id}')
    def learning_transition(sid: str, transition_id: int):
        transition = owned_learning_transition(sid, transition_id)
        for side in ('before', 'after'):
            transition['has_' + side + '_image'] = bool(transition.pop(side + '_png', b''))
        return transition

    @app.get('/api/sessions/{sid}/learning/transitions/{transition_id}/screenshots/{side}')
    def learning_screenshot(sid: str, transition_id: int, side: str):
        if side not in ('before', 'after'):
            raise HTTPException(404, 'Learning screenshot not found')
        transition = owned_learning_transition(sid, transition_id)
        image = transition.get(side + '_png')
        if not image:
            raise HTTPException(404, 'Learning screenshot not available')
        return Response(image, media_type='image/png')

    @app.delete('/api/sessions/{sid}/learning/experiences/{experience_id}', status_code=204)
    def revoke_experience(sid: str, experience_id: int):
        with manager.lock:
            manager.get(sid, details=False)
            revoked = manager.store.learning.revoke(sid, experience_id)
        if not revoked:
            raise HTTPException(404, 'Experience not found for this session')
        return Response(status_code=204)

    @app.get('/api/sessions/{sid}/messages')
    def messages(sid: str):
        return manager.messages(sid)

    @app.get('/api/sessions/{sid}/traces')
    def model_traces(sid: str):
        with manager.lock:
            manager.get(sid, details=False)
            return manager.store.list_model_traces(sid)

    def owned_model_trace(sid, trace_id):
        with manager.lock:
            manager.get(sid, details=False)
            trace = manager.store.get_model_trace(sid, trace_id)
        if trace is None:
            raise HTTPException(status_code=404, detail='Model trace not found for this session')
        return trace

    @app.get('/api/sessions/{sid}/traces/{trace_id}')
    def model_trace(sid: str, trace_id: int):
        trace = owned_model_trace(sid, trace_id)
        trace.pop('screenshot_png')
        for image in trace.get('request_images', []):
            image['url'] = f"/api/sessions/{sid}/traces/{trace_id}/images/{image['index']}"
        return trace

    @app.get('/api/sessions/{sid}/traces/{trace_id}/images/{image_index}')
    def model_trace_image(sid: str, trace_id: int, image_index: int):
        with manager.lock:
            manager.get(sid, details=False)
            image = manager.store.get_model_trace_image(sid, trace_id, image_index)
        if image is None:
            raise HTTPException(404, 'Model trace image not found for this session')
        return Response(image['image_bytes'], media_type=image['media_type'])

    @app.get('/api/sessions/{sid}/traces/{trace_id}/screenshot')
    def model_trace_screenshot(sid: str, trace_id: int):
        trace = owned_model_trace(sid, trace_id)
        return Response(trace['screenshot_png'], media_type='image/png')

    @app.post('/api/sessions/{sid}/messages')
    def add_message(sid: str, request: ConversationMessageCreate):
        return manager.add_message(sid, request.content)

    @app.patch('/api/sessions/{sid}/budget')
    def set_budget(sid: str, budget: RunBudget):
        return manager.set_budget(sid, budget)

    @app.get('/api/sessions/{sid}/screenshot')
    def screenshot(sid: str):
        return Response(manager.screenshot(sid), media_type='image/png')

    @app.post('/api/sessions/{sid}/start')
    def start(sid: str, budget: RunBudget | None = None):
        return manager.start(sid, budget)

    @app.post('/api/sessions/{sid}/pause')
    def pause(sid: str):
        return manager.pause(sid)

    @app.post('/api/sessions/{sid}/resume')
    def resume(sid: str):
        return manager.resume(sid)

    @app.post('/api/sessions/{sid}/stop')
    def stop(sid: str):
        return manager.stop(sid)

    @app.post('/api/sessions/{sid}/manual')
    def manual(sid: str):
        return manager.manual(sid)

    @app.post('/api/sessions/{sid}/actions')
    def actions(sid: str, batch: ManualActions):
        return manager.manual_actions(sid, batch.actions)

    @app.delete('/api/sessions/{sid}')
    def delete(sid: str):
        manager.delete(sid)
        return {'deleted':True}

    @app.get('/api/sessions/{sid}/memory')
    def memory(sid: str):
        with manager.lock:
            manager.get(sid, details=False)
            return manager.store.recall_session(sid, limit=100)

    @app.post('/api/sessions/{sid}/memory')
    def add_memory(sid: str, request: MemoryCreate):
        return {'id':manager.add_memory(sid, request.kind, request.content, 'user')}

    @app.patch('/api/sessions/{sid}/memory/{memory_id}')
    def update_memory(sid: str, memory_id: int, request: MemoryEdit):
        with manager.lock:
            manager.get(sid, details=False)
            memory = manager.store.update_session_memory(sid, memory_id, request.content)
        if memory is None:
            raise HTTPException(status_code=404, detail='Memory not found for this session')
        return memory

    @app.delete('/api/sessions/{sid}/memory/{memory_id}', status_code=204)
    def delete_memory(sid: str, memory_id: int):
        with manager.lock:
            manager.get(sid, details=False)
            deleted = manager.store.delete_session_memory(sid, memory_id)
        if not deleted:
            raise HTTPException(status_code=404, detail='Memory not found for this session')
        return Response(status_code=204)

    @app.api_route('/api/games/{gid}/memory', methods=['GET', 'POST'])
    @app.api_route('/api/games/{gid}/memory/{memory_id}', methods=['PATCH', 'DELETE'])
    def retired_game_memory(gid: str, memory_id: str | None = None):
        raise HTTPException(
            status_code=410,
            detail='URL-scoped game memory is retired. Use /api/sessions/{sid}/memory for the current conversation.',
        )

    @app.get('/')
    def index():
        return FileResponse(ASSETS/'static'/'index.html')

    app.mount('/static', StaticFiles(directory=ASSETS/'static'), name='static')
    app.mount('/demos', StaticFiles(directory=ASSETS/'demos', html=True), name='demos')
    return app


def main():
    import uvicorn
    uvicorn.run(create_app(), host='127.0.0.1', port=int(os.environ.get('VGA_PORT', '8777')), log_level='info')


if __name__ == '__main__':
    main()
