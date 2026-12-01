"""Common LONG reads retain independently typed archive/documentary evidence."""
from copy import deepcopy

import pytest

from tests.test_mid_archive_bridge import archive_case, local_archive_case  # noqa: F401


PENDING_WARNING = {
    'scope': 'mid_archive', 'reason': 'archive_projection_pending',
    'message': 'Retained MID captures are not yet verified in LONG; results may omit compacted facts.',
    'action': 'long_pending_list',
}
UNAVAILABLE_WARNING = {
    'scope': 'mid_archive', 'reason': 'archive_projection_unavailable',
    'message': 'Retained MID capture availability could not be verified; results may omit compacted facts.',
    'action': 'long_pending_list',
}


async def retain_capture(case, text='A compacted historical fact.\n'):
    """Use the actual F13 writer/readback, not an invented pending envelope."""
    import hashlib
    from live_mem.core.mid_archive import prepare_mid_archive
    preimage = 'space-a/2026-11-09T08-00-00-' + 'b' * 32
    path = '_backups/' + preimage + '/bank/progress.md'
    await case.storage.put(path, text)
    document = {'bank_path': 'progress.md', 'sha256': hashlib.sha256(text.encode()).hexdigest(),
                'size_bytes': len(text.encode())}
    key = await prepare_mid_archive(case.storage, space_id='space-a', preimage_id=preimage, documents=[document])
    return key, path


@pytest.fixture
async def retrieval_case(archive_case):
    c = archive_case
    await c.engine.prepare_archive_ingest('space-a', preimage_id='capture-1')
    meta = await c.storage.get_json('space-a/_meta.json')
    c.archive_id = (await c.storage.get_json(c.bridge._archive_binding_key('space-a', meta)))['memory_id']
    c.remote[c.archive_id]['ontology'] = 'auto_0123456789abcdef'
    previous = c.client.call_tool.side_effect
    c.read_calls = []
    c.rows = {
        'documentary': [{'id': f'doc-{i}', 'source_path': f'docs/{i}', 'content': f'document {i}'} for i in range(3)],
        c.archive_id: [{'id': f'archive-{i}', 'source_path': f'archive/{i}', 'content': f'archived {i}'} for i in range(3)],
    }
    c.error = None
    c.signals = {}
    # None models a Graph Memory that predates capture selection and ignores it;
    # a list is what a latest-only archive read selects; 'refused' rejects it.
    c.latest = None
    async def read(name, args):
        if name == 'memory_list':
            return await previous(name, args)
        c.read_calls.append((name, deepcopy(args)))
        mid = args['memory_id']
        if c.error and mid == c.archive_id:
            if isinstance(c.error, Exception):
                raise c.error
            return c.error
        if name == 'memory_search':
            return {'status': 'ok', 'memory_id': mid, 'result_count': 3,
                    'results': [{'entity': {'name': 'Same name', 'type': mid}, 'documents': [d]} for d in c.rows[mid]]}
        if name == 'memory_query':
            rows, echo = c.rows[mid], {}
            if args.get('capture_selection') == 'latest' and c.latest is not None:
                if c.latest == 'refused':
                    return {'status': 'error', 'message': 'unexpected argument capture_selection'}
                rows, echo = c.latest, {'capture_selection': 'latest', 'capture_selection_documents': len(c.latest)}
            return {'status': 'ok', 'memory_id': mid, 'retrieval_mode': 'hybrid', **c.signals.get(mid, {}), **echo,
                    'entities': [{'name': 'Same name', 'type': mid} for _ in range(3)],
                    'rag_chunks': [{'doc_id': d['id'], 'text': d['content']} for d in rows],
                    'source_documents': rows,
                    'stats': {'entities_found': 3, 'rag_chunks_retained': 3, 'rag_chunk_limit': 3,
                              'rag_chunks_filtered': 0}}
        if name == 'document_list':
            docs = c.rows[mid]
            off, lim = args.get('offset', 0), args.get('limit')
            return {'status': 'ok', 'total_count': len(docs), 'documents': docs[off:off+lim] if lim else docs}
        if name == 'document_get':
            docs = [d for d in c.rows[mid] if d['id'] == args.get('document_id') or d['source_path'] == args.get('source_path')]
            if not docs:
                target = args.get('document_id') or args.get('source_path')
                return {'status': 'error', 'message': f"Document '{target}' not found"}
            return {'status': 'ok', 'document': docs[0], 'content': docs[0]['content']}
        raise AssertionError(name)
    c.client.call_tool.side_effect = read
    return c


