"""Missing journal oracles; reuse normal-consolidation storage and plans (#1363)."""
import json
import asyncio
import threading
from hashlib import sha256
from io import BytesIO
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from live_mem.core.consolidation_journal import Journal, JournalError
from tests.test_normal_consolidation_safety import RecordingStorage, _output, _edit


@pytest.fixture
def conditioned(monkeypatch):
    """S3 conditional put and paginated listing without ledger fixtures."""
    from botocore.exceptions import ClientError
    from live_mem.core import storage as mod
    state = SimpleNamespace(objects={}, calls=[], pages=None, lock=threading.Lock())
    settings = SimpleNamespace(storage_backend='s3', s3_bucket_name='test', s3_endpoint_url='https://test.invalid',
        s3_signature_mode='dual', s3_sse=None, s3_sse_kms_key_id=None, proxy_url=None, s3_region_name='test',
        s3_access_key_id='test-access', s3_secret_access_key='test-secret')
    monkeypatch.setattr(mod, 'get_settings', lambda: settings)
    def client(*args, **kwargs):
        def put(**params):
            with state.lock:
                if params.get('IfNoneMatch') == '*' and params['Key'] in state.objects:
                    raise ClientError({'Error': {'Code': 'PreconditionFailed'}}, 'PutObject')
                old = state.objects.get(params['Key'])
                if 'IfMatch' in params and (old is None or params['IfMatch'] != '"' + sha256(old).hexdigest() + '"'):
                    raise ClientError({'Error': {'Code': 'PreconditionFailed'}}, 'PutObject')
                state.calls.append(('put', params))
                state.objects[params['Key']] = params['Body']
                return {}
        def get(**params):
            with state.lock:
                body = state.objects.get(params['Key'])
                if body is None:
                    raise ClientError({'Error': {'Code': 'NoSuchKey'}}, 'GetObject')
                return {'Body': BytesIO(body), 'ContentLength': len(body), 'ETag': '"' + sha256(body).hexdigest() + '"'}
        def delete(**params):
            with state.lock:
                body = state.objects.get(params['Key'])
                if 'IfMatch' in params and (body is None or params['IfMatch'] != '"' + sha256(body).hexdigest() + '"'):
                    raise ClientError({'Error': {'Code': 'PreconditionFailed'}}, 'DeleteObject')
                state.calls.append(('delete', params))
                state.objects.pop(params['Key'], None)
                return {}
        def listing(**params):
            state.calls.append(('list', params))
            entries = [{'Key': key, 'Size': len(value), 'ETag': '"test"',
                        'LastModified': datetime(2026, 1, 1, tzinfo=timezone.utc)}
                       for key, value in sorted(state.objects.items()) if key.startswith(params['Prefix'])]
            start = (int(params['ContinuationToken']) if params.get('ContinuationToken') else
                     sum(row['Key'] <= params.get('StartAfter', '') for row in entries))
            end = start + params['MaxKeys']
            page = {'IsTruncated': end < len(entries), 'Contents': entries[start:end]}
            if page['IsTruncated']:
                page['NextContinuationToken'] = str(end)
            return page
        return SimpleNamespace(meta=SimpleNamespace(config=kwargs['config'], events=Mock()),
                               put_object=put, get_object=get, delete_object=delete,
                               list_objects_v2=listing, close=lambda: None)
    monkeypatch.setattr(mod.boto3, 'client', client)
    state.storage = mod.StorageService()
    return state


class JournalStorage(RecordingStorage):
    async def list_objects(self, prefix, max_keys=0, *, start_after=''):
        rows = await super().list_objects(prefix)
        rows = [row for row in rows if row['Key'] > start_after]
        return rows[:max_keys] if max_keys else rows

    async def put_create_once(self, key, content):
        if key in self.objects:
            return False
        await self.put(key, content, "application/json")
        return True


SPACE = "old-space"
KEY = f"{SPACE}/live/20261027T100000_agent_decision_12345678.md"
SOURCE = '---\nagent: "agent"\ncategory: "decision"\ntimestamp: "2026-10-27T10:00:00Z"\n---\nExact source é\n'


def inputs(storage, *, discarded=False):
    from live_mem.core.consolidator import _PreparedNormalBankWrite, _PreparedNormalBatch
    storage.objects.update({KEY: SOURCE, f"{SPACE}/_meta.json": "{}", f"{SPACE}/bank/facts.md": "old"})
    notes = [{"key": KEY, "content": SOURCE}]
    plan = _output(discarded=[{"note": 1, "reason": "superseded"}]) if discarded else _output(_edit())
    batch = _PreparedNormalBatch(bank_writes=() if discarded else (_PreparedNormalBankWrite(filename="facts.md", content="new", action='edit', operations_applied=1, cleanup_keys=(), notes=(1,)),),
                            synthesis_content='Synthesis', files_created=0, files_updated=0 if discarded else 1, operations_applied=0 if discarded else 1,
                            notes_applied=() if discarded else (1,), notes_discarded=(1,) if discarded else (),
                            discard_reasons=((1, "superseded"),) if discarded else ())
    return notes, plan, batch, [{"key": f"{SPACE}/bank/facts.md", "content": "old"}]


@pytest.mark.parametrize("discarded", [False, True])
async def test_prepare_preserves_exact_notes_without_changing_old_space(discarded):
    s = JournalStorage(); args = inputs(s, discarded=discarded); before = dict(s.objects)
    journal = Journal(s, SPACE)
    record = await journal.prepare(*args)
    assert record["notes"][0]["raw"] == SOURCE
    assert record["notes"][0]["content"] == "Exact source é"
    assert record["notes"][0]["status"] == ("discarded" if discarded else "integrated")
    assert record["notes"][0].get("reason") == ("superseded" if discarded else None)
    assert record["notes"][0]["noted_at"] == "2026-10-27T10:00:00Z"
    assert {k:v for k,v in s.objects.items() if "/journal/" not in k} == before
    assert len([k for k in s.objects if k.endswith('.prepare.json')]) == 1
    frozen = {k:v for k,v in s.objects.items() if '/journal/' in k}
    assert await journal.prepare(*args) == record
    assert {k:v for k,v in s.objects.items() if '/journal/' in k} == frozen
    args[1]["synthesis"] = "different plan"
    with pytest.raises(JournalError, match="journal_conflict"):
        await journal.prepare(*args)


async def test_pending_and_partial_are_never_reported_as_applied():
    s = JournalStorage(); journal = Journal(s, SPACE)
    record = await journal.prepare(*inputs(s))
    result = await journal.query()
    assert result["entries"][0]["application_status"] == "pending"
    assert result["entries"][0]["edits"][0]["verification"] == "unknown"
    await journal.finish(record, {"status": "partial", "persistence_failed": True})
    row = (await journal.query())["entries"][0]
    assert row["application_status"] == "partial"
    assert row["edits"][0]["verification"] == "unknown"
    assert "content" not in row["edits"][0]
    assert "raw" not in row["notes"][0]


async def test_verified_result_survives_note_gc_and_has_exact_attribution():
    s = JournalStorage(); journal = Journal(s, SPACE)
    record = await journal.prepare(*inputs(s))
    s.objects[f"{SPACE}/bank/facts.md"] = "new"
    s.objects[f'{SPACE}/_synthesis.md'] = journal.prepared(record).synthesis_md
    await journal.finish(record, {"status": "ok"})
    await s.delete(KEY)
    row = (await journal.query(file="facts.md", section="## Status", text="source É"))["entries"][0]
    assert row["consolidation_id"] == record["consolidation_id"]
    assert row["application_status"] == "applied"
    assert row["edits"][0]["notes"] == [KEY.rsplit("/", 1)[-1]]
    assert row["edits"][0]["verification"] == "verified"
    assert (await journal.query(file="else.md"))["entries"] == []
    assert (await journal.query(section="## Status"))["status"] == "error"
    before = dict(s.objects)
    with pytest.raises(JournalError, match='journal_conflict'):
        await journal.finish(record, {'status':'partial'})
    assert s.objects == before


async def test_completed_continuation_preserves_pending_marker_during_source_preparation(monkeypatch):
    from hivemind_authority.consolidation_continuation import empty
    from live_mem.core import reservation_guard
    from live_mem.core.consolidation_continuation import ConsolidationContinuation

    storage = JournalStorage()
    storage.adapter = SimpleNamespace(runtime=SimpleNamespace(storage=storage))
    journal = Journal(storage, SPACE)
    record = await journal.prepare(*inputs(storage))
    storage.objects[f"{SPACE}/bank/facts.md"] = "new"
    storage.objects[f"{SPACE}/_synthesis.md"] = journal.prepared(record).synthesis_md
    await journal.finish(record, {"status": "ok"})
    await storage.delete(KEY)
    marker_key = journal.pending_key(record["consolidation_id"])
    before = dict(storage.objects)
    continuation = ConsolidationContinuation(storage, {"space_id": SPACE}, empty(), None)
    continuation.source_hashes = dict(journal.marker(record)["sources"])

    async def reserved(space):
        assert space == SPACE
        raise reservation_guard.SpaceReservedError(space)

    monkeypatch.setattr(reservation_guard, "_checker", reserved)
    with pytest.raises(reservation_guard.SpaceReservedError):
        await continuation.release_completed_markers()
    assert storage.objects == before

    monkeypatch.setattr(reservation_guard, "_checker", None)
    await continuation.release_completed_markers()
    assert storage.objects == {key: value for key, value in before.items() if key != marker_key}


