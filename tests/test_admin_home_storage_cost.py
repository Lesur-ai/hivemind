"""Home SHORT cost characterization, not an HTTP/S3 performance benchmark.

The listing still covers the whole prefix, but notes are read newest first in
batches of 50 and reading stops once the page is complete, so the displayed
limit bounds the note GETs to one batch. Exercise the real loop over the
established offline storage seam so direct-dict read fakes cannot hide its
GETs. A future backend change may deliberately change these measurements.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from live_mem.core.live import LiveService
from live_mem.core.storage import StorageService
from live_mem.core.space import SpaceService
from tests.test_hivemind_note_replication import (
    SPACE,
    _make_note,
    _note_md,
    _runtime,
    _seed_hivemind_space,
)
from tests.test_write_sink import WriteSinkFakeStorage


PREFIX = f"{SPACE}/live/"
EXPECTED_READ_BATCH = 50  # Pinned on purpose, not imported: a batch size change must fail here.
BODY = "Synthetic note é — " + "x" * 80


class MeasuredStorage(WriteSinkFakeStorage):
    # Use the production loop, not LiveFakeStorage's dictionary shortcut.
    list_and_get = StorageService.list_and_get

    def __init__(self) -> None:
        super().__init__()
        self.lists: list[tuple[str, int]] = []
        self.reads: list[tuple[str, int]] = []
        self.heads: list[str] = []

    async def list_objects(self, prefix: str, max_keys: int = 0) -> list[dict]:
        objects = await super().list_objects(prefix, max_keys)
        # The shared fake reports characters. S3 reports bytes.
        for item in objects:
            item["Size"] = len(self.objects[item["Key"]].encode("utf-8"))
        self.lists.append((prefix, len(objects)))
        return objects

    async def get(self, key: str) -> str | None:
        value = await super().get(key)
        self.reads.append((key, len(value.encode("utf-8")) if value is not None else 0))
        return value

    async def exists(self, key: str) -> bool:
        self.heads.append(key)
        return await super().exists(key)


def _seed_notes(storage: MeasuredStorage, count: int) -> list[str]:
    storage.objects[f"{SPACE}/_meta.json"] = "{}"
    storage.objects[PREFIX + ".keep"] = ""
    keys = []
    for index in range(count):
        timestamp = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=index)
        key = PREFIX + f"{timestamp:%Y%m%dT%H%M%S}_agent_observation_{index:08d}.md"
        storage.objects[key] = _note_md(
            agent="agent", category="observation", body=BODY,
            ts=timestamp.isoformat(), tags=[],
        )
        keys.append(key)
    return keys


async def _measure(storage: MeasuredStorage) -> tuple[dict, dict]:
    before = storage.snapshot()
    mutations = storage.put_calls, storage.delete_calls
    storage.lists.clear()
    storage.reads.clear()
    storage.heads.clear()
    with patch("live_mem.core.live.get_storage", return_value=storage):
        result = await LiveService().read_notes(SPACE, limit=20)
    assert result["status"] == "ok"
    assert storage.snapshot() == before
    assert (storage.put_calls, storage.delete_calls) == mutations
    assert storage.heads == [f"{SPACE}/_meta.json"]
    assert not any(key.endswith(".keep") for key, _ in storage.reads)
    note_reads = [(key, size) for key, size in storage.reads if key.startswith(PREFIX) and key.endswith(".md")]
    origin_reads = [(key, size) for key, size in storage.reads if key.startswith(PREFIX + "_origin/")]
    metrics = {
        "list_calls": len(storage.lists),
        "listed_objects": sum(count for _, count in storage.lists),
        "note_gets": len(note_reads),
        "note_bytes_read": sum(size for _, size in note_reads),
        "origin_gets": len(origin_reads),
        "control_gets": sum(not key.startswith(PREFIX) for key, _ in storage.reads),
        "all_gets": len(storage.reads),
        "all_bytes_read": sum(size for _, size in storage.reads),
        "returned_notes": len(result["notes"]),
        "returned_content_bytes": sum(len(note["content"].encode("utf-8")) for note in result["notes"]),
        "serialized_result_bytes": len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")),
        "has_more": result["has_more"],
    }
    return result, metrics


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [0, 20, 200, 2000])
async def test_home_latest_notes_limit_does_not_bound_prefix_reads(count: int) -> None:
    storage = MeasuredStorage()
    keys = _seed_notes(storage, count)
    result, metrics = await _measure(storage)

    # release/1.7 (#3749): the listing still covers the prefix (keys only, .keep
    # never GET), but notes are read per batch of 50, newest first, and stop
    # once the page is complete: the 20-note limit now bounds the GETs to one
    # batch of 50 instead of the whole prefix.
    read_keys = keys[-EXPECTED_READ_BATCH:]  # The newest batch; every seeded note has its own second.
    assert storage.lists == [(PREFIX, count + 1)]  # Includes .keep, never GETs it.
    assert metrics["note_gets"] == len(read_keys) == min(count, EXPECTED_READ_BATCH)
    assert sorted(key for key, _ in storage.reads if key.startswith(PREFIX)) == sorted(read_keys)
    assert metrics["note_bytes_read"] == sum(len(storage.objects[key].encode("utf-8")) for key in read_keys)
    assert metrics["origin_gets"] == 0
    assert metrics["control_gets"] == 3  # Missing node, membership and node health.
    assert metrics["all_gets"] == len(read_keys) + 3
    assert metrics["all_bytes_read"] == metrics["note_bytes_read"]
    assert result["total"] == metrics["returned_notes"] == min(count, 20)
    assert result["has_more"] is (count > 20)
    assert [note["filename"] for note in result["notes"]] == [key.rsplit("/", 1)[1] for key in reversed(keys[-20:])]
    assert metrics["returned_content_bytes"] == min(count, 20) * len(BODY.encode("utf-8"))
    print("HOME_STORAGE_COST " + json.dumps({"case": f"local-{count}", **metrics}, sort_keys=True))


@pytest.mark.asyncio
async def test_home_hivemind_sidecar_reads_are_counted_but_never_displayed() -> None:
    storage = MeasuredStorage()
    _seed_notes(storage, 1)
    await _seed_hivemind_space(storage)
    peer = _make_note()
    await _runtime(storage).replicate_inbound(
        note=peer, event_id="home-cost-seed", event_ts="2026-01-01T00:00:01+00:00",
    )
    result, metrics = await _measure(storage)

    assert storage.lists == [(PREFIX, 4)]  # Two notes, their one sidecar, .keep.
    assert metrics["note_gets"] == metrics["returned_notes"] == 2
    # release/1.7 (#3749): the page loader skips the sidecar by key, so it is
    # never GET during note loading. Only provenance looks up the two returned
    # notes: their sidecars, one existing and one absent (local note), once each.
    assert metrics["origin_gets"] == 2
    assert sorted(key for key, _ in storage.reads if key.startswith(PREFIX + "_origin/")) == sorted(
        f"{PREFIX}_origin/{note['note_id']}.json" for note in result["notes"])
    assert sorted(key for key, _ in storage.reads if key.startswith(PREFIX) and key.endswith(".md")) == sorted(
        f"{PREFIX}{note['filename']}" for note in result["notes"])
    assert metrics["control_gets"] == 6
    assert metrics["all_gets"] == 10
    assert result["has_more"] is False
    assert all(note["filename"].endswith(".md") for note in result["notes"])
    assert {note["provenance"]["is_local"] for note in result["notes"]} == {True, False}
    print("HOME_STORAGE_COST " + json.dumps({"case": "hivemind-2", **metrics}, sort_keys=True))


@pytest.mark.asyncio
@pytest.mark.parametrize('credential,allowed', [
    (None, None),
    ({'permissions': ['read'], 'allowed_resources': []}, []),
    ({'permissions': ['read'], 'allowed_resources': ['visible']}, ['visible']),
    ({'permissions': ['admin'], 'allowed_resources': []}, None),
])
@pytest.mark.parametrize('options,counts', [({}, True), ({'include_counts': False}, False)])
async def test_dashboard_space_list_tool_keeps_auth_filter_and_default(credential, allowed, options, counts):
    from mcp.server.mcpserver import MCPServer
    from live_mem.tools.space import register
    mcp = MCPServer('dashboard-metadata-test')
    register(mcp)
    handler = mcp._tool_manager.get_tool('space_list')
    assert handler.parameters['properties']['include_counts']['default'] is True
    service = AsyncMock()
    service.list_spaces.return_value = {'status': 'ok', 'spaces': []}
    with patch('live_mem.auth.context._get_effective_token_info', return_value=credential), \
         patch('live_mem.core.space.get_space_service', return_value=service):
        result = await handler.fn(**options)
    if credential is None:
        assert result['status'] == 'error' and 'Authentication' in result['message']
        service.list_spaces.assert_not_awaited()
    else:
        assert result['status'] == 'ok'
        service.list_spaces.assert_awaited_once_with(allowed_space_ids=allowed, include_counts=counts)


@pytest.mark.asyncio
@pytest.mark.parametrize('sort,ascending,descending', [
    ('name', ['a', 'b', 'c', 'z'], ['z', 'c', 'b', 'a']),
    ('created_at', ['a', 'b', 'c', 'z'], ['c', 'b', 'a', 'z']),
    ('last_consolidation', ['a', 'b', 'c', 'z'], ['b', 'a', 'z', 'c']),
])
@pytest.mark.parametrize('order', ['asc', 'desc'])
async def test_space_keyset_complete_traversal_with_ties_missing_and_utc(space_pages, sort, ascending, descending, order):
    service, _ = space_pages
    seen, cursor = [], ''
    for _ in range(5):
        page = await service.page_spaces(allowed_space_ids=['a', 'b', 'c', 'z'], include_counts=False,
                                         limit=1, sort=sort, order=order, cursor=cursor)
        assert page['status'] == 'ok' and page['total'] == 4
        seen.extend(s['space_id'] for s in page['spaces'])
        cursor = page['next_cursor']
        if cursor is None:
            break
    assert cursor is None
    assert seen == (ascending if order == 'asc' else descending)


@pytest.mark.asyncio
async def test_space_search_uses_visible_query_universe_and_never_the_owner_label(space_pages):
    # #2810: the free owner label is neither searched, filtered, faceted nor returned.
    service, _ = space_pages
    page = await service.page_spaces(allowed_space_ids=['a', 'b', 'c', 'z'], query='SHARED', limit=1)
    assert page['total'] == 3 and [s['space_id'] for s in page['spaces']] == ['a']
    assert 'owner_options' not in page and 'owner' not in page['spaces'][0]
    for query, expected in [('ALICE', []), ('TEAM', []), ('Z', ['z'])]:
        result = await service.page_spaces(allowed_space_ids=['a', 'b', 'c', 'z'], query=query)
        assert [s['space_id'] for s in result['spaces']] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize('options', [
    {'limit': 0}, {'limit': 101}, {'limit': True}, {'limit': '2'}, {'query': 'x' * 257},
    {'sort': 'count'}, {'sort': 'owner'}, {'order': 'up'},
])
async def test_space_page_rejects_invalid_arguments_before_io(space_pages, options):
    service, storage = space_pages
    result = await service.page_spaces(**options)
    assert result['status'] == 'error' and result['code'] == 'invalid_argument'
    assert storage.query.await_count == 0


@pytest.mark.parametrize('lane,expected', [
    (None, 'unavailable'),
    ({'running_job': {'status': 'running'}, 'queued_count': 2}, 'running'),
    ({'running_job': {'status': 'unknown'}, 'queued_count': 2}, 'unavailable'),
    ({'queued_count': 1}, 'queued'),
    ({'queued_count': 0, 'lane_state': 'idle'}, 'no_recent_history'),
    ({'queued_count': 0, 'lane_state': 'failed'}, 'failed'),
    ({'latest_jobs': [{'status': 'succeeded', 'result': {'status': 'partial'}}]}, 'partial'),
    ({'latest_jobs': [{'status': 'succeeded', 'result': {'batches_completed': 1, 'batches_total': 2}}]}, 'partial'),
    ({'latest_jobs': [{'status': 'failed', 'result': {}}]}, 'failed'),
    ({'latest_jobs': [{'status': 'succeeded', 'result': {}}]}, 'completed'),
    ({'latest_jobs': [{'status': 'succeeded', 'redacted': True}]}, 'unavailable'),
    ({'latest_jobs': [{'status': 'failed', 'redacted': True},
                      {'status': 'succeeded', 'finished_at': '2026-01-01T10:00:00Z'}]}, 'unavailable'),
    ({'latest_jobs': [{'status': 'succeeded', 'redacted': True},
                      {'status': 'failed', 'finished_at': '2026-01-01T10:00:00Z'}]}, 'unavailable'),
    ({'latest_jobs': [{'status': 'failed', 'finished_at': '2026-01-01T00:00:00Z'},
                      {'status': 'succeeded', 'finished_at': '2026-02-01T00:00:00Z'}]}, 'completed'),
])
def test_status_uses_latest_permitted_observation(lane, expected):
    from live_mem.core.space import _space_listing_status
    assert _space_listing_status(lane) == expected


@pytest.mark.asyncio
async def test_snapshot_single_pages_do_not_cache_and_caller_quota_preserves_other_views(space_pages):
    service, _ = space_pages
    args = dict(sort='short', allowed_space_ids=['a', 'b', 'c'], include_counts=False, limit=1)
    other = await service.page_spaces(**args, audience={'id': 'other'})
    for _ in range(10):
        assert (await service.page_spaces(**args, audience={'id': 'busy'}))['status'] == 'ok'
    assert len(service._listing_snapshots.entries) == 5
    assert (await service.page_spaces(**args, audience={'id': 'other'}, cursor=other['next_cursor']))['status'] == 'ok'
    before = len(service._listing_snapshots.entries)
    one = await service.page_spaces(**{**args, 'limit': 100}, audience={'id': 'single'})
    assert one['next_cursor'] is None and len(service._listing_snapshots.entries) == before


def test_redacted_history_selection_guard_is_mutation_proven(monkeypatch):
    import inspect
    from live_mem.core import space as module
    source = inspect.getsource(module._space_listing_status)
    old = "terminal[0] if any(job.get('redacted') for job in terminal) else max(terminal, key=finished)"
    assert source.count(old) == 1
    namespace = dict(vars(module))
    exec(compile(source.replace(old, 'max(terminal, key=finished)'), '<redacted-latest-mutant>', 'exec'), namespace)
    monkeypatch.setattr(module, '_space_listing_status', namespace['_space_listing_status'])
    with pytest.raises(AssertionError):
        test_status_uses_latest_permitted_observation({'latest_jobs': [
            {'status': 'failed', 'redacted': True},
            {'status': 'succeeded', 'finished_at': '2026-01-01T10:00:00Z'}]}, 'unavailable')



@pytest.fixture
def space_pages(monkeypatch):
    """Replace retired object fan-out with OP2's bounded read contract.

    Real persistence/no-canonical-I/O lives in test_core_catalog; these cases
    exercise ordering, filters, cursors and failures with controlled readings.
    """
    from types import SimpleNamespace
    from live_mem.core import core_catalog, operational_observers as observations
    from live_mem.core.core_catalog import CatalogSpace, CatalogPage
    from live_mem.core.operational_observers import LongView, LaneView
    metadata = {
        'c': {'owner': 'Team', 'description': 'shared', 'created_at': '2026-01-01T01:00:00+01:00', 'last_consolidation': 'bad'},
        'b': {'owner': 'Team', 'description': 'shared', 'created_at': '2026-01-01T00:00:00Z', 'last_consolidation': '2026-02-01T00:00:00Z'},
        'a': {'owner': 'Alice', 'description': 'shared', 'created_at': '2025-01-01T00:00:00Z', 'last_consolidation': '2026-01-01T00:00:00Z'},
        'z': {'owner': '', 'description': 'other', 'created_at': '', 'last_consolidation': None},
        'y': {'owner': 'Hidden', 'description': 'secret'},
    }
    fake = SimpleNamespace(metadata=metadata, counts={}, longs={}, lanes={}, complete=True,
        lifecycle_epochs={}, metadata_epochs={}, lifecycle_active={}, _healthy=True,
        runtime=SimpleNamespace(reconciliation_token='generation', status=SimpleNamespace(state='ready')))
    async def page(*, after='', limit=100):
        ids = [sid for sid in sorted(fake.metadata) if sid > after][:limit]
        return CatalogPage(tuple(CatalogSpace(sid, 'incarnation', 'revision', fake.metadata[sid],
            fake.counts.get(sid, 1), 1, fake.counts.get(sid, 1), 1, 'fresh', '2026-01-01T00:00:00Z') for sid in ids),
            fake.complete, ids[-1] if len(ids) == limit else '', '2026-01-01T00:00:00Z')
    fake.query = AsyncMock(side_effect=page)
    async def observed(sid, **kwargs):
        value = fake.longs.get(sid, ('known', None, fake.counts.get(sid, 1), 'fresh', None))
        return LongView(*value), LaneView(False, 0, 'fresh', None)
    fake.observed = AsyncMock(side_effect=observed)
    async def summary(sid):
        return fake.lanes.get(sid, dict(space_id=sid, lane_state='idle', queued_count=0, running_job=None,
                                      latest_jobs=[], queued_jobs=[], queued_job_ids=[], manual_compaction=None))
    fake.summary = AsyncMock(side_effect=summary)
    monkeypatch.setattr(core_catalog, 'get_core_catalog', lambda: fake)
    monkeypatch.setattr(observations, 'observed', fake.observed)
    monkeypatch.setattr('live_mem.core.consolidation_queue.peek_consolidation_queue',
                        lambda: SimpleNamespace(get_space_summary=fake.summary))
    return SpaceService(), fake


@pytest.mark.parametrize('counts', [False, True, None])
@pytest.mark.parametrize('allowed', [None, [], ['a', 'b', 'c']])
async def test_dashboard_metadata_inventory_io_and_legacy_default(space_pages, counts, allowed):
    service, catalog = space_pages
    options = {} if counts is None else dict(include_counts=counts)
    result = await service.list_spaces(allowed_space_ids=allowed, **options)
    ids = sorted(catalog.metadata) if allowed is None else allowed
    assert result['status'] == 'ok' and result['total'] == len(ids)
    assert [row['space_id'] for row in result['spaces']] == ids
    for row in result['spaces']:
        assert row['description'] == catalog.metadata[row['space_id']]['description']
        if counts is False:
            assert 'live_notes_count' not in row and 'bank_files_count' not in row
        else:
            assert row['live_notes_count'] == row['bank_files_count'] == 1


@pytest.mark.parametrize('sort', ['short', 'mid', 'long'])
@pytest.mark.parametrize('order', ['asc', 'desc'])
async def test_numeric_snapshot_orders_global_inventory_and_reuses_reads(space_pages, sort, order):
    service, catalog = space_pages
    catalog.counts = dict(a=2, b=0, c=11)
    args = dict(allowed_space_ids=['a', 'b', 'c'], sort=sort, order=order, limit=1, include_long=True)
    first = await service.page_spaces(**args)
    assert first['total'] == 3
    calls = (catalog.query.await_count, catalog.observed.await_count, catalog.summary.await_count)
    second = await service.page_spaces(**args, cursor=first['next_cursor'])
    third = await service.page_spaces(**args, cursor=second['next_cursor'])
    assert [page['spaces'][0]['space_id'] for page in (first, second, third)] == (
        ['b', 'a', 'c'] if order == 'asc' else ['c', 'a', 'b'])
    assert calls == (catalog.query.await_count, catalog.observed.await_count, catalog.summary.await_count)


@pytest.mark.parametrize('order,expected', [('asc', ['b', 'a', 'c', 'z']), ('desc', ['a', 'b', 'z', 'c'])])
async def test_long_unknowns_are_last_not_zero(space_pages, order, expected):
    service, catalog = space_pages
    catalog.longs = dict(a=('known', None, 12, 'fresh', None), b=('known', None, 0, 'fresh', None),
        c=('unknown', 'not_observed', None, 'unknown', None), z=('not_connected', None, None, 'fresh', None))
    result = await service.page_spaces(allowed_space_ids=['a', 'b', 'c', 'z'], sort='long', order=order, include_long=True)
    assert [row['space_id'] for row in result['spaces']] == expected
    assert next(row for row in result['spaces'] if row['space_id'] == 'b')['long']['documents'] == 0
    assert next(row for row in result['spaces'] if row['space_id'] == 'z')['long']['documents'] is None
    catalog.longs['b'] = ('known', None, 0, 'stale', None)
    result = await service.page_spaces(allowed_space_ids=['a', 'b'], sort='long', include_long=True)
    assert [row['space_id'] for row in result['spaces']] == ['a', 'b']
    assert result['spaces'][1]['long']['freshness'] == 'stale'


async def test_status_snapshot_facets_stability_and_scope(space_pages):
    service, catalog = space_pages
    catalog.lanes = {'a': dict(latest_jobs=[dict(status='succeeded')]),
                     'b': dict(running_job=dict(status='running')), 'c': dict(lane_state='failed')}
    args = dict(allowed_space_ids=['a', 'b', 'c'], statuses=['running', 'failed'], limit=1)
    first = await service.page_spaces(**args)
    assert first['total'] == 2 and first['spaces'][0]['space_id'] == 'b'
    assert {x['status']: x['count'] for x in first['status_options']} == dict(
        running=1, queued=0, failed=1, partial=0, completed=1, no_recent_history=0, unavailable=0)
    catalog.lanes['c'] = dict(latest_jobs=[dict(status='succeeded')])
    second = await service.page_spaces(**args, cursor=first['next_cursor'])
    assert second['spaces'][0]['consolidation_status'] == 'failed'
    assert catalog.summary.await_count == 3
    assert (await service.page_spaces(**args))['total'] == 1
    scoped = await service.page_spaces(allowed_space_ids=['a', 'b', 'c'])
    assert sum(x['count'] for x in scoped['status_options']) == 3 and 'owner_options' not in scoped


async def test_space_capacity_applies_after_the_query_and_returns_no_owner_label(space_pages, monkeypatch):
    # #2810: replaces the bounded owner_options test; the label is never a facet or a row field.
    from live_mem.core import space as module
    service, catalog = space_pages
    catalog.metadata = {f's{i:03}': dict(owner=f's{i:03}') for i in range(301)}
    monkeypatch.setattr(module, '_SPACE_SNAPSHOT_MAX_ROWS', 2)
    result = await service.page_spaces(query='s300')
    assert result['total'] == 1 and result['spaces'][0]['space_id'] == 's300'
    assert 'owner' not in result['spaces'][0] and 'owner_options' not in result


@pytest.mark.parametrize('match_none', [False, True])
async def test_explicit_match_none_and_literal_description_data(space_pages, match_none):
    service, catalog = space_pages
    literal = '__hivemind_match_none__'
    catalog.metadata['a']['description'] = literal
    result = await service.page_spaces(query=literal, match_none=match_none)
    assert result['total'] == (0 if match_none else 1)
    assert [row['space_id'] for row in result['spaces']] == ([] if match_none else ['a'])


@pytest.mark.parametrize('sort', ['name', 'created_at', 'last_consolidation', 'short', 'mid', 'long'])
async def test_space_cursor_binds_identity_scope_filters_and_absolute_expiry(space_pages, monkeypatch, sort):
    from live_mem.core import space as module
    service, catalog = space_pages
    clock = [1000.]
    monkeypatch.setattr(module.time, 'monotonic', lambda: clock[0])
    args = dict(allowed_space_ids=['a', 'b', 'c'], audience={'id': 'one'}, sort=sort, limit=1)
    first = await service.page_spaces(**args)
    cursor = first['next_cursor']
    equivalent = await service.page_spaces(**{**args, 'allowed_space_ids': ['c', 'b', 'a'], 'limit': 2}, cursor=cursor)
    assert equivalent['status'] == 'ok' and len(equivalent['spaces']) == 2
    for delta in [dict(audience={'id': 'two'}), dict(allowed_space_ids=[]), dict(query='shared'),
                  dict(order='desc'), dict(statuses=['running']), dict(match_none=True)]:
        assert (await service.page_spaces(**{**args, **delta}, cursor=cursor))['code'] == 'cursor_invalid'
    for forged in ['?', cursor[:-3], cursor + '!', 'x' * 2049]:
        assert (await service.page_spaces(**args, cursor=forged))['code'] == 'cursor_invalid'
    clock[0] += 59
    assert (await service.page_spaces(**args, cursor=cursor))['status'] == 'ok'
    clock[0] += 1
    assert (await service.page_spaces(**args, cursor=cursor))['code'] == 'cursor_invalid'
    clock[0] += 1
    fresh = await service.page_spaces(**args)
    catalog.lifecycle_epochs['a'] = catalog.lifecycle_epochs.get('a', 0) + 1
    assert (await service.page_spaces(**args, cursor=fresh['next_cursor']))['code'] == 'cursor_invalid'
    fresh = await service.page_spaces(**args)
    monkeypatch.setattr(module, '_SPACE_MAX_SNAPSHOTS', 1)
    await service.page_spaces(**args)
    assert (await service.page_spaces(**args, cursor=fresh['next_cursor']))['code'] == 'cursor_invalid'
    fresh = await service.page_spaces(**args)
    monkeypatch.setattr(module, '_SPACE_CURSOR_KEY', b'restarted')
    assert (await service.page_spaces(**args, cursor=fresh['next_cursor']))['code'] == 'cursor_invalid'


@pytest.mark.parametrize('change', ['revoke', 'manage', 'lifecycle', 'sealed', 'authority_revision'])
@pytest.mark.parametrize('compatibility', [False, True])
async def test_snapshot_authority_revocation_during_counting(space_pages, monkeypatch, change, compatibility):
    service, catalog = space_pages
    from live_mem.auth import context
    token = dict(type='auth17', mode='managed', agent_id='me')
    rights = {'read', 'manage'}
    visible = [True]
    authority_revision = [0]
    monkeypatch.setattr(context, 'listing_authority_revision', lambda _: authority_revision[0])
    monkeypatch.setattr(context, '_get_effective_token_info', lambda: token)
    monkeypatch.setattr(context, 'managed_spaces', lambda _: ['a', 'b', 'c'])
    monkeypatch.setattr(context, 'managed_actions', lambda *a: rights)
    monkeypatch.setattr('live_mem.core.local_mode.space_visible', lambda sid: visible[0])
    async def altered(sid, **kwargs):
        if change == 'revoke': token.clear()
        if change == 'manage': rights.discard('manage')
        if change == 'lifecycle': catalog.lifecycle_epochs['a'] = catalog.lifecycle_epochs.get('a', 0) + 1
        if change == 'sealed': visible[0] = False
        if change == 'authority_revision': authority_revision[0] += 1
        return dict(space_id=sid, lane_state='idle', queued_count=0, latest_jobs=[])
    catalog.summary.side_effect = altered
    method = service.list_spaces if compatibility else service.page_spaces
    result = await method(allowed_space_ids=['a', 'b', 'c'])
    assert result.get('code') == 'cursor_invalid'
    assert not service._listing_snapshots.entries


async def test_store_authority_aba_invalidates_catalog_snapshot(space_pages, monkeypatch):
    """Extend the revision case above to real grant transactions, including ABA."""
    from types import SimpleNamespace
    from uuid import uuid4
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.loader import SnapshotLoader
    from hivemind_authority.protocol import Audit
    from live_mem.auth import context
    from live_mem.core import auth_runtime
    service, catalog = space_pages
    deployment, tenant, user, grant = (str(uuid4()) for _ in range(4))
    stamp = '2026-11-02T20:00:00.000000Z'
    store = FakeAuthority(deployment)
    def event():
        return Audit(str(uuid4()), stamp, 'system', deployment, 'system', deployment, 'test', 'space', 'a', 'success')
    def seed(tx):
        tx.put('users', dict(origin='oidc', user_id=user, status='active', email='u@example.org', email_normalized='u@example.org',
                             created_at=stamp, updated_at=stamp))
        tx.put('tenants', dict(tenant_id=tenant, name='tenant', status='active'))
        q = tx.scoped(tenant)
        q.put('tenant_members', dict(tenant_id=tenant, user_id=user, role='member'))
        q.put('spaces', dict(space_id='a', tenant_id=tenant, owner_user_id=None, kind='common', created_at=stamp, status_changed_at=stamp, retired_at=None, status='active'))
        q.put('grants', dict(grant_id=grant, tenant_id=tenant, subject_kind='user', subject_id=user,
                             scope_kind='space', scope_id='a', level='manage', created_by=user, revoked_at=None))
    store.transact(None, 0, event(), seed)
    loader = SnapshotLoader(store)
    runtime = SimpleNamespace(state='ready', authority=store, authority_snapshot=loader.load)
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: runtime)
    token = dict(type='auth17', mode='managed', agent_id='me', tenant_id=tenant)
    monkeypatch.setattr(context, '_get_effective_token_info', lambda: token)
    monkeypatch.setattr(context, 'managed_spaces', lambda _: ['a', 'b', 'c'])
    monkeypatch.setattr(context, 'managed_actions', lambda *args: {'read', 'manage'})
    changed = False
    async def altered(sid, **kwargs):
        nonlocal changed
        if not changed:
            changed = True
            def update(revoked):
                store.transact(tenant, store.store_version, event(), lambda q: q.put('grants',
                    dict(q.get('grants', (grant,))) | {'revoked_at': revoked}))
            update(stamp)
            update(None)
        return dict(space_id=sid, lane_state='idle', queued_count=0, latest_jobs=[])
    catalog.summary.side_effect = altered
    result = await service.page_spaces(allowed_space_ids=['a', 'b', 'c'])
    assert result.get('code') == 'cursor_invalid'
    assert not service._listing_snapshots.entries


async def test_status_reuses_managed_lane_redaction(space_pages, monkeypatch):
    service, catalog = space_pages
    from live_mem.auth import context
    token = dict(type='auth17', mode='managed', agent_id='me')
    rights = {'read'}
    monkeypatch.setattr(context, '_get_effective_token_info', lambda: token)
    monkeypatch.setattr(context, 'managed_spaces', lambda _: ['a'])
    monkeypatch.setattr(context, 'managed_actions', lambda *a: rights)
    for newest, older in [('failed', 'succeeded'), ('succeeded', 'failed')]:
        catalog.lanes['a'] = dict(space_id='a', lane_state='idle', queued_count=0, latest_jobs=[
            dict(job_id='private', requested_by='other', status=newest, finished_at='2026-01-02T00:00:00Z', result={'status': 'partial'}),
            dict(job_id='own', requested_by='me', status=older, finished_at='2026-01-01T00:00:00Z', result={})])
        row, = (await service.page_spaces())['spaces']
        assert row['consolidation_status'] == 'unavailable'
        assert 'private' not in json.dumps(row) and 'partial' not in json.dumps(row)
    token['agent_id'] = 'other'
    assert (await service.page_spaces())['spaces'][0]['consolidation_status'] == 'partial'
    token['agent_id'] = 'me'; rights.add('manage')
    assert (await service.page_spaces())['spaces'][0]['consolidation_status'] == 'partial'


async def test_snapshot_bounds_timeout_cancellation_and_failure_do_not_cache(space_pages, monkeypatch):
    import asyncio
    from live_mem.core import space as module
    service, catalog = space_pages
    monkeypatch.setattr(module, '_SPACE_SNAPSHOT_MAX_ROWS', 2)
    assert (await service.page_spaces())['code'] == 'listing_capacity_exceeded'
    monkeypatch.setattr(module, '_SPACE_SNAPSHOT_MAX_ROWS', 10000)
    monkeypatch.setattr(module, '_SPACE_SNAPSHOT_MAX_BYTES', 1)
    assert (await service.page_spaces())['code'] == 'listing_capacity_exceeded'
    monkeypatch.setattr(module, '_SPACE_SNAPSHOT_MAX_BYTES', 16 * 1024 * 1024)
    catalog.query.side_effect = ConnectionError('secret detail')
    assert 'secret' not in str(await service.page_spaces())
    async def stalled(**kwargs):
        await asyncio.Event().wait()
    catalog.query.side_effect = stalled
    monkeypatch.setattr(module, '_SPACE_LIST_TIMEOUT', .02)
    assert (await service.page_spaces())['code'] == 'listing_timeout'
    catalog.query.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await service.page_spaces()
    assert not service._listing_snapshots.entries


@pytest.mark.parametrize('guard,change', [('authority', 'manage'), ('lifecycle', 'lifecycle')])
async def test_catalog_publication_guards_are_mutation_proven(space_pages, monkeypatch, guard, change):
    from live_mem.core import space_query
    monkeypatch.setattr(space_query, guard, (lambda *args, **kwargs: ({}, {}, frozenset())) if guard == 'lifecycle' else (lambda *args, **kwargs: 'unchecked'))
    with pytest.raises(AssertionError):
        await test_snapshot_authority_revocation_during_counting(space_pages, monkeypatch, change, False)


async def test_space_page_malformed_legacy_text_and_long_name_cursor(space_pages):
    # #2810: the long sort key moved from the removed owner sort to the display name.
    service, catalog = space_pages
    catalog.metadata = {'a': dict(owner={'legacy': 'text'}, description=['legacy'], display_name='🚀' * 10000 + 'zz'),
                        'b': dict(display_name='🚀' * 10000), 'c': dict(display_name='🚀' * 10000 + 'z')}
    first = await service.page_spaces(limit=1, sort='name')
    assert len(first['next_cursor']) < 2048 and first['spaces'][0]['space_id'] == 'b'
    second = await service.page_spaces(limit=1, sort='name', cursor=first['next_cursor'])
    assert second['spaces'][0]['space_id'] == 'c'
    legacy = next(row for row in (await service.page_spaces())['spaces'] if row['space_id'] == 'a')
    assert 'owner' not in legacy and legacy['description'] == ['legacy']
    assert catalog.metadata['a']['owner'] == {'legacy': 'text'}
    catalog.lifecycle_epochs['a'] = catalog.lifecycle_epochs.get('a', 0) + 1
    assert (await service.page_spaces(limit=1, sort='name', cursor=first['next_cursor']))['code'] == 'cursor_invalid'


async def test_snapshot_cold_collections_have_bounded_concurrency(space_pages, monkeypatch):
    import asyncio
    from live_mem.core import space as module
    service, catalog = space_pages
    active, peak = 0, 0
    async def stalled(**kwargs):
        nonlocal active, peak
        active += 1; peak = max(peak, active)
        try:
            await asyncio.Event().wait()
        finally:
            active -= 1
    catalog.query.side_effect = stalled
    monkeypatch.setattr(module, '_SPACE_LIST_TIMEOUT', .03)
    results = await asyncio.gather(*(service.page_spaces() for _ in range(3)))
    assert peak == 2 and active == 0
    assert [r['code'] for r in results] == ['listing_timeout'] * 3
    assert not service._listing_snapshots.entries