async def test_search_and_query_keep_both_catalogues_bounded_with_provenance(retrieval_case):
    c = retrieval_case
    result = await c.engine.search('space-a', 'Same name', limit=2)
    assert result['status'] == 'ok' and result['result_count'] == 2
    assert {r['memory_id'] for r in result['results']} == {'documentary', c.archive_id}
    assert {r['entity']['type'] for r in result['results']} == {'documentary', c.archive_id}
    result = await c.engine.query('space-a', 'Same name', limit=2)
    assert len(result['entities']) == result['stats']['entities_found'] == 2
    assert len(result['rag_chunks']) == result['stats']['rag_chunks_retained'] == 3
    assert {r['memory_id'] for r in result['entities']} == {'documentary', c.archive_id}
    assert all('memory_id' in r for r in result['source_documents'])
    assert set(result['memory_ids']) == {'documentary', c.archive_id}

    # An older readable archive is not evidence for a newer retained capture.
    await retain_capture(c)
    before = c.storage.snapshot()
    for method in ('search', 'query'):
        result = await getattr(c.engine, method)('space-a', 'Same name', limit=2)
        assert result['status'] == 'ok' and result['partial'] is True
        assert result['warnings'] == [PENDING_WARNING]
        field = 'results' if method == 'search' else 'entities'
        assert len(result[field]) == 2
    # A Documents-only read excludes the archive corpus: it is not made partial
    # by captures it was never asked to cover.
    result = await c.engine.query('space-a', 'Same name', limit=2, scope='document')
    assert result['status'] == 'ok' and result['scope'] == 'document'
    assert 'partial' not in result and 'warnings' not in result
    assert c.storage.snapshot() == before


@pytest.mark.parametrize('method', ['search', 'query'])
async def test_unreadable_pending_inventory_never_claims_archive_completeness(retrieval_case, monkeypatch, method):
    c = retrieval_case
    previous = c.storage.list_objects
    checks = []
    async def failed(prefix, max_keys=0):
        if prefix == 'space-a/_mid_archive_pending/':
            checks.append(max_keys)
            raise ConnectionError('private-storage-error')
        return await previous(prefix, max_keys=max_keys)
    monkeypatch.setattr(c.storage, 'list_objects', failed)
    before = c.storage.snapshot()
    result = await getattr(c.engine, method)('space-a', 'Same name', limit=2)
    assert result['status'] == 'ok' and result['partial'] is True
    assert result['warnings'] == [UNAVAILABLE_WARNING]
    assert checks == [1, 1]  # Bounded observations, not a scan of every capture.
    assert c.storage.snapshot() == before and 'private-storage-error' not in str(result)


@pytest.mark.parametrize('hold', ['global_pause', 'not_allowlisted', 'paused', 'recreated_space', 'invalid_record'])
async def test_retained_capture_warning_survives_processing_holds(retrieval_case, monkeypatch, hold):
    """Stopping/rebinding projection never makes retained work disappear to reads."""
    from live_mem.config import get_settings
    c = retrieval_case
    key, _ = await retain_capture(c)
    if hold == 'global_pause':
        monkeypatch.setattr(get_settings(), 'mid_auto_archive', False)
    elif hold == 'not_allowlisted':
        monkeypatch.setattr(get_settings(), 'mid_auto_archive_spaces', ['another-space'])
    elif hold == 'paused':
        record = await c.storage.get_json(key)
        record.update(error='invalid_output', invalid_output_failures=3)
        await c.storage.put_json(key, record)
    elif hold == 'recreated_space':
        meta = await c.storage.get_json('space-a/_meta.json')
        meta['created_at'] = '2026-11-09T09:00:00+00:00'
        await c.storage.put_json('space-a/_meta.json', meta)
    else:
        await c.storage.put(key, '{invalid record')
    before = c.storage.snapshot()
    result = await c.engine.query('space-a', 'Same name')
    assert result['status'] == 'ok' and result['partial'] is True
    assert PENDING_WARNING in result['warnings']
    assert c.storage.snapshot() == before