async def test_journal_provenance_keeps_growing_history_and_exact_legacy_transition(monkeypatch):
    # Search/reuse: verified_result_survives_note_gc above owns exact history;
    # auth_authorship owns v1 bounds/forgery; MCP integration owns real admission.
    from dataclasses import replace
    from live_mem.core.auth_authorship import (NoteAuthor, label_note, source_reference,
        decorate_sources, prepare_journal_sources, read_sources, MAX_SOURCE_BYTES)
    from tests.test_auth_authorship import uid
    storage = JournalStorage()
    journal = Journal(storage, SPACE)
    args = inputs(storage)
    author = NoteAuthor(2, uid(81000), uid(81001), 'agent', uid(81001), uid(81002),
                        'user', uid(81003), 7, 'historical-agent')
    legacy_raw = label_note('---\nagent: "historical-agent"\n---\nlegacy fact', author)
    legacy = [source_reference(SPACE + '/live/legacy.md', legacy_raw)]
    current = decorate_sources('# Facts\n\nLegacy fact.\n', legacy)
    storage.objects[SPACE + '/bank/facts.md'] = current
    history = list(legacy)
    records = []
    for batch_index in range(6):
        notes = []
        for index in range(100):
            ident = 82000 + batch_index * 100 + index
            raw = label_note('---\nagent: "historical-agent"\n---\nexact source ' + str(ident),
                             replace(author, note_id=uid(ident), association_revision=8 + batch_index))
            key = SPACE + '/live/note-' + str(ident) + '.md'
            storage.objects[key] = raw
            notes.append(dict(key=key, content=raw))
            history.append(source_reference(key, raw))
        _, identifier = await journal.identity(notes)
        keys = [note['key'] for note in notes]
        batch = replace(args[2], bank_writes=(replace(args[2].bank_writes[0],
            content='# Facts\n\nAll previous facts retained.\n', notes=tuple(range(1, 101))),),
            notes_applied=tuple(range(1, 101)))
        bank = [dict(key=SPACE + '/bank/facts.md', content=current)]
        previous_synthesis = storage.objects.get(SPACE + '/_synthesis.md')
        prepared, synthesis_refs = prepare_journal_sources(batch, SPACE, identifier, bank, previous_synthesis)
        storage.decorate_synthesis = lambda content: decorate_sources(content, synthesis_refs, version=2)
        plan = dict(args[1]); plan['file_edits'] = [dict(action='create', filename='facts.md',
            content='All previous facts retained.', notes=list(range(1, 101)))]
        record = await journal.prepare(notes, plan, prepared, bank, previous_synthesis)
        records.append(record)
        if batch_index == 0:
            prior, = [row for row in record['provenance_before'] if row['key'] == SPACE + '/bank/facts.md']
            assert prior['envelope'] == dict(version=1, sources=legacy)
        current = prepared.bank_writes[0].content
        storage.objects[SPACE + '/bank/facts.md'] = current
        storage.objects[SPACE + '/_synthesis.md'] = journal.prepared(record).synthesis_md
        await journal.finish(record, dict(status='ok'))
        for note in notes:
            await storage.delete(note['key'])
        assert await journal.consumed(record)
        assert len(read_sources(current)) == 1 and len(current.encode()) < 300
        assert await journal.provenance(read_sources(current)[0]) == record
    assert len(history) == 601 and len(json.dumps(history).encode()) > MAX_SOURCE_BYTES
    # Walk existing exact-ID links after SHORT cleanup. No flattened lifetime union.
    reference = read_sources(current)[0]
    for batch_index, expected in reversed(list(enumerate(records))):
        record = await journal.provenance(reference)
        assert record == expected
        row, = (await journal.query(text=reference['consolidation_id']))['entries']
        assert row['notes'][0]['authorship']['associated_principal_id'] == author.associated_principal_id
        assert row['notes'][0]['authorship']['association_revision'] == 8 + batch_index
        prior, = [item for item in row['provenance_before'] if item['key'] == SPACE + '/bank/facts.md']
        if prior['envelope']['version'] == 1:
            assert prior['envelope']['sources'] == legacy
            break
        reference, = prior['envelope']['sources']
    else:
        pytest.fail('legacy association was lost')
    # Missing, foreign, renamed and altered historical evidence never verify.
    before = dict(storage.objects)
    ref = read_sources(current)[0]
    for invalid in (dict(ref, key='foreign/bank/facts.md'), dict(ref, key=SPACE + '/bank/renamed.md'),
                    dict(ref, consolidation_id='f'*64)):
        with pytest.raises(JournalError):
            await journal.provenance(invalid)
    key = journal.key(ref['consolidation_id'], 'prepare')
    storage.objects[key] = storage.objects[key].replace('All previous facts retained.', 'tampered')
    with pytest.raises(JournalError):
        await journal.provenance(ref)
    storage.objects = before

    # A checksum-valid record with inconsistent prepared output must also refuse.
    from live_mem.core.consolidation_journal import encoded, digest
    damaged = json.loads(before[key])
    damaged['prepared']['bank_writes'][0]['content'] += 'changed historical output'
    damaged['content_sha256'] = digest(encoded({k: v for k, v in damaged.items() if k != 'content_sha256'}))
    storage.objects[key] = encoded(damaged)
    outcome_key = journal.key(ref['consolidation_id'], 'result')
    outcome = json.loads(storage.objects[outcome_key])
    outcome['preparation_sha256'] = digest(encoded(damaged))
    storage.objects[outcome_key] = encoded(outcome)
    with pytest.raises(JournalError):
        await journal.provenance(ref)
    storage.objects = dict(before)

    # A valid foreign journal is still not a proof readable through this space.
    foreign = Journal(storage, 'foreign')
    foreign_notes = [dict(key='foreign/live/new.md', content=legacy_raw)]
    _, foreign_id = await foreign.identity(foreign_notes)
    foreign_batch, foreign_synthesis = prepare_journal_sources(args[2], 'foreign', foreign_id, [], None)
    storage.decorate_synthesis = lambda content: decorate_sources(content, foreign_synthesis, version=2)
    foreign_record = await foreign.prepare(foreign_notes, args[1], foreign_batch, [])
    storage.objects['foreign/bank/facts.md'] = foreign_batch.bank_writes[0].content
    storage.objects['foreign/_synthesis.md'] = foreign.prepared(foreign_record).synthesis_md
    await foreign.finish(foreign_record, dict(status='ok'))
    foreign_ref, = read_sources(foreign_batch.bank_writes[0].content)
    assert await foreign.provenance(foreign_ref) == foreign_record
    with pytest.raises(JournalError):
        await journal.provenance(foreign_ref)

    # First v1 transition must retain all known refs or perform no journal/bank effect.
    transition = JournalStorage()
    transition_journal = Journal(transition, SPACE)
    args = inputs(transition)
    old_refs = [dict(kind='unclaimed', key=SPACE + '/live/' + str(i) + 'x'*400,
                    content_sha256='a'*64, origin_instance_id=None) for i in range(400)]
    old = decorate_sources('# Facts\n', old_refs)
    bank = [dict(key=SPACE + '/bank/facts.md', content=old)]
    transition.objects[bank[0]['key']] = old
    _, identifier = await transition_journal.identity(args[0])
    prepared, refs = prepare_journal_sources(args[2], SPACE, identifier, bank, None)
    transition.decorate_synthesis = lambda content: decorate_sources(content, refs, version=2)
    snapshot = dict(transition.objects)
    monkeypatch.setattr('live_mem.core.consolidation_journal.RECORD_BYTES', 100_000)
    with pytest.raises(JournalError, match='journal_capacity'):
        await transition_journal.prepare(args[0], args[1], prepared, bank)
    assert transition.objects == snapshot


async def test_exact_journal_lookup_retains_large_v1_transition_details():
    # Search: growing-history/transition test covers retention and capacity;
    # query_honestly_bounds_bytes below covers the response boundary.
    from live_mem.core.auth_authorship import decorate_sources, prepare_journal_sources
    from live_mem.core.consolidation_journal import OUTPUT_BYTES
    storage = JournalStorage()
    journal = Journal(storage, SPACE)
    args = inputs(storage)
    bank = list(args[3])
    for file_index in range(8):
        refs = [dict(kind='unclaimed', key=SPACE + '/live/' + str(file_index) + '-' + str(i) + 'x'*400,
                     content_sha256='a'*64, origin_instance_id=None) for i in range(160)]
        raw = decorate_sources('# Legacy\n', refs)
        key = SPACE + '/bank/legacy-' + str(file_index) + '.md'
        storage.objects[key] = raw
        bank.append(dict(key=key, content=raw))
    _, identifier = await journal.identity(args[0])
    prepared, synth_refs = prepare_journal_sources(args[2], SPACE, identifier, bank, None)
    storage.decorate_synthesis = lambda content: decorate_sources(content, synth_refs, version=2)
    record = await journal.prepare(args[0], args[1], prepared, bank)
    storage.objects[SPACE + '/bank/facts.md'] = prepared.bank_writes[0].content
    storage.objects[SPACE + '/_synthesis.md'] = journal.prepared(record).synthesis_md
    await journal.finish(record, dict(status='ok'))
    result = await journal.query(text=identifier)
    row, = result['entries']
    assert row['provenance_before'] == record['provenance_before']
    assert sum(len(item['envelope']['sources']) for item in row['provenance_before'] if item['envelope']) == 1280
    assert result['partial'] is False and result['has_more'] is False
    assert 512*1024 < len(json.dumps(result).encode()) <= OUTPUT_BYTES


async def test_transaction_time_is_independent_of_note_date(monkeypatch):
    s = JournalStorage(); journal = Journal(s, SPACE)
    monkeypatch.setattr("live_mem.core.consolidation_journal.now", lambda: "2026-10-27T10:00:00Z")
    args = inputs(s); args[0][0]["content"] = SOURCE.replace("2026-10-27T10:00:00Z", "2026-02-03T10:00:00Z")
    await journal.prepare(*args)
    assert len((await journal.query(from_="2026-10-01"))["entries"]) == 1
    assert (await journal.query(to="2026-03-01"))["entries"] == []


async def test_query_honestly_bounds_bytes_and_count(monkeypatch):
    s = JournalStorage(); journal = Journal(s, SPACE)
    await journal.prepare(*inputs(s))
    monkeypatch.setattr("live_mem.core.consolidation_journal.OUTPUT_BYTES", 200)
    result = await journal.query()
    assert result["entries"] == [] and result["partial"] and result["has_more"]
    assert len(json.dumps(result, ensure_ascii=False).encode()) <= 200


async def test_legacy_space_without_journal_is_empty_and_read_only():
    s = JournalStorage(); inputs(s); before = dict(s.objects)
    result = await Journal(s, SPACE).query()
    assert result["entries"] == [] and result["history_complete"] is False
    assert result["history_start"] is None
    assert s.objects == before


@pytest.mark.parametrize("kind", ["io", "json", "unknown-key"])
async def test_storage_faults_and_corruption_are_not_absence(kind):
    s = JournalStorage(); j = Journal(s, SPACE); record = await j.prepare(*inputs(s))
    key = f"{SPACE}/journal/{record['consolidation_id']}.prepare.json"
    if kind == "json": s.objects[key] = "{broken"
    elif kind == "unknown-key": s.objects[f"{SPACE}/journal/recent/not-a-record.json"] = "{}"
    else:
        async def fail(*args, **kwargs): raise RuntimeError("SECRET backend")
        s.list_objects = fail
    with pytest.raises((JournalError, RuntimeError)):
        await j.query()


async def test_purge_only_validated_journal_prefix():
    s = JournalStorage(); j = Journal(s, SPACE); await j.prepare(*inputs(s))
    s.objects["other/journal/preserve"] = "other"
    s.objects[f"_backups/{SPACE}/old/journal/preserve"] = "backup"
    before = {k:v for k,v in s.objects.items() if not k.startswith(f"{SPACE}/journal/")}
    result = await j.purge()
    assert result["deleted"] == 3
    assert s.objects == before
    assert (await j.query())["entries"] == []


@pytest.mark.parametrize("space", ["../other", "a/b", "", "a\\b"])
def test_namespace_rejected_before_io(space):
    with pytest.raises(JournalError): Journal(JournalStorage(), space)


def pipeline(monkeypatch, storage, *, discarded=False):
    from live_mem.core import consolidator as module
    from live_mem.core.write_sink import DirectLocalWriteSink
    from tests.test_normal_consolidation_safety import _service, _seed, NOTE, SPACE, _create
    bank = _seed(storage)
    service = _service()
    service._batch_size = 1
    service._validation_enabled = False
    service._bank_file_max_size = 35000
    service._collect_inputs = AsyncMock(return_value=dict(
        notes=[dict(key=NOTE, content=storage.objects[NOTE])], notes_keys=[NOTE],
        notes_remaining=0, bank_files=bank, rules="unchanged rules", discarded_notes=[], synthesis=""))
    service._resolve_direct_local_compaction_sink = AsyncMock(return_value=DirectLocalWriteSink(storage))
    service._call_llm = AsyncMock(return_value=dict(status="ok", usage={}, data=(
        _output(discarded=[dict(note=1, reason="superseded")]) if discarded else _output(_create()))))
    monkeypatch.setattr(module, "get_storage", lambda: storage)
    return service, SPACE, NOTE


