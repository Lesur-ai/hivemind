"""OP3 oracles: the background LONG and lane producers over the real OP1 store.

Search/reuse decisions: PLAN-1489. `document_counts` stays covered by
test_long_status.py; these cases only own what a *background* producer adds:
packed observations, generation/incarnation fences, restart staleness and the
non-disclosure of queue outcomes. Every scenario runs over an S3-shaped
in-memory object store and the real SQLite object store (no Mesh claim).
"""
import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from hivemind_storage.operational import CatalogRecord, Freshness, Observation, SourceBinding
from hivemind_storage.sqlite import ConditionFailed
from live_mem.core import consolidation_queue, graph_bridge
from live_mem.core import operational_observers as obs
from live_mem.core.consolidation_queue import ConsolidationQueueService
from live_mem.core.graph_bridge import GraphBridgeService, LongReading
from live_mem.core.operational import OperationalRuntime, initialize
from live_mem.core.storage import SQLiteStorageService
from tests.fakes import FakeGraphTransport, validate_fake_graph_url
from tests.test_core_catalog import catalog, finish, seed  # noqa: F401  (real OP2 fixture)
from tests.test_consolidation_queue import FakeConsolidator, _OutcomeConsolidator, _terminal_status
from tests.test_long_status import FakeStorage
from tests.test_sqlite_storage_integration import settings

URL = 'https://gm.example.com'


class Graph:
    """Controllable fake Graph: per-memory counts, listing and failure modes."""

    def __init__(self):
        self.counts, self.listed, self.mode, self.revoked = {}, None, 'ok', set()

    def stats(self, args):
        memory = args['memory_id']
        if memory in self.revoked:
            return {'status': 'error', 'message': 'Authorization failed'}
        if self.mode == 'connection':
            raise ConnectionError('graph down')
        if self.mode == 'timeout':
            raise TimeoutError()
        bad = {'stats_error': {'status': 'error', 'message': 'tok-secret https://private mem-secret'},
               'negative': {'status': 'ok', 'document_count': -1},
               'bool': {'status': 'ok', 'document_count': True},
               'string': {'status': 'ok', 'document_count': '2'},
               'huge': {'status': 'ok', 'document_count': 2**53}}
        return bad.get(self.mode) or {'status': 'ok', 'document_count': self.counts[memory]}

    def listing(self, _args):
        if self.listed == 'error':
            return {'status': 'error'}
        ids = self.counts if self.listed is None else self.listed
        return {'status': 'ok', 'memories': [{'id': memory} for memory in ids]}


class Env:
    async def open(self, tmp_path, kind):
        self.config = SimpleNamespace(operational_directory=str(tmp_path / 'operational'))
        (tmp_path / 'operational').mkdir(mode=0o700)
        initialize(self.config)
        self.kind = kind
        self.storage = (FakeStorage() if kind == 's3'
                        else SQLiteStorageService(settings(tmp_path / 'objects.db')))
        self.graph = Graph()
        self.factory = FakeGraphTransport.factory(responses={
            'memory_list': self.graph.listing, 'memory_stats': self.graph.stats})
        self.bridge = GraphBridgeService(client_factory=self.factory, url_validator=validate_fake_graph_url)
        self.meta_reads = 0
        original = self.storage.get_json

        async def counted(key):
            self.meta_reads += 1
            return await original(key)

        self.storage.get_json = counted
        await self.boot()

    async def boot(self):
        self.runtime = OperationalRuntime(self.config)
        await self.runtime.start()
        self.observers = obs.OperationalObservers(self.runtime, self.bridge)
        self.long, self.jobs = self.observers.long, self.observers.jobs

    async def restart(self):
        await self.runtime.close()
        await self.boot()

    async def close(self):
        await self.observers.close()
        await self.runtime.close()
        if self.kind == 'sqlite':
            await self.storage.close_exact_io()
            await self.storage.close_legacy_io()

    async def db(self, method, *args, **kwargs):
        return await self.runtime.begin(method, *args, **kwargs).wait()

    async def add_space(self, space, *, memory='mem-a', count=0, bound=True, owner_user_id=None,
                        incarnation='inc-1', token='tok-secret'):
        meta = {'space_id': space, 'version': 1, 'created_at': '2026-10-31T00:00:00+00:00'}
        if bound:
            meta['graph_memory'] = {'url': URL, 'token': token, 'memory_id': memory,
                                    'ontology': 'general', 'binding': 'explicit'}
            self.graph.counts[memory] = count
        if owner_user_id:
            meta['owner_user_id'] = owner_user_id
        await self.storage.put_json(f'{space}/_meta.json', meta)
        await self.db('put_catalog', CatalogRecord(space, incarnation, 'rev-1', space, ''), expected=None)

    async def rows(self, space):
        return await self.db('observations', space, now=datetime.now(timezone.utc), max_age_seconds=3600)

    def database_bytes(self):
        return Path(self.runtime.store.path).read_bytes()


@pytest.fixture(params=['s3', 'sqlite'])
async def env(request, tmp_path, monkeypatch):
    value = Env()
    await value.open(tmp_path, request.param)
    monkeypatch.setattr(graph_bridge, 'get_storage', lambda: value.storage)
    monkeypatch.setattr(consolidation_queue, '_queue_service', None)
    yield value
    await value.close()


@pytest.fixture(autouse=True)
def isolated_notices():
    yield
    graph_bridge.set_long_listener(None)
    consolidation_queue.set_lane_listener(None)


async def long_of(space):
    return (await obs.observed(space))[0]


async def lane_of(space):
    return (await obs.observed(space))[1]


async def test_known_count_is_bound_sequenced_secret_free_and_read_without_remote_io(env):
    await env.add_space('alpha', memory='mem-a', count=7)
    await env.long._observe(['alpha'])
    view = await long_of('alpha')
    assert (view.state, view.documents, view.freshness) == ('known', 7, 'fresh')
    assert (await lane_of('alpha')).freshness == 'unknown'  # nothing published for the lane yet
    assert len(env.factory.instances) == 1
    assert env.factory.instances[0].tool_names() == ['memory_list', 'memory_stats']
    (row,) = await env.rows('alpha')
    assert (row.binding.source, row.metric, row.sequence, row.volatile) == ('graph.long', 'long', 1, True)
    assert row.value == 7 << 4 | obs.KNOWN
    data = env.database_bytes()
    assert not any(secret in data for secret in (b'tok-secret', b'gm.example.com', b'mem-a'))
    # Readers never touch Graph or object storage, whatever their number.
    sessions, reads = len(env.factory.instances), env.meta_reads
    for _ in range(50):
        assert (await long_of('alpha')).documents == 7
    assert (len(env.factory.instances), env.meta_reads) == (sessions, reads)


