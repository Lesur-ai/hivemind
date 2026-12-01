"""Rotation test helpers and their host-factor waits (ledger rotation cases removed by #1731)."""

import functools
import json
import os
from dataclasses import replace
from pathlib import Path
import pytest


def uid(n):
    return f"00000000-0000-4000-8000-{n:012x}"


HOST_FACTOR_ENV = 'HIVEMIND_TEST_HOST_FACTOR'
HOST_FACTOR_MAX = 10


def parse_host_factor(raw):
    """Slow-host multiplier for test liveness bounds; invalid input fails the test."""
    if raw is None:
        return 1.0
    try:
        factor = float(raw)
    except ValueError:
        factor = None
    if factor is None or not 1 <= factor <= HOST_FACTOR_MAX:  # Also rejects nan/inf.
        pytest.fail(f'{HOST_FACTOR_ENV}={raw!r} must be a number in [1, {HOST_FACTOR_MAX}]',
                    pytrace=False)
    return factor


@functools.cache
def host_factor():
    return parse_host_factor(os.environ.get(HOST_FACTOR_ENV))


def host_scaled(seconds, factor=None):
    """Scale a test wait only; never a product bound. Factor 1 keeps exact ints."""
    value = seconds * (host_factor() if factor is None else factor)
    return int(value) if value == int(value) else value