@pytest.mark.parametrize('scope', ['all', 'mid_archive'])
@pytest.mark.parametrize('transition', ['capture_during_read', 'ack_during_read'])
async def test_capture_availability_is_observed_across_graph_io(retrieval_case, monkeypatch, transition, scope):
    """The combined read and the Memory-only read share one observation rule."""
    c = retrieval_case
    key = None
    if transition == 'ack_during_read':
        key, _ = await retain_capture(c)
    previous = c.client.call_tool.side_effect
    async def read(name, args):
        nonlocal key
        response = await previous(name, args)
        if name == 'memory_query' and args['memory_id'] == c.archive_id:
            if transition == 'capture_during_read':
                key, _ = await retain_capture(c)
            else:
                # Simulate the existing projector's atomic ACK boundary; its
                # destination/path/SHA/terminal proofs have separate tests.
                c.storage.objects.pop(key)
        return response
    c.client.call_tool.side_effect = read
    result = await c.engine.query('space-a', 'Same name', scope=scope)
    assert result['status'] == 'ok' and result['partial'] is True
    assert result['warnings'] == [PENDING_WARNING]


@pytest.mark.parametrize('scope', ['mid_archive', 'document'])
async def test_answer_graph_uses_the_cited_binding_or_returns_only_documents(retrieval_case, scope):
    c = retrieval_case
    memory = c.archive_id if scope == 'mid_archive' else 'documentary'
    docs = {'first': 'same.md', 'second': 'same.md'}
    previous = c.client.call_tool.side_effect
    calls = []
    async def read(name, args):
        if name != 'memory_graph':
            return await previous(name, args)
        calls.append(args)
        return {'status': 'ok', 'format': 'answer', 'memory_id': memory,
                'nodes': [{'id': 'entity:fw-one', 'label': 'fw-one', 'node_type': 'entity'}],
                'edges': [{'from': 'doc:second', 'to': 'entity:fw-one', 'type': 'MENTIONS'}]}
    c.client.call_tool.side_effect = read
    graph = await c.engine.answer_graph('space-a', scope, memory, docs, 'fw-one')
    assert calls == [{'memory_id': memory, 'format': 'preview', 'document_ids': list(docs), 'answer_text': 'fw-one'}]
    nodes = {node['id']: node for node in graph['nodes']}
    edge, = graph['edges']
    assert nodes[edge['from']]['document_id'] == 'second' and nodes[edge['to']]['label'] == 'fw-one'
    assert not graph['truncated']
    fallback = await c.engine.answer_graph('space-a', scope, 'previous-binding', docs, 'fw-one')
    assert len(calls) == 1 and not fallback['edges']
    assert {node['document_id'] for node in fallback['nodes']} == set(docs)
    assert fallback['truncated']


async def test_answer_never_presents_memory_as_complete_while_captures_are_retained(retrieval_case):
    """An answer over Memory inherits the retained-capture observation of its read:
    insufficient evidence must not read as an absent fact while a capture is pending."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    from live_mem.core.graph_answer import answer_question

    c = retrieval_case
    await retain_capture(c)
    before = c.storage.snapshot()
    provider = SimpleNamespace(
        profile=SimpleNamespace(max_output_tokens=1000, context_window=16000),
        complete=AsyncMock(return_value=SimpleNamespace(finish_reason='stop', text='{"text":"","citations":[]}')),
    )
    with patch('live_mem.core.graph_answer.get_inference_runtime',
               return_value=SimpleNamespace(chat_provider=lambda: provider)):
        result = await answer_question(c.engine, 'space-a', 'Same name', ['mid_archive', 'document'],
                                       AsyncMock(return_value=None))
    assert result['answer'] == {'status': 'insufficient'}
    # This Graph Memory ignores capture selection (#3022): its read covered history.
    assert result['corpora'] == [{'scope': 'mid_archive', 'status': 'ok', 'partial': True, 'captures': 'history'},
                                 {'scope': 'document', 'status': 'ok', 'partial': False}]
    assert c.storage.snapshot() == before


def _replies(*texts):
    """A provider whose successive completions return ``texts``; '!' is a cut-off reply."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    return SimpleNamespace(
        profile=SimpleNamespace(max_output_tokens=1000, context_window=16000),
        complete=AsyncMock(side_effect=[
            SimpleNamespace(finish_reason='length' if text == '!' else 'stop', text=text) for text in texts]))


