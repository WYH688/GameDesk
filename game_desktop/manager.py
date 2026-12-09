"""One serialized executor per desktop, with cancellable model decisions."""
from dataclasses import dataclass, field
from datetime import datetime, timezone
import threading
import time
import uuid
from urllib.parse import urlsplit, urlunsplit

from .desktop import DesktopClient
from .memory import game_key
from .planner import (
    CONVERSATION_LIMIT, PlannerError, bounded_conversation, fetch_rules, planning_episode_content, planning_history,
)
from .schemas import Action, ConversationMessageCreate, Decision, RunBudget, SessionCreate, validate_batch


_MODEL_RETRY_DELAYS = (1, 2, 4, 8)


class _PlanningInterrupted(Exception):
    """A prepared model request was cancelled before submission."""


def now():
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Entry:
    data: dict
    handle: dict | None = None
    desktop: object = None
    worker: threading.Thread | None = None
    generation: int = 0
    elapsed: float = 0
    running_since: float | None = None
    active_planner: object = field(default=None, repr=False)
    page_check_pending: bool = False
    page_recovery_target: str = ''
    deleting: bool = False
    actions_lock: threading.Lock = field(default_factory=threading.Lock)
    retry_cancel: threading.Event = field(default_factory=threading.Event, repr=False)