class RotationWaits:
    """Finite test budgets; phase witnesses read real receipts outside the lane."""

    def __init__(self, runtime, parent, monkeypatch, life):
        import asyncio
        from coverage import Coverage
        self.runtime, self.parent = runtime, parent
        self.instrumented = Coverage.current() is not None
        self.host_factor = host_factor()
        self.stage_seconds = host_scaled(60 if self.instrumented else 10, self.host_factor)
        self.total_seconds = host_scaled(90 if self.instrumented else 30, self.host_factor)
        self.deadline = asyncio.get_running_loop().time() + self.total_seconds
        self.cleanup_deadline = None
        self.in_scenario = False
        self.lifes = []
        self.bind_life(monkeypatch, life)

    def diagnostic(self, stage):
        runtime = self.runtime
        try:
            current = runtime.control._state()[1]
            phases = [(r.phase, r.outcome) for r in current.operation_receipts
                      if r.parent_request_id == self.parent]
            fences = sorted(f.status for f in current.commit_fences)
            tickets = sorted(t.status for t in runtime.control._tickets(current).values())
        except Exception:
            phases, fences, tickets = 'unreadable', 'unreadable', 'unreadable'
        owned = runtime.native.tasks.get(self.parent)
        try:
            owners = self.lifespan_owners()
        except Exception:
            owners = 'unavailable'  # Observer failure must not mask the failure.
        return (f'rotation stage={stage} coverage={self.instrumented} {self.caps()} '
                f'phases={phases} fences={fences} tickets={tickets} '
                f'lane={runtime.control.lane.state} owned_done={owned is None or owned[1].done()} '
                f'lifespan_owners={owners}')

    def caps(self):
        scaled = '' if self.host_factor == 1 else f' host_factor={self.host_factor:g}'
        return f'body_cap={self.total_seconds}s stage_cap={self.stage_seconds}s{scaled}'

    def lifespan_owners(self):
        """Failure-only observation; absent handles do not certify drainage."""
        import asyncio
        from pathlib import Path
        from live_mem.core.auth_runtime import get_auth_runtime
        rows = []
        def record(role, task, parent=None):
            if task is None:
                return
            coro = task.get_coro()
            frame = getattr(coro, 'cr_frame', None)
            source = (f'{Path(frame.f_code.co_filename).name}:{frame.f_lineno}'
                      if frame is not None else 'terminal')
            rows.append((role, parent, getattr(coro, '__qualname__', type(coro).__name__),
                         source, task.done(), task.cancelled()))
        for index, life in enumerate(self.lifes):
            main = getattr(life, 'main_task', None)
            coro = getattr(life, 'main_coroutine', None)
            if main is None and coro is not None:
                matches = [task for task in asyncio.all_tasks() if task.get_coro() is coro]
                main = matches[0] if len(matches) == 1 else None
            if main is not None:
                record(f'life{index}.main', main)
            else:
                rows.append((f'life{index}.main', None,
                             'unknown' if coro is not None else 'not-acquired',
                             'unknown', None, None))
        def runtime_owners(prefix, runtime):
            rows.append((f'{prefix}.auth.state', None, runtime.state, 'metadata', None, None))
            record(f'{prefix}.auth.close', runtime._close_task)
            for parent, (_, task) in runtime.native.tasks.items():
                record(f'{prefix}.auth.native', task, parent)
            for parent, (_, task) in runtime.executor.tasks.items():
                record(f'{prefix}.auth.executor', task, parent)
            for attempt in runtime.owner._attempts.values():
                record(f'{prefix}.auth.attempt', attempt.task)
            record(f'{prefix}.auth.lane', runtime.control.lane._runner)
            for role, tasks in [('auth.read', runtime._authentication_tasks),
                                ('auth.short', runtime.short.tasks),
                                ('auth.mid', runtime.mid.tasks),
                                ('auth.history', runtime.history.tasks),
                                ('auth.history.store', runtime.history.store.tasks)]:
                for task in tuple(tasks):
                    record(f'{prefix}.{role}', task)
        current = get_auth_runtime()
        if current is not None:
            runtime_owners('current', current)
        else:
            rows.append(('current.auth.state', None, 'not-observed', 'unknown', None, None))
        if self.runtime is not current:
            runtime_owners('initial', self.runtime)
        return rows

    def remaining(self):
        import asyncio
        deadline = self.deadline if self.in_scenario else (self.cleanup_deadline or self.deadline)
        return min(self.stage_seconds, max(0, deadline - asyncio.get_running_loop().time()))

    async def wait(self, awaitable, stage, *, shield=False):
        import asyncio
        started = asyncio.get_running_loop().time()
        budget = asyncio.timeout(self.remaining())
        try:
            async with budget:
                result = await (asyncio.shield(awaitable) if shield else awaitable)
        except TimeoutError:
            if not budget.expired():
                raise
            pytest.fail(self.diagnostic(stage), pytrace=False)
        print(f'rotation stage={stage} coverage={self.instrumented} {self.caps()} '
              f'elapsed={asyncio.get_running_loop().time()-started:.3f}s')
        return result

    async def signal(self, event, stage, task=None):
        import asyncio
        async def observe():
            while not event.is_set():
                if task is not None and task.done():
                    self.completed_without_signal(task, stage)
                await asyncio.sleep(.01)
        await self.wait(observe(), stage)

    async def phase(self, phase, task):
        import asyncio
        async def observe():
            while True:
                rows = [r for r in self.runtime.control._state()[1].operation_receipts
                        if r.parent_request_id == self.parent and r.phase == phase]
                if rows:
                    assert len(rows) == 1 and rows[0].outcome == 'committed'
                    return
                if task.done():
                    self.completed_without_signal(task, phase)
                await asyncio.sleep(.01)
        await self.wait(observe(), phase)

    def completed_without_signal(self, task, stage):
        result = task.result()  # Preserve the original exception and traceback.
        status = getattr(result, 'status_code', None)
        pytest.fail(self.diagnostic(stage + f' missing after task completion status={status}'),
                    pytrace=False)

    def begin_cleanup(self):
        import asyncio
        if self.cleanup_deadline is None:
            self.cleanup_deadline = asyncio.get_running_loop().time() + self.stage_seconds

    def scenario(self):
        import asyncio
        from contextlib import asynccontextmanager
        @asynccontextmanager
        async def bounded():
            self.in_scenario = True
            budget = asyncio.timeout_at(self.deadline)
            try:
                async with budget:
                    yield
            except TimeoutError:
                if not budget.expired():
                    raise
                pytest.fail(self.diagnostic('scenario deadline'), pytrace=False)
            finally:
                self.in_scenario = False
                self.begin_cleanup()
        return bounded()

    def bind_life(self, monkeypatch, life):
        import asyncio
        import sys
        shutdown = life.shutdown
        self.lifes.append(life)
        async def bounded_shutdown():
            primary = sys.exception()
            previous = None
            if primary is not None:
                previous = primary.__cause__
                if previous is None and not primary.__suppress_context__:
                    previous = primary.__context__
            if not self.in_scenario:
                self.begin_cleanup()
            try:
                return await self.wait(shutdown(), 'lifespan shutdown', shield=True)
            except BaseException as secondary:
                if primary is not None and primary is not secondary:
                    if isinstance(secondary, asyncio.CancelledError):
                        raise secondary from primary
                    try:
                        primary.add_note(self.diagnostic('lifespan shutdown'))
                    except Exception:
                        primary.add_note('rotation cleanup diagnostic unavailable')
                    if previous is not None and previous is not secondary:
                        raise primary from BaseExceptionGroup(
                            'rotation primary and cleanup failures', [previous, secondary])
                    raise primary from secondary
                raise
        monkeypatch.setattr(life, 'shutdown', bounded_shutdown)

    async def cleanup(self, *tasks):
        import asyncio
        self.begin_cleanup()
        owned = self.runtime.native.tasks.get(self.parent)
        pending = set(t for t in tasks if t is not None)
        if owned is not None:
            pending.add(owned[1])
        if pending:
            _, unfinished = await asyncio.wait(pending, timeout=self.remaining())
            for task in pending - unfinished:
                if not task.cancelled():
                    task.exception()
            if unfinished:
                pytest.fail(self.diagnostic('cleanup pending owned work'), pytrace=False)