async def _ask(c, scopes, provider, authorize=None):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch
    from live_mem.core.graph_answer import answer_question
    c.read_calls.clear()
    with patch('live_mem.core.graph_answer.get_inference_runtime',
               return_value=SimpleNamespace(chat_provider=lambda: provider)):
        return await answer_question(c.engine, 'space-a', 'Same name', scopes,
                                     authorize or AsyncMock(return_value=None))


def _archive_reads(c):
    return [args for name, args in c.read_calls if name == 'memory_query' and args['memory_id'] == c.archive_id]


def _excerpts(provider, call):
    import json
    return [e['text'] for e in json.loads(provider.complete.await_args_list[call].args[0].messages[1].content)['excerpts']]


INSUFFICIENT = '{"text":"","citations":[]}'
LATEST_ONLY = [{'id': 'archive-2', 'source_path': 'archive/2', 'content': 'archived 2'}]


async def test_answer_from_the_latest_captures_needs_no_history_pass(retrieval_case):
    """#3022: a question answered by the latest capture of each bank file reads once."""
    c = retrieval_case
    c.latest = LATEST_ONLY
    provider = _replies('{"text":"Archived two.","citations":[1]}')
    result = await _ask(c, ['mid_archive'], provider)
    assert result['answer'] == {'status': 'ok', 'text': 'Archived two.', 'citations': [1]}
    assert result['corpora'] == [{'scope': 'mid_archive', 'status': 'ok', 'partial': False, 'captures': 'latest'}]
    assert [s['document_id'] for s in result['sources']] == ['archive-2']
    assert [args.get('capture_selection') for args in _archive_reads(c)] == ['latest']
    assert provider.complete.await_count == 1
    # The answer graph is read for the pass that answered.
    graph, = [args for name, args in c.read_calls if name == 'memory_graph']
    assert graph['memory_id'] == c.archive_id and graph['document_ids'] == ['archive-2']


@pytest.mark.parametrize('latest', ['insufficient', 'no_source'])
@pytest.mark.parametrize('history', ['answers', 'insufficient'])
async def test_history_answers_once_when_the_latest_captures_cannot(retrieval_case, latest, history):
    """#3022: one history pass, one extra synthesis, and the response names it."""
    c = retrieval_case
    c.latest = LATEST_ONLY if latest == 'insufficient' else []
    first = [INSUFFICIENT] if latest == 'insufficient' else []
    second = '{"text":"Archived zero.","citations":[1]}' if history == 'answers' else INSUFFICIENT
    provider = _replies(*first, second)
    result = await _ask(c, ['mid_archive'], provider)
    assert [args.get('capture_selection') for args in _archive_reads(c)] == ['latest', None]
    assert provider.complete.await_count == len(first) + 1
    if latest == 'insufficient':
        assert _excerpts(provider, 0) == ['archived 2']
    assert _excerpts(provider, -1) == ['archived 0', 'archived 1', 'archived 2']
    assert result['corpora'] == [{'scope': 'mid_archive', 'status': 'ok', 'partial': False, 'captures': 'history'}]
    assert [s['document_id'] for s in result['sources']] == ['archive-0', 'archive-1', 'archive-2']
    if history == 'answers':
        assert result['answer'] == {'status': 'ok', 'text': 'Archived zero.', 'citations': [1]}
        graph, = [args for name, args in c.read_calls if name == 'memory_graph']
        assert graph['document_ids'] == ['archive-0']
    else:
        assert result['answer'] == {'status': 'insufficient'}