async def test_fresh_batches_split_when_encoded_sources_cannot_share_a_record(monkeypatch):
    storage = JournalStorage()
    service, space, first = pipeline(monkeypatch, storage, discarded=True)
    del service._collect_inputs
    service._batch_size = 2
    second = f"{space}/live/second.md"
    storage.objects[first] = SOURCE + "é" * 1000
    storage.objects[second] = SOURCE + "b" * 1900
    monkeypatch.setattr("live_mem.core.consolidation_journal.RECORD_BYTES", 6000)

    result = await service.consolidate(space, enforce_cooldown=False)

    assert result["status"] == "ok", result
    assert result["notes_deleted"] == 2
    assert service._call_llm.await_count == 2
    assert first not in storage.objects and second not in storage.objects


@pytest.mark.parametrize("cause", ["journal_source_capacity", "context_source_capacity"])
async def test_over_capacity_source_is_reported_and_retained_across_fresh_runs(monkeypatch, cause):
    storage = JournalStorage()
    service, space, retained = pipeline(monkeypatch, storage, discarded=True)
    del service._collect_inputs
    service._max_notes = 200
    healthy = f"{space}/live/second.md"
    if cause == "journal_source_capacity":
        from live_mem.core.consolidation_journal import _source_bytes

        original = SOURCE + "é" * 1600
        source_only = _source_bytes({"key": retained, "content": original})
        monkeypatch.setattr("live_mem.core.consolidation_journal.RECORD_BYTES", source_only + 50)
    else:
        from live_mem.core.consolidator import _normal_input_tokens

        prompt = service._build_prompt(space, "", "", [{"key": healthy, "content": SOURCE}], [])
        service._context_window = _normal_input_tokens(prompt) + 256
        original = SOURCE + "a" * 2000
    storage.objects[retained] = original
    storage.objects[healthy] = SOURCE

    retained_only = await service.consolidate(space, note_keys=[retained], enforce_cooldown=False)
    assert retained_only["status"] == "conflict"
    assert service._call_llm.await_count == 0

    first = await service.consolidate(space, enforce_cooldown=False)
    assert first["status"] == "ok", first
    assert first["quarantined_notes"] == {cause: 1}
    assert first["notes_deleted"] == 1
    assert healthy not in storage.objects
    assert storage.objects[retained] == original
    assert service._call_llm.await_count == 1

    restarted, _, _ = pipeline(monkeypatch, JournalStorage(), discarded=True)
    del restarted._collect_inputs
    restarted._context_window = service._context_window
    restarted._resolve_direct_local_compaction_sink = service._resolve_direct_local_compaction_sink
    idle = await restarted.consolidate(space, enforce_cooldown=False)
    assert idle["status"] == "ok"
    assert idle["quarantined_notes"] == {cause: 1}
    assert idle["notes_processed"] == 0
    assert restarted._call_llm.await_count == 0
    assert storage.objects[retained] == original


@pytest.mark.parametrize("cause", ["context", "prepared_record"])
async def test_group_capacity_falls_back_to_singletons_without_quarantining_sources(monkeypatch, cause):
    from live_mem.core.consolidator import _normal_input_tokens

    storage = JournalStorage()
    service, space, first = pipeline(monkeypatch, storage, discarded=True)
    del service._collect_inputs
    second = f"{space}/live/second.md"
    for key in (first, second):
        storage.objects[key] = SOURCE + "x" * 650
    service._batch_size = 2
    if cause == "context":
        inputs = await service._collect_inputs(space, storage=storage)
        prompt = service._build_prompt(space, inputs["rules"], inputs["synthesis"],
                                       inputs["notes"][:1], inputs["bank_files"])
        service._context_window = _normal_input_tokens(prompt) + 16
        expected_calls = 2
    else:
        monkeypatch.setattr("live_mem.core.consolidation_journal.RECORD_BYTES", 4200)
        original = service._call_llm.return_value
        service._call_llm.side_effect = [
            dict(status="ok", usage={"total_tokens": 17}, data=_output(
                synthesis="x" * 950,
                discarded=[{"note": i, "reason": "superseded"} for i in (1, 2)],
            )),
            original,
            original,
        ]
        expected_calls = 3

    result = await service.consolidate(space, enforce_cooldown=False)

    assert result["status"] == "ok", result
    assert result["notes_deleted"] == 2
    assert result["isolated_batches"] == 1
    assert not result.get("quarantined_notes")
    assert service._call_llm.await_count == expected_calls
    if cause == "prepared_record":
        assert result["llm_tokens_used"] == 17


async def test_capacity_split_uses_permanent_context_stop_for_initial_singleton(monkeypatch):
    from live_mem.core.consolidator import _normal_input_tokens

    storage = JournalStorage()
    service, space, first = pipeline(monkeypatch, storage)
    del service._collect_inputs
    del service._call_llm
    second = f"{space}/live/second.md"
    storage.objects[first] = storage.objects[second] = SOURCE
    service._batch_size = 2
    prompt = service._build_prompt(space, "", "", [{"key": first, "content": SOURCE}], [])
    service._context_window = _normal_input_tokens(prompt) + 128
    storage.objects[f"{space}/_rules.md"] = "Additional space rules.\n" * 128
    before = dict(storage.objects)

    result = await service.consolidate(space, enforce_cooldown=False)

    assert result["status"] == "error", result
    assert result["isolated_batches"] == 1 and result["failed_note"] == 1
    assert result["diagnostic"]["cause"] == "context_window_exhausted"
    assert result["diagnostic"]["category"] == "permanent"
    assert not result.get("quarantined_notes")
    assert service._complete_chat.calls == 0
    assert storage.objects == before


async def test_pending_source_replays_preparation_even_if_the_window_shrinks(monkeypatch):
    from live_mem.core.consolidator import _normal_input_tokens

    storage = JournalStorage()
    service, space, source = pipeline(monkeypatch, storage, discarded=True)
    del service._collect_inputs
    original = SOURCE + "a" * 16_384
    storage.objects[source] = original
    service._write_results = AsyncMock(side_effect=RuntimeError("interrupted after preparation"))

    interrupted = await service.consolidate(space, enforce_cooldown=False)
    assert interrupted["status"] != "ok"
    assert storage.objects[source] == original
    assert await Journal(storage, space)._pending()

    del service._write_results
    base_prompt = service._build_prompt(space, "", "", [{"key": source, "content": SOURCE}], [])
    service._context_window = _normal_input_tokens(base_prompt) + 256
    resumed = await service.consolidate(space, enforce_cooldown=False)

    assert resumed["status"] == "ok", resumed
    assert resumed["notes_deleted"] == 1
    assert not resumed.get("quarantined_notes")
    assert service._call_llm.await_count == 1


async def test_unparseable_legacy_source_does_not_preempt_a_valid_batch_prefix(monkeypatch):
    storage = JournalStorage()
    service, space, first = pipeline(monkeypatch, storage, discarded=True)
    del service._collect_inputs
    later = f"{space}/live/second.md"
    storage.objects[later] = "---\nIncomplete legacy metadata\n"

    result = await service.consolidate(space, enforce_cooldown=False)

    assert result["status"] == "partial", result
    assert result["notes_deleted"] == 1
    assert first not in storage.objects
    assert storage.objects[later] == "---\nIncomplete legacy metadata\n"


@pytest.mark.parametrize("discarded", [False, True])
async def test_old_space_first_batch_is_durable_before_consumption(monkeypatch, discarded):
    s = JournalStorage(); service, space, note = pipeline(monkeypatch, s, discarded=discarded)
    before_bank = s.objects[f"{space}/bank/facts.md"]
    result = await service.consolidate(space, enforce_cooldown=False)
    assert result["status"] == "ok", result
    records = (await Journal(s, space).query())["entries"]
    assert len(records) == 1 and records[0]["application_status"] == "applied"
    assert records[0]["notes"][0]["status"] == ("discarded" if discarded else "integrated")
    assert note not in s.objects and s.objects[f"{space}/bank/facts.md"] == before_bank
    events = s.events
    prepare = next(i for i, e in enumerate(events) if e[0] == 'put' and e[1].endswith('.prepare.json'))
    proof = next(i for i, e in enumerate(events) if e[0] == 'put' and e[1].endswith('.result.json'))
    deletion = next(i for i, e in enumerate(events) if e[0].startswith('delete'))
    assert prepare < proof < deletion
    if not discarded:
        bank_write = next(i for i,e in enumerate(events) if e == ('put', f'{space}/bank/new.md'))
        assert prepare < bank_write < proof
    prompt = repr(service._call_llm.call_args)
    assert 'preparation_sha256' not in prompt and '.prepare.json' not in prompt


@pytest.mark.parametrize("boundary", ["prepare", "bank", "result", "cancel"])
async def test_interruption_preserves_sources_then_reuses_proven_bundle(monkeypatch, boundary):
    s = JournalStorage(); service, space, note = pipeline(monkeypatch, s)
    put = s.put
    async def fault(key, content, content_type='text/plain'):
        if ((boundary in ('prepare', 'result') and key.endswith(f'.{boundary}.json'))
                or boundary in ('bank', 'cancel') and key == f'{space}/bank/new.md'):
            if boundary == 'cancel': raise asyncio.CancelledError
            raise RuntimeError('secret backend failure')
        await put(key, content, content_type)
    s.put = fault
    if boundary == 'cancel':
        with pytest.raises(asyncio.CancelledError): await service.consolidate(space, enforce_cooldown=False)
    else:
        result = await service.consolidate(space, enforce_cooldown=False)
        assert result['status'] != 'ok' and 'secret backend' not in repr(result)
    assert note in s.objects
    if boundary == 'prepare':
        assert f'{space}/bank/new.md' not in s.objects
        assert not (await Journal(s, space).query())['entries']
    else:
        records = (await Journal(s, space).query())['entries']
        assert len(records) == 1 and records[0]['application_status'] != 'applied'
        calls = service._call_llm.call_count
        s.put = put
        result = await service.consolidate(space, enforce_cooldown=False)
        assert result['status'] == 'ok', result
        assert service._call_llm.call_count == calls and note not in s.objects
        assert len((await Journal(s, space).query())['entries']) == 1


async def test_verified_retry_after_metadata_failure_reuses_batch_without_llm(monkeypatch):
    s = JournalStorage(); service, space, note = pipeline(monkeypatch, s)
    put = s.put
    async def fault(key, content, content_type='text/plain'):
        if key == f'{space}/_meta.json': raise RuntimeError('failed metadata')
        await put(key, content, content_type)
    s.put = fault
    first = await service.consolidate(space, enforce_cooldown=False)
    assert first['status'] != 'ok' and note in s.objects
    assert (await Journal(s, space).query())['entries'][0]['application_status'] == 'applied'
    s.put = put
    second = await service.consolidate(space, enforce_cooldown=False)
    assert second['status'] == 'ok', second
    assert service._call_llm.call_count == 1 and note not in s.objects
    assert len((await Journal(s, space).query())['entries']) == 1


@pytest.mark.parametrize('boundary', ['first-inference', 'second-inference', 'first-write',
    'later-write', 'short-delete', 'final-status', 'finalized-prefix'])