@pytest.mark.parametrize('listed,state,reason,documents', [
    (None, 'known', None, 0),                       # the memory is listed: a real zero
    ([], 'unknown', 'memory_unconfirmed', None),    # absent memory: Graph still answers ok/0
    ('error', 'unknown', 'memory_unconfirmed', None),
])
async def test_zero_is_known_only_when_the_memory_is_listed(env, listed, state, reason, documents):
    await env.add_space('alpha', memory='mem-a', count=0)
    env.graph.listed = listed
    await env.long._observe(['alpha'])
    view = await long_of('alpha')
    assert (view.state, view.reason, view.documents) == (state, reason, documents)


@pytest.mark.parametrize('mode,state,reason', [
    ('stats_error', 'unavailable', 'error'), ('negative', 'unknown', 'invalid_response'),
    ('bool', 'unknown', 'invalid_response'), ('string', 'unknown', 'invalid_response'),
    ('huge', 'unknown', 'invalid_response'), ('connection', 'unavailable', 'unreachable'),
    ('timeout', 'unavailable', 'timeout'),
])
async def test_failure_states_are_distinct_and_never_become_zero(env, mode, state, reason):
    await env.add_space('alpha', memory='mem-a', count=3)
    env.graph.mode = mode
    await env.long._observe(['alpha'])
    view = await long_of('alpha')
    assert (view.state, view.reason, view.documents) == (state, reason, None)
    assert view.freshness == 'fresh'  # the failure itself was just observed
    assert b'mem-secret' not in env.database_bytes()


async def test_unbound_space_is_not_connected_and_binding_replacement_rekeys(env):
    await env.add_space('plain', bound=False)
    await env.long._observe(['plain'])
    plain = await long_of('plain')
    assert (plain.state, plain.reason, plain.documents) == ('not_connected', None, None)
    old = await env.db('source_epoch', 'plain', 'graph.long')

    env.graph.counts['mem-new'] = 9  # connect: the confirmed outcome notifies
    await env.storage.put_json('plain/_meta.json', {
        'space_id': 'plain', 'version': 1, 'created_at': '2026-10-31T00:00:00+00:00',
        'graph_memory': {'url': URL, 'token': 'tok-secret', 'memory_id': 'mem-new',
                         'ontology': 'general', 'binding': 'explicit'}})
    env.long.notify('plain')
    await env.long._step()
    view = await long_of('plain')
    assert (view.state, view.documents) == ('known', 9)
    new = await env.db('source_epoch', 'plain', 'graph.long')
    assert new != old and len(new) == 64
    (row,) = await env.rows('plain')
    assert row.sequence == 1  # a replaced epoch restarts its own order


async def test_delayed_reading_after_a_newer_notice_is_dropped(env):
    await env.add_space('alpha', memory='mem-a', count=5)
    await env.long._observe(['alpha'])
    gate, real = asyncio.Event(), env.bridge.observe_long

    async def slow(ids, **kwargs):
        result = await real(ids, **kwargs)  # taken now: 6
        await gate.wait()
        return result

    env.bridge.observe_long = slow
    env.graph.counts['mem-a'] = 6
    task = asyncio.create_task(env.long._observe(['alpha']))
    while not len(env.factory.instances) == 2:
        await asyncio.sleep(0)
    env.graph.counts['mem-a'] = 8  # newer truth + the notice that confirms it
    env.long.notify('alpha')
    gate.set()
    await task
    assert (await long_of('alpha')).documents == 5  # the late 6 never overwrote anything
    assert 'alpha' in env.long.dirty
    env.bridge.observe_long = real
    await env.long._step()
    assert (await long_of('alpha')).documents == 8


async def test_incarnation_change_during_a_read_discards_it_and_the_sweep_repairs(env):
    await env.add_space('alpha', memory='mem-a', count=5)
    gate, real = asyncio.Event(), env.bridge.observe_long

    async def slow(ids, **kwargs):
        result = await real(ids, **kwargs)
        await gate.wait()
        return result

    env.bridge.observe_long = slow
    task = asyncio.create_task(env.long._observe(['alpha']))
    while not env.factory.instances:
        await asyncio.sleep(0)
    old = await env.db('catalog', 'alpha')  # delete + recreate while the reply is in flight
    await env.db('remove_catalog', 'alpha', expected=old)
    await env.db('put_catalog', CatalogRecord('alpha', 'inc-2', 'rev-9', 'alpha', ''), expected=None)
    gate.set()
    await task
    assert (await long_of('alpha')).freshness == 'unknown'  # nothing resurrected for inc-2
    env.bridge.observe_long = real
    await env.long._step()   # the sweep finds the missing row ...
    await env.long._step()   # ... and the next step re-observes it
    view = await long_of('alpha')
    assert (view.state, view.documents) == ('known', 5)
    (row,) = await env.rows('alpha')
    assert row.binding.incarnation == 'inc-2'


@pytest.mark.parametrize('rebinding', [False, True])
async def test_a_notice_during_publication_suppresses_the_stale_write_and_marks_the_row_pending(env, rebinding):
    """R1-1: the generation fence must hold until the write is submitted, not only before it.

    `rebinding` also covers the epoch replacement: the superseded reading must not even
    retire the previous epoch, because the notice that superseded it queued a newer read.
    """
    await env.add_space('alpha', memory='mem-a', count=5)
    await env.long._observe(['alpha'])
    before = await env.db('source_epoch', 'alpha', 'graph.long')
    if rebinding:                                  # the binding was replaced: this read needs a rebind
        await env.add_space('alpha2', memory='mem-b', count=6)
        meta = await env.storage.get_json('alpha2/_meta.json')
        await env.storage.put_json('alpha/_meta.json', dict(meta, space_id='alpha'))
    env.graph.counts['mem-b' if rebinding else 'mem-a'] = 6   # the reading that must never be written
    original, fired = env.runtime.begin, []

    def begin(method, *args, **kwargs):
        if method == 'source_epoch' and not fired:  # a database await inside the publication
            fired.append(method)
            env.long.notify('alpha')                # a binding change is confirmed right now
        return original(method, *args, **kwargs)

    env.runtime.begin = begin
    await env.long._observe(['alpha'])
    env.runtime.begin = original
    assert fired
    assert await env.db('source_epoch', 'alpha', 'graph.long') == before   # no epoch was retired either
    (row,) = [r for r in await env.rows('alpha') if r.binding.source == 'graph.long']
    assert row.value >> 4 == 5                     # the superseded 6 was not published
    view = (await obs.observed('alpha', observers=env.observers))[0]
    assert (view.documents, view.freshness) == (5, 'stale')  # a pending notice is never "fresh"
    await env.long._step()
    view = (await obs.observed('alpha', observers=env.observers))[0]
    assert (view.documents, view.freshness) == (6, 'fresh')  # settled by the newer read