async def test_history_pass_reuses_the_documents_already_read(retrieval_case):
    """#3022: with both corpora, only the archive is read again; documents are not re-queried."""
    c = retrieval_case
    c.latest = []
    provider = _replies('{"text":"Document zero.","citations":[1]}',
                        '{"text":"Archived and documented.","citations":[1,4]}')
    result = await _ask(c, ['mid_archive', 'document'], provider)
    documentary = [args for name, args in c.read_calls if name == 'memory_query' and args['memory_id'] == 'documentary']
    assert documentary == [{'memory_id': 'documentary', 'query': 'Same name', 'limit': 8}]
    assert [args.get('capture_selection') for args in _archive_reads(c)] == ['latest', None]
    assert _excerpts(provider, 0) == ['document 0', 'document 1', 'document 2']
    assert _excerpts(provider, 1) == ['archived 0', 'archived 1', 'archived 2', 'document 0', 'document 1', 'document 2']
    assert result['answer'] == {'status': 'ok', 'text': 'Archived and documented.', 'citations': [1, 4]}
    assert [(s['number'], s['document_id']) for s in result['sources']] == [
        (1, 'archive-0'), (2, 'archive-1'), (3, 'archive-2'), (4, 'doc-0'), (5, 'doc-1'), (6, 'doc-2')]
    assert result['corpora'] == [{'scope': 'mid_archive', 'status': 'ok', 'partial': False, 'captures': 'history'},
                                 {'scope': 'document', 'status': 'ok', 'partial': False}]
    assert 'answer_graph' not in result


@pytest.mark.parametrize('scopes', [['mid_archive'], ['mid_archive', 'document']])
async def test_empty_history_adds_no_synthesis_over_the_same_evidence(retrieval_case, scopes):
    """#3022: an archive empty in both passes leaves the first answer, now labelled history."""
    c = retrieval_case
    c.latest, c.rows[c.archive_id] = [], []
    provider = _replies('{"text":"Document zero.","citations":[1]}')
    result = await _ask(c, scopes, provider)
    assert [args.get('capture_selection') for args in _archive_reads(c)] == ['latest', None]
    assert provider.complete.await_count == len(scopes) - 1
    assert result['corpora'][0] == {'scope': 'mid_archive', 'status': 'empty', 'partial': False, 'captures': 'history'}
    assert result['answer'] == ({'status': 'insufficient'} if len(scopes) == 1
                                else {'status': 'ok', 'text': 'Document zero.', 'citations': [1]})


@pytest.mark.parametrize('latest', ['sources', 'no_source'])
@pytest.mark.parametrize('first', ['unavailable', 'cut_off'])
async def test_unavailable_answer_never_searches_history(retrieval_case, first, latest):
    """#3022: a provider failure is not missing evidence, even when the latest
    captures returned nothing beside the documents."""
    c = retrieval_case
    c.latest = LATEST_ONLY if latest == 'sources' else []
    provider = _replies('{"text":"Uncited.","citations":[9]}' if first == 'unavailable' else '!')
    result = await _ask(c, ['mid_archive'] if latest == 'sources' else ['mid_archive', 'document'], provider)
    assert result['answer'] == {'status': 'unavailable'}
    assert result['corpora'][0]['captures'] == 'latest'
    assert len(_archive_reads(c)) == 1 and provider.complete.await_count == 1


@pytest.mark.parametrize('second', ['unavailable', 'insufficient'])
async def test_history_pass_never_replaces_a_better_answer(retrieval_case, second):
    """#3022: the latest pass stands when the extra synthesis does no better."""
    c = retrieval_case
    # Documents answer while the latest captures hold nothing, or the latest captures are insufficient.
    first = '{"text":"Document zero.","citations":[1]}' if second == 'insufficient' else INSUFFICIENT
    scopes = ['mid_archive', 'document'] if second == 'insufficient' else ['mid_archive']
    c.latest = [] if second == 'insufficient' else LATEST_ONLY
    provider = _replies(first, '!' if second == 'unavailable' else INSUFFICIENT)
    result = await _ask(c, scopes, provider)
    assert provider.complete.await_count == 2 and len(_archive_reads(c)) == 2
    assert result['corpora'][0]['captures'] == 'latest'
    if second == 'insufficient':
        assert result['answer'] == {'status': 'ok', 'text': 'Document zero.', 'citations': [1]}
        assert [s['document_id'] for s in result['sources']] == ['doc-0', 'doc-1', 'doc-2']
    else:
        assert result['answer'] == {'status': 'insufficient'}
        assert [s['document_id'] for s in result['sources']] == ['archive-2']