async def test_expired_durable_job_cancels_and_fresh_job_uses_journal(monkeypatch, tmp_path, boundary):
    # The old restart test deliberately changes its oracle: the same journal
    # still recovers, but only an explicitly submitted new job can use it.
    from uuid import uuid4
    from hivemind_authority.jobs import JobRepository
    from hivemind_authority.sqlite import SQLiteAuthority
    from live_mem.core.durable_queue import DurableConsolidationQueue
    from live_mem.worker import JobWorker
    from tests import test_authority_fake as contract
    from tests.test_normal_consolidation_safety import _create

    storage = JournalStorage()
    service, space, seed_note = pipeline(monkeypatch, storage)
    multi = boundary in ('second-inference', 'later-write', 'finalized-prefix')
    notes = [f'{space}/live/20000101T0000{i:02d}_alice_observation_deadbeef.md'
             for i in range(10 if multi else 5)]
    del storage.objects[seed_note]
    storage.objects.update({key: f'source note {i}' for i, key in enumerate(notes)})
    service._batch_size = 5
    shared = f'{space}/bank/facts.md'
    original = storage.objects[shared]
    positions = list(range(1, 6))
    first_plan = _output(_edit(operations=[dict(_edit()['operations'][0], notes=positions,
                                              content='- confirmed first batch')]))
    second_plan = _output(_edit(operations=[dict(_edit()['operations'][0], notes=positions,
                                               content='- confirmed second batch')]),
                          _create('second.md', notes=positions))
    if boundary == 'first-write':
        first_plan['file_edits'].append(_create('second.md', notes=positions))

    async def collect(*_args, **_kwargs):
        live = await storage.list_and_get(f'{space}/live/')
        return dict(notes=live, notes_keys=[item['key'] for item in live], notes_remaining=0,
                    bank_files=await storage.list_and_get(f'{space}/bank/'), rules='unchanged rules',
                    discarded_notes=[], synthesis=storage.objects.get(f'{space}/_synthesis.md', ''))

    service._collect_inputs = collect
    crashed, old_process = asyncio.Event(), True
    provider_batches = []
    async def pause():
        crashed.set()
        await asyncio.Event().wait()

    async def infer(*_args, **_kwargs):
        if old_process:
            batch = len(provider_batches) + 1
            provider_batches.append(batch)
            if (boundary, batch) in (('first-inference', 1), ('second-inference', 2)):
                await pause()
            if boundary == 'finalized-prefix' and batch == 2:
                return dict(status='error', message='controlled later batch refusal')
        else:
            batch = 2 if multi else 1
            provider_batches.append(batch)
        plan = first_plan if batch == 1 else second_plan
        if not old_process and boundary == 'short-delete':
            plan = _output(_create('fresh.md'))
        return dict(status='ok', usage={}, data=plan)

    service._call_llm = AsyncMock(side_effect=infer)
    put, delete = storage.put, storage.delete
    shared_writes = []
    async def put_then_interrupt(key, content, content_type='text/plain'):
        await put(key, content, content_type)
        if key == shared:
            shared_writes.append(content)
        if old_process and key == shared and (
                boundary == 'first-write' or boundary == 'later-write' and 'confirmed second batch' in content):
            await pause()

    async def delete_then_interrupt(key):
        await delete(key)
        if old_process and boundary == 'short-delete' and key == notes[1]:
            await pause()

    storage.put, storage.delete = put_then_interrupt, delete_then_interrupt
    path = tmp_path / 'jobs.sqlite'
    store = SQLiteAuthority(path, contract.DEPLOYMENT)
    def seed(tx):
        tx.put('tenants', dict(tenant_id=contract.TENANT, name='team', status='active'))
        tx.scoped(contract.TENANT).put('spaces', dict(space_id=space, tenant_id=contract.TENANT,
            owner_user_id=None, kind='common', created_at=contract.AT, status_changed_at=contract.AT,
            retired_at=None, status='active'))
    store.transact(None, 0, contract.event(), seed)
    job_id = str(uuid4())
    work = dict(requested_by='alice', selected='')
    JobRepository(store).enqueue(contract.TENANT, job_id, space, 'consolidation', work, contract.AT)
    handled = []
    async def handle(job):
        handled.append(job['job_id'])
        result = await service.consolidate(space, enforce_cooldown=False)
        if old_process and boundary in ('final-status', 'finalized-prefix'):
            assert result['status'] == ('ok' if boundary == 'final-status' else 'partial'), result
            await pause()
        return result
    worker = JobWorker(JobRepository(store), {'consolidation': handle}, owner='old',
                       clock=lambda: contract.AT, lease_seconds=3)
    task = asyncio.create_task(worker.run_once(contract.TENANT))
    try:
        await asyncio.wait_for(crashed.wait(), 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        deleted = {'short-delete': 2, 'final-status': 5, 'finalized-prefix': 5}.get(boundary, 0)
        assert {key for key in notes if key in storage.objects} == set(notes[deleted:])
        if boundary == 'first-inference':
            assert storage.objects[shared] == original
        else:
            assert storage.objects[shared].count('confirmed first batch') == 1
        if boundary == 'later-write':
            assert storage.objects[shared].count('confirmed second batch') == 1
        if boundary in ('first-write', 'later-write'):
            assert f'{space}/bank/second.md' not in storage.objects
        records = (await Journal(storage, space).query())['entries']
        expected = {
            'first-inference': [], 'first-write': ['pending'], 'later-write': ['applied', 'pending'],
        }.get(boundary, ['applied'])
        assert sorted(row['application_status'] for row in records) == expected
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        store.close()
    old_process = False
    if boundary == 'short-delete':
        unrelated = f'{space}/live/20000101T000020_alice_observation_deadbeef.md'
        storage.objects[unrelated] = 'unrelated source after crash'
    later = '2026-11-02T20:00:04.000000Z'
    for owner in ('new', 'second-restart'):
        reopened = SQLiteAuthority(path, contract.DEPLOYMENT)
        try:
            jobs = JobRepository(reopened)
            worker = JobWorker(jobs, {'consolidation': handle}, owner=owner, clock=lambda: later, lease_seconds=3)
            before, events = dict(storage.objects), len(storage.events)
            assert await worker.run_once(contract.TENANT) == 'idle'
            assert storage.objects == before and len(storage.events) == events
            assert handled == [job_id]
            row = jobs.get(contract.TENANT, job_id)
            status = DurableConsolidationQueue._project(row)
            assert (status['status'], status['state'], status['attempts'], status['error']) == (
                'failed', 'dead_letter', 1, 'lease_expired')
            assert status['progress']['phase'] == 'cancelled'
            assert not reopened.read(contract.TENANT, lambda q: q.active_jobs_for_space(space))
            assert reopened.verify_audit()
        finally:
            reopened.close()

    reopened = SQLiteAuthority(path, contract.DEPLOYMENT)
    try:
        jobs = JobRepository(reopened)
        fresh = str(uuid4())
        jobs.enqueue(contract.TENANT, fresh, space, 'consolidation', work, later)
        worker = JobWorker(jobs, {'consolidation': handle}, owner='new', clock=lambda: later, lease_seconds=3)
        calls = service._call_llm.call_count
        assert await worker.run_once(contract.TENANT) == 'succeeded'
        assert handled == [job_id, fresh]
        assert jobs.status(contract.TENANT, fresh)['state'] == 'succeeded'
        assert not any(key.startswith(f'{space}/live/') for key in storage.objects)
        fresh_inference = boundary in ('first-inference', 'second-inference', 'short-delete', 'finalized-prefix')
        assert service._call_llm.call_count == calls + int(fresh_inference)
        assert storage.objects[shared].count('confirmed first batch') == 1
        assert storage.objects[shared].count('confirmed second batch') == int(multi)
        if boundary in ('first-write', 'later-write'):
            # A partly applied batch may PUT its frozen postimage again. A
            # confirmed earlier batch is never written again; no edit is recomputed.
            assert len(shared_writes) == 2 + int(multi)
            assert shared_writes[-1] == shared_writes[-2]
        else:
            assert len(shared_writes) == 1 + int(multi)
        assert reopened.verify_audit()
    finally:
        reopened.close()


@pytest.mark.parametrize('boundary', ['prepare', 'result'])
async def test_lost_journal_write_reply_keeps_sources_and_one_batch(monkeypatch, boundary):
    s = JournalStorage(); service, space, note = pipeline(monkeypatch, s)
    create = s.put_create_once
    async def lost(key, content):
        result = await create(key, content)
        if key.endswith(f'.{boundary}.json'): raise TimeoutError('lost reply')
        return result
    s.put_create_once = lost
    result = await service.consolidate(space, enforce_cooldown=False)
    assert result['status'] != 'ok' and note in s.objects
    rows = (await Journal(s, space).query())['entries']
    assert len(rows) == 1
    assert rows[0]['application_status'] == ('pending' if boundary == 'prepare' else 'applied')
    assert service._call_llm.call_count == 1
    s.put_create_once = create
    recovered = await service.consolidate(space, enforce_cooldown=False)
    assert recovered['status'] == 'ok', recovered
    assert note not in s.objects and service._call_llm.call_count == 1
    assert len((await Journal(s, space).query())['entries']) == 1


async def test_changed_batch_grouping_and_orphan_result_refuse(monkeypatch):
    s = JournalStorage(); j = Journal(s, SPACE); args = inputs(s)
    record = await j.prepare(*args)
    grouped = await j.batches([*args[0], dict(key=SPACE+'/live/second.md', content='another')], 20)
    assert grouped[0][0] == args[0]
    assert len(grouped) == 2
    await s.delete(j.key(record['consolidation_id'], 'prepare'))
    s.objects[j.key(record['consolidation_id'], 'result')] = '{}'
    with pytest.raises(JournalError, match='journal_binding'):
        await j.query()
    with pytest.raises(JournalError, match='journal_binding'):
        await j.previous(args[0])


@pytest.mark.parametrize('target', ['bank/new.md', '_synthesis.md'])
async def test_unknown_interrupted_postimage_refuses_without_overwriting(monkeypatch, target):
    s = JournalStorage(); service, space, note = pipeline(monkeypatch, s)
    put = s.put
    async def fail(key, content, content_type='text/plain'):
        if key == space+'/bank/new.md': raise TimeoutError('before effect')
        await put(key,content,content_type)
    s.put = fail
    await service.consolidate(space,enforce_cooldown=False)
    s.put = put
    s.objects[space+'/'+target] = 'newer independent human edit'
    before = dict(s.objects)
    result = await service.consolidate(space,enforce_cooldown=False)
    assert result['status'] != 'ok' and result['failure_reason'] == 'journal_recovery_required'
    assert s.objects == before and note in s.objects
    assert service._call_llm.call_count == 1


async def test_partial_synthesis_retry_uses_frozen_bytes_and_preserves_partial_proof(monkeypatch):
    s = JournalStorage(); service, space, note = pipeline(monkeypatch,s)
    put = s.put
    async def fail(key,content,content_type='text/plain'):
        if key == space+'/_synthesis.md': raise TimeoutError('before synthesis effect')
        await put(key,content,content_type)
    s.put = fail
    first = await service.consolidate(space,enforce_cooldown=False)
    assert first['status'] != 'ok' and note in s.objects
    partial = {k:v for k,v in s.objects.items() if k.endswith('.partial.json')}
    assert len(partial) == 1
    prep = json.loads(next(v for k,v in s.objects.items() if k.endswith('.prepare.json')))
    s.put = put
    result = await service.consolidate(space,enforce_cooldown=False)
    assert result['status'] == 'ok' and note not in s.objects
    assert s.objects[space+'/_synthesis.md'] == prep['prepared']['synthesis_md']
    assert all(s.objects[k] == v for k,v in partial.items())
    assert service._call_llm.call_count == 1


async def test_corrupt_retained_cleanup_bundle_fails_before_any_effect(monkeypatch):
    s = JournalStorage(); service, space, note = pipeline(monkeypatch,s)
    put = s.put
    async def fail(key,content,content_type='text/plain'):
        await put(key,content,content_type)
        if key.endswith('.prepare.json'): raise TimeoutError('lost preparation reply before any bank effect')
    s.put = fail
    await service.consolidate(space,enforce_cooldown=False)
    s.put = put
    assert not any(k.endswith(('.partial.json','.result.json')) for k in s.objects)
    key = next(k for k in s.objects if k.endswith('.prepare.json'))
    record = json.loads(s.objects[key])
    record['prepared']['bank_writes'][0]['cleanup_keys'] = [space+'/bank/facts.md']
    s.objects[key] = json.dumps(record)
    before = dict(s.objects)
    result = await service.consolidate(space,enforce_cooldown=False)
    assert result['status'] != 'ok' and result['failure_reason'] == 'journal_binding'
    assert s.objects == before and note in s.objects and service._call_llm.call_count == 1


@pytest.mark.parametrize('state',['before','absent','changed'])
async def test_interrupted_legacy_alias_cleanup_checks_its_own_preimage(state):
    from dataclasses import replace
    s = JournalStorage(); args = list(inputs(s)); j = Journal(s,SPACE)
    alias = SPACE+'/bank/cafe\u0301.md'
    s.objects[alias] = 'legacy alias bytes'
    args[3].append(dict(key=alias,content=s.objects[alias]))
    args[2] = replace(args[2],bank_writes=(replace(args[2].bank_writes[0],cleanup_keys=(alias,)),))
    record = await j.prepare(*args)
    if state=='absent': del s.objects[alias]
    if state=='changed': s.objects[alias]='valuable new human edit'
    before = dict(s.objects)
    if state=='changed':
        with pytest.raises(JournalError,match='journal_recovery_required'): await j.previous(args[0])
        assert s.objects == before
    else:
        assert (await j.previous(args[0]))[1] is None
        s.objects[SPACE+'/bank/facts.md']='new'
        s.objects[SPACE+'/_synthesis.md']=j.prepared(record).synthesis_md
        if state=='before':
            with pytest.raises(JournalError,match='journal_verification_failed'): await j.finish(record,dict(status='ok'))
        else:
            await j.finish(record,dict(status='ok'))
            assert (await j.outcome(record))['application_status']=='applied'


@pytest.mark.parametrize('fault', ['conflict', 'backend'])
async def test_conflicting_conditional_preparation_readback_keeps_sources(monkeypatch, caplog, fault):
    s=JournalStorage();service,space,note=pipeline(monkeypatch,s)
    create=s.put_create_once
    async def conflict(key,content):
        if key.endswith('.prepare.json'):
            if fault == 'backend':
                raise RuntimeError('PRIVATE_BACKEND_DOCUMENT_AND_SECRET')
            s.objects[key]='conflicting existing bytes'
            return False
        return await create(key,content)
    s.put_create_once=conflict
    result=await service.consolidate(space,enforce_cooldown=False)
    assert result['status']!='ok' and note in s.objects
    assert space+'/bank/new.md' not in s.objects
    expected = 'journal_conflict' if fault == 'conflict' else 'journal_unavailable'
    assert 'Consolidation journal preparation refused' in caplog.text and expected in caplog.text
    assert 'PRIVATE_BACKEND_DOCUMENT_AND_SECRET' not in caplog.text + json.dumps(result)


async def test_partial_source_consumption_restores_original_batch_before_new_notes(monkeypatch):
    from tests.test_normal_consolidation_safety import _output, _create
    s = JournalStorage(); service, space, first = pipeline(monkeypatch,s)
    second, third = space+'/live/second.md', space+'/live/third.md'
    s.objects[second] = s.objects[first].replace('source note','second source')
    service._batch_size = 2
    async def collect(*args,**kwargs):
        notes = [dict(key=k,content=v) for k,v in sorted(s.objects.items()) if k.startswith(space+'/live/')]
        return dict(notes=notes,notes_keys=[n['key'] for n in notes],notes_remaining=0,
            bank_files=[dict(key=k,content=v) for k,v in s.objects.items() if k.startswith(space+'/bank/')],
            rules='unchanged',discarded_notes=[],synthesis=s.objects.get(space+'/_synthesis.md',''))
    service._collect_inputs = collect
    service._call_llm = AsyncMock(side_effect=[dict(status='ok',usage={},data=_output(_create(notes=[1,2]))),
        dict(status='ok',usage={},data=_output(_create('fresh.md')))])
    delete = s.delete
    async def fail(key):
        if key == second: raise TimeoutError('source deletion failed')
        await delete(key)
    s.delete = fail
    result = await service.consolidate(space,enforce_cooldown=False)
    assert result['notes_deleted'] == 1 and first not in s.objects and second in s.objects
    original = next(k for k in s.objects if k.endswith('.prepare.json'))
    old_bank_puts = s.events.count(('put',space+'/bank/new.md'))
    s.delete = delete; s.objects[third] = SOURCE; service._batch_size = 1
    result = await service.consolidate(space,enforce_cooldown=False)
    assert result['status'] == 'ok',result
    assert result['notes_deleted'] == 2 and service._call_llm.call_count == 2
    assert s.events.count(('put',space+'/bank/new.md')) == old_bank_puts
    assert original in s.objects and len([k for k in s.objects if k.endswith('.prepare.json')]) == 2
    assert not any('/journal/pending/' in k for k in s.objects)


@pytest.mark.parametrize('boundary',['prepare','bank','synthesis'])
async def test_other_agent_cannot_overtake_unfinished_batch_then_both_resume(monkeypatch,boundary):
    from tests.test_normal_consolidation_safety import _create
    s=JournalStorage();service,space,a=pipeline(monkeypatch,s)
    b=space+'/live/20000101T000001_bob_observation_cafebabe.md';s.objects[b]=SOURCE
    scope={'keys':[a]}
    async def collect(*args,**kwargs):
        notes=[dict(key=k,content=s.objects[k]) for k in scope['keys'] if k in s.objects]
        return dict(notes=notes,notes_keys=[n['key'] for n in notes],notes_remaining=0,
            bank_files=[dict(key=k,content=v) for k,v in s.objects.items() if k.startswith(space+'/bank/')],
            rules='unchanged',discarded_notes=[],synthesis=s.objects.get(space+'/_synthesis.md',''))
    service._collect_inputs=collect
    service._call_llm=AsyncMock(side_effect=lambda *args,**kwargs:
        dict(status='ok',usage={},data=_output(_create('alice.md' if scope['keys']==[a] else 'bob.md'))))
    put=s.put
    async def fail(key,content,content_type='text/plain'):
        if (boundary=='prepare' and key.endswith('.prepare.json') or
            boundary=='bank' and key==space+'/bank/alice.md' or
            boundary=='synthesis' and key==space+'/_synthesis.md'):
            raise TimeoutError('transient before this effect')
        await put(key,content,content_type)
    s.put=fail
    assert (await service.consolidate(space,enforce_cooldown=False))['status']!='ok'
    s.put=put;scope['keys']=[b];before=dict(s.objects);calls=service._call_llm.call_count
    blocked=await service.consolidate(space,enforce_cooldown=False)
    assert blocked['status']=='error' and blocked['failure_reason']=='journal_selection_required'
    assert 'original' in blocked['message'] and 'manage' in blocked['message']
    assert s.objects==before and service._call_llm.call_count==calls
    scope['keys']=[a]
    assert (await service.consolidate(space,enforce_cooldown=False))['status']=='ok'
    scope['keys']=[b]
    assert (await service.consolidate(space,enforce_cooldown=False))['status']=='ok'
    assert a not in s.objects and b not in s.objects
    assert not any('/journal/pending/' in k for k in s.objects)


async def test_mixed_pending_scope_has_actionable_manager_recovery(monkeypatch):
    from tests.test_normal_consolidation_safety import _create
    s=JournalStorage();service,space,a=pipeline(monkeypatch,s)
    b=space+'/live/bob.md';c=space+'/live/third.md';fresh=space+'/live/alice-new.md'
    s.objects[b]=SOURCE;scope={'keys':[a,b]};service._batch_size=2
    async def collect(*args,**kwargs):
        notes=[dict(key=k,content=s.objects[k]) for k in scope['keys'] if k in s.objects]
        return dict(notes=notes,notes_keys=[n['key'] for n in notes],notes_remaining=0,
            bank_files=[dict(key=k,content=v) for k,v in s.objects.items() if k.startswith(space+'/bank/')],
            rules='unchanged',discarded_notes=[],synthesis=s.objects.get(space+'/_synthesis.md',''))
    service._collect_inputs=collect
    service._call_llm=AsyncMock(side_effect=[dict(status='ok',usage={},data=_output(_create('mixed.md',notes=[1,2]))),
        dict(status='ok',usage={},data=_output(_create('new-alice.md'))),
        dict(status='ok',usage={},data=_output(_create('third.md')))])
    put=s.put
    async def fail(key,content,content_type='text/plain'):
        if key==space+'/bank/mixed.md':raise TimeoutError('before effect')
        await put(key,content,content_type)
    s.put=fail;await service.consolidate(space,enforce_cooldown=False);s.put=put
    s.objects[fresh]=SOURCE;s.objects[c]=SOURCE
    for keys in ([a,fresh],[c]):
        scope['keys']=keys;before=dict(s.objects)
        blocked=await service.consolidate(space,enforce_cooldown=False)
        assert blocked['failure_reason']=='journal_selection_required'
        assert 'agent=""' in blocked['message'] and 'manage' in blocked['message']
        assert s.objects==before and service._call_llm.call_count==1
    # Models the explicitly authorized manager's full selection, never widening a writer's scope.
    scope['keys']=[a,b,fresh]
    recovered=await service.consolidate(space,enforce_cooldown=False)
    assert recovered['status']=='ok' and recovered['notes_deleted']==3
    assert service._call_llm.call_count==2 and c in s.objects
    scope['keys']=[c]
    assert (await service.consolidate(space,enforce_cooldown=False))['status']=='ok'


async def test_applied_batch_awaiting_gc_does_not_block_other_agent():
    s=JournalStorage();j=Journal(s,SPACE);args=inputs(s,discarded=True)
    record=await j.prepare(*args);await j.finish(record,dict(status='ok'))
    other=dict(key=SPACE+'/live/other.md',content=SOURCE)
    assert (await j.batches([other],1))[0][0]==[other]


def real_collector(monkeypatch):
    from live_mem.core.consolidator import ConsolidatorService
    s=JournalStorage();service,space,first=pipeline(monkeypatch,s)
    del s.objects[first]
    def note(agent,stamp):
        return f'---\nagent: "{agent}"\ncategory: "observation"\ntimestamp: "{stamp}"\n---\nFact from {agent}.\n'
    keys=[]
    for i in range(2):
        key=f'{space}/live/1999010{i+1}T000000_bob_observation_0000000{i}.md'
        s.objects[key]=note('bob',f'1999-01-0{i+1}T00:00:00Z');keys.append(key)
    alice=f'{space}/live/20000101T000000_alice_observation_deadbeef.md'
    s.objects[alice]=note('alice','2000-01-01T00:00:00Z')
    service._collect_inputs=ConsolidatorService._collect_inputs.__get__(service)
    service._max_notes=2
    return s,service,space,alice,keys


@pytest.mark.parametrize('agent',['','bob'])
async def test_real_normal_selection_has_no_total_note_ceiling(monkeypatch,agent):
    s,service,space,alice,bobs=real_collector(monkeypatch)
    third=space+'/live/19990103T000000_bob_observation_00000003.md';s.objects[third]=s.objects[bobs[0]]
    selected=await service._collect_inputs(space,agent=agent,storage=s)
    expected=[*bobs,third]+([] if agent else [alice])
    assert selected['notes_keys']==expected and selected['notes_remaining']==0


async def test_real_gc_allowlist_keeps_its_order_and_ceiling(monkeypatch):
    s,service,space,alice,bobs=real_collector(monkeypatch)
    requested=[alice,bobs[1],bobs[0]]
    selected=await service._collect_inputs(space,agent='',note_keys=requested,storage=s)
    assert selected['notes_keys']==requested[:2] and selected['notes_remaining']==1
    assert (await service._collect_inputs(space,agent='',note_keys=[],storage=s))['notes_keys']==[]


async def test_real_global_manager_resumes_pending_behind_older_backlog(monkeypatch):
    from tests.test_normal_consolidation_safety import _create
    s,service,space,alice,bobs=real_collector(monkeypatch)
    count={'n':0}
    def infer(*args,**kwargs):
        count['n']+=1
        return dict(status='ok',usage={},data=_output(_create(f'fact-{count["n"]}.md')))
    service._call_llm=AsyncMock(side_effect=infer)
    put=s.put
    async def fail(key,content,content_type='text/plain'):
        if key==space+'/bank/fact-1.md':raise TimeoutError('before first bank effect')
        await put(key,content,content_type)
    s.put=fail
    assert (await service.consolidate(space,agent='alice',enforce_cooldown=False))['status']!='ok'
    s.put=put
    preparation={k:v for k,v in s.objects.items() if k.endswith('.prepare.json')}
    assert len(preparation)==1
    blocked=await service.consolidate(space,agent='bob',enforce_cooldown=False)
    assert blocked['failure_reason']=='journal_selection_required' and count['n']==1
    recovered=await service.consolidate(space,agent='',enforce_cooldown=False)
    assert recovered['status']=='ok' and recovered['notes_deleted']==3,recovered
    assert recovered['notes_total']==3 and recovered['notes_remaining']==0
    assert count['n']==3 and all(s.objects[k]==v for k,v in preparation.items())
    assert all(k not in s.objects for k in [alice,*bobs])
    assert len([k for k in s.objects if k.endswith('.prepare.json')])==3
    assert not any('/journal/pending/' in k for k in s.objects)


async def test_bounded_recent_search_date_seek_and_exact_old_batch(monkeypatch):
    from datetime import datetime,timedelta,timezone
    import live_mem.core.consolidation_journal as module
    s = JournalStorage(); j = Journal(s,SPACE); args = inputs(s,discarded=True)
    oldest = None
    for i in range(205):
        stamp = (datetime(2025,1,1,tzinfo=timezone.utc)+timedelta(days=i)).isoformat()
        monkeypatch.setattr(module,'now',lambda stamp=stamp:stamp)
        args[0][0] = dict(key=f'{SPACE}/live/n-{i}.md',content=SOURCE+str(i))
        record = await j.prepare(*args)
        await j.finish(record,dict(status='ok')); await j.consumed(record)
        if i == 0: oldest = record['consolidation_id']
    recent = await j.query(text='not present')
    assert recent['entries'] == [] and recent['partial'] and recent['has_more']
    found = await j.query(to='2025-01-02',text='source é')
    assert len(found['entries']) == 2 and not found['partial']
    direct = await j.query(text=oldest)
    assert len(direct['entries']) == 1 and direct['entries'][0]['consolidation_id'] == oldest


async def test_purge_validates_all_pages_before_deleting_anything():
    s = JournalStorage(); j = Journal(s,SPACE)
    for i in range(405): s.objects[j.key(f'{i:064x}','prepare')] = '{}'
    s.objects[j.prefix+'zz-invalid'] = 'retain'
    before = dict(s.objects)
    with pytest.raises(JournalError,match='journal_purge_inventory'): await j.purge()
    assert s.objects == before and not any(e[0]=='delete' for e in s.events)
    del s.objects[j.prefix+'zz-invalid']
    assert (await j.purge())['deleted'] == 405 and s.objects == {}


@pytest.mark.parametrize('with_journal', [False, True])
async def test_existing_backup_restore_retains_optional_history(monkeypatch, with_journal):
    from live_mem.core import backup as module
    from live_mem.core.backup import BackupService
    s = JournalStorage(); inputs(s)
    s.objects[f'{SPACE}/_rules.md'] = 'unchanged legacy rules'
    if with_journal: await Journal(s, SPACE).prepare(*inputs(s))
    s.objects[f"{SPACE}/_meta.json"] = json.dumps(dict(space_id=SPACE, catalog_incarnation="old-incarnation"))
    source = dict(s.objects)
    monkeypatch.setattr(module, 'get_storage', lambda: s)
    backup = await BackupService().create(SPACE, storage=s)
    assert backup['status'] == 'created', backup
    for key, value in source.items():
        assert s.objects[f"_backups/{backup['backup_id']}/"+key[len(SPACE)+1:]] == value
    for key in source: del s.objects[key]
    restored = await BackupService().restore(backup['backup_id'])
    assert restored['status'] == 'ok', restored
    marker = json.loads(s.objects[f'{SPACE}/_meta.json'])
    origin = restored['catalog_restore_origin']
    assert origin['source'] == 'backup' and origin['backup_ref'] == backup['backup_id']
    assert origin['authorized_by'] == dict(kind='unattributed', name=None, owner_email=None, user_id=None, reference=None)
    assert origin['authorized_at'] and origin['captured_at'] is None
    assert marker == dict(space_id=SPACE, catalog_incarnation=marker['catalog_incarnation'], catalog_restore_origin=origin)
    assert len(marker['catalog_incarnation']) == 32 and marker['catalog_incarnation'] != 'old-incarnation'
    expected = dict(source, **{f'{SPACE}/_meta.json': s.objects[f'{SPACE}/_meta.json']})
    assert {k:v for k,v in s.objects.items() if k.startswith(SPACE+'/')} == expected
    assert len((await Journal(s, SPACE).query())['entries']) == int(with_journal)


async def test_stable_order_count_and_discard_text_lookup(monkeypatch):
    monkeypatch.setattr('live_mem.core.consolidation_journal.now', lambda: '2026-10-27T10:00:00Z')
    s = JournalStorage(); j = Journal(s, SPACE); args = inputs(s, discarded=True)
    first = await j.prepare(*args)
    args[0][0] = dict(key=SPACE+'/live/second.md', content=SOURCE.replace('Exact source é', 'Another source'))
    second = await j.prepare(*args)
    result = await j.query(limit=1)
    assert [r['consolidation_id'] for r in result['entries']] == [max(first['consolidation_id'], second['consolidation_id'])]
    assert result['has_more'] and not result['partial']
    found = (await j.query(text='exact SOURCE É'))['entries']
    assert len(found) == 1 and found[0]['notes'][0]['reason'] == 'superseded'
    assert not found[0]['edits'] and 'replacement' not in repr(found[0])


async def test_tool_access_precedes_io_and_revocation_precedes_disclosure(monkeypatch):
    from tests.test_mcp_tool_surface import _build, _token
    from live_mem.auth.context import current_token_info, invalidate_token_in_store, update_fresh_token
    from live_mem.tools import call_tool_direct
    _build()
    s = JournalStorage(); await Journal(s, SPACE).prepare(*inputs(s))
    monkeypatch.setattr('live_mem.core.storage.get_storage', lambda: s)
    token = _token('reader', ['read'], [SPACE]); token['token_hash'] = 'journal-1363-read'
    update_fresh_token(token)
    context = current_token_info.set(token)
    try:
        before = list(s.events)
        assert (await call_tool_direct('journal_query', {'space_id':'foreign'}))['status'] == 'error'
        assert s.events == before
        assert (await call_tool_direct('journal_query', {'space_id':SPACE, 'from':'2000-01-01'}))['status'] == 'ok'
        inventory = s.list_objects
        async def revoked(*args, **kwargs):
            value = await inventory(*args, **kwargs)
            invalidate_token_in_store(token['token_hash'])
            return value
        s.list_objects = revoked
        result = await call_tool_direct('journal_query', {'space_id':SPACE})
        assert result['status'] == 'error' and 'entries' not in result
    finally:
        current_token_info.reset(context)
        update_fresh_token(token)


async def test_mixed_batch_retains_sources_and_only_declared_edit_attribution():
    from tests.test_normal_consolidation_safety import _service, _create
    s = JournalStorage(); notes, _, _, bank = inputs(s)
    notes.append(dict(key=SPACE+'/live/second.md', content=SOURCE.replace('Exact source é', 'Entirely superseded fact')))
    plan = _output(_create(notes=[1]), discarded=[dict(note=2, reason='superseded')])
    prepared = await _service()._prepare_normal_batch(space_id=SPACE,llm_output=plan,bank_files=bank,notes_count=2)
    record = await Journal(s, SPACE).prepare(notes, plan, prepared, bank)
    assert [n['raw'] for n in record['notes']] == [n['content'] for n in notes]
    row = (await Journal(s, SPACE).query())['entries'][0]
    assert [n['status'] for n in row['notes']] == ['integrated','discarded']
    assert row['edits'][0]['notes'] == [notes[0]['key'].rsplit('/',1)[-1]]
    filtered = (await Journal(s, SPACE).query(file='new.md'))['entries'][0]
    assert len(filtered['notes']) == 1 and filtered['notes'][0]['status'] == 'integrated'


async def test_conditional_backend_never_overwrites_or_downgrades(conditioned):
    storage = conditioned.storage
    assert await storage.put_create_once(SPACE+'/journal/key', 'first')
    assert not await storage.put_create_once(SPACE+'/journal/key', 'changed')
    assert conditioned.objects[SPACE+'/journal/key'] == b'first'
    puts = [kw for op,kw in conditioned.calls if op == 'put']
    assert len(puts) == 1 and puts[0]['IfNoneMatch'] == '*'
    await storage.close_exact_io()
    await storage.close_legacy_io()


async def test_backend_date_seek_keeps_opaque_continuation(conditioned):
    from live_mem.core.storage import StorageService
    s = StorageService(); conditioned.pages = None
    conditioned.objects.update({f'old-space/journal/recent/{i}':b'{}' for i in range(8)})
    client = s._client_meta; original = client.list_objects_v2
    def short_pages(**kwargs):
        return original(**{**kwargs,'MaxKeys':min(kwargs['MaxKeys'],2)})
    client.list_objects_v2 = short_pages
    rows = await s.list_objects('old-space/journal/recent/',max_keys=4,start_after='old-space/journal/recent/2')
    assert [r['Key'].rsplit('/',1)[-1] for r in rows] == ['3','4','5','6']
    calls = [kw for op,kw in conditioned.calls if op=='list']
    assert calls[0]['StartAfter'].endswith('/2') and 'ContinuationToken' not in calls[0]
    assert all('StartAfter' not in kw and 'ContinuationToken' in kw for kw in calls[1:])
    await s.close_exact_io(); await s.close_legacy_io()



# ── #3780: every record is reachable page by page ───────────────────────────

async def _many_records(storage, journal, count, monkeypatch, *, finish=True):
    """``count`` distinct consolidation records, one per second, newest last."""
    clock = iter(f"2026-10-27T10:{index // 60:02}:{index % 60:02}Z" for index in range(count + 5))
    monkeypatch.setattr("live_mem.core.consolidation_journal.now", lambda: next(clock))
    ids = []
    for index in range(count):
        notes, plan, batch, bank = inputs(storage)
        key = f"{SPACE}/live/20261027T1000{index:02}_agent_decision_{index:08x}.md"
        raw = SOURCE.replace("Exact source", f"Exact source {index}")
        storage.objects[key] = raw
        record = await journal.prepare([{"key": key, "content": raw}], plan, batch, bank)
        if finish and index % 2 == 0:
            await journal.finish(record, {"status": "partial", "persistence_failed": True})
        ids.append(record["consolidation_id"])
    return ids


@pytest.mark.parametrize("limit", [100, 2])
async def test_query_reaches_every_record_past_the_scan_limit(monkeypatch, limit):
    monkeypatch.setattr("live_mem.core.consolidation_journal.SCAN_LIMIT", 3)
    s = JournalStorage(); journal = Journal(s, SPACE)
    ids = await _many_records(s, journal, 9, monkeypatch)
    pages, cursor = [], ""
    while True:
        page = await journal.query(limit=limit, **({"cursor": cursor} if cursor else {}))
        pages.append(page)
        if not page["has_more"]:
            break
        assert page["next_cursor"]
        cursor = page["next_cursor"]
    seen = [row["consolidation_id"] for page in pages for row in page["entries"]]
    assert seen == list(reversed(ids)) and len(set(seen)) == 9  # newest first, none skipped or repeated
    assert pages[-1]["next_cursor"] == ""
    first = await journal.query(limit=limit)  # no cursor: today's first page, plus next_cursor
    assert first == pages[0] and first["has_more"] is True


async def test_query_paging_is_stable_when_a_newer_record_arrives(monkeypatch):
    monkeypatch.setattr("live_mem.core.consolidation_journal.SCAN_LIMIT", 3)
    s = JournalStorage(); journal = Journal(s, SPACE)
    ids = await _many_records(s, journal, 8, monkeypatch)
    first = await journal.query(limit=100)
    monkeypatch.setattr("live_mem.core.consolidation_journal.now", lambda: "2026-10-28T00:00:00Z")
    notes, plan, batch, bank = inputs(s)
    key = f"{SPACE}/live/20261028T000000_agent_decision_ffffffff.md"
    raw = SOURCE.replace("Exact source", "Exact source newer")
    s.objects[key] = raw
    await journal.prepare([{"key": key, "content": raw}], plan, batch, bank)
    second = await journal.query(limit=100, cursor=first["next_cursor"])
    third = await journal.query(limit=100, cursor=second["next_cursor"])
    seen = [row["consolidation_id"] for page in (first, second, third) for row in page["entries"]]
    assert seen == list(reversed(ids)) and not third["has_more"]


@pytest.mark.parametrize("cursor", ["!!", "e30", "x" * 600,
                                    "eyJ2IjoxLCJhZnRlciI6IjEyMyJ9", "eyJ2IjoyLCJhZnRlciI6InJlY2VudC8wLTAuanNvbiJ9"])
async def test_query_refuses_a_cursor_this_server_did_not_issue(cursor):
    s = JournalStorage(); journal = Journal(s, SPACE)
    await journal.prepare(*inputs(s))
    with pytest.raises(JournalError, match="journal_cursor"):
        await journal.query(cursor=cursor)


async def test_a_record_not_yet_readable_is_partial_and_never_a_page_without_a_next_one(monkeypatch):
    """Round 1 finding: a marker written before its record must not give has_more with an empty cursor."""
    s = JournalStorage(); journal = Journal(s, SPACE)
    ids = await _many_records(s, journal, 3, monkeypatch, finish=False)  # pending markers, newest last
    original = journal.record
    newest = await original(ids[-1])
    del s.objects[journal.recent_key(newest["recorded_at"], ids[-1])]  # marker only: no index row, no record yet

    async def unreadable_newest(identifier):
        return None if identifier == ids[-1] else await original(identifier)
    monkeypatch.setattr(journal, "record", unreadable_newest)
    result = await journal.query(limit=100)
    assert [row["consolidation_id"] for row in result["entries"]] == [ids[1], ids[0]]
    assert result["partial"] is True and result["has_more"] is False and result["next_cursor"] == ""
    only = JournalStorage(); alone = Journal(only, SPACE)
    [lone] = await _many_records(only, alone, 1, monkeypatch, finish=False)
    row = await alone.record(lone)
    del only.objects[alone.recent_key(row["recorded_at"], lone)]

    async def nothing(identifier):
        return None
    monkeypatch.setattr(alone, "record", nothing)
    result = await alone.query()
    assert result["entries"] == [] and result["partial"] is True and result["has_more"] is False
    assert result["next_cursor"] == ""  # a client looping on has_more stops; it retries later because partial


async def test_a_gap_is_visible_on_every_page_of_the_read_and_gone_once_the_record_is_readable(monkeypatch):
    """Round 2 finding: limit=1 pages must not let a cursor cross an unreadable record silently."""
    s = JournalStorage(); journal = Journal(s, SPACE)
    ids = await _many_records(s, journal, 3, monkeypatch, finish=False)
    original = journal.record
    newest = await original(ids[-1])
    index_key = journal.recent_key(newest["recorded_at"], ids[-1])
    index_row = s.objects.pop(index_key)

    async def unreadable_newest(identifier):
        return None if identifier == ids[-1] else await original(identifier)
    monkeypatch.setattr(journal, "record", unreadable_newest)
    pages, cursor = [], ""
    while True:
        page = await journal.query(limit=1, **({"cursor": cursor} if cursor else {}))
        pages.append(page)
        if not page["has_more"]:
            break
        cursor = page["next_cursor"]
    assert [row["consolidation_id"] for p in pages for row in p["entries"]] == [ids[1], ids[0]]
    assert all(p["partial"] is True for p in pages)  # the gap is flagged on the last page too
    monkeypatch.setattr(journal, "record", original)  # the record is readable now: a fresh read has no gap
    s.objects[index_key] = index_row
    fresh = await journal.query(limit=100)
    assert [row["consolidation_id"] for row in fresh["entries"]] == [ids[2], ids[1], ids[0]]
    assert fresh["partial"] is False


# ── #3846: pending markers never cap the history ────────────────────────────

async def _read_all(journal, limit):
    pages, cursor = [], ""
    while True:
        page = await journal.query(limit=limit, **({"cursor": cursor} if cursor else {}))
        pages.append(page)
        if not page["has_more"]:
            return pages
        assert page["next_cursor"]
        cursor = page["next_cursor"]


@pytest.mark.parametrize("count", [3, 4, 5, 7, 8, 9, 11])  # around SCAN_LIMIT+1 (4) and the prune threshold 2*(SCAN_LIMIT+1) (8)
@pytest.mark.parametrize("limit", [100, 2])
async def test_query_pages_past_the_pending_marker_list_and_keeps_order_with_unindexed_markers(monkeypatch, limit, count):
    """Search: test_query_reaches_every_record_past_the_scan_limit (same fixture, SCAN_LIMIT only) and
    test_a_gap_is_visible_on_every_page_of_the_read_and_gone_once_the_record_is_readable (unindexed marker).
    Extended: the pending list is read in pages smaller than the marker count, markers without an index row
    interleave by time, and no page refuses with journal_pending_capacity."""
    monkeypatch.setattr("live_mem.core.consolidation_journal.SCAN_LIMIT", 3)
    monkeypatch.setattr("live_mem.core.consolidation_journal.PENDING_LIMIT", 2)
    s = JournalStorage(); journal = Journal(s, SPACE)
    ids = await _many_records(s, journal, count, monkeypatch, finish=False)  # every one still pending
    for identifier in [ids[i] for i in (2, 7, 10) if i < count]:  # a marker and a record, no index row yet
        s.objects.pop(journal.recent_key((await journal.record(identifier))["recorded_at"], identifier))
    pages = await _read_all(journal, limit)
    seen = [row["consolidation_id"] for page in pages for row in page["entries"]]
    assert seen == list(reversed(ids)) and len(set(seen)) == count
    assert pages[-1]["next_cursor"] == "" and pages[-1]["partial"] is False  # no gap: the last page is complete


async def test_query_reads_more_than_one_thousand_pending_markers_and_more_than_eight_mib():
    """The real bounds: 1,001 markers, then markers whose data exceeds SCAN_BYTES. Records are not readable
    yet, so the read is partial (the gap stays visible) and answers instead of refusing."""
    from live_mem.core.consolidation_journal import SCAN_BYTES, PENDING_LIMIT, digest, encoded
    s = JournalStorage(); journal = Journal(s, SPACE)

    def add(index, sources):
        identifier = digest(encoded(sources))
        stamp = "2026-10-27T10:%02d:%02dZ" % (index // 60 % 60, index % 60)
        s.objects[journal.pending_key(identifier)] = encoded(dict(
            version=1, consolidation_id=identifier, recorded_at=stamp, sources=sources))
    for index in range(PENDING_LIMIT + 1):
        add(index, [["%s/live/n%05d.md" % (SPACE, index), "a" * 64]])
    page = await journal.query()
    assert page["status"] == "ok" and page["entries"] == [] and page["partial"] is True
    s.objects.clear(); total = 0; index = 0
    while total <= SCAN_BYTES:
        sources = [["%s/live/n%05d-%04d.md" % (SPACE, index, n), "b" * 64] for n in range(1000)]
        add(index, sources); total += len(encoded(sources).encode()); index += 1
    page = await journal.query()
    assert page["status"] == "ok" and page["partial"] is True and index > 1


def _serve_pending(storage, mode):
    """Make the pending listing misbehave; every other listing stays faithful."""
    honest = JournalStorage.list_objects

    async def listing(prefix, max_keys=0, *, start_after=""):
        rows = await honest(storage, prefix, max_keys, start_after=start_after)
        if not prefix.endswith("/pending/"):
            return rows
        first = await honest(storage, prefix, max_keys)
        if mode == "stuck":  # ignores the cursor: the same full page again
            return first
        if mode == "overlap":  # the next page repeats the key it started after
            return [{"Key": start_after}] + rows[:max_keys - 1] if start_after else rows
        if mode == "behind":  # a page that goes back before the cursor
            return first if start_after else rows
        if mode == "unsorted":
            return list(reversed(rows))
        if mode == "duplicate":
            return rows[:1] * 2 + rows[1:max_keys - 1] if len(rows) > 1 else rows
        if mode == "oversize":  # more keys than asked for
            return await honest(storage, prefix, 0, start_after=start_after)
        return rows
    storage.list_objects = listing


@pytest.mark.parametrize("mode", ["stuck", "overlap", "behind", "unsorted", "duplicate", "oversize"])
async def test_a_pending_listing_that_does_not_advance_is_refused_never_read_as_complete(monkeypatch, mode):
    """Search: tests above (well-formed pending lists only) and test_query_reaches_every_record_past_the_scan_limit.
    Extended: the pending list is paged by key, so a page that repeats, overlaps, goes back, is unsorted,
    holds a duplicate or exceeds the page size must refuse (journal_document), not end the list as complete."""
    monkeypatch.setattr("live_mem.core.consolidation_journal.SCAN_LIMIT", 3)
    monkeypatch.setattr("live_mem.core.consolidation_journal.PENDING_LIMIT", 2)
    s = JournalStorage(); journal = Journal(s, SPACE)
    await _many_records(s, journal, 7, monkeypatch, finish=False)
    _serve_pending(s, mode)
    with pytest.raises(JournalError, match="journal_document"):
        await journal.query(limit=100)


async def test_a_short_pending_page_is_not_the_end_of_the_list(monkeypatch):
    """Extended: only an empty page ends the list; a storage that returns fewer keys than asked
    (a lower server cap) must not hide the markers after the short page."""
    monkeypatch.setattr("live_mem.core.consolidation_journal.SCAN_LIMIT", 3)
    monkeypatch.setattr("live_mem.core.consolidation_journal.PENDING_LIMIT", 4)
    s = JournalStorage(); journal = Journal(s, SPACE)
    ids = await _many_records(s, journal, 7, monkeypatch, finish=False)
    honest = JournalStorage.list_objects

    async def capped(prefix, max_keys=0, *, start_after=""):
        return await honest(s, prefix, min(max_keys or 2, 2) if prefix.endswith("/pending/") else max_keys, start_after=start_after)
    s.list_objects = capped
    pending, _ = await journal._pending_page(None, None, "")
    assert set(pending) == set(ids[-4:])  # the SCAN_LIMIT+1 smallest keys of all 7


@pytest.mark.parametrize("count", [3, 4, 5, 8, 9, 20])
async def test_pending_page_keeps_only_recorded_at_of_the_oldest_and_bounds_memory(monkeypatch, count):
    """Extended: the kept entries carry the marker's recorded_at only (no sources payload), at most
    SCAN_LIMIT+1 of the smallest keys, and the working set never exceeds 2*(SCAN_LIMIT+1)."""
    import heapq
    monkeypatch.setattr("live_mem.core.consolidation_journal.SCAN_LIMIT", 3)
    monkeypatch.setattr("live_mem.core.consolidation_journal.PENDING_LIMIT", 2)
    s = JournalStorage(); journal = Journal(s, SPACE)
    ids = await _many_records(s, journal, count, monkeypatch, finish=False)
    widest = []
    real = heapq.nsmallest
    monkeypatch.setattr(heapq, "nsmallest", lambda n, items: (widest.append(len(items)), real(n, items))[1])
    pending, bound = await journal._pending_page(None, None, "")
    assert all(type(value) is str for value in pending.values())
    assert set(pending) == set(ids[-min(count, 4):])  # newest first: the smallest recent keys are the newest records
    assert max(widest, default=0) <= 2 * 4 + 1  # the prune fires once one more than 2*(SCAN_LIMIT+1) is held
    assert (bound != "") == (count > 4)


# ── #3846 R1: pending discovery is bounded per request ──────────────────────

def _scans_held():
    from live_mem.core import consolidation_journal
    return consolidation_journal._scans


def _count_marker_reads(monkeypatch, journal):
    reads = []
    original = journal._marker

    async def counting(identifier):
        reads.append(identifier)
        return await original(identifier)
    monkeypatch.setattr(journal, "_marker", counting)
    return reads


@pytest.mark.parametrize("limit", [100, 2])
async def test_every_query_and_continuation_reads_a_bounded_number_of_pending_markers(monkeypatch, limit):
    """Search: test_query_pages_past_the_pending_marker_list_and_keeps_order_with_unindexed_markers (order and
    completeness, no read count) and test_query_reads_more_than_one_thousand_pending_markers_and_more_than_eight_mib
    (first request only). Extended: marker reads per request (first page and every continuation) stay within
    PENDING_READS while the read still returns every record newest first, none skipped or repeated."""
    monkeypatch.setattr("live_mem.core.consolidation_journal.PENDING_READS", 5)
    s = JournalStorage(); journal = Journal(s, SPACE)
    ids = await _many_records(s, journal, 23, monkeypatch, finish=False)
    for identifier in ids[::3]:  # some markers have no index row yet
        s.objects.pop(journal.recent_key((await journal.record(identifier))["recorded_at"], identifier))
    reads = _count_marker_reads(monkeypatch, journal)
    pages, cursor = [], ""
    while True:
        before = len(reads)
        page = await journal.query(limit=limit, **({"cursor": cursor} if cursor else {}))
        assert len(reads) - before <= 5
        pages.append(page)
        if not page["has_more"]:
            break
        assert page["next_cursor"]
        cursor = page["next_cursor"]
    seen = [row["consolidation_id"] for page in pages for row in page["entries"]]
    assert seen == list(reversed(ids)) and pages[-1]["partial"] is False
    assert pages[0]["entries"] == [] and pages[0]["has_more"] is True and pages[0]["partial"] is True  # progress only
    assert len(_scans_held()) <= 16


async def test_pending_discovery_is_also_bounded_in_bytes(monkeypatch):
    """Extended: the byte budget ends a request after the marker that crosses it, whatever the read count."""
    monkeypatch.setattr("live_mem.core.consolidation_journal.SCAN_BYTES", 1)
    s = JournalStorage(); journal = Journal(s, SPACE)
    ids = await _many_records(s, journal, 6, monkeypatch, finish=False)
    reads = _count_marker_reads(monkeypatch, journal)
    page = await journal.query(limit=100)
    assert len(reads) == 1 and page["entries"] == [] and page["has_more"] is True
    monkeypatch.setattr("live_mem.core.consolidation_journal.SCAN_BYTES", 8 * 1024 * 1024)
    seen = []
    while page["has_more"]:
        page = await journal.query(limit=100, cursor=page["next_cursor"])
        seen += [row["consolidation_id"] for row in page["entries"]]
    assert seen == list(reversed(ids))


async def test_a_progress_cursor_is_bound_to_its_read_and_refused_when_unknown(monkeypatch):
    """Extended: the saved scan is looked up by the supplied token and must belong to the same space, dates and
    position: a changed, foreign, forged or lost token is refused."""
    monkeypatch.setattr("live_mem.core.consolidation_journal.PENDING_READS", 2)
    s = JournalStorage(); journal = Journal(s, SPACE)
    await _many_records(s, journal, 7, monkeypatch, finish=False)
    first = await journal.query(limit=100)
    with pytest.raises(JournalError, match="journal_cursor"):
        await journal.query(limit=100, from_="2026-10-01", cursor=first["next_cursor"])
    other = Journal(s, "other-space")  # a token of one space never opens another space's scan
    with pytest.raises(JournalError, match="journal_cursor"):
        await other.query(cursor=first["next_cursor"])
    forged = journal.cursor("", False, "0" * 64)
    with pytest.raises(JournalError, match="journal_cursor"):
        await journal.query(limit=100, cursor=forged)
    second = await journal.query(limit=100, cursor=first["next_cursor"])
    _scans_held().clear()
    with pytest.raises(JournalError, match="journal_cursor"):
        await journal.query(limit=100, cursor=second["next_cursor"])


async def _drain(journal, page, **query):
    seen = [row["consolidation_id"] for row in page["entries"]]
    while page["has_more"]:
        page = await journal.query(limit=100, cursor=page["next_cursor"], **query)
        seen += [row["consolidation_id"] for row in page["entries"]]
    return seen


async def test_identical_reads_interleave_and_a_retried_progress_page_repeats_without_gaps(monkeypatch):
    """Search: no earlier case interleaves reads or retries a progress cursor. Two identical fresh reads keep their
    own progress; a retried cursor answers the same candidates with a new cursor, and each continuation still
    ends with every record exactly once."""
    monkeypatch.setattr("live_mem.core.consolidation_journal.PENDING_READS", 2)
    s = JournalStorage(); journal = Journal(s, SPACE)
    ids = await _many_records(s, journal, 7, monkeypatch, finish=False)
    _scans_held().clear()
    a = await journal.query(limit=100); b = await journal.query(limit=100)
    assert a["next_cursor"] != b["next_cursor"] and len(_scans_held()) == 2
    a2 = await journal.query(limit=100, cursor=a["next_cursor"])  # b's progress was not replaced by a
    a2_again = await journal.query(limit=100, cursor=a["next_cursor"])
    assert len({a["next_cursor"], a2["next_cursor"], a2_again["next_cursor"]}) == 3
    assert {k: v for k, v in a2.items() if k != "next_cursor"} == {k: v for k, v in a2_again.items() if k != "next_cursor"}
    expected = list(reversed(ids))
    assert await _drain(journal, a2) == await _drain(journal, a2_again) == await _drain(journal, b) == expected
    _scans_held().clear()  # only progress pages keep a snapshot: a page that completes its discovery keeps none
    page, progress = await journal.query(limit=100), 1
    while page["has_more"]:
        page = await journal.query(limit=100, cursor=page["next_cursor"])
        progress += page["entries"] == [] and page["has_more"]
    assert len(_scans_held()) == progress


async def test_resuming_does_not_change_the_saved_scan_and_a_second_active_scan_is_unaffected(monkeypatch):
    """Extended: resuming works on a private copy; the saved snapshot keeps its position and candidates."""
    monkeypatch.setattr("live_mem.core.consolidation_journal.PENDING_READS", 2)
    monkeypatch.setattr("live_mem.core.consolidation_journal.SCAN_LIMIT", 3)
    s = JournalStorage(); journal = Journal(s, SPACE)
    ids = await _many_records(s, journal, 12, monkeypatch, finish=False)
    _scans_held().clear()
    first = await journal.query(limit=100)
    token = journal.after(first["next_cursor"])[2]
    saved = _scans_held()[token]
    before = (saved.start, list(saved.kept), dict(saved.stamps), saved.truncated)
    other = await journal.query(from_="2026-10-01", limit=100)  # a second active scan, other dates
    await journal.query(limit=100, cursor=first["next_cursor"])
    assert _scans_held()[token] is saved and before == (saved.start, saved.kept, saved.stamps, saved.truncated)
    assert await _drain(journal, other, from_="2026-10-01") == list(reversed(ids))


async def test_held_scans_stay_few_and_small(monkeypatch):
    """Extended: retained discovery state is a handful of entries of at most 2*(SCAN_LIMIT+1) candidates."""
    monkeypatch.setattr("live_mem.core.consolidation_journal.PENDING_READS", 1)
    monkeypatch.setattr("live_mem.core.consolidation_journal.SCAN_LIMIT", 3)
    _scans_held().clear()
    s = JournalStorage(); journal = Journal(s, SPACE)
    await _many_records(s, journal, 20, monkeypatch, finish=False)
    for day in range(30):  # many distinct reads, each leaving one unfinished scan
        await journal.query(from_="2026-10-%02d" % (day % 28 + 1))
    assert len(_scans_held()) <= 16
    assert all(len(scan.kept) <= 2 * 4 for scan in _scans_held().values())