async def short(client, bearer, content, *, allow_fenced=False):
    from tests.test_auth_native_vertical import response_message
    headers = {'Authorization':'Bearer '+bearer,'Accept':'application/json, text/event-stream'}
    init = await client.post('/mcp',headers=headers,json={'jsonrpc':'2.0','id':1,'method':'initialize','params':{
        'protocolVersion':'2025-06-18','capabilities':{},'clientInfo':{'name':'native-rotation','version':'1'}}})
    assert init.status_code == 200, init.text
    headers['Mcp-Session-Id'] = init.headers['mcp-session-id']
    await client.post('/mcp',headers=headers,json={'jsonrpc':'2.0','method':'notifications/initialized'})
    try:
        response = await client.post('/mcp',headers=headers,json={'jsonrpc':'2.0','id':2,'method':'tools/call',
            'params':{'name':'short_note','arguments':{'space_id':'ordinary','category':'observation','content':content}}})
        assert response.status_code == 200, response.text
        result=json.loads(response_message(response)['result']['content'][0]['text'])
        if allow_fenced and result == {'status':'error','message':'control_authority'}:
            return result
        assert result['status']=='created' and result['space_id']=='ordinary' and result['filename'].endswith('.md'), result
        return result
    finally:
        await client.delete('/mcp',headers=headers)


    # This is a validated prepared authority snapshot, not a claimed committed
    # membership/project mutation through a product route.


def _diagnostic_runtime(reads, parent, *, native_tasks=None):
    """Small diagnostic context; no auth policy, storage or real product work."""
    from types import SimpleNamespace as NS
    state = NS(operation_receipts=(NS(parent_request_id=parent, phase='deny', outcome='committed'),),
               commit_fences=(NS(status='revoking'),))
    def current():
        reads['state'] += 1
        return b'', state
    def tickets(_state):
        reads['tickets'] += 1
        return {'fixture-ticket': NS(status='pending')}
    return NS(state='draining', control=NS(_state=current, _tickets=tickets,
               lane=NS(state='ready', _runner=None)), native=NS(tasks=native_tasks or {}),
              executor=NS(tasks={}), owner=NS(_attempts={}), _close_task=None,
              _authentication_tasks=set(), short=NS(tasks=set()), mid=NS(tasks=set()),
              history=NS(tasks=set(), store=NS(tasks=set())))


