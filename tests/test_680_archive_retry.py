"""Regression proofs for incident #680; synthetic content only."""
from copy import deepcopy
import hashlib
import json

import pytest

from live_mem.core.mid_archive import projection_status, source_path
from tests.test_mid_archive_projection import SPACE, PREIMAGE, TEXT, setup_case
from tests.test_mid_archive_auto_projection import auto_case
from tests.test_automatic_ontology_construction import Provider, Saved, catalogue, construct, document, result, string_values
from mcp_memory.core import ontology_construction as core


@pytest.mark.parametrize("automatic", [True, False])
async def test_admission_does_not_erase_failed_cycle_or_backoff(automatic):
    storage, docs, key, long, now, worker = await (auto_case() if automatic else setup_case())
    long.complete_immediately = False
    submissions = long.archive_submissions if automatic else long.submissions
    await worker.run_space(SPACE)
    for failure in range(1, 4):
        for job in long.jobs.values():
            job['status'] = 'failed'
        now[0] += 30
        await worker.run_space(SPACE)
        failed = await storage.get_json(key)
        assert failed['failures'] == failure
        assert failed['next_attempt_at'] == now[0] + 30 * 2 ** (failure - 1)
        count = len(submissions)
        await worker.run_space(SPACE)
        assert len(submissions) == count
        now[0] = failed['next_attempt_at']
        await worker.run_space(SPACE)
        admitted = await storage.get_json(key)
        assert admitted['failures'] == failure
        assert admitted['error'] == 'projection_unavailable'
        assert len(submissions) == count + 1
    assert await storage.get('_backups/' + PREIMAGE + '/bank/nested/progress.md') == TEXT


async def test_archive_reindex_holds_worker_and_retry_until_index_is_ready():
    from live_mem.core.mid_archive import pending_files

    storage, docs, key, long, now, worker = await auto_case()
    record = await storage.get_json(key)
    record.update(error='projection_unavailable', failures=3, next_attempt_at=now[0])
    await storage.put_json(key, record)
    long.embedding_collection = {'state': 'reindex_required', 'reason': 'static_profile_mismatch'}
    before = storage.snapshot()

    await worker.run_space(SPACE)
    assert storage.snapshot() == before
    assert not long.prepare_calls and not long.archive_submissions

    reply = await worker.retry_capture(SPACE, PREIMAGE)
    assert reply['failure_reason'] == 'archive_reindex_required' and not reply['resumed']
    assert storage.snapshot() == before
    pending = await pending_files(storage, long, SPACE)
    assert pending['captures'][0]['hold'] == {
        'code': 'archive_reindex_required', 'reason': 'static_profile_mismatch',
        'action': 'long_archive_reindex',
    }

    long.embedding_collection = {'state': 'ready'}
    await worker.run_space(SPACE)
    assert len(long.archive_submissions) == 1
    assert await storage.get(key) is None
    assert await storage.get('_backups/' + PREIMAGE + '/bank/nested/progress.md') == TEXT


async def paused_case():
    storage, docs, key, long, now, worker = await auto_case()
    long.complete_immediately = False
    for failure in range(1, 4):
        await worker.run_space(SPACE)
        for job in long.jobs.values():
            job.update(status='failed', error='invalid_output', automatic_ontology={
                'rejection_reason': 'malformed_json', 'untrusted': 'PRIVATE SOURCE'})
        now[0] += 30
        await worker.run_space(SPACE)
        record = await storage.get_json(key)
        assert record['failures'] == failure
        now[0] = record['next_attempt_at']
    return storage, docs, key, long, now, worker