@pytest.mark.parametrize('graph', ['ignored', 'refused'])
async def test_full_history_read_is_never_presented_as_latest(retrieval_case, graph):
    """#3022: without Graph Memory's echo the first read already covered history,
    so it is labelled so and no second pass repeats it."""
    c = retrieval_case
    c.latest = None if graph == 'ignored' else 'refused'
    provider = _replies(INSUFFICIENT)
    result = await _ask(c, ['mid_archive'], provider)
    assert result['answer'] == {'status': 'insufficient'}
    assert result['corpora'] == [{'scope': 'mid_archive', 'status': 'ok', 'partial': False, 'captures': 'history'}]
    assert [s['document_id'] for s in result['sources']] == ['archive-0', 'archive-1', 'archive-2']
    assert [args.get('capture_selection') for args in _archive_reads(c)] == (
        ['latest'] if graph == 'ignored' else ['latest', None])
    assert provider.complete.await_count == 1


async def test_unavailable_history_keeps_the_latest_answer(retrieval_case):
    c = retrieval_case
    c.latest = LATEST_ONLY
    provider = _replies(INSUFFICIENT)
    previous = c.client.call_tool.side_effect

    async def read(name, args):
        if name == 'memory_query' and args['memory_id'] == c.archive_id and 'capture_selection' not in args:
            raise ConnectionError('unreachable')
        return await previous(name, args)
    c.client.call_tool.side_effect = read
    result = await _ask(c, ['mid_archive'], provider)
    assert result['answer'] == {'status': 'insufficient'}
    assert result['corpora'] == [{'scope': 'mid_archive', 'status': 'ok', 'partial': False, 'captures': 'latest'}]
    assert [s['document_id'] for s in result['sources']] == ['archive-2']
    assert provider.complete.await_count == 1


@pytest.mark.parametrize('revoked', ['after_history_read', 'after_history_answer'])
async def test_history_pass_rechecks_read_access(retrieval_case, revoked):
    """#3022: a reader revoked during the history pass never receives its answer."""
    from unittest.mock import AsyncMock
    c = retrieval_case
    c.latest = LATEST_ONLY
    denied = {'status': 'error', 'code': 'access_denied'}
    # Checks: after the first read, after the first answer, after the history read, after the history answer.
    checks = [None, None, denied] if revoked == 'after_history_read' else [None, None, None, denied]
    authorize = AsyncMock(side_effect=checks)
    provider = _replies(INSUFFICIENT, '{"text":"Archived zero.","citations":[1]}')
    result = await _ask(c, ['mid_archive'], provider, authorize)
    assert result == denied
    assert authorize.await_count == len(checks)
    assert provider.complete.await_count == (1 if revoked == 'after_history_read' else 2)
    assert not [args for name, args in c.read_calls if name == 'memory_graph']


@pytest.mark.parametrize('offset,expected', [(0, ['doc-0', 'doc-1']), (2, ['doc-2', 'archive-0']), (4, ['archive-1', 'archive-2']), (6, [])])
async def test_document_listing_paginates_across_namespaces(retrieval_case, offset, expected):
    c = retrieval_case
    result = await c.engine.list_documents('space-a', limit=2, offset=offset)
    assert result['status'] == 'ok' and result['total_count'] == 6
    assert [d['document_id'] for d in result['documents']] == expected
    assert result['count'] == len(expected)
    assert all('memory_id' in d for d in result['documents'])


@pytest.mark.parametrize('lookup', [{'document_id': 'archive-1'}, {'source_path': 'archive/1'}])
async def test_document_get_opens_archive_evidence(retrieval_case, lookup):
    c = retrieval_case
    result = await c.engine.get_document('space-a', include_content=True, **lookup)
    assert result['status'] == 'ok' and result['content'] == 'archived 1'
    assert result['document']['memory_id'] == c.archive_id