def _observe_diagnostic_main(monkeypatch, life):
    """Retain only the fake ASGI's exact task; no lifecycle action is changed."""
    import asyncio
    from types import SimpleNamespace
    observed = SimpleNamespace(task=None)
    delegated = life.main
    def main():
        coro = delegated()
        def capture():
            matches = [task for task in asyncio.all_tasks() if task.get_coro() is coro]
            assert len(matches) == 1
            observed.task = matches[0]
        asyncio.get_running_loop().call_soon(capture)
        return coro
    monkeypatch.setattr(life, 'main', main)
    return observed


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['success', 'failure', 'failure-observer-unavailable'])
async def test_rotation_wait_logging_reads_state_only_on_failure(monkeypatch, capsys, outcome):
    import asyncio
    from types import SimpleNamespace
    from live_mem.core import auth_runtime
    from tests.test_asgi_lifespan_integration import _lifespan, _inner_app

    reads = {'state': 0, 'tickets': 0}
    parent = uid(39991)
    runtime = _diagnostic_runtime(reads, parent)
    owner_release = asyncio.Event()
    owned = observed = None
    waits = initial_stage = None
    async def shutdown():
        return None
    life = SimpleNamespace(shutdown=shutdown)
    async def native_owned_probe():
        private_local = 'fixture-local-must-not-appear-in-diagnostic'
        await owner_release.wait()
        return private_local
    try:
        if outcome != 'success':
            owned = asyncio.create_task(native_owned_probe())
            current = _diagnostic_runtime({'state': 0, 'tickets': 0}, parent,
                                          native_tasks={parent: (None, owned)})
            monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: current)
            life = _lifespan(_inner_app())
            observed = _observe_diagnostic_main(monkeypatch, life)
            await life.startup()
            if outcome == 'failure-observer-unavailable':
                def unavailable():
                    raise RuntimeError('observer-private-error-must-not-appear')
                monkeypatch.setattr(auth_runtime, 'get_auth_runtime', unavailable)
        else:
            def unexpected_current_read():
                pytest.fail('successful logging read current runtime', pytrace=False)
            monkeypatch.setattr(auth_runtime, 'get_auth_runtime', unexpected_current_read)
        waits = RotationWaits(runtime, parent, monkeypatch, life)
        assert (waits.stage_seconds, waits.total_seconds) == tuple(
            map(host_scaled, (60, 90) if waits.instrumented else (10, 30)))
        initial_stage = waits.stage_seconds
        original_deadline = waits.deadline
        if outcome == 'success':
            expected = object()
            async def complete():
                return expected
            assert await waits.wait(complete(), 'fixture success') is expected
            # The old log called diagnostic(), which reads both registry and
            # tickets even though the successful operation needs neither.
            assert reads == {'state': 0, 'tickets': 0}
            output = capsys.readouterr().out
            assert 'stage=fixture success' in output and 'elapsed=' in output
            assert f'body_cap={waits.total_seconds}s' in output
            assert f'stage_cap={waits.stage_seconds}s' in output
            assert 'phases=' not in output and 'lifespan_owners=' not in output
        else:
            waits.stage_seconds = .01  # This timeout is a unit probe only.
            with pytest.raises(pytest.fail.Exception) as caught:
                await waits.wait(asyncio.Event().wait(), 'fixture failure')
            detail = str(caught.value)
            assert reads == {'state': 1, 'tickets': 1}
            assert 'stage=fixture failure' in detail
            assert "phases=[('deny', 'committed')]" in detail
            assert "fences=['revoking']" in detail and "tickets=['pending']" in detail
            if outcome == 'failure-observer-unavailable':
                assert 'lifespan_owners=unavailable' in detail
                assert 'observer-private-error-must-not-appear' not in detail
            else:
                assert 'current.auth.native' in detail and 'native_owned_probe' in detail
                assert 'test_auth_native_rotation.py:' in detail
                assert 'life0.main' in detail and not owned.done()
            assert 'fixture-local-must-not-appear-in-diagnostic' not in detail
            assert observed.task is getattr(life, 'main_task', None)
        assert waits.deadline == original_deadline
    finally:
        owner_release.set()
        if waits is not None:
            waits.stage_seconds = initial_stage  # Only the timeout probe was short.
        if observed is not None:
            await life.shutdown()
        tasks = [task for task in (owned, observed.task if observed else None) if task is not None]
        if tasks:
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 1)
            assert all(task.done() for task in tasks)