async def test_a_lane_notice_during_publication_is_not_overwritten_by_the_stale_value(env):
    """R1-1, job side: a lane change noticed while the previous value is being written wins."""
    await env.add_space('alpha')
    state = {'lane': 0}                                   # the queue is idle when the value is read

    async def lane(_space):
        return state['lane']

    env.jobs._lane = lane
    original, fired = env.runtime.begin, []

    def begin(method, *args, **kwargs):
        if method == 'source_epoch' and not fired:
            fired.append(method)
            state['lane'] = obs.pack_lane(True, 1)       # a job starts, and its notice lands, mid-publication
            env.jobs.notify('alpha')
        return original(method, *args, **kwargs)

    env.runtime.begin = begin
    await env.jobs._publish('alpha')
    env.runtime.begin = original
    assert fired and await env.rows('alpha') == ()       # the idle value read before the notice is dropped
    assert (await obs.observed('alpha', observers=env.observers))[1].freshness == 'unknown'
    await env.jobs._step()
    lane_view = (await obs.observed('alpha', observers=env.observers))[1]
    assert (lane_view.running, lane_view.queued, lane_view.freshness) == (True, 1, 'fresh')


@pytest.mark.parametrize('which', ['long', 'jobs'])
async def test_sustained_notices_cannot_starve_the_catalog_sweep(env, monkeypatch, which):
    """R1-2: one hot space emitting a notice at every step must not stop reconciliation."""
    monkeypatch.setattr(obs, 'SWEEP_PAGE_SECONDS', 0)
    await env.add_space('hot', memory='mem-h', count=1)
    await env.add_space('cold', memory='mem-c', count=2)
    observer = env.long if which == 'long' else env.jobs
    for _ in range(6):
        observer.notify('hot')
        await observer._step()
    long, lane = await obs.observed('cold')
    if which == 'long':
        assert (long.state, long.documents) == ('known', 2)
    else:
        assert (lane.running, lane.queued, lane.freshness) == (False, 0, 'fresh')


class _StallingClient(FakeGraphTransport):
    """Mirrors GraphMemoryClient.call_tools_batch: sequential, bounded per call, one
    error entry per expired call, each reply delivered as it is obtained; `mem-hang` never
    answers at all (session-level hang) and `pace` is the time a healthy call takes."""

    pace = 0.0

    async def call_tools_batch(self, calls, on_result=None):
        if any(args.get('memory_id') == 'mem-hang' for _, args in calls):
            await asyncio.sleep(3600)
        results = []
        for name, args in calls:
            async def answer(name=name, args=args):
                if args.get('memory_id') == 'mem-stall':
                    await asyncio.sleep(3600)
                await asyncio.sleep(self.pace)
                return self._resolve(name, args)
            try:
                reply = await asyncio.wait_for(answer(), timeout=self.timeout)
            except asyncio.TimeoutError:
                reply = {'status': 'error', 'message': 'timed out'}
            results.append(reply)
            if on_result is not None:
                on_result(len(results) - 1, reply)
        return results


def _stalling_bridge(env, pace=0.0, *, client_class=_StallingClient):
    instances = []

    def factory(url, token, **kwargs):  # FakeGraphTransport.factory always builds the base class
        client = client_class(url, token, responses={
            'memory_list': env.graph.listing, 'memory_stats': env.graph.stats}, **kwargs)
        client.pace = pace
        instances.append(client)
        return client

    return GraphBridgeService(client_factory=factory, url_validator=validate_fake_graph_url), instances


@pytest.mark.parametrize('stalled,expected', [
    ('mem-stall', ('unavailable', 'error')),     # one call exceeds its own bound
    ('mem-hang', ('unavailable', 'timeout')),    # the whole session never answers
])
async def test_a_stalled_memory_cannot_discard_the_counts_of_healthy_ones(env, monkeypatch, stalled, expected):
    """R1-3: completed readings survive; each call and each session has its own bound."""
    for name, value in (('_OBSERVE_CALL_TIMEOUT', 0.05), ('_OBSERVE_SESSION_SLACK', 0.05), ('_OBSERVE_SESSION_SPACES', 1)):
        monkeypatch.setattr(graph_bridge, name, value, raising=False)
    bridge, instances = _stalling_bridge(env)
    await env.add_space('a', memory=stalled, count=1)   # first in its group: what follows is at stake
    await env.add_space('b', memory='mem-b', count=5)
    await env.add_space('c', memory='mem-c', count=7)
    readings = await bridge.observe_long(['a', 'b', 'c'], timeout=1.0)
    assert (readings['b'].state, readings['b'].documents) == ('known', 5)
    assert (readings['c'].state, readings['c'].documents) == ('known', 7)
    assert (readings['a'].state, readings['a'].reason, readings['a'].documents) == (*expected, None)
    assert instances and all(instance.timeout <= 0.05 for instance in instances)  # never the whole budget


async def test_production_sized_session_keeps_completed_counts_when_the_whole_call_deadline_expires(env, monkeypatch):
    """R1-3, round 2: with the production session size, replies already obtained survive a
    deadline that expires in the middle of a session (nothing is rebuilt from a final list)."""
    for name, value in (('_OBSERVE_CALL_TIMEOUT', 0.2), ('_OBSERVE_SESSION_SLACK', 0.5)):
        monkeypatch.setattr(graph_bridge, name, value)
    assert graph_bridge._OBSERVE_SESSION_SPACES == 25      # production batching, no override
    loop = asyncio.get_running_loop()
    timeouts = []
    original_deadlines = []

    def capture_timeout(delay):
        timeout = asyncio.timeout(delay)
        timeouts.append(timeout)
        return timeout

    class Client(_StallingClient):
        async def call_tools_batch(self, calls, on_result=None):
            def deliver(index, reply):
                on_result(index, reply)
                if calls[index][1].get('memory_id') == 'mem-stall':
                    # Expire the real deadline only after the per-call timeout reply is recorded.
                    fetch_timeout = timeouts[-1]
                    original_deadlines.append(fetch_timeout.when())
                    fetch_timeout.reschedule(loop.time())

            return await super().call_tools_batch(calls, on_result=deliver)

    bridge, _ = _stalling_bridge(env, client_class=Client)
    spaces = [f's{i:02d}' for i in range(25)]
    for index, space in enumerate(spaces):
        await env.add_space(space, memory='mem-stall' if index == 12 else f'mem-{index}', count=index + 1)
    budget = 2.0
    started = loop.time()
    monkeypatch.setattr(graph_bridge, 'asyncio', SimpleNamespace(**{**vars(asyncio), 'timeout': capture_timeout}))
    readings = await bridge.observe_long(spaces, timeout=budget)
    assert timeouts[-1].expired()
    (original_deadline,) = original_deadlines
    # Allow for scheduling between the test's timestamp and the bridge setting its deadline.
    assert original_deadline <= started + budget + 0.1
    assert loop.time() - started < 2.5
    assert [(readings[s].state, readings[s].documents) for s in spaces[:9]] == [
        ('known', i + 1) for i in range(9)]                   # answered before the deadline: kept
    assert (readings['s12'].state, readings['s12'].reason) == ('unavailable', 'error')   # its own call expired
    assert (readings['s24'].state, readings['s24'].reason) == ('unavailable', 'timeout')  # never reached
    assert readings['s24'].binding is not None             # and it still carries its binding identity