async def test_manual_backoff_retry_is_one_schedule_for_concurrent_requests(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock
    storage, docs, key, long, now, worker = await setup_case()
    record = await storage.get_json(key)
    record.update(error='projection_unavailable', failures=7, next_attempt_at=now[0] + 3600)
    await storage.put_json(key, record)
    status = await projection_status(storage, SPACE)
    assert status['blocked'] == 1 and status['retrying'] == 1 and status['next_attempt_at'] == record['next_attempt_at']
    read = storage.get_json
    async def interleaved_read(path):
        value = await read(path)
        if path == key: await asyncio.sleep(0)
        return value
    monkeypatch.setattr(storage, 'get_json', interleaved_read)
    worker._save = AsyncMock(wraps=worker._save)
    first, second = await asyncio.gather(worker.retry_capture(SPACE, PREIMAGE), worker.retry_capture(SPACE, PREIMAGE))
    assert [first['outcome'], second['outcome']] == ['accepted', 'pending']
    assert first['resumed'] is True and second['resumed'] is False
    worker._save.assert_awaited_once()
    scheduled = await storage.get_json(key)
    assert scheduled['next_attempt_at'] == 0 and scheduled['error'] is None
    assert all(scheduled[k] == record[k] for k in ('documents', 'jobs', 'completed', 'binding_sha256'))
    assert not long.submissions
    await worker.run_space(SPACE)
    assert len(long.submissions) == 1 and await storage.get(key) is None
    assert await storage.get('_backups/' + PREIMAGE + '/bank/nested/progress.md') == TEXT


@pytest.mark.parametrize('switch,allowed,override,reason', [
    (False, None, None, 'archive_disabled'),
    (False, [SPACE], None, 'archive_disabled'),      # #1993: the switch overrides the list.
    (True, [], None, 'archive_not_allowlisted'),      # Explicit empty list admits no space.
    (True, ['archive-other'], None, 'archive_not_allowlisted'),
    (True, [SPACE], False, 'archive_disabled'),
])
@pytest.mark.parametrize('paused', [False, True])
async def test_manual_retry_refuses_disabled_transfer_without_mutation(paused, switch, allowed, override, reason, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    storage, docs, key, long, now, worker = await (paused_case() if paused else setup_case())
    if not paused:
        record = await storage.get_json(key)
        record.update(error='projection_unavailable', failures=7, next_attempt_at=now[0] + 3600)
        await storage.put_json(key, record)
    before = storage.snapshot()
    submitted = (len(long.submissions), len(getattr(long, 'archive_submissions', ())))
    probes = []
    for name in ('ingest_status', 'archive_ingest_status', 'get_document', 'get_archive_document'):
        if hasattr(long, name):
            original = getattr(long, name)
            async def probe(*args, _original=original, _name=name, **kwargs):
                probes.append(_name)
                return await _original(*args, **kwargs)
            monkeypatch.setattr(long, name, probe)
    settings = SimpleNamespace(mid_auto_archive=switch, mid_auto_archive_spaces=allowed)
    monkeypatch.setattr('live_mem.config.get_settings', lambda: settings)
    mid_overrides = AsyncMock(return_value=(None, override))
    monkeypatch.setattr('live_mem.core.mid_policy.mid_overrides', mid_overrides)
    await worker.run_space(SPACE)
    reply = await worker.retry_capture(SPACE, PREIMAGE)
    assert reply['outcome'] == 'refused' and reply['failure_reason'] == reason
    assert reply['resumed'] is False and storage.snapshot() == before
    # A refusal neither probes nor submits LONG work.
    assert not probes
    assert (len(long.submissions), len(getattr(long, 'archive_submissions', ()))) == submitted
    # Once the space is eligible again, the same capture resumes through retry.
    settings.mid_auto_archive, settings.mid_auto_archive_spaces = True, [SPACE]
    mid_overrides.return_value = (None, None)
    reply = await worker.retry_capture(SPACE, PREIMAGE)
    assert reply['outcome'] == 'accepted' and reply['resumed'] is True


@pytest.mark.parametrize('job_state', ['queued', 'running', 'wrong_sha', 'wrong_id', 'unknown'])
async def test_manual_retry_observes_active_job_without_another_admission(job_state):
    storage, docs, key, long, now, worker = await setup_case()
    long.complete_immediately = False
    await worker.run_space(SPACE)
    record = await storage.get_json(key)
    record.update(error='projection_unavailable', failures=7, next_attempt_at=now[0] + 3600)
    await storage.put_json(key, record)
    job = next(iter(long.jobs.values()))
    job['status'] = job_state if job_state in ('queued', 'running') else 'unknown' if job_state == 'unknown' else 'running'
    if job_state == 'wrong_sha': job['sha256'] = '0' * 64
    if job_state == 'wrong_id': job['job_id'] = 'foreign-job'
    before = storage.snapshot()
    if job_state in ('queued', 'running'):
        reply = await worker.retry_capture(SPACE, PREIMAGE)
        assert reply['outcome'] == 'already_running' and reply['resumed'] is False
    else:
        with pytest.raises(ValueError, match='document_unverified'):
            await worker.retry_capture(SPACE, PREIMAGE)
    assert storage.snapshot() == before and len(long.submissions) == 1


async def test_manual_retry_keeps_its_fixed_deadline_whatever_a_pass_is_given(monkeypatch):
    from types import SimpleNamespace
    from live_mem.config import get_settings
    from live_mem.core import mid_archive_projection as module
    storage, docs, key, long, now, worker = await setup_case()
    long.complete_immediately = False
    await worker.run_space(SPACE)
    record = await storage.get_json(key)
    record.update(error='projection_unavailable', failures=7, next_attempt_at=now[0] + 3600)
    await storage.put_json(key, record)
    # The operator gave a pass an hour; the interactive retry still stops after its own minute.
    monkeypatch.setattr(get_settings(), 'mid_archive_projection_timeout_seconds', 3600)
    ticks = [0.0]
    monkeypatch.setattr(module, 'time', SimpleNamespace(monotonic=lambda: ticks[0]))
    index_status = long.archive_index_status
    async def slow_index_status(space_id):
        ticks[0] += 61
        return await index_status(space_id)
    long.archive_index_status = slow_index_status
    before = storage.snapshot()
    with pytest.raises(TimeoutError, match='projection_unavailable'):
        await worker.retry_capture(SPACE, PREIMAGE)
    assert storage.snapshot() == before and len(long.submissions) == 1


@pytest.mark.parametrize('state', ['unpinned', 'unpinned_with_destination', 'unpinned_incarnation_changed', 'not_pending'])
async def test_manual_retry_distinguishes_unpinned_and_absent_capture(state):
    storage, docs, key, long, now, worker = await setup_case()
    record = await storage.get_json(key)
    record.update(error='projection_unavailable', failures=7, next_attempt_at=now[0] + 3600)
    if state == 'not_pending':
        await storage.delete(key)
    else:
        record['binding_sha256'] = None
        await storage.put_json(key, record)
        if state == 'unpinned':
            meta = await storage.get_json(SPACE + '/_meta.json')
            meta.pop('graph_memory')
            await storage.put_json(SPACE + '/_meta.json', meta)
        elif state == 'unpinned_incarnation_changed':
            meta = await storage.get_json(SPACE + '/_meta.json')
            meta['created_at'] = '2026-09-17T09:00:00+00:00'
            await storage.put_json(SPACE + '/_meta.json', meta)
    before = storage.snapshot()
    if state == 'unpinned_incarnation_changed':
        with pytest.raises(ValueError, match='^identity_changed$'):
            await worker.retry_capture(SPACE, PREIMAGE)
    else:
        reply = await worker.retry_capture(SPACE, PREIMAGE)
        reason = 'capture_not_pending' if state == 'not_pending' else 'destination_unpinned'
        assert reply['status'] == 'error' and reply['outcome'] == 'refused'
        assert reply['failure_reason'] == reason and reply['resumed'] is False
    assert storage.snapshot() == before and not long.submissions and not long.jobs


async def test_manual_retry_reuses_frozen_catalogue_and_stored_success():
    storage, docs, key, long, now, worker = await auto_case()
    long.frozen = True
    record = await storage.get_json(key)
    record.update(error='projection_unavailable', failures=7, next_attempt_at=now[0] + 3600)
    await storage.put_json(key, record)
    first = source_path(record, docs[0])
    long.documents[(SPACE, first)] = {'source_path': first, 'sha256': docs[0]['sha256'], 'ingestion_status': 'succeeded'}
    assert (await worker.retry_capture(SPACE, PREIMAGE))['outcome'] == 'accepted'
    assert not long.archive_submissions and long.prepare_calls == []
    await worker.run_space(SPACE)
    assert len(long.archive_submissions) == 1
    sent, automatic = long.archive_submissions[0]
    assert automatic is False and [d['source_path'] for d in sent] == [source_path(record, docs[1])]
    assert await storage.get(key) is None
    assert await storage.get('_backups/' + PREIMAGE + '/bank/nested/progress.md') == TEXT


async def test_manual_retry_refuses_fully_acknowledged_capture():
    storage, docs, key, long, now, worker = await setup_case()
    record = await storage.get_json(key)
    record.update(error='projection_unavailable', failures=1, completed=[source_path(record, docs[0])])
    await storage.put_json(key, record)
    before = storage.snapshot()
    reply = await worker.retry_capture(SPACE, PREIMAGE)
    assert reply['outcome'] == 'refused' and reply['failure_reason'] == 'no_pending_files'
    assert reply['resumed'] is False and storage.snapshot() == before


async def test_manual_retry_unconfirmed_write_is_unknown_and_retains_capture(monkeypatch):
    storage, docs, key, long, now, worker = await paused_case()
    original_get, original_put = storage.get_json, storage.put_json
    written = False
    async def put(path, value):
        nonlocal written
        await original_put(path, value)
        if path == key: written = True
    async def read(path):
        if path == key and written: raise OSError('PRIVATE STORAGE DETAILS')
        return await original_get(path)
    monkeypatch.setattr(storage, 'put_json', put)
    monkeypatch.setattr(storage, 'get_json', read)
    reply = await worker.retry_capture(SPACE, PREIMAGE)
    assert reply['status'] == reply['outcome'] == 'unknown' and reply['resumed'] is False
    assert 'PRIVATE' not in json.dumps(reply)
    assert (await original_get(key))['documents'] == docs
    assert len(long.archive_submissions) == 3


async def test_invalid_output_is_retried_by_the_system_and_a_manual_retry_retries_now():
    from live_mem.core.mid_archive import retry_delay
    storage, docs, key, long, now, worker = await paused_case()
    record = await storage.get_json(key)
    assert record['error'] == 'invalid_output'
    assert record['rejection_reason'] == 'malformed_json'
    assert record['failures'] == 3 and record['next_attempt_at'] == now[0]
    status = await projection_status(storage, SPACE)
    assert status['blocked'] == 1 and status['retrying'] == 1 and status['failures'] == 3
    assert status['next_attempt_at'] == record['next_attempt_at']  # said in the status: no "paused"
    assert status['rejection_reason'] == 'malformed_json'
    assert 'PRIVATE SOURCE' not in json.dumps(status)
    # No provider call before next_attempt_at; the system retries at it, without any click.
    now[0] -= 1
    await worker.run_space(SPACE)
    assert len(long.archive_submissions) == 3
    now[0] += 1
    await worker.run_space(SPACE)
    assert len(long.archive_submissions) == 4
    for job in long.jobs.values():  # the retry fails too: a longer wait, then a manual retry clears it
        job.update(status='failed', error='invalid_output', automatic_ontology={'rejection_reason': 'malformed_json'})
    now[0] += 30
    await worker.run_space(SPACE)
    again = await storage.get_json(key)
    assert again['failures'] == 4 and again['next_attempt_at'] > now[0]
    # A manual retry still works and simply retries now: it clears the wait, calls nothing.
    reply = await worker.retry_capture(SPACE, PREIMAGE)
    assert reply['status'] == 'ok' and reply['resumed'] is True
    after = await storage.get_json(key)
    assert after['documents'] == again['documents'] and after['jobs'] == again['jobs']
    assert after['completed'] == again['completed'] and after['binding_sha256'] == again['binding_sha256']
    assert after['next_attempt_at'] == 0 and after['error'] is None and len(long.archive_submissions) == 4
    assert (await worker.retry_capture(SPACE, PREIMAGE))['resumed'] is False
    long.complete_immediately = True
    await worker.run_space(SPACE)
    assert len(long.archive_submissions) == 5 and await storage.get(key) is None
    assert await storage.get('_backups/' + PREIMAGE + '/bank/nested/progress.md') == TEXT


def test_retry_delay_grows_to_a_ceiling_and_a_paid_failure_is_retried_eleven_times_then_twice_a_day():
    from live_mem.core.mid_archive import (PAID_RETRY_CEILING_SECONDS, RETRY_CEILING_SECONDS,
                                           retry_delay)
    free = [retry_delay('projection_unavailable', n) for n in range(1, 40)]
    paid = [retry_delay(code, n) for code in ('invalid_output', 'inference_timeout') for n in range(1, 40)]
    assert free[:8] == [30, 60, 120, 240, 480, 960, 1920, 3600] and set(free[7:]) == {RETRY_CEILING_SECONDS}
    assert paid[:12] == [30, 60, 120, 240, 480, 960, 1920, 3840, 7680, 15360, 30720, 43200]
    assert set(paid[11:39]) == {PAID_RETRY_CEILING_SECONDS} == {43200}
    assert 86400 // PAID_RETRY_CEILING_SECONDS == 2  # a capture that never recovers retries twice a day
    assert retry_delay('invalid_output', 0) == 30 and all(a <= b for a, b in zip(paid, paid[1:39]))


@pytest.mark.parametrize('tamper', ['source', 'identity', 'binding', 'space_id', 'route', 'record'])
async def test_resume_refuses_changed_authority_or_source(tamper, monkeypatch):
    storage, docs, key, long, now, worker = await paused_case()
    original = await storage.get_json(key)
    target = SPACE
    if tamper == 'source':
        await storage.put('_backups/' + PREIMAGE + '/bank/nested/progress.md', 'altered')
    elif tamper == 'space_id':
        target = 'another-space'
    elif tamper == 'route':
        from unittest.mock import AsyncMock
        worker.registry.resolve_sink = AsyncMock(return_value=object())
    elif tamper == 'record':
        original['documents'][0]['sha256'] = 'invalid'
        await storage.put_json(key, original)
    else:
        meta = await storage.get_json(SPACE + '/_meta.json')
        if tamper == 'identity':
            meta['created_at'] = '2026-09-17T09:00:00+00:00'
        else:
            meta['graph_memory']['memory_id'] = 'different-memory'
        await storage.put_json(SPACE + '/_meta.json', meta)
    with pytest.raises(ValueError):
        await worker.retry_capture(target, PREIMAGE)
    assert await storage.get_json(key) == original
    assert len(long.archive_submissions) == 3


async def test_reference_transport_rehydrates_owned_quote_before_checkpoint():
    docs, state, saved, packets = [document('one.md', 'Alice knows Bob.')], {}, Saved(), []
    provider = Provider()
    async def references(messages, response_schema_json):
        packet = json.loads(messages[1].content)
        packets.append(packet)
        if 'passages' not in packet['data']:
            return await provider(messages, response_schema_json)
        evidence_schema = packet['schema']['properties']['assertions']['items']['properties']['evidence']['items']
        assert evidence_schema['required'] == ['passage_id']
        assert 'quote' not in evidence_schema['properties']
        return result({'assertions': [{'subject': 'Alice', 'predicate': 'knows', 'object': 'Bob',
            'polarity': 'affirmed', 'condition': None, 'evidence': [{'passage_id': packet['data']['passages'][0]['passage_id']}]}]})
    await construct(docs, references, state, saved)
    extraction = next(v for v in state['calls'].values() if 'assertions' in v['payload'])
    assert extraction['payload']['assertions'][0]['evidence'][0]['quote'] == docs[0]['text']
    assert extraction['payload_sha256'] == core._digest(extraction['payload'])
    assert state['extraction_transport_sha256']


@pytest.mark.parametrize('kind', ['malformed_json', 'schema_failure', 'evidence_failure'])
async def test_rejection_category_is_fixed_and_persisted_without_response(kind, monkeypatch, caplog):
    async def no_wait(_):
        pass
    monkeypatch.setattr(core.asyncio, 'sleep', no_wait)
    state = {}
    async def rejected(messages, _response_schema_json):
        packet = json.loads(messages[1].content)
        if kind == 'malformed_json':
            return result(None).__class__(text='{"PRIVATE SOURCE":', configured_model='synthetic', model_evidence='configured_only', finish_reason='stop')
        if kind == 'schema_failure':
            return result({'assertions': 'PRIVATE SOURCE'})
        return result({'assertions': [{'subject': 'Alice', 'predicate': 'knows', 'object': 'Bob', 'polarity': 'affirmed', 'condition': None, 'evidence': [{'passage_id': 'PRIVATE SOURCE'}]}]})
    with pytest.raises(core.OntologyConstructionError, match='^invalid_output$') as failure:
        await construct([document('one.md', 'Alice knows Bob.')], rejected, state)
    assert failure.value.rejection_reason == kind
    assert [r['rejection_reason'] for r in state['attempts']] == [kind, kind]
    assert not state['calls']
    public = {key: value for key, value in state.items() if key != 'rejected_outputs'}
    assert not any('PRIVATE SOURCE' in value for value in string_values([public, failure.value.detail]))
    assert 'PRIVATE SOURCE' not in caplog.text
    [logical] = state['rejected_outputs']
    private = state['rejected_outputs'][logical]
    assert len(private) == 2
    for row, receipt in zip(private, state['attempts'], strict=True):
        assert set(row) == {'text', 'request_sha256', 'response_sha256'}
        assert 'PRIVATE SOURCE' in row['text']
        assert row['response_sha256'] == hashlib.sha256(row['text'].encode()).hexdigest() == receipt['response_sha256']
        assert row['request_sha256'] == receipt['request_sha256'] and logical == receipt['logical_call_sha256']


async def test_sibling_job_failures_count_one_construction_cycle():
    storage, docs, key, long, now, worker = await auto_case()
    long.complete_immediately = False
    await worker.run_space(SPACE)
    jobs = list(long.jobs.values())
    jobs[0].update(status='failed', error='invalid_output')
    now[0] += 30
    await worker.run_space(SPACE)
    assert (await storage.get_json(key))['failures'] == 0
    assert len(long.archive_submissions) == 1
    jobs[1].update(status='failed', error='invalid_output')
    now[0] += 30
    await worker.run_space(SPACE)
    record = await storage.get_json(key)
    assert record['failures'] == record['invalid_output_failures'] == 1
    assert len(long.archive_submissions) == 1


async def test_legacy_checkpoint_reuses_all_admissions_without_rekeying():
    docs = [document(f'{i}.md', f'Actor {i} knows Bob.') for i in range(14)]
    manifest, d1, d2 = core._surface(docs)
    selection = {phase: [{k: deepcopy(v) for k,v in p.items() if k != 'text'} for p in rows]
                 for phase, rows in [('d1', d1), ('d2', d2)]}
    binding = core._digest([core.METHOD, manifest, 100_000, core.SYSTEM, core.INDUCE,
        core.REPLACE, core.EXTRACT, core.CORRECTION, core.RUNTIME_RELATION_POLICY,
        core._CATALOGUE_SCHEMA, core._EXTRACTION_SCHEMA, selection])
    state = {'method': core.METHOD, 'input_sha256': binding, 'calls': {}, 'splits': [], 'attempts': []}
    for source in (d1+d2)[:9]:
        units = core._passage_units(source)
        data = {'source_id': source['id'], 'passages': units}
        key = core._digest([{'role':m.role, 'content':m.content} for m in core._messages(core.EXTRACT, data, core._EXTRACTION_SCHEMA)])
        payload = {'assertions':[{'subject':'Alice', 'predicate':'knows', 'object':'Bob',
            'polarity':'affirmed', 'condition':None, 'evidence':[{'passage_id':p['passage_id'], 'quote':p['text']}]} for p in units]}
        state['calls'][key] = {'payload':payload, 'payload_sha256':core._digest(payload)}
    prior = deepcopy(state['calls'])
    provider = Provider()
    await construct(docs, provider, state)
    assert len(provider.requests) == 5  # 3 missing extractions + D1/D2 only.
    assert all(state['calls'][k] == v for k,v in prior.items())
    assert state['input_sha256'] == binding
    assert state['extraction_transport_sha256'] == core._digest([core.EXTRACT_REFERENCES, core._REFERENCE_SCHEMA])
    assert state['attempts'][0]['logical_call_sha256'] != state['attempts'][0]['request_sha256']


@pytest.mark.parametrize('change', ['source', 'budget', 'canonical', 'transport', 'framing', 'catalogue-response-schema', 'admission'])
async def test_changed_binding_refused_before_provider_or_checkpoint_write(change, monkeypatch):
    docs = [document('one.md', 'Alice knows Bob.')]
    state = {}
    await construct(docs, state=state)
    before = deepcopy(state)
    budget = 100_000
    if change == 'source':
        docs = [document('one.md', 'A changed claim.')]
    elif change == 'budget':
        budget += 1
    elif change == 'canonical':
        monkeypatch.setattr(core, 'EXTRACT', core.EXTRACT+'Changed.')
    elif change == 'transport':
        monkeypatch.setattr(core, 'EXTRACT_REFERENCES', core.EXTRACT_REFERENCES+'Changed.')
    elif change == 'framing':
        monkeypatch.setattr(core, 'OUTPUT_FRAMING', core.OUTPUT_FRAMING+'Changed.')
    elif change == 'catalogue-response-schema':
        state['catalogue_response_schema_sha256'] = '0' * 64
        before = deepcopy(state)
    else:
        state.pop('extraction_transport_sha256')  # Legacy migration must not bless corruption.
        next(iter(state['calls'].values()))['payload']['assertions'][0]['subject'] = 'Changed'
        before = deepcopy(state)
    async def forbidden(*_):
        raise AssertionError('refused checkpoint reached provider/storage')
    with pytest.raises(core.OntologyConstructionError, match='checkpoint'):
        await core.construct_ontology(docs, checkpoint=state, complete=forbidden, save_checkpoint=forbidden,
                                      input_budget_bytes=budget)
    assert state == before


@pytest.mark.parametrize('change', ['unknown', 'duplicate', 'order', 'missing_id', 'empty_id', 'quote', 'empty_evidence', 'polarity', 'extra', 'assertions_type'])
def test_reference_guards_reject_before_attaching_quotes(change):
    units=[{'passage_id':'p1', 'text':'First claim.', 'text_start':0},
           {'passage_id':'p2', 'text':'Second claim.', 'text_start':13}]
    payload={'assertions':[{'subject':'Alice', 'predicate':'knows', 'object':'Bob', 'polarity':'affirmed',
        'condition':None, 'evidence':[{'passage_id':'p1'}]}]}
    row=payload['assertions'][0]
    if change == 'unknown': row['evidence'][0]['passage_id']='unknown'
    elif change == 'duplicate': row['evidence']*=2
    elif change == 'order': row['evidence']=[{'passage_id':'p2'},{'passage_id':'p1'}]
    elif change == 'missing_id': row['evidence'][0].clear()
    elif change == 'empty_id': row['evidence'][0]['passage_id']=''
    elif change == 'quote': row['evidence'][0]['quote']='PRIVATE SOURCE'
    elif change == 'empty_evidence': row['evidence']=[]
    elif change == 'polarity': row['polarity']='unknown'
    elif change == 'extra': row['fabricated']='PRIVATE SOURCE'
    else: payload['assertions']='PRIVATE SOURCE'
    before=deepcopy(payload)
    with pytest.raises(core.OntologyConstructionError): core._restore_references(payload, units)
    assert payload == before


@pytest.mark.parametrize('permissions,spaces', [(['read'],[SPACE]), (['write'],[SPACE]), (['manage'],['different-space'])])
async def test_retry_tool_checks_scope_and_manage_before_any_storage(permissions, spaces, monkeypatch):
    from unittest.mock import Mock
    from tests.test_mcp_tool_surface import _build, _token
    from live_mem.auth.context import current_token_info
    from live_mem.core import mid_archive_projection
    created = Mock(side_effect=AssertionError('unauthorized request reached projector'))
    monkeypatch.setattr(mid_archive_projection, 'MidArchiveProjector', created)
    mcp, _ = _build()
    token = current_token_info.set(_token('synthetic-user', permissions, spaces))
    try:
        reply = await mcp._tool_manager._tools['mid_archive_retry'].fn(space_id=SPACE, preimage_id=PREIMAGE)
    finally:
        current_token_info.reset(token)
    assert reply['status'] == 'error'
    created.assert_not_called()


async def test_retry_tool_returns_only_safe_code_when_storage_fails(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from tests.test_mcp_tool_surface import _build, _token
    from live_mem.auth.context import current_token_info
    from live_mem.core import mid_archive_projection
    worker=SimpleNamespace(retry_capture=AsyncMock(side_effect=RuntimeError('PRIVATE SOURCE token=secret')))
    monkeypatch.setattr(mid_archive_projection,'MidArchiveProjector',lambda: worker)
    mcp,_ = _build()
    token=current_token_info.set(_token('synthetic-user',['manage'],[SPACE]))
    try:
        reply=await mcp._tool_manager._tools['mid_archive_retry'].fn(space_id=SPACE,preimage_id=PREIMAGE)
    finally:
        current_token_info.reset(token)
    assert reply['status']=='error' and reply['failure_reason']=='projection_unavailable'
    assert 'PRIVATE SOURCE' not in json.dumps(reply) and 'secret' not in json.dumps(reply)


async def test_retry_tool_manage_admits_failed_backoff_through_registered_handler(monkeypatch):
    from tests.test_mcp_tool_surface import _build, _token
    from live_mem.auth.context import current_token_info
    from live_mem.core import mid_archive_projection
    storage, docs, key, long, now, worker = await setup_case()
    record = await storage.get_json(key)
    record.update(error='projection_unavailable', failures=7, next_attempt_at=now[0] + 3600)
    await storage.put_json(key, record)
    monkeypatch.setattr(mid_archive_projection, 'MidArchiveProjector', lambda: worker)
    mcp, _ = _build()
    token = current_token_info.set(_token('synthetic-manager', ['manage'], [SPACE]))
    try:
        reply = await mcp._tool_manager._tools['mid_archive_retry'].fn(space_id=SPACE, preimage_id=PREIMAGE)
    finally:
        current_token_info.reset(token)
    assert reply['status'] == 'ok' and reply['outcome'] == 'accepted' and reply['resumed'] is True
    assert (await storage.get_json(key))['next_attempt_at'] == 0 and not long.submissions


async def test_framing_mismatch_cannot_write_missing_transport_upgrade():
    docs=[document("one.md", "Alice knows Bob.")]
    state={}
    await construct(docs,state=state)
    state.pop("extraction_transport_sha256")
    state["output_framing_sha256"]="0"*64
    before=deepcopy(state)
    async def forbidden(*_):
        raise AssertionError("mismatched framing reached provider/storage")
    with pytest.raises(core.OntologyConstructionError,match="checkpoint_binding_mismatch"):
        await core.construct_ontology(docs,checkpoint=state,complete=forbidden,save_checkpoint=forbidden,input_budget_bytes=100_000)
    assert state==before


@pytest.mark.parametrize("code", ["inference_timeout", "inference_rate_limited", "inference_unavailable"])
async def test_transport_job_category_survives_status_with_backoff(code):
    storage,docs,key,long,now,worker=await auto_case()
    long.complete_immediately=False
    await worker.run_space(SPACE)
    for job in long.jobs.values():job.update(status="failed",error=code)
    now[0]+=30
    await worker.run_space(SPACE)
    record=await storage.get_json(key)
    assert record["error"]==code and record["failures"]==1
    assert record["next_attempt_at"]==now[0]+30
    assert record.get("invalid_output_failures",0)==0
    status=await projection_status(storage,SPACE)
    assert status["error"]==code and status["blocked"]==0


async def test_retry_raising_route_resolver_returns_route_refused_without_changes():
    from unittest.mock import AsyncMock
    storage,docs,key,long,now,worker=await paused_case()
    before=await storage.get_json(key)
    worker.registry.resolve_sink=AsyncMock(side_effect=RuntimeError("PRIVATE SOURCE token=secret"))
    with pytest.raises(ValueError,match="^route_refused$"):
        await worker.retry_capture(SPACE,PREIMAGE)
    assert await storage.get_json(key)==before
    assert len(long.archive_submissions)==3


@pytest.mark.parametrize('codes', [
    ('inference_timeout',) * 3,
    ('inference_rate_limited',) * 3,
    ('inference_unavailable',) * 3,
    ('inference_unavailable', 'inference_rate_limited', 'inference_timeout'),
    ('inference_timeout', 'inference_timeout', 'inference_unavailable'),
])
async def test_three_failed_transport_cycles_keep_retrying_with_the_delay_of_their_class(codes):
    from live_mem.core.mid_archive import retry_delay
    storage, docs, key, long, now, worker = await auto_case()
    long.complete_immediately = False
    for cycle, code in enumerate(codes, 1):
        await worker.run_space(SPACE)
        for job in long.jobs.values():
            job.update(status='failed', error=code)
        now[0] += 30
        await worker.run_space(SPACE)
        record = await storage.get_json(key)
        assert record['failures'] == cycle
        assert record['next_attempt_at'] == now[0] + retry_delay(code, cycle)
        now[0] = record['next_attempt_at']
    status = await projection_status(storage, SPACE)
    assert status['error'] == code and status['blocked'] == 1 and status['failures'] == 3
    assert status['next_attempt_at'] == record['next_attempt_at']
    # Whatever the class, the capture is tried again by the system (a restart changes nothing).
    worker = type(worker)(storage=storage, long_engine=long, registry=worker.registry,
                          locks=worker.locks, clock=lambda: now[0])
    await worker.run_space(SPACE)
    assert len(long.archive_submissions) == 4


@pytest.mark.parametrize('job_error', ['graph_relation_endpoint_missing', 'PRIVATE PROVIDER graph_relation_endpoint_missing'])
async def test_write_stage_endpoint_message_never_spends_extraction_budget(job_error):
    storage, docs, key, long, now, worker = await setup_case()
    long.complete_immediately = False
    for cycle in range(1, 5):
        await worker.run_space(SPACE)
        for job in long.jobs.values():
            job.update(status='failed', error=job_error, current_step='graph_create')
        now[0] += 30
        await worker.run_space(SPACE)
        record = await storage.get_json(key)
        assert record['error'] == 'projection_unavailable'
        assert record.get('invalid_output_failures', 0) == 0
        assert record.get('rejection_reason') is None
        assert (await projection_status(storage, SPACE))['blocked'] == int(cycle >= 3)  # warns, never pauses
        assert 'PRIVATE' not in json.dumps(record)
        now[0] = record['next_attempt_at']
    assert len(long.submissions) == 4
    assert await storage.get('_backups/' + PREIMAGE + '/bank/nested/progress.md') == TEXT


@pytest.mark.parametrize('category,retryable,failure', [
    ('timeout', True, 'inference_timeout'), ('timeout', False, 'inference_timeout'),
    ('invalid_response', False, 'inference_invalid_response')])
async def test_one_construction_request_of_a_retry_costs_at_most_four_attempts(monkeypatch, category, retryable, failure):
    """Evidence for the cost text: a model request of one retry is attempted at most four times by LONG."""
    from live_mem.core.mid_archive import PAID_RETRY_CEILING_SECONDS, retry_delay
    from hivemind_inference.errors import InferenceError
    calls = 0

    async def no_wait(_):
        pass
    monkeypatch.setattr(core.asyncio, 'sleep', no_wait)

    async def fail(_, _schema):
        nonlocal calls
        calls += 1
        raise InferenceError(category=category, role='chat', provider_id='openai-compatible',
                             adapter_id='openai-compatible', retryable=retryable, correlation_id='test')
    with pytest.raises(core.OntologyConstructionError, match=failure):
        await construct([document('a.md', 'A claim.')], fail)
    assert calls <= 4
    assert 86400 // PAID_RETRY_CEILING_SECONDS == 2  # steady state: retries a day once at the ceiling
    times = [0]
    for n in range(1, 40):
        times.append(times[-1] + retry_delay('invalid_output', n))
    assert len([t for t in times if t <= 86400]) == 12  # the initial attempt and 11 retries in the first 24 hours
    assert times[11] == 61410 and times[12] == 104610
    assert {times[n + 1] - times[n] for n in range(11, 39)} == {43200}  # then two a day