@pytest.mark.parametrize('raw, expected', [(None, 1.0), ('1', 1.0), (' 4 ', 4.0),
                                          ('1.5', 1.5), ('10', 10.0)])
def test_host_factor_accepts_bounded_multipliers(raw, expected):
    assert parse_host_factor(raw) == expected


@pytest.mark.parametrize('raw', ['', ' ', 'four', '4s', '0', '0.99', '-2', 'nan', 'inf',
                                 '10.01'])
def test_host_factor_refuses_invalid_value_as_test_failure(raw):
    with pytest.raises(pytest.fail.Exception) as caught:
        parse_host_factor(raw)
    assert str(caught.value) == f'{HOST_FACTOR_ENV}={raw!r} must be a number in [1, 10]'


def test_host_factor_reads_environment_once(monkeypatch):
    host_factor.cache_clear()
    try:
        monkeypatch.setenv(HOST_FACTOR_ENV, '2')
        assert host_factor() == 2.0
        monkeypatch.setenv(HOST_FACTOR_ENV, '3')
        assert host_factor() == 2.0
        monkeypatch.setenv(HOST_FACTOR_ENV, '0')
        assert host_factor() == 2.0
    finally:
        host_factor.cache_clear()  # Later callers read the real environment.


def test_host_scaled_keeps_unit_bounds_exact():
    assert [(host_scaled(s, 1.0), type(host_scaled(s, 1.0))) for s in (2, 3, 10)] == [
        (2, int), (3, int), (10, int)]
    assert (host_scaled(10, 4.0), host_scaled(3, 1.5), host_scaled(.04, 1.0)) == (40, 4.5, .04)


@pytest.mark.asyncio
@pytest.mark.parametrize('factor', [1.0, 2.0])
async def test_rotation_waits_scale_only_time_bounds_by_host_factor(monkeypatch, capsys,
                                                                   factor):
    import asyncio
    import sys
    from types import SimpleNamespace
    monkeypatch.setattr(sys.modules[__name__], 'host_factor', lambda: factor)
    reads = {'state': 0, 'tickets': 0}
    parent = uid(39993)
    runtime = _diagnostic_runtime(reads, parent)
    async def shutdown():
        return None
    loop = asyncio.get_running_loop()
    started = loop.time()
    waits = RotationWaits(runtime, parent, monkeypatch, SimpleNamespace(shutdown=shutdown))
    created = loop.time()
    stage, body = (60, 90) if waits.instrumented else (10, 30)
    if factor == 1:
        caps = f'body_cap={body}s stage_cap={stage}s'  # Unchanged pre-#1062 format.
        expected = (stage, body)
    else:
        caps = f'body_cap={body * 2}s stage_cap={stage * 2}s host_factor=2'
        expected = (stage * 2, body * 2)
    assert (waits.stage_seconds, waits.total_seconds) == expected
    assert all(type(value) is int for value in expected + (waits.stage_seconds,
                                                           waits.total_seconds))
    assert started + expected[1] <= waits.deadline <= created + expected[1]
    assert waits.remaining() == expected[0]
    async def complete():
        return 'done'
    assert await waits.wait(complete(), 'fixture scaled') == 'done'
    assert capsys.readouterr().out.startswith(
        f'rotation stage=fixture scaled coverage={waits.instrumented} {caps} elapsed=')
    assert reads == {'state': 0, 'tickets': 0}
    detail = waits.diagnostic('fixture scaled failure')
    assert detail.startswith(f'rotation stage=fixture scaled failure '
                             f'coverage={waits.instrumented} {caps} '
                             "phases=[('deny', 'committed')] fences=['revoking'] "
                             "tickets=['pending'] lane=ready ")
    before = loop.time()
    waits.begin_cleanup()
    assert before + expected[0] <= waits.cleanup_deadline <= loop.time() + expected[0]


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['value-error', 'cancelled', 'prior-cause',
                                 'prior-context', 'suppressed-context',
                                 'cancel-during-cleanup'])