async def test_default_budget_lets_a_slow_but_bounded_session_finish(env, monkeypatch):
    """The default fetch budget follows the session bounds, not a smaller arbitrary cap."""
    for name, value in (('_OBSERVE_CALL_TIMEOUT', 0.1), ('_OBSERVE_SESSION_SLACK', 0.3)):
        monkeypatch.setattr(graph_bridge, name, value)
    bridge, _ = _stalling_bridge(env, pace=0.08)           # every call within its own bound
    spaces = [f's{i:02d}' for i in range(25)]
    for index, space in enumerate(spaces):
        await env.add_space(space, memory=f'mem-{index}', count=index + 1)
    readings = await bridge.observe_long(spaces)           # default budgets: about 2.1 s needed, 2.9 s allowed
    assert [readings[s].state for s in spaces] == ['known'] * 25


def test_fetch_budget_is_a_schedule_independent_upper_bound():
    """R1-3, round 3: never below the sequential worst case, whatever the permit scheduling."""
    backstop = graph_bridge._session_backstop
    assert graph_bridge._fetch_budget([]) == 0.0
    assert graph_bridge._fetch_budget([25]) == backstop(25)
    assert graph_bridge._fetch_budget([60]) == pytest.approx(2 * backstop(25) + backstop(10))
    assert graph_bridge._fetch_budget([5] * 5) == pytest.approx(5 * backstop(5))   # five groups on four permits
    assert graph_bridge._fetch_budget([25] * 8) == pytest.approx(8 * backstop(25))
    waves = lambda n: -(-n // graph_bridge._SPACE_LONG_CONCURRENCY)  # noqa: E731
    assert graph_bridge._resolve_budget(12) == pytest.approx(
        waves(12) * graph_bridge._OBSERVE_RESOLVE_TIMEOUT + graph_bridge._OBSERVE_SESSION_SLACK)


async def test_default_budget_covers_queued_concurrency_waves(env, monkeypatch):
    """R1-3, round 3: five groups on four permits need two waves; every bounded healthy call completes."""
    for name, value in (('_OBSERVE_CALL_TIMEOUT', 0.15), ('_OBSERVE_SESSION_SLACK', 0.05)):
        monkeypatch.setattr(graph_bridge, name, value)
    bridge, _ = _stalling_bridge(env, pace=0.11)           # 6 calls x 0.11 per group, two waves: ~1.3 s
    spaces = [f's{i:02d}' for i in range(25)]
    for index, space in enumerate(spaces):                  # five credentials, five spaces each
        await env.add_space(space, memory=f'mem-{index}', count=index + 1, token=f'tok-{index // 5}')
    readings = await bridge.observe_long(spaces)
    assert [(readings[s].state, readings[s].documents) for s in spaces] == [('known', i + 1) for i in range(25)]


async def test_stalled_metadata_reads_beyond_the_concurrency_cannot_starve_healthy_spaces(env, monkeypatch):
    """R1-3 class sweep: a permit held by a stalled read is freed by its own bound, not by the phase."""
    for name, value in (('_OBSERVE_RESOLVE_TIMEOUT', 0.1), ('_OBSERVE_SESSION_SLACK', 0.3)):
        monkeypatch.setattr(graph_bridge, name, value, raising=False)
    stalled, healthy = [f'a{i}' for i in range(6)], [f'b{i}' for i in range(6)]   # more stalled than permits (4)
    for index, space in enumerate(stalled + healthy):
        await env.add_space(space, memory=f'mem-{index}', count=index + 1)
    original = env.storage.get_json

    async def get_json(key):
        if key.startswith('a'):
            await asyncio.sleep(3600)
        return await original(key)

    env.storage.get_json = get_json
    readings = await env.bridge.observe_long(stalled + healthy)   # default budgets
    assert [readings[s].state for s in healthy] == ['known'] * 6
    assert all((readings[s].state, readings[s].reason) == ('unavailable', 'timeout') for s in stalled)


async def test_a_stalled_metadata_read_costs_only_its_own_space(env):
    """R1-3, sibling path: the resolution phase must not take the other spaces' counts down."""
    await env.add_space('a', memory='mem-a', count=1)
    await env.add_space('b', memory='mem-b', count=5)
    await env.add_space('c', memory='mem-c', count=7)
    original = env.storage.get_json

    async def get_json(key):
        if key == 'a/_meta.json':
            await asyncio.sleep(3600)
        return await original(key)

    env.storage.get_json = get_json

    class SlowGraph(FakeGraphTransport):          # answering takes real time, as a real Graph does
        async def call_tools_batch(self, calls, on_result=None):
            await asyncio.sleep(0.05)
            return await super().call_tools_batch(calls, on_result)

    def factory(url, token, **kwargs):
        return SlowGraph(url, token, responses={'memory_list': env.graph.listing, 'memory_stats': env.graph.stats}, **kwargs)

    bridge = GraphBridgeService(client_factory=factory, url_validator=validate_fake_graph_url)
    readings = await bridge.observe_long(['a', 'b', 'c'], timeout=1.0)
    assert (readings['a'].state, readings['a'].reason, readings['a'].documents) == ('unavailable', 'timeout', None)
    assert [(readings[s].state, readings[s].documents) for s in 'bc'] == [('known', 5), ('known', 7)]


async def test_catalog_revision_change_retires_rows_and_producers_republish(env):
    await env.add_space('alpha', memory='mem-a', count=4)
    await env.long._observe(['alpha'])
    await env.jobs._publish('alpha')
    old = await env.db('catalog', 'alpha')  # e.g. a consolidation counter changed
    await env.db('put_catalog', CatalogRecord('alpha', old.incarnation, 'rev-2', old.name, old.owner), expected=old)
    assert (await long_of('alpha')).freshness == 'unknown' and (await lane_of('alpha')).freshness == 'unknown'
    env.observers._catalog_published('alpha')  # what the catalog does after replacing a record
    await env.long._step()
    await env.jobs._step()
    assert (await long_of('alpha')).documents == 4
    lane = await lane_of('alpha')
    assert (lane.running, lane.queued, lane.freshness) == (False, 0, 'fresh')
    assert {row.sequence for row in await env.rows('alpha')} == {1}


async def test_catalog_publication_notifies_producers_once_per_replaced_record(catalog):  # noqa: F811
    seen = []

    def boom(_space):
        raise RuntimeError('listener fault')

    catalog.listeners.extend([boom, seen.append])
    await seed(catalog, 'alpha')
    await finish(catalog)
    assert seen == ['alpha']      # a failing neighbour never blocks reconciliation
    await finish(catalog)
    assert seen == ['alpha']      # an unchanged canonical state replays silently
    meta = await catalog.storage.get_json('alpha/_meta.json')
    await catalog.storage.put_json('alpha/_meta.json', dict(meta, description='changed'))
    catalog.invalidate('alpha')
    await finish(catalog)
    assert seen == ['alpha', 'alpha']


async def test_personal_and_sealed_spaces_are_never_read_from_graph(env, monkeypatch):
    await env.add_space('alpha', memory='mem-a', count=2)
    await env.add_space('personal', memory='mem-p', count=1, owner_user_id='user-1')
    await env.add_space('sealed', memory='mem-s', count=1)
    monkeypatch.setattr('live_mem.core.local_mode.space_visible', lambda space: space != 'sealed')
    await env.long._observe(['alpha', 'personal', 'sealed'])
    assert env.factory.instances[0].args_for('memory_stats') == [{'memory_id': 'mem-a'}]
    for space in ('personal', 'sealed'):
        view = await long_of(space)
        assert (view.state, view.reason, view.documents) == ('unavailable', 'unobservable', None)
    assert (await long_of('alpha')).documents == 2


async def test_revoked_machine_authority_is_unavailable_per_target_and_recovers(env):
    await env.add_space('a', memory='mem-a', count=1)
    await env.add_space('b', memory='mem-b', count=2, token='other-credential')
    env.graph.revoked = {'mem-b'}
    before = env.database_bytes()
    await env.long._observe(['a', 'b'])
    assert (await long_of('a')).documents == 1
    revoked = await long_of('b')
    assert (revoked.state, revoked.reason, revoked.documents) == ('unavailable', 'error', None)
    env.graph.revoked = set()
    await env.long._observe(['b'])
    assert (await long_of('b')).documents == 2
    assert before != env.database_bytes()  # only the operational store changed


async def test_restart_reads_prior_rows_stale_then_resumes_sequence(env):
    await env.add_space('alpha', memory='mem-a', count=7)
    await env.long._observe(['alpha'])
    await env.long._observe(['alpha'])
    await env.jobs._publish('alpha')
    await env.restart()
    long, lane = await obs.observed('alpha')
    assert (long.documents, long.freshness) == (7, 'stale')   # retained, never fresh
    assert (lane.running, lane.queued, lane.freshness) == (False, 0, 'stale')
    await env.long._observe(['alpha'])
    assert (await long_of('alpha')).freshness == 'fresh'
    (row,) = [r for r in await env.rows('alpha') if r.binding.source == 'graph.long']
    assert row.sequence == 3  # strictly after the retained row, in a new process


async def test_restart_never_resumes_a_persisted_running_label(env):
    await env.add_space('alpha')
    queue = ConsolidationQueueService()
    consolidation_queue._queue_service = queue
    fake = FakeConsolidator()
    with patch('live_mem.core.consolidation_queue.get_consolidator', return_value=fake), \
            patch('live_mem.core.mid_automation.compact_after_consolidation', AsyncMock(return_value={'status': 'not_needed'})):
        await queue.enqueue('alpha', 'agent-a', 'agent-a')
        await asyncio.wait_for(fake.started.wait(), 1)
        await env.jobs._publish('alpha')
        assert (await lane_of('alpha')).running is True
        await env.restart()                          # the process dies mid-job
        consolidation_queue._queue_service = None    # a new process has no queue
        stale = await lane_of('alpha')
        assert (stale.running, stale.freshness) == (True, 'stale')   # unverified, not truth
        await env.jobs._step()                       # sweep: finds the unverified label ...
        await env.jobs._step()                       # ... and the live owner confirms idle
        live = await lane_of('alpha')
        assert (live.running, live.queued, live.freshness) == (False, 0, 'fresh')
        assert consolidation_queue._queue_service is None  # nothing was resumed or recreated
        fake.release.set()
        await queue.close()


async def test_equal_valued_stale_rows_are_reconfirmed_after_restart_and_on_heartbeat(env, monkeypatch):
    """A retained row whose value still matches must not stay `stale` forever."""
    await env.add_space('alpha', memory='mem-a', count=7)
    await env.long._observe(['alpha'])
    await env.jobs._publish('alpha')            # idle (False, 0), same value after restart
    await env.restart()
    long, lane = await obs.observed('alpha')
    assert (long.freshness, lane.freshness) == ('stale', 'stale')
    monkeypatch.setattr(obs, 'SWEEP_PAGE_SECONDS', 0)
    for _ in range(2):                          # sweep marks the row, the next step republishes it
        await env.long._step()
        await env.jobs._step()
    long, lane = await obs.observed('alpha')
    assert (long.documents, long.freshness) == (7, 'fresh')
    assert (lane.running, lane.queued, lane.freshness) == (False, 0, 'fresh')
    before = {r.binding.source: r.sequence for r in await env.rows('alpha')}
    monkeypatch.setattr(obs, 'JOB_HEARTBEAT_SECONDS', 0)   # heartbeat elapsed: re-confirm the same idle truth
    await asyncio.sleep(0.01)
    await env.jobs._step()
    await env.jobs._step()
    after = {r.binding.source: r.sequence for r in await env.rows('alpha')}
    assert after['core.jobs'] > before['core.jobs'] and after['graph.long'] == before['graph.long']


async def test_publisher_self_heals_when_another_writer_advanced_the_sequence(env):
    await env.add_space('alpha', memory='mem-a', count=1)
    await env.long._observe(['alpha'])
    (row,) = await env.rows('alpha')
    ahead = Observation(row.binding, 'long', 'foreign', 10, datetime.now(timezone.utc),
                        99 << 4 | obs.KNOWN, Freshness.FRESH, True)
    await env.db('put_observation', ahead)
    with pytest.raises(ConditionFailed):   # OP1 refuses a regression ...
        await env.db('put_observation', Observation(row.binding, 'long', 'late', 3, datetime.now(timezone.utc),
                                                    5 << 4 | obs.KNOWN, Freshness.FRESH, True))
    await env.long._observe(['alpha'])     # ... and the producer resumes after the conflict
    (row,) = await env.rows('alpha')
    assert (row.sequence, row.value) == (11, 1 << 4 | obs.KNOWN)


async def test_lane_tracks_running_and_queued_and_discloses_no_outcome(env):
    await env.add_space('alpha')
    queue = ConsolidationQueueService()
    consolidation_queue._queue_service = queue
    consolidation_queue.set_lane_listener(env.jobs.notify)
    secret = 'PRIVATE-PARTIAL-DETAIL'
    fake = FakeConsolidator()
    with patch('live_mem.core.consolidation_queue.get_consolidator', return_value=fake), \
            patch('live_mem.core.mid_automation.compact_after_consolidation', AsyncMock(return_value={'status': 'not_needed'})):
        first = await queue.enqueue('alpha', 'agent-private', 'agent-private')
        await asyncio.wait_for(fake.started.wait(), 1)
        await queue.enqueue('alpha', 'agent-b', 'agent-b')
        assert 'alpha' in env.jobs.dirty
        await env.jobs._step()
        lane = await lane_of('alpha')
        assert (lane.running, lane.queued, lane.freshness) == (True, 1, 'fresh')
        fake.release.set()
        await _terminal_status(queue, first['job_id'], 'succeeded')
    failing = _OutcomeConsolidator(result={'status': 'partial', 'message': secret,
                                           'operation_failures': [{'detail': secret}]})
    with patch('live_mem.core.consolidation_queue.get_consolidator', return_value=failing), \
            patch('live_mem.core.mid_automation.compact_after_consolidation', AsyncMock(return_value={'status': 'not_needed'})):
        for _ in range(100):  # the second queued job drains with the previous consolidator
            await asyncio.sleep(0.01)
            if not (await queue.lane_snapshot('alpha'))[0]:
                break
        job = await queue.enqueue('alpha', 'agent-private', 'agent-private')
        failed = await _terminal_status(queue, job['job_id'], 'failed')
        assert failed['status'] == 'failed'
    await env.jobs._step()
    lane = await lane_of('alpha')
    assert (lane.running, lane.queued) == (False, 0)   # a failure is not a lane state
    data = env.database_bytes()
    assert not any(token in data for token in (secret.encode(), b'agent-private', b'agent-b', b'operation_failures'))


async def test_manual_compaction_counts_as_running(env):
    await env.add_space('alpha')
    queue = ConsolidationQueueService()
    consolidation_queue._queue_service = queue
    consolidation_queue.set_lane_listener(env.jobs.notify)
    gate = asyncio.Event()

    async def compaction():
        await gate.wait()
        return {'status': 'ok'}

    with patch('live_mem.core.mid_automation._auto_consolidation_service', None):
        task = asyncio.create_task(queue.observe_manual_compaction('alpha', 'operator', compaction))
        await asyncio.sleep(0.01)
        assert await queue.lane_snapshot('alpha') == (True, 0)
        await env.jobs._step()
        assert (await lane_of('alpha')).running is True
        gate.set()
        await task
    await env.jobs._step()
    assert (await lane_of('alpha')).running is False


async def test_notice_faults_never_change_a_job_or_a_graph_outcome(env):
    def boom(*_args):
        raise RuntimeError('listener fault')

    consolidation_queue.set_lane_listener(boom)
    graph_bridge.set_long_listener(boom)
    queue = ConsolidationQueueService()
    with patch('live_mem.core.consolidation_queue.get_consolidator',
               return_value=_OutcomeConsolidator(result={'status': 'ok'})), \
            patch('live_mem.core.mid_automation.compact_after_consolidation', AsyncMock(return_value={'status': 'not_needed'})):
        job = await queue.enqueue('alpha', 'agent-a', 'agent-a')
        assert (await _terminal_status(queue, job['job_id'], 'succeeded'))['status'] == 'succeeded'
    assert graph_bridge._long_changed('alpha') is None
    await env.add_space('alpha', memory='mem-a')
    assert (await env.bridge.disconnect('alpha'))['status'] == 'disconnected'


@pytest.mark.parametrize('reply,notified', [
    ({'status': 'succeeded'}, True), ({'status': 'failed'}, True), ({'status': 'running'}, False),
    ({'status': 'ok', 'jobs': [{'status': 'running'}, {'status': 'succeeded'}]}, True),
    ({'status': 'ok', 'jobs': [{'status': 'queued'}]}, False), ({'status': 'error'}, False),
])
async def test_only_a_settled_graph_job_is_a_confirmed_long_outcome(env, reply, notified):
    await env.add_space('alpha', memory='mem-a')
    seen = []
    graph_bridge.set_long_listener(lambda space, delay: seen.append((space, delay)))
    env.factory._default_kwargs['responses'].update(ingest_job_status=reply, ingest_job_list=reply)
    await env.bridge.ingest_status('alpha', 'job-1')
    await env.bridge.ingest_list('alpha')
    assert seen == ([('alpha', 0.0)] * 2 if notified else [])
    # The pinned MID archive is a separate Graph memory: its jobs never move this count.
    seen.clear()
    with patch.object(env.bridge, '_resolve_archive_read_client_and_memory',
                      AsyncMock(return_value=(env.bridge._make_bound_client(
                          SimpleNamespace(url=URL, token='t', secret_ref=None, memory_id='mem-a')), 'mem-a', None))):
        await env.bridge.ingest_list('alpha', archive=True)
    assert seen == []


@pytest.mark.parametrize('reply,delays', [
    ({'status': 'accepted', 'job_id': 'job-1'}, [30.0]),   # one nudge; the settled state is confirmed later
    ({'status': 'error', 'message': 'rejected'}, []),
])
async def test_accepted_async_ingest_nudges_once_and_a_refusal_does_not(env, reply, delays):
    await env.add_space('alpha', memory='mem-a', count=1)
    env.factory._default_kwargs['responses']['memory_ingest_batch_async'] = reply
    seen = []
    graph_bridge.set_long_listener(lambda space, delay: seen.append((space, delay)))
    await env.bridge.ingest_async('alpha', documents=[{'source_path': 'a.md', 'content': 'text'}])
    assert seen == [('alpha', delay) for delay in delays]


async def test_disconnect_notifies_only_after_the_binding_is_persisted(env):
    await env.add_space('alpha', memory='mem-a', count=1)
    seen = []

    async def record(space, delay):
        # The notice fires synchronously; what it may observe is the persisted state.
        seen.append((space, delay, (await env.storage.get_json('alpha/_meta.json')).get('graph_memory')))

    pending = []
    graph_bridge.set_long_listener(lambda space, delay: pending.append(asyncio.ensure_future(record(space, delay))))
    assert (await env.bridge.disconnect('alpha'))['status'] == 'disconnected'
    await asyncio.gather(*pending)
    assert seen == [('alpha', 0.0, None)]  # by the time anyone reacts, the binding is already gone
    pending.clear()
    assert (await env.bridge.disconnect('alpha'))['status'] == 'ok'  # already unbound: nothing changed
    assert pending == []


async def test_background_tasks_publish_on_notice_and_stop_cleanly(env):
    await env.add_space('alpha', memory='mem-a', count=3)
    await env.observers.start()
    try:
        assert graph_bridge._long_listener == env.long.notify
        graph_bridge._long_changed('alpha')
        consolidation_queue._lane_changed('alpha')
        for _ in range(300):
            long, lane = await obs.observed('alpha')
            if long.documents == 3 and lane.freshness == 'fresh':
                break
            await asyncio.sleep(0.01)
        assert (long.documents, lane.freshness) == (3, 'fresh')
    finally:
        await env.observers.close()
    assert graph_bridge._long_listener is None and consolidation_queue._lane_listener is None
    assert env.long._task is None and env.jobs._task is None


async def test_notices_ignore_malformed_space_ids_and_coalesce(env):
    for bad in ('../x', '', 'a/b', None, 7):
        env.long.notify(bad)
    assert env.long.dirty == {}
    env.long.notify('alpha', 5.0)    # a delayed nudge supersedes nothing and invalidates no reader
    assert not env.long.pending('alpha') and 'alpha' not in env.long.generation
    env.long.notify('alpha')         # a confirmed outcome does both
    assert env.long.pending('alpha')
    assert list(env.long.dirty) == ['alpha'] and env.long.generation['alpha'] == 1
    assert env.long.dirty['alpha'] <= __import__('time').monotonic()  # the earlier due time wins
    with pytest.raises(ValueError):
        await env.bridge.observe_long([f's{i}' for i in range(101)])


def test_packing_round_trips_and_rejects_corrupt_values():
    for reading, packed in ((LongReading('known', documents=2**53 - 1), (2**53 - 1) << 4 | 1),
                            (LongReading('known', documents=0), 1),
                            (LongReading('unavailable', 'timeout'), obs.TIMEOUT)):
        assert obs.pack_long(reading) == packed
    row = lambda value: SimpleNamespace(value=value, freshness=Freshness.FRESH,  # noqa: E731
                                        observed_at=datetime.now(timezone.utc))
    now = datetime.now(timezone.utc)
    assert obs.decode_long(row(15), now).reason == 'invalid_response'          # unknown state code
    assert obs.decode_long(row(5 << 4 | obs.ERROR), now).reason == 'invalid_response'  # count on a failure
    assert obs.decode_long(None, now).freshness == 'unknown'
    lane = obs.decode_lane(row(obs.pack_lane(True, 3)), now)
    assert (lane.running, lane.queued) == (True, 3)


@pytest.mark.parametrize('spaces', [300, pytest.param(3000, marks=pytest.mark.slow)])
async def test_volume_and_lag_do_not_depend_on_viewers(env, spaces, record_property, capsys, monkeypatch):
    """Nightly measurement: bootstrap work is O(spaces); viewers add no remote work."""
    import time as clock
    if spaces == 3000 and env.kind != 's3':
        pytest.skip('commits and Graph/meta calls do not depend on the object backend; 300 covers both')
    monkeypatch.setattr(obs, 'SWEEP_PAGE_SECONDS', 0)  # pace by steps here, not by the wall clock
    for index in range(spaces):
        space = f's{index:05d}'
        env.graph.counts[f'mem-{index}'] = index % 11 + 1
        await env.storage.put_json(f'{space}/_meta.json', {
            'space_id': space, 'version': 1, 'graph_memory': {
                'url': URL, 'token': 'tok-secret', 'memory_id': f'mem-{index}', 'binding': 'explicit'}})
        await env.db('put_catalog', CatalogRecord(space, 'inc', 'rev', space, ''), expected=None)
    env.factory.instances.clear()
    env.meta_reads = 0
    methods = {'bind_source': 0, 'put_observation': 0}
    original = env.runtime.begin

    def counting(method, *args, **kwargs):
        methods[method] = methods.get(method, 0) + 1
        return original(method, *args, **kwargs)

    env.runtime.begin = counting
    started = clock.perf_counter()
    for _ in range(spaces // obs.LONG_BATCH * 8 + 50):  # catalog sweep + batches, bounded
        await env.long._step()
        if len(env.factory.instances) >= -(-spaces // obs.LONG_BATCH) and not env.long.dirty:
            break
    for _ in range(spaces // 100 * 2 + 4):  # alternating sweep page / publication of that page
        await env.jobs._step()
    bootstrap = clock.perf_counter() - started
    assert methods['put_observation'] == 2 * spaces  # one LONG and one lane row per space
    stats = sum(len(inst.args_for('memory_stats')) for inst in env.factory.instances)
    sessions, gets = len(env.factory.instances), env.meta_reads
    assert stats == spaces and sessions == -(-spaces // obs.LONG_BATCH)
    known = sum([(await long_of(f's{i:05d}')).state == 'known' for i in range(0, spaces, max(1, spaces // 100))])
    assert known == len(range(0, spaces, max(1, spaces // 100)))
    latencies = []
    for viewers in (0, 50):
        for _ in range(viewers):
            for index in range(0, spaces, max(1, spaces // 20)):
                begin = clock.perf_counter()
                await long_of(f's{index:05d}')
                latencies.append((clock.perf_counter() - begin) * 1000)
        assert (len(env.factory.instances), env.meta_reads) == (sessions, gets)  # viewers: zero remote work
    latencies.sort()
    line = (f'OP3_VOLUME N={spaces} graph_sessions={sessions} memory_stats={stats} meta_gets={gets} '
            f'op1_binds={methods["bind_source"]} op1_puts={methods["put_observation"]} '
            f'bootstrap_seconds={bootstrap:.2f} refresh_period_s={obs.LONG_REFRESH_SECONDS} '
            f'stats_per_s_steady={spaces / obs.LONG_REFRESH_SECONDS:.2f} '
            f'query_p50_ms={latencies[len(latencies) // 2]:.2f} query_p95_ms={latencies[int(len(latencies) * .95)]:.2f}')
    record_property('op3_volume', line)
    with capsys.disabled():
        print(line)


async def test_auth17_observer_publishes_through_the_real_graph_admission(env, monkeypatch):
    """Only Graph's persistence is substituted, never the MCP tools or admission."""
    import httpx
    from mcp.server.mcpserver import MCPServer
    from tests.test_mcp2_transport import _running_http, apply_graph_memory_baseline_env

    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory import server
    from mcp_memory.auth import native_reader
    from mcp_memory.auth.context import bind_mcp_auth
    from mcp_memory.auth.middleware import AuthMiddleware as GraphAuth
    from mcp_memory.auth.s3_token_validator import S3TokenValidator
    from live_mem.auth.graph_read import GraphReadRouter
    from live_mem.auth.middleware import AuthMiddleware as CoreAuth
    from live_mem.core import auth_runtime
    from live_mem.core.authority_reads import long_observer_proof
    from live_mem.core.memory_id import derive_memory_id
    from hivemind_authority.fake import FakeAuthority
    from tests.test_authority_reads import DEPLOYMENT, _graph_runtime

    runtime, bearer, _, _, owner = _graph_runtime(FakeAuthority(DEPLOYMENT), spaces=7, owned=True)
    runtime.native_route_ready = True
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: runtime)
    monkeypatch.setattr('live_mem.core.local_mode.space_visible', lambda space: space != 'space-05')
    monkeypatch.setattr('mcp_memory.auth.local_mode_gate.read_transport_bundle', lambda: None)
    core_app = CoreAuth(GraphReadRouter(None))
    requests = []

    async def core(scope, receive, send):
        async def record(message):
            if message['type'] == 'http.response.start':
                requests.append((scope['path'], message['status']))
            await send(message)
        await core_app(scope, receive, record)

    graph = MCPServer('observer-auth17', tools=server.mcp._tool_manager.list_tools(), middleware=[bind_mcp_auth])
    graph_traffic = []
    for index in range(7):
        space = f'space-{index:02d}'
        await env.add_space(space, bound=index != 3, memory=derive_memory_id(space),
                            owner_user_id=owner if index == 4 else None)
    first, empty, absent, unbound, personal, sealed, other = [f'space-{n:02d}' for n in range(7)]
    counts = {derive_memory_id(first): 7, derive_memory_id(other): 12}
    listed = {derive_memory_id(space) for space in (first, empty, personal, sealed, other)}

    async def list_memories():
        return [SimpleNamespace(id=memory, name='private name', description=None, ontology='general',
                                ontology_setup_mode=None, created_at=None) for memory in listed]

    async def stats(memory):
        graph_traffic.append(memory)
        return SimpleNamespace(document_count=counts.get(memory, 0), entity_count=0,
                               relation_count=0, top_entities=[])

    async def collection(*args, **kwargs):
        return {}

    monkeypatch.setattr(server, 'get_graph', lambda: SimpleNamespace(list_memories=list_memories,
                                                                    get_memory_stats=stats))
    monkeypatch.setattr(server, 'get_vector_store', lambda: SimpleNamespace(get_collection_info=collection))
    settings = SimpleNamespace(storage_backend=env.kind, hivemind_core_internal_url='http://core.test:8003',
        hivemind_auth_core_url='http://core.test', hivemind_auth_deployment_id=DEPLOYMENT,
        hivemind_auth_transport_token=bearer)
    transport = httpx.ASGITransport(app=core)
    async with httpx.AsyncClient(base_url='http://core.test', transport=transport) as client:
        reader = native_reader.NativeCoreReader(settings, validator=S3TokenValidator(), client=client)
        try:
            # SQLite would use its separate machine socket. Route that real
            # HTTP callback to the same Core app, as with the ticket client.
            if env.kind == 'sqlite':
                reader._machine = httpx.AsyncClient(base_url=settings.hivemind_core_internal_url, transport=transport)
                from mcp_memory.auth.core_authority import AuthorityUnavailable
                reader.observe = AsyncMock(side_effect=AuthorityUnavailable())
            await reader.start()
            monkeypatch.setattr(native_reader, 'get_native_reader', lambda: reader)
            app = GraphAuth(graph.streamable_http_app(json_response=True))
            app._settings = settings
            async with _running_http(app) as graph_url:
                for space in (first, empty, absent, personal, sealed, other):
                    key = f'{space}/_meta.json'
                    meta = await env.storage.get_json(key)
                    meta['graph_memory'].update(url=graph_url, binding='embedded',
                                                token=graph_bridge.EMBEDDED_TOKEN_SENTINEL)
                    await env.storage.put_json(key, meta)
                monkeypatch.setattr(graph_bridge, 'get_settings', lambda: SimpleNamespace(
                    long_embedded_url=graph_url, long_embedded_token=bearer))
                bridge = GraphBridgeService(url_validator=lambda url, **kwargs: None)
                env.long._bridge = bridge
                try:
                    check = await client.post('/_internal/auth17/check',
                        headers={'Authorization': f'Bearer {bearer}'}, json={
                            'version': 1, 'deployment_id': DEPLOYMENT, 'snapshot_sha256': 'a' * 64,
                            'caller_bearer': bearer})
                    assert check.status_code == 403
                    requests.clear()
                    for _ in range(2):
                        await env.long._observe([first, empty, absent, unbound, personal, sealed])
                        assert (await long_of(first)).documents == 7, requests
                        assert (await long_of(empty)).documents == 0
                        assert (await long_of(absent)).reason == 'memory_unconfirmed'
                        assert (await long_of(unbound)).state == 'not_connected'
                        for space in (personal, sealed):
                            assert (await long_of(space)).reason == 'unobservable'
                    assert any(path.endswith('/long-observer-authorize') for path, _ in requests)
                    assert all(status == 200 for _, status in requests)
                    expected_reads = [derive_memory_id(space) for space in (first, empty, absent)] * 2
                    assert graph_traffic == expected_reads

                    # An admitted observer can see only its batch and only the two tool results.
                    async with long_observer_proof(runtime, [first], timeout=5) as proof:
                        witness = graph_bridge.GraphMemoryClient(graph_url, bearer, timeout=5,
                            http_client_provider=bridge._pooled_http_client, observer_proof=proof)
                        listing, outside, denied = await witness.call_tools_batch([
                            ('memory_list', {}),
                            ('memory_stats', {'memory_id': derive_memory_id(other)}),
                            ('system_whoami', {}),
                        ])
                        assert listing == {'status': 'ok', 'count': 1,
                                           'memories': [{'id': derive_memory_id(first)}]}
                        assert outside['status'] == denied['status'] == 'error'
                        assert graph_traffic == expected_reads
                    expired = await client.post('/_internal/auth17/tickets/long-observer-authorize',
                        headers={'Authorization': f'Bearer {bearer}'},
                        json={'version': 1, 'deployment_id': DEPLOYMENT, 'proof': proof})
                    assert expired.status_code == 403
                finally:
                    await bridge.close_http_client()
        finally:
            await reader.close()
            runtime.authority._db.close()
