"""Statistics cardinality witness and optional real Neo4j equivalence proof (#1861)."""
import os
import re
from uuid import uuid4
from contextlib import asynccontextmanager

import pytest

from tests.fakes.neo4j_fakes import bind_fake_neo4j
from tests.fakes.inference_fakes import apply_graph_memory_baseline_env


async def test_statistics_aggregates_documents_before_matching_entities(monkeypatch):
    apply_graph_memory_baseline_env(monkeypatch)
    graph = bind_fake_neo4j(monkeypatch)
    service = graph.GraphService.__new__(graph.GraphService)
    queries = []

    class Result:
        async def single(self):
            return None

    class Session:
        async def run(self, query, **kwargs):
            queries.append(query)
            return Result()

    @asynccontextmanager
    async def session():
        yield Session()

    service.session = session
    await service.get_memory_stats('fixture')
    query = re.sub(r'\s+', ' ', queries[0]).lower()
    doc = query.index('optional match (d:document')
    entity = query.index('optional match (e:entity')
    assert re.search(r'with\s+[^\n]*count\s*\(\s*distinct\s+d\s*\)', query[doc:entity])


@pytest.mark.skipif(not os.getenv('HIVEMIND_TEST_NEO4J_URI'), reason='isolated Neo4j fixture required')
async def test_statistics_match_original_and_bound_profile_rows(monkeypatch):
    apply_graph_memory_baseline_env(monkeypatch)
    from neo4j import AsyncGraphDatabase
    from mcp_memory.core.graph import GraphService

    driver = AsyncGraphDatabase.driver(os.environ['HIVEMIND_TEST_NEO4J_URI'], auth=None)
    service = GraphService.__new__(GraphService)
    service.session = driver.session
    old = '''MATCH (m:Memory {id: $memory_id})
      OPTIONAL MATCH (d:Document {memory_id: $memory_id})
      OPTIONAL MATCH (e:Entity {memory_id: $memory_id})
      WITH m, count(DISTINCT d) as doc_count, count(DISTINCT e) as entity_count
      OPTIONAL MATCH (:Entity {memory_id: $memory_id})-[r:RELATED_TO]-()
      RETURN doc_count, entity_count, count(DISTINCT r) as rel_count'''
    try:
        async with driver.session() as session:
            # Test-only indexes keep unrelated fixture nodes out of the row bound.
            for label, prop in [('Memory', 'id'), ('Document', 'memory_id'), ('Entity', 'memory_id')]:
                await (await session.run(f'CREATE INDEX IF NOT EXISTS FOR (n:{label}) ON (n.{prop})')).consume()
            await (await session.run('CALL db.awaitIndexes()')).consume()
            prefix = str(uuid4())
            for label, docs, entities in [('both', 20, 30), ('no-docs', 0, 3), ('no-entities', 3, 0)]:
                mid = prefix + label
                await (await session.run('CREATE (:Memory {id:$id})', id=mid)).consume()
                await (await session.run('UNWIND range(1,$n) AS i CREATE (:Document {memory_id:$id, id:i})', id=mid, n=docs)).consume()
                await (await session.run("UNWIND range(1,$n) AS i CREATE (:Entity {memory_id:$id, id:i, name:toString(i), type:CASE WHEN i % 2 = 0 THEN 'A' ELSE 'B' END, mention_count:i})", id=mid, n=entities)).consume()
                if entities:
                    await (await session.run('MATCH (a:Entity {memory_id:$id, id:1}), (b:Entity {memory_id:$id, id:2}) CREATE (a)-[:RELATED_TO]->(b)', id=mid)).consume()
                expected = await (await session.run(old, memory_id=mid)).single()
                actual = await service.get_memory_stats(mid)
                assert (actual.document_count, actual.entity_count, actual.relation_count) == tuple(expected)
                types = {'A': entities // 2, 'B': (entities + 1) // 2} if entities else {}
                assert actual.entity_types == {k: v for k, v in types.items() if v}
                assert actual.top_entities == [
                    {'name': str(i), 'type': 'A' if i % 2 == 0 else 'B', 'mentions': i}
                    for i in range(entities, max(entities - 10, 0), -1)
                ]
            archive = prefix + '-archive'
            await (await session.run('CREATE (:Memory {id:$id})', id=archive)).consume()
            assert await service.count_archived_captures(archive) == 0
            await (await session.run("""
                UNWIND $entries AS entry
                CREATE (:Document {memory_id:$id, source_path:entry[0], ingestion_status:entry[1]})
                """, id=archive, entries=[
                    ('.hivemind/mid-archive/space/run-1/bank/a.md', 'succeeded'),
                    ('.hivemind/mid-archive/space/run-1/bank/b.md', 'succeeded'),
                    ('.hivemind/mid-archive/space/run-2/bank/a.md', 'succeeded'),
                    ('.hivemind/mid-archive/space/run-3/bank/a.md', 'failed'),
                ])).consume()
            assert await service.count_archived_captures(archive) == 2
            await (await session.run("""
                CREATE (:Document {memory_id:$id, source_path:'legacy.md', ingestion_status:'succeeded'})
                """, id=archive)).consume()
            assert await service.count_archived_captures(archive) is None
            import inspect
            source = inspect.getsource(GraphService.get_memory_stats)
            query = source.split('"""')[3]
            result = await session.run('PROFILE ' + query, memory_id=prefix + 'both')
            summary = await result.consume()
            def rows(plan):
                return [plan['args'].get('Rows', 0)] + [v for child in plan.get('children', []) for v in rows(child)]
            assert max(rows(summary.profile)) <= 100
            old_result = await session.run('PROFILE ' + old, memory_id=prefix + 'both')
            assert max(rows((await old_result.consume()).profile)) >= 600
    finally:
        await driver.close()


async def test_capture_statistics_keep_memory_access_and_skip_unneeded_stats(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory import server

    count = AsyncMock(return_value=2)
    other_stats = AsyncMock(side_effect=AssertionError('unexpected full statistics'))
    monkeypatch.setattr(server, 'get_graph',
                        lambda: SimpleNamespace(count_archived_captures=count, get_memory_stats=other_stats))
    monkeypatch.setattr(server, 'check_memory_access',
                        lambda mid: None if mid == 'allowed' else {'status': 'unauthorized'})
    assert await server.memory_stats('foreign', archive_captures=True) == {'status': 'unauthorized'}
    count.assert_not_awaited()
    assert await server.memory_stats('allowed', archive_captures=True) == {
        'status': 'ok', 'memory_id': 'allowed', 'capture_count': 2,
    }
    count.assert_awaited_once_with('allowed')
    other_stats.assert_not_awaited()


async def test_preview_tool_dispatch_is_bounded_and_preserves_access(monkeypatch):
    """Gap: stats tests never exercised memory_graph's format/access dispatch."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory import server
    graph = SimpleNamespace(get_graph_preview=AsyncMock(return_value={
        'nodes': [], 'edges': [], 'total_node_count': 0, 'total_edge_count': 0}),
        get_full_graph=AsyncMock(side_effect=AssertionError('unbounded graph read')))
    monkeypatch.setattr(server, 'get_graph', lambda: graph)
    monkeypatch.setattr(server, 'check_memory_access', lambda mid: None)
    reply = await server.memory_graph('fixture', format='preview')
    assert reply == {'status': 'ok', 'memory_id': 'fixture', 'format': 'preview',
                     'nodes': [], 'edges': [], 'total_node_count': 0, 'total_edge_count': 0}
    graph.get_graph_preview.assert_awaited_once_with('fixture')
    graph.get_full_graph.assert_not_awaited()
    graph.get_answer_graph = AsyncMock(return_value={'nodes': [], 'edges': [], 'truncated': False})
    answer = await server.memory_graph('fixture', format='preview', document_ids=['cited'], answer_text='Router')
    assert answer['format'] == 'answer'
    graph.get_answer_graph.assert_awaited_once_with('fixture', ['cited'], 'Router')
    invalid = await server.memory_graph('fixture', format='full', document_ids=['cited'], answer_text='Router')
    assert invalid['status'] == 'error'
    graph.get_full_graph.assert_not_awaited()
    graph.get_graph_preview.reset_mock()
    monkeypatch.setattr(server, 'check_memory_access', lambda mid: {'status': 'unauthorized'})
    assert await server.memory_graph('fixture', format='preview') == {'status': 'unauthorized'}
    graph.get_graph_preview.assert_not_awaited()
    graph.get_full_graph.assert_not_awaited()


@pytest.mark.skipif(not os.getenv('HIVEMIND_TEST_NEO4J_URI'), reason='isolated Neo4j fixture required')
async def test_preview_matches_projection_and_bounds_real_records(monkeypatch):
    """Gap: real Cypher selection/fill/edge semantics and driver record bound."""
    apply_graph_memory_baseline_env(monkeypatch)
    from datetime import datetime, timedelta, timezone
    from neo4j import AsyncGraphDatabase
    from mcp_memory.core.graph import GraphService
    from live_mem.core.graph_bridge import _graph_view_payload
    apply_graph_memory_baseline_env(monkeypatch)
    driver = AsyncGraphDatabase.driver(os.environ['HIVEMIND_TEST_NEO4J_URI'], auth=None)
    service = GraphService.__new__(GraphService)
    reads = []

    class CountedResult:
        def __init__(self, result, reading):
            self.result, self.reading = result, reading
        async def __aiter__(self):
            async for row in self.result:
                self.reading[2] += 1
                yield row
        async def single(self):
            row = await self.result.single()
            self.reading[2] += int(row is not None)
            return row

    class Session:
        def __init__(self, raw): self.raw = raw
        async def run(self, query, **params):
            reading = [query, params, 0]
            reads.append(reading)
            return CountedResult(await self.raw.run(query, **params), reading)

    @asynccontextmanager
    async def session():
        async with driver.session() as raw:
            yield Session(raw)
    service.session = session
    prefix = 'qa-preview-' + str(uuid4())
    try:
        async with driver.session() as raw:
            for label in ('Document', 'Entity'):
                await (await raw.run(f'CREATE INDEX IF NOT EXISTS FOR (n:{label}) ON (n.memory_id)')).consume()
            await (await raw.run('CREATE CONSTRAINT document_source_path_unique IF NOT EXISTS FOR (d:Document) REQUIRE (d.memory_id,d.source_path) IS UNIQUE')).consume()
            await (await raw.run('CALL db.awaitIndexes()')).consume()
            for case, entities, documents, ties in [
                ('small', 8, 3, False), ('entities', 220, 3, False),
                ('documents', 8, 180, False), ('empty', 0, 0, False),
                ('ties', 180, 30, True), ('fill', 150, 2, False),
                ('legacy-counts', 180, 2, True),
            ]:
                mid = prefix + '-' + case
                await (await raw.run('CREATE (:Memory {id:$mid})', mid=mid)).consume()
                await (await raw.run('''UNWIND range(1,$n) AS i
                    CREATE (:Entity {memory_id:$mid, name:'e' + right('00000'+toString(i),5),
                        type:'Concept', description:'visible', mention_count:CASE WHEN $case='legacy-counts' AND i % 2=0 THEN 0 WHEN $ties THEN 1 ELSE $n-i+1 END,
                        source_docs:['s3://private/source']})''', mid=mid, n=entities, ties=ties, case=case)).consume()
                document_inputs = [dict(id=f'd{i:05d}', filename=f'file-{i}.md',
                    ingested_at=datetime(2026, 1, 1, tzinfo=timezone.utc)
                        + timedelta(days=(i * 7) % 11 if documents > 24 else 0))
                    for i in range(1, documents + 1)]
                await (await raw.run('''UNWIND $documents AS d CREATE (:Document {
                    memory_id:$mid, id:d.id, filename:d.filename,
                    ingested_at:d.ingested_at, uri:'s3://private/file', hash:'private-hash',
                    source_path:'/private/path-'+d.id})''', mid=mid, documents=document_inputs)).consume()
                await (await raw.run('''MATCH (a:Entity {memory_id:$mid}), (b:Entity {memory_id:$mid})
                    WHERE a.name < b.name AND b.name <= 'e00030'
                    CREATE (a)-[:RELATED_TO {type:'LINK', weight:2}]->(b)''', mid=mid)).consume()
                await (await raw.run('''MATCH (d:Document {memory_id:$mid}), (e:Entity {memory_id:$mid})
                    WHERE e.name <= 'e00003' CREATE (d)-[:MENTIONS {count:1}]->(e)''', mid=mid)).consume()
                full = await service.get_full_graph(mid)
                # Legacy read had no tie/edge order guarantee; normalize precisely
                # the deterministic ordering explicitly declared by #1880.
                # Independent oracle from fixture inputs, not either Cypher reply.
                recent_documents = sorted(document_inputs,
                    key=lambda d: (-d['ingested_at'].timestamp(), d['id']))
                document_rank = {f"doc:{d['id']}": i for i, d in enumerate(recent_documents)}
                full['nodes'].sort(key=lambda n: (n['node_type'] == 'document',
                    document_rank[n['id']] if n['node_type'] == 'document' else -(n.get('mentions') or 0),
                    n['id']))
                full['edges'].sort(key=lambda e: (e['type'] == 'MENTIONS',
                    e['from'], e['to'], e['type'], e['weight']))
                expected = _graph_view_payload({'status': 'ok', 'format': 'preview', **full})
                if case == 'small':
                    # Two documents have the same entities. Only the cited document can
                    # contribute mentions. Only a relation with cited provenance appears.
                    await (await raw.run("""
                        MATCH (a:Entity {memory_id:$mid, name:'e00001'})-[r:RELATED_TO]->
                              (b:Entity {memory_id:$mid, name:'e00002'})
                        SET r.source_doc='d00002'""", mid=mid)).consume()
                    focused = await service.get_answer_graph(mid, ['d00002'], 'E00001, e00002 and e0000300.')
                    assert {n['label'] for n in focused['nodes']} == {'e00001', 'e00002'}
                    assert {(e['from'], e['to'], e['type']) for e in focused['edges']} == {
                        ('doc:d00002', 'entity:e00001', 'MENTIONS'),
                        ('doc:d00002', 'entity:e00002', 'MENTIONS'),
                        ('entity:e00001', 'entity:e00002', 'LINK')}
                    prefixes = await service.get_answer_graph(mid, ['d00002'], 'e00001-fw and e00002.js')
                    assert not prefixes['nodes'] and not prefixes['edges']
                    other = await service.get_answer_graph(mid, ['d00001'], 'e00001 / e00002')
                    assert all(e['type'] == 'MENTIONS' for e in other['edges'])
                    assert await service.get_answer_graph(mid, ['missing'], 'e00001') == {
                        'nodes': [], 'edges': [], 'truncated': False}
                reads.clear()
                bounded = await service.get_graph_preview(mid)
                actual = _graph_view_payload({'status': 'ok', 'format': 'preview', **bounded})
                assert actual == expected, case
                retained_documents = recent_documents[:min(documents, max(24, 160 - entities))]
                assert [n['id'] for n in bounded['nodes'] if n['node_type'] == 'document'] == [
                    f"doc:{d['id']}" for d in retained_documents], case
                assert [n['filename'] for n in actual['nodes'] if n['node_type'] == 'document'] == [
                    d['filename'] for d in retained_documents], case
                assert len(bounded['nodes']) <= 160 and len(bounded['edges']) <= 320
                assert 4 <= len(reads) <= 5
                assert sum(r[2] for r in reads) <= 505  # <=184 node rows +320 edges +1 totals
                for query, params, count in reads:
                    assert params['memory_id'] == mid
                    if 'LIMIT $limit' in query:
                        assert count <= params['limit'] <= 320
                    else:
                        assert count == 1 and 'COUNT {' in query
                assert not any(k in str(bounded) for k in ('s3://', 'private-hash', '/private/path', 'source_docs'))
    finally:
        async with driver.session() as raw:
            await (await raw.run('MATCH (n) WHERE n.memory_id STARTS WITH $prefix OR n.id STARTS WITH $prefix DETACH DELETE n', prefix=prefix)).consume()
        await driver.close()