async def test_rotation_shutdown_preserves_primary_and_cleanup_cause(monkeypatch, kind):
    import asyncio
    import traceback
    from types import SimpleNamespace
    from live_mem.core import auth_runtime

    runtime = _diagnostic_runtime({'state': 0, 'tickets': 0}, uid(39992))
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: runtime)
    secondary = RuntimeError('fixture cleanup failure')
    prior = OSError('fixture visible predecessor')
    hidden = OSError('fixture-hidden-context-must-stay-hidden')
    shutdown_entered, shutdown_release = asyncio.Event(), asyncio.Event()
    shutdown_tasks = []
    async def shutdown():
        shutdown_tasks.append(asyncio.current_task())
        if kind == 'cancel-during-cleanup':
            shutdown_entered.set()
            await shutdown_release.wait()
            return
        raise secondary
    life = SimpleNamespace(shutdown=shutdown)
    waits = RotationWaits(runtime, uid(39992), monkeypatch, life)
    assert (waits.stage_seconds, waits.total_seconds) == tuple(
        map(host_scaled, (60, 90) if waits.instrumented else (10, 30)))
    original_deadline = waits.deadline
    entered, block = asyncio.Event(), asyncio.Event()
    originals = []
    async def run():
        try:
            if kind == 'value-error':
                raise ValueError('fixture primary failure')
            if kind == 'prior-cause':
                try:
                    raise hidden
                except OSError:
                    raise ValueError('fixture primary failure') from prior
            if kind == 'prior-context':
                try:
                    raise prior
                except OSError:
                    raise ValueError('fixture primary failure')
            if kind == 'suppressed-context':
                try:
                    raise hidden
                except OSError:
                    raise ValueError('fixture primary failure') from None
            if kind == 'cancel-during-cleanup':
                raise ValueError('fixture primary failure') from prior
            entered.set()
            await block.wait()
        except BaseException as primary:
            originals.append(primary)
            raise
        finally:
            # Existing lifecycle tests and restart call this public interface
            # while their original failure remains active in finally/except.
            await life.shutdown()
    caller = asyncio.create_task(run())
    try:
        if kind == 'cancelled':
            await asyncio.wait_for(entered.wait(), 1)
            caller.cancel()  # Only this witness's caller, never durable work.
        elif kind == 'cancel-during-cleanup':
            await asyncio.wait_for(shutdown_entered.wait(), 1)
            caller.cancel('fixture cancellation during cleanup')
        is_cancelled = kind in ('cancelled', 'cancel-during-cleanup')
        expected = asyncio.CancelledError if is_cancelled else ValueError
        with pytest.raises(expected) as caught:
            await caller
        if kind == 'cancel-during-cleanup':
            assert caught.value.args == ('fixture cancellation during cleanup',)
            assert caught.value.__cause__ is originals[0]
            assert originals[0].__cause__ is prior
            assert caller.cancelling() == 1
            assert len(shutdown_tasks) == 1 and not shutdown_tasks[0].done()
            assert not shutdown_tasks[0].cancelled()
        else:
            assert caught.value is originals[0]
            if kind in ('prior-cause', 'prior-context'):
                assert isinstance(caught.value.__cause__, BaseExceptionGroup)
                assert caught.value.__cause__.exceptions == (prior, secondary)
            else:
                assert caught.value.__cause__ is secondary
            notes = '\n'.join(caught.value.__notes__)
            assert 'lifespan shutdown' in notes and 'current.auth.state' in notes
            if kind in ('prior-cause', 'suppressed-context'):
                rendered = ''.join(traceback.format_exception(caught.value))
                assert 'fixture-hidden-context-must-stay-hidden' not in rendered
                assert 'fixture-hidden-context-must-stay-hidden' not in notes
        assert caller.done() and caller.cancelled() == is_cancelled
        assert waits.deadline == original_deadline
    finally:
        block.set()
        shutdown_release.set()
        if not caller.done():
            caller.cancel()
        await asyncio.wait_for(asyncio.gather(caller, *shutdown_tasks,
                                             return_exceptions=True), 1)
        assert all(task.done() for task in shutdown_tasks)