@pytest.mark.parametrize('method', ['search', 'query', 'list_documents'])
@pytest.mark.parametrize('transport_error', [False, True])
async def test_unavailable_archive_preserves_documentary_results_with_explicit_warning(retrieval_case, method, transport_error):
    c = retrieval_case
    c.error = ConnectionError('unreachable') if transport_error else {'status': 'error', 'message': 'archive unavailable'}
    args = ('space-a', 'query') if method != 'list_documents' else ('space-a',)
    result = await getattr(c.engine, method)(*args)
    assert result['status'] == 'ok' and result['partial'] is True
    assert result['warnings'] == [{'scope': 'mid_archive', 'reason': 'archive_unavailable',
                                    'message': 'Archive evidence is unavailable; documentary results only.'}]
    field = {'search': 'results', 'query': 'entities', 'list_documents': 'documents'}[method]
    assert len(result[field]) == 3


async def test_changed_archive_incarnation_is_rejected_before_query(retrieval_case):
    c = retrieval_case
    c.remote[c.archive_id]['created_at'] = '2026-10-01T00:00:00.123456'
    result = await c.engine.search('space-a', 'anything')
    assert result['status'] == 'ok' and result['partial'] is True
    assert result['warnings'][0]['reason'] == 'archive_destination_changed'
    assert not any(args['memory_id'] == c.archive_id for _, args in c.read_calls)


async def test_archive_lookup_unavailable_never_becomes_document_absence(retrieval_case):
    c = retrieval_case
    c.error = {'status': 'error', 'message': 'archive unavailable'}
    result = await c.engine.get_document('space-a', source_path='archive/1')
    assert result == c.error
    result = await c.engine.get_document('space-a', document_id='doc-1')
    assert result['status'] == 'ok'


@pytest.mark.parametrize('method', ['search', 'query', 'list_documents', 'get_document'])
async def test_local_archive_collision_never_delivers_archive_evidence(retrieval_case, monkeypatch, method):
    c = retrieval_case
    assert await local_archive_case(c, monkeypatch) == c.archive_id
    await c.storage.put(f'{c.archive_id}/_hivemind/node.json', 'historical authority')
    before = c.storage.snapshot()
    c.read_calls.clear()
    if method == 'get_document':
        result = await c.engine.get_document('space-a', source_path='archive/1', include_content=True)
        assert result['status'] == 'error' and result.get('recovery_required') is True
    else:
        args = ('space-a', 'query') if method != 'list_documents' else ('space-a',)
        result = await getattr(c.engine, method)(*args)
        assert result['status'] == 'ok' and result['partial'] is True
        field = {'search': 'results', 'query': 'entities', 'list_documents': 'documents'}[method]
        assert len(result[field]) == 3
    assert all(args['memory_id'] == 'documentary' for _, args in c.read_calls)
    assert c.storage.snapshot() == before


async def test_query_preserves_context_diagnostics_from_both_namespaces(retrieval_case):
    c = retrieval_case
    c.signals = {
        'documentary': {'partial': False, 'warnings': [{'reason': 'legacy_unannotated', 'doc_id': 'same'}],
                         'legacy_context_cost': {'source_reads': 1}},
        c.archive_id: {'partial': True, 'warnings': [{'reason': 'source_unavailable', 'doc_id': 'same'}],
                       'legacy_context_cost': {'source_reads': 0}},
    }
    result = await c.engine.query('space-a', 'When?', limit=2)
    assert result['partial'] is True
    assert 'legacy_context_cost' not in result
    assert result['legacy_context_costs'] == [
        {'memory_id': 'documentary', 'source_reads': 1}, {'memory_id': c.archive_id, 'source_reads': 0}]
    assert result['warnings'] == [
        {'reason': 'legacy_unannotated', 'doc_id': 'same', 'memory_id': 'documentary'},
        {'reason': 'source_unavailable', 'doc_id': 'same', 'memory_id': c.archive_id},
    ]
    c.error = ConnectionError('unavailable')
    result = await c.engine.query('space-a', 'When?', limit=2)
    assert result['partial'] is True
    assert result['warnings'][0]['reason'] == 'legacy_unannotated'
    assert result['warnings'][1]['reason'] == 'archive_unavailable'