class SessionManager:
    def __init__(self, store, runtime, planner, *, desktop_factory=DesktopClient):
        self.store, self.runtime, self.planner = store, runtime, planner
        self.desktop_factory = desktop_factory
        self.lock = threading.RLock()
        self._entries = {}
        for saved in store.sessions():
            if not saved.get('memory_scope_initialized'):
                # URL archives cannot establish which conversation owned a row.
                # Mark even empty scopes once; events must never rebuild deleted rules.
                saved['memory_scope_initialized'] = True
                saved['memory_scope_notice'] = (
                    '旧版按网址保存的记忆已保留归档，无法确认所属对话。请为本游戏重新添加规则；仅用于当前对话的游戏。'
                    if store.has_legacy_memory(saved['game_id']) else ''
                )
            entry = Entry(saved, elapsed=float(saved.get('elapsed_seconds', 0)))
            self._entries[saved['id']] = entry
            self._restore(entry)

    def _restore(self, entry):
        previous_state = entry.data.get('state')
        entry.data.update(state='stopped', viewer_url='', error='Desktop is unavailable; create a new session to continue.')
        try:
            handle = self.runtime.recover(entry.data['id']) if hasattr(self.runtime, 'recover') else None
            if handle:
                entry.handle = handle
                if not handle.get('running', True):
                    raise ValueError('Saved desktop is stopped. Delete this session and create a new desktop.')
                entry.desktop = self.desktop_factory(handle)
                entry.desktop.release_all()
                state = previous_state if previous_state in ('ready', 'completed', 'waiting', 'stopped') else 'paused'
                if state == 'paused':
                    # Capture legacy run limits before the saved next-start budget can be edited.
                    entry.data.setdefault('active_budget', dict(entry.data['budget']))
                entry.data.update(state=state, viewer_url=handle['viewer_url'], error='')
                entry.page_check_pending = True
                self._event(entry, 'restored', {'state': state})
        except Exception as exc:
            entry.desktop = None
            entry.data.update(state='error', error=str(exc)[:1000])
            self._event(entry, 'restore_error', {'error': entry.data['error']})
        self._save(entry)

    def check_restored_desktops(self, sid=None):
        """Defer recovered-page I/O until an API request, after the server is listening."""
        with self.lock:
            entries = [self._entry(sid)] if sid is not None else list(self._entries.values())
            entries = [entry for entry in entries if entry.page_check_pending and not entry.deleting
                       and not (entry.worker and entry.worker.is_alive())]
        for entry in entries:
            with entry.actions_lock:
                with self.lock:
                    if (self._entries.get(entry.data['id']) is not entry or entry.deleting or not entry.page_check_pending
                            or (entry.worker and entry.worker.is_alive())):
                        continue
                    # One attempt per recovery. An explicit start can try again.
                    entry.page_check_pending = False
                try:
                    self._observe_desktop(entry)
                except Exception as exc:
                    with self.lock:
                        entry.data['error'] = ('Desktop page recovery failed: ' + str(exc))[:1000]
                        self._event(entry, 'desktop_page_restore_error', {'error': entry.data['error']})
                        self._save(entry)

    def _observe_desktop(self, entry, generation=None):
        """Caller holds actions_lock so blank-page recovery shares input serialization."""
        with self.lock:
            entry.page_check_pending = False
        observation = entry.desktop.observe()
        failed_recovery_page = (entry.page_recovery_target
                                and observation.get('url') == 'chrome-error://chromewebdata/')
        if observation.get('url') != 'about:blank' and not failed_recovery_page:
            entry.page_recovery_target = ''
            return observation
        with self.lock:
            if generation is not None and not self._current(entry, generation):
                return observation
        url = entry.page_recovery_target or self.desktop_url(entry.data['url'])
        entry.page_recovery_target = url
        entry.desktop.navigate(url)
        observation = entry.desktop.observe()
        if observation.get('url') in ('about:blank', 'chrome-error://chromewebdata/'):
            raise RuntimeError('Desktop did not open the saved game URL')
        entry.page_recovery_target = ''
        self._event(entry, 'desktop_page_restored', {'url': url})
        return observation

    def _entry(self, sid):
        if sid not in self._entries:
            raise KeyError('Session not found')
        return self._entries[sid]

    def _save(self, entry):
        entry.data['updated_at'] = now()
        entry.data['elapsed_seconds'] = round(self._elapsed(entry), 1)
        self.store.save_session(entry.data)

    @staticmethod
    def _elapsed(entry):
        return entry.elapsed + (time.monotonic() - entry.running_since if entry.running_since is not None else 0)

    @staticmethod
    def _finish_clock(entry):
        if entry.running_since is not None:
            entry.elapsed += time.monotonic() - entry.running_since
            entry.running_since = None

    def _event(self, entry, kind, payload):
        self.store.event(entry.data['id'], kind, payload)

    def _session_memories(self, sid, query='', limit=12):
        memories = self.store.recall_session(sid, query, limit)
        for memory in memories:
            if memory['kind'] == 'episode':
                memory['content'] = planning_episode_content(memory['content'])
        return memories

    def _assistant_message(self, entry, content, kind):
        self.store.add_conversation_message(
            entry.data['id'], 'assistant', content[:600], status='processed', metadata={'kind': kind},
        )

    def get(self, sid, details=True):
        with self.lock:
            e = self._entry(sid)
            data = dict(e.data)
            data['busy'] = bool(e.worker and e.worker.is_alive())
            data['elapsed_seconds'] = round(self._elapsed(e), 1)
        if details:
            data['memories'] = self._session_memories(sid, limit=30)
            data['events'] = self.store.events(sid, limit=80)
        return data

    def list(self):
        with self.lock:
            return [self.get(sid, False) for sid in reversed(self._entries)]

    def is_busy(self, sid):
        return self.get(sid, False)['busy']

    def create(self, request: SessionCreate):
        sid = uuid.uuid4().hex[:16]
        data = dict(id=sid, game_id=game_key(request.url), name=request.name or urlsplit(request.url).hostname,
                    url=request.url, goal=request.goal, state='creating', viewer_url='', error='', outcome='',
                    steps=0, calls=0, budget=request.budget.model_dump(), created_at=now(), updated_at=now(),
                    memory_scope_initialized=True, memory_scope_notice='')
        e = Entry(data)
        with self.lock:
            self._entries[sid] = e
            self._save(e)
            if request.rules_text:
                self.add_memory(sid, 'rules', request.rules_text, 'user')
            e.worker = threading.Thread(target=self._provision, args=(e, request), daemon=True)
            e.worker.start()
        return self.get(sid)

    @staticmethod
    def desktop_url(url):
        """Only loopback game URLs need the container's host gateway."""
        parts = urlsplit(url)
        if parts.hostname in ('127.0.0.1', 'localhost', '::1'):
            authority = 'host.docker.internal' + (':' + str(parts.port) if parts.port else '')
            return urlunsplit((parts.scheme, authority, parts.path, parts.query, parts.fragment))
        return url

    def _provision(self, e, request):
        handle = None
        try:
            handle = self.runtime.create(e.data['id'])
            desktop = self.desktop_factory(handle)
            with self.lock:
                if e.data['state'] != 'creating':
                    self.runtime.destroy(handle)
                    return
                e.handle, e.desktop = handle, desktop
            desktop.navigate(self.desktop_url(request.url))
            for url in request.rules_urls:
                try:
                    self.add_memory(e.data['id'], 'rules', fetch_rules(url)[:20000], url)
                    self._event(e, 'rules_read', {'source': url})
                except Exception as exc:
                    self._event(e, 'rules_error', {'source': url, 'error': str(exc)[:500]})
            with self.lock:
                e.data['viewer_url'] = handle['viewer_url']
                if e.data['state'] == 'creating':
                    e.data.update(state='ready')
                    self._event(e, 'ready', {'url': request.url})
                self._save(e)
        except Exception as exc:
            cleanup_error = None
            if handle:
                try:
                    self.runtime.destroy(handle)
                except Exception as destroy_error:
                    cleanup_error = str(destroy_error)[:500]
            with self.lock:
                e.handle = handle if cleanup_error else None
                e.desktop = None
                e.data.update(state='error', viewer_url='', error=str(exc)[:1000])
                self._event(e, 'error', {'error': e.data['error']})
                if cleanup_error:
                    self._event(e, 'cleanup_error', {'error': cleanup_error})
                self._save(e)

    def update_planner(self, planner):
        with self.lock:
            self.planner = planner

    def messages(self, sid):
        with self.lock:
            self._entry(sid)
            return self.store.conversation_messages(sid, limit=100)

    def add_message(self, sid, content):
        content = ConversationMessageCreate(content=content).content
        with self.lock:
            e = self._entry(sid)
            message = self.store.add_conversation_message(sid, 'user', content)
            self._dispatch_waiting(e)
            return message

    def _dispatch_waiting(self, e):
        """Called under the manager lock, after any prior worker released input."""
        if e.data['state'] != 'waiting' or (e.worker and e.worker.is_alive()):
            return
        try:
            self.start(e.data['id'])
        except ValueError as exc:
            # The message has already been saved; report configuration trouble
            # on the session without making submission appear to have failed.
            e.data['error'] = str(exc)[:1000]
            self._save(e)

    def add_memory(self, sid, kind, content, source='user'):
        with self.lock:
            e = self._entry(sid)
            memory_id = self.store.add_session_memory(sid, kind, content, source)
            if kind in ('rule', 'rules') and e.data.get('memory_scope_notice'):
                e.data.update(memory_scope_notice='', memory_scope_initialized=True)
                self._save(e)
            return memory_id

    def set_budget(self, sid, budget):
        budget = RunBudget.model_validate(budget)
        with self.lock:
            e = self._entry(sid)
            e.data['budget'] = budget.model_dump()
            self._save(e)
        return self.get(sid)

    def start(self, sid, budget=None, *, continuing=False):
        with self.lock:
            e = self._entry(sid)
            if e.deleting:
                raise ValueError('Desktop is being deleted')
            if e.worker and e.worker.is_alive():
                raise ValueError('A worker is still finishing; wait before starting again')
            if not e.desktop or e.data['state'] in ('creating', 'running'):
                raise ValueError('Desktop is not ready')
            if continuing and e.data['state'] not in ('paused', 'manual'):
                raise ValueError('Only paused or manual sessions can resume')
            # Pause/manual retain the same round. A recovered entry or one that
            # has never run captures the current planner on its first Resume.
            run_planner = e.active_planner if continuing and e.active_planner is not None else self.planner
            if run_planner is None:
                raise ValueError('Configure a model API key before starting')
            if budget is not None:
                e.data['budget'] = RunBudget.model_validate(budget).model_dump()
            if not continuing or budget is not None or 'active_budget' not in e.data:
                e.data['active_budget'] = dict(e.data['budget'])
            run_budget = RunBudget.model_validate(e.data['active_budget'])
            e.active_planner = run_planner
            if not continuing:
                e.data.update(steps=0, calls=0)
                e.elapsed = 0
            e.generation += 1
            generation = e.generation
            e.retry_cancel.clear()
            e.data.update(state='running', error='', outcome='')
            self._save(e)
            recent = self.store.conversation_messages(sid, limit=1)
            message_boundary = recent[-1]['id'] if recent else 0
            e.worker = threading.Thread(
                target=self._run, args=(e, generation, run_budget, run_planner, message_boundary), daemon=True,
            )
            e.worker.start()
        return self.get(sid)

    def resume(self, sid):
        return self.start(sid, continuing=True)

    def _current(self, e, generation):
        return e.generation == generation and e.data['state'] == 'running'

    def _plan_decision(self, e, generation, deadline, planner, observation, memories, history, messages):
        if callable(getattr(planner, 'decide_with_trace', None)):
            trace_session_id = e.data['id']

            def trace_started(model, endpoint, payload, screenshot_png):
                trace_id = self.store.add_model_trace(
                    trace_session_id, model, endpoint, payload, screenshot_png,
                )
                # Payload/trace preparation may take time. Check again at the
                # submission boundary so an intervening pause or expired budget
                # cancels this attempt without charging an unsent request.
                with self.lock:
                    current = self._current(e, generation)
                    if not current or time.monotonic() >= deadline:
                        e.data['calls'] -= 1
                        self._save(e)
                        reason = 'Run interrupted before submission' if not current else 'Run time budget expired before submission'
                        self.store.finish_model_trace(trace_session_id, trace_id, 'cancelled', error=reason)
                        raise _PlanningInterrupted()
                return trace_id

            def trace_finished(trace_id, status, http_status, response_body, error):
                self.store.finish_model_trace(
                    trace_session_id, trace_id, status, http_status, response_body, error,
                )

            decision = planner.decide_with_trace(
                observation, e.data['goal'], memories, history, messages=messages,
                trace_started=trace_started, trace_finished=trace_finished,
            )
        else:
            decision = planner.decide(observation, e.data['goal'], memories, history, messages=messages)
        return Decision.model_validate(decision)

    def _run(self, e, generation, budget, planner, message_boundary):
        started = time.monotonic()
        with self.lock:
            e.running_since = started
        deadline = started + max(0, budget.max_seconds - e.elapsed)
        outcome = ''
        last = None
        claimed = []
        requeue_error = ''
        max_retries = getattr(planner, 'max_retries', 0)
        try:
            while True:
                with self.lock:
                    if not self._current(e, generation):
                        return
                    if e.data['steps'] >= budget.max_steps or e.data['calls'] >= budget.max_calls or time.monotonic() >= deadline:
                        outcome = 'budget'
                        break
                with e.actions_lock:
                    observation = self._observe_desktop(e, generation)
                with self.lock:
                    if not self._current(e, generation):
                        return
                    if time.monotonic() >= deadline:
                        outcome = 'budget'
                        break
                    # Read recent context before claiming: a later arrival can only enter
                    # this cycle through the atomic claim, never a follow-up history read.
                    recent = self.store.conversation_messages(e.data['id'], limit=CONVERSATION_LIMIT)
                    claimed = self.store.claim_pending_messages(e.data['id'])
                    # Include omitted rows in the boundary too. Old/expired or
                    # oversized guidance must not create endless fresh budgets.
                    message_boundary = max([message_boundary, *(message['id'] for message in claimed)])
                    messages = bounded_conversation([
                        *(message for message in recent if message['status'] == 'processed'), *claimed,
                    ])
                    included_ids = {message['id'] for message in messages}
                    self.store.finish_messages(
                        [message['id'] for message in claimed if message['id'] not in included_ids], 'queued',
                    )
                    claimed = [message for message in claimed if message['id'] in included_ids]
                memories = self._session_memories(e.data['id'], e.data['goal'])
                history = planning_history(self.store.events(e.data['id'], limit=8))
                self._event(e, 'observation', {k: observation.get(k) for k in ('url', 'title', 'text')})
                decision = None
                for attempt in range(max_retries + 1):
                    with self.lock:
                        if not self._current(e, generation):
                            return
                        if e.data['calls'] >= budget.max_calls or time.monotonic() >= deadline:
                            outcome = 'budget'
                            break
                        # The planner sends one request per attempt. Retries use
                        # the same captured context and never execute actions.
                        e.data['calls'] += 1
                        self._save(e)
                    try:
                        decision = self._plan_decision(
                            e, generation, deadline, planner, observation, memories, history, messages,
                        )
                        break
                    except _PlanningInterrupted:
                        with self.lock:
                            if not self._current(e, generation):
                                return
                            outcome = 'budget'
                            break
                    except PlannerError as exc:
                        with self.lock:
                            if not self._current(e, generation):
                                return
                            if not exc.retryable or attempt >= max_retries:
                                raise
                            if e.data['calls'] >= budget.max_calls or time.monotonic() >= deadline:
                                outcome = 'budget'
                                break
                            delay = min(_MODEL_RETRY_DELAYS[min(attempt, len(_MODEL_RETRY_DELAYS) - 1)],
                                        max(0, deadline - time.monotonic()))
                            self._event(e, 'model_retry', {
                                'retry': attempt + 1, 'max_retries': max_retries,
                                'delay_seconds': delay, 'error': str(exc)[:1000],
                            })
                            self._assistant_message(
                                e, f'模型请求失败，将重试 {attempt + 1}/{max_retries}（等待 {delay:g} 秒）。', 'progress',
                            )
                        # Pause/stop/manual/shutdown wake this wait immediately.
                        e.retry_cancel.wait(delay)
                if decision is None:
                    break
                with e.actions_lock:
                    with self.lock:
                        if not self._current(e, generation):
                            self._event(e, 'discarded', {'reason': 'Paused or stopped while model was pending'})
                            return
                        if time.monotonic() >= deadline:
                            self._event(e, 'discarded', {'reason': 'Run time budget expired'})
                            outcome = 'budget'
                            break
                        self._event(e, 'decision', decision.model_dump())
                        # This validated decision has accepted its guidance. Consume it
                        # before effects begin so a later pause cannot replay it.
                        self.store.finish_messages([message['id'] for message in claimed], 'processed')
                        claimed = []
                        progress = decision.thought.strip() or f"Planning step {e.data['steps'] + 1}."
                        self._assistant_message(e, progress, 'progress')
                    # Pause invalidates generation first, then waits for this executor to release.
                    if decision.actions:
                        e.desktop.actions(decision.actions)
                    if decision.rules:
                        self.add_memory(e.data['id'], 'rules', decision.rules, observation.get('url', 'screen'))
                    if decision.memory:
                        self.store.add_session_memory(e.data['id'], 'strategy', decision.memory, 'model:session:' + e.data['id'])
                    with self.lock:
                        if not self._current(e, generation):
                            self._event(e, 'discarded', {'reason': 'Paused or stopped while actions were pending'})
                            return
                        if time.monotonic() >= deadline:
                            self._event(e, 'discarded', {'reason': 'Run time budget expired'})
                            outcome = 'budget'
                            break
                        e.data['steps'] += 1
                        self._save(e)
                        last = decision
                if decision.outcome != 'continue':
                    outcome = decision.outcome
                    break
                if not decision.actions:
                    time.sleep(0.15)
            with self.lock:
                if self._current(e, generation):
                    summary = f"Goal: {e.data['goal']}. Result: {outcome}; steps={e.data['steps']}; calls={e.data['calls']}."
                    self.store.add_session_episode(e.data['id'], e.data['game_id'], summary, outcome)
                    e.data.update(state='waiting', outcome=outcome)
                    self._event(e, 'completed', {'outcome': outcome, 'summary': summary})
                    result = 'Run budget reached.' if outcome == 'budget' else f'Run finished: {outcome}.'
                    self._assistant_message(e, result + f" Steps: {e.data['steps']}; model calls: {e.data['calls']}.", 'result')
                    self._save(e)
        except Exception as exc:
            requeue_error = 'The decision could not be completed. Guidance is queued for retry.'
            with self.lock:
                if self._current(e, generation):
                    e.data.update(state='error', error=str(exc)[:1000], outcome='error')
                    self._event(e, 'error', {'error': e.data['error']})
                    self.store.add_session_episode(e.data['id'], e.data['game_id'], 'Run error: ' + e.data['error'], 'error')
                    self._assistant_message(e, 'The run stopped because a decision could not be completed. Review the event log for details.', 'error')
                    self._save(e)
        finally:
            try:
                self.store.finish_messages([message['id'] for message in claimed], 'queued', error=requeue_error)
            finally:
                try:
                    with self.lock:
                        self._finish_clock(e)
                        self._save(e)
                finally:
                    try:
                        self._release(e)
                    finally:
                        with self.lock:
                            if e.worker is threading.current_thread():
                                e.worker = None
                                if (e.generation == generation and e.data['state'] == 'waiting'
                                        and self.store.has_queued_user_messages(e.data['id'], after_id=message_boundary)):
                                    self._dispatch_waiting(e)

    def _release(self, e):
        if e.desktop:
            with e.actions_lock:
                try:
                    e.desktop.release_all()
                except Exception as exc:
                    self._event(e, 'release_error', {'error': str(exc)[:300]})

    def _interrupt(self, sid, state, *, preserve_waiting=False):
        with self.lock:
            e = self._entry(sid)
            if e.deleting:
                raise ValueError('Desktop is being deleted')
            if preserve_waiting and e.data['state'] == 'waiting':
                state = 'waiting'
            if state in ('paused', 'manual') and not e.desktop:
                raise ValueError('Desktop is not ready')
            e.generation += 1
            e.retry_cancel.set()
            self._finish_clock(e)
            e.data['state'] = state
            self._event(e, state, {})
            self._save(e)
        self._release(e)
        return self.get(sid)

    def pause(self, sid):
        return self._interrupt(sid, 'paused')

    def manual(self, sid):
        return self._interrupt(sid, 'manual')

    def stop(self, sid):
        return self._interrupt(sid, 'stopped')

    def manual_actions(self, sid, actions):
        actions = validate_batch([Action.model_validate(a) for a in actions])
        with self.lock:
            e = self._entry(sid)
            if e.data['state'] != 'manual' or (e.worker and e.worker.is_alive()):
                raise ValueError('Take manual control and wait for the pending worker to finish')
        with e.actions_lock:
            with self.lock:
                if self._entries.get(sid) is not e or e.deleting:
                    raise ValueError('Desktop is unavailable or being deleted')
                if e.data['state'] != 'manual':
                    raise ValueError('Manual control ended')
            e.desktop.actions(actions)
            self._event(e, 'manual_actions', [a.model_dump() for a in actions])
        return self.get(sid)

    def screenshot(self, sid):
        with self.lock:
            e = self._entry(sid)
            if not e.desktop:
                raise ValueError('Desktop is not ready')
        return e.desktop.screenshot()

    def delete(self, sid):
        self.stop(sid)
        with self.lock:
            e = self._entry(sid)
        with e.actions_lock:
            with self.lock:
                if self._entries.get(sid) is not e:
                    raise KeyError('Session not found')
                if e.worker and e.worker.is_alive():
                    raise ValueError('Worker is finishing; delete again shortly')
                e.deleting = True
            try:
                if e.handle:
                    self.runtime.destroy(e.handle)
                with self.lock:
                    self.store.delete_session(sid)
                    del self._entries[sid]
            finally:
                with self.lock:
                    e.deleting = False

    def shutdown(self):
        # Retain desktops and waiting state for recovery. Invalidate each worker
        # before releasing input so a finalizer cannot dispatch queued guidance.
        for sid in list(self._entries):
            self._interrupt(sid, 'stopped', preserve_waiting=True)
