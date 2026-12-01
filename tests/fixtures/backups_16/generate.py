"""Regenerate the #1423 historical 1.6 backup fixtures with the ACTUAL 1.6 code.

Never collected by pytest and never imported by the product. Run it from a
checkout of a 1.6 commit (its own `src/`, Graph `src/` and `tests/` are put
first on `sys.path`, so every backup byte comes from that version):

    cd <1.6 checkout> && uv run --project <this repo> python -I \\
        <this repo>/tests/fixtures/backups_16/generate.py --source . --label 1.6.5 --output <dir>

What runs for real (that version's code): Core `SpaceService.create`,
`LiveService.write_note`, the embedded LONG auto-bind of
`GraphBridgeService.push` over 1.6's own `FakeGraphTransport`, Core
`BackupService.create`/`download` and `SpaceService.export_space` over the 1.6
`StorageService` driving an in-memory boto3 double; Graph
`GraphService.export_memory_data` over 1.6's recording Neo4j session double,
real T03 temporal records (1.6.3+), `build_embedding_collection_identity`, and
Graph `BackupService.create_backup`/`download_backup` over the Graph
`StorageService` and the same boto3 double. Neo4j, Qdrant, S3 and inference are
not involved: their real-service qualification belongs to #1424.
"""
import argparse
import asyncio
import base64
from contextlib import asynccontextmanager
import hashlib
import json
import os
import subprocess
import sys
from types import SimpleNamespace

SPACE = 'alpha-team'
BUCKET = 'hivemind-16-fixture'
EMBEDDED_URL = 'http://graph-memory:8002'
NOTES = [('decision', 'Adopt the weekly review ritual.', 'process,review'),
         ('observation', 'Café crème léger: les accents restent en UTF-8.', 'i18n'),
         ('progress', 'Imported the onboarding checklist.', '')]
BANK = {'activeContext.md': '# Active Context\n\nWeekly review adopted.\n'}
ORIGINAL = b'# Field guide\n\nMira connects to Pip through the relay.\n'


class NeoTime:
    """A Neo4j temporal value as the driver returns it: export calls `to_native()`."""

    def __init__(self, text):
        from datetime import datetime
        self.value = datetime.fromisoformat(text)

    def to_native(self):
        return self.value


def _modified():
    from datetime import datetime, timezone
    return datetime(2026, 10, 1, 8, 0, tzinfo=timezone.utc)


MODIFIED = _modified()


class Memory:
    """A boto3 client double over one dict: exactly the calls the 1.6 storage layers make."""

    def __init__(self):
        self.objects = {}

    def client(self, *args, **kwargs):
        from botocore.exceptions import ClientError
        from unittest.mock import Mock
        store = self.objects

        def missing(operation):
            return ClientError({'Error': {'Code': 'NoSuchKey'}, 'ResponseMetadata': {'HTTPStatusCode': 404}},
                               operation)

        class Body:
            def __init__(self, data):
                self.data, self.offset = data, 0

            def read(self, amount=None):
                end = len(self.data) if amount is None else self.offset + amount
                chunk = self.data[self.offset:end]
                self.offset += len(chunk)
                return chunk

            def close(self):
                pass

            def iter_chunks(self, chunk_size=1024):
                while chunk := self.read(chunk_size):
                    yield chunk

        def etag(data):
            return '"%s"' % hashlib.md5(data).hexdigest()

        def put_object(Bucket, Key, Body, ContentType=None, Metadata=None, **_):
            data = Body if isinstance(Body, bytes) else Body.read() if hasattr(Body, 'read') else Body.encode()
            store[Key] = (bytes(data), ContentType or 'binary/octet-stream', dict(Metadata or {}))
            return {'ETag': etag(store[Key][0])}

        def get_object(Bucket, Key, **_):
            if Key not in store:
                raise missing('GetObject')
            data, content_type, metadata = store[Key]
            return {'Body': Body(data), 'ContentLength': len(data), 'ContentType': content_type,
                    'Metadata': metadata, 'ETag': etag(data)}

        def head_object(Bucket, Key, **_):
            if Key not in store:
                raise missing('HeadObject')
            return {'ContentLength': len(store[Key][0]), 'ETag': etag(store[Key][0])}

        def delete_object(Bucket, Key, **_):
            store.pop(Key, None)

        def copy_object(Bucket, Key, CopySource, **_):
            store[Key] = store[CopySource['Key'] if isinstance(CopySource, dict) else CopySource.split('/', 1)[1]]

        def list_objects_v2(Bucket, Prefix='', Delimiter=None, MaxKeys=1000, ContinuationToken=None, **_):
            keys = sorted(k for k in store if k.startswith(Prefix))
            contents, prefixes = [], []
            for key in keys:
                rest = key[len(Prefix):]
                if Delimiter and Delimiter in rest:
                    common = Prefix + rest.split(Delimiter, 1)[0] + Delimiter
                    if common not in prefixes:
                        prefixes.append(common)
                else:
                    contents.append({'Key': key, 'Size': len(store[key][0]), 'ETag': etag(store[key][0]),
                                     'LastModified': MODIFIED})
            rows = [('c', row) for row in contents] + [('p', p) for p in prefixes]
            start = int(ContinuationToken or 0)
            page = rows[start:start + MaxKeys]
            result = {'IsTruncated': start + MaxKeys < len(rows), 'KeyCount': len(page),
                      'Contents': [row for kind, row in page if kind == 'c'],
                      'CommonPrefixes': [{'Prefix': row} for kind, row in page if kind == 'p']}
            if result['IsTruncated']:
                result['NextContinuationToken'] = str(start + MaxKeys)
            return result

        def get_paginator(name):
            def paginate(**kwargs):
                token = None
                while True:
                    page = list_objects_v2(**kwargs, **({'ContinuationToken': token} if token else {}))
                    yield page
                    if not page['IsTruncated']:
                        return
                    token = page['NextContinuationToken']
            return SimpleNamespace(paginate=paginate)

        return SimpleNamespace(
            meta=SimpleNamespace(config=kwargs.get('config'), events=Mock()), put_object=put_object,
            get_object=get_object, head_object=head_object, delete_object=delete_object,
            copy_object=copy_object, list_objects_v2=list_objects_v2, get_paginator=get_paginator,
            head_bucket=lambda **_: {}, close=lambda: None)


def environment(source):
    import tempfile
    for path in (os.path.join(source, 'services', 'graph-memory', 'src'), os.path.join(source, 'src'), source):
        sys.path.insert(0, os.path.abspath(path))
    os.environ.update(
        # The 1.6.5 maintenance bridge persists its controller here (M2).
        MAINTENANCE_STATE_DIR=tempfile.mkdtemp(prefix='hivemind-16-fixture-'),
        S3_ENDPOINT_URL='https://storage.invalid', S3_BUCKET_NAME=BUCKET, S3_ACCESS_KEY_ID='fixture-access',
        S3_SECRET_ACCESS_KEY='fixture-secret', S3_REGION_NAME='us-east-1', S3_SIGNATURE_MODE='sigv4',
        ADMIN_BOOTSTRAP_KEY='bootstrap-key-for-the-historical-fixture-only', LONG_EMBEDDED_URL=EMBEDDED_URL,
        LONG_EMBEDDED_TOKEN='embedded-bearer-for-the-historical-fixture')


async def core_archives(memory):
    import live_mem.core.storage as storage_module
    from live_mem.core.space import get_space_service
    from live_mem.core.live import get_live_service
    from live_mem.core.backup import get_backup_service
    from live_mem.core.graph_bridge import GraphBridgeService
    import tests.fakes as fakes
    import inspect
    storage_module._storage = None
    service = get_space_service()
    arguments = dict(owner='fixture', bootstrap_admin=True)
    if inspect.signature(service.create).parameters['rules'].default is inspect.Parameter.empty:
        # 1.6.0: the space_create tool loads the default rules file before this call.
        with open(os.path.join(os.getcwd(), 'RULES', 'live-mem.standard.memory.bank.md')) as handle:
            arguments['rules'] = handle.read()
    created = await service.create(SPACE, 'Historical 1.6 fixture space', **arguments)
    assert created.get('status') == 'created', created
    storage = storage_module.get_storage()
    for name, content in BANK.items():
        if await storage.get(f'{SPACE}/bank/{name}') is None:
            # The consolidator writes bank files through this same storage call.
            await storage.put(f'{SPACE}/bank/{name}', content, 'text/markdown')
    for category, content, tags in NOTES:
        written = await get_live_service().write_note(SPACE, category, content, tags)
        assert written.get('status') in ('ok', 'created'), written
    # First LONG push: the real embedded auto-bind persists the sentinel block.
    # 1.6.0 tests inject only the transport; later versions also inject their URL check.
    seams = dict(client_factory=fakes.FakeGraphTransport.factory())
    if hasattr(fakes, 'validate_fake_graph_url'):
        seams['url_validator'] = fakes.validate_fake_graph_url
    bridge = GraphBridgeService(**seams)
    pushed = await bridge.push(SPACE)
    assert pushed.get('status') in ('ok', 'partial'), pushed
    backup = await get_backup_service().create(SPACE, 'Historical fixture backup')
    assert backup['status'] == 'created', backup
    download = await get_backup_service().download(backup['backup_id'])
    export = await get_space_service().export_space(SPACE)
    meta = json.loads(memory.objects[f'{SPACE}/_meta.json'][0])
    return {'core-backup': base64.b64decode(download['archive_base64']),
            'core-export': base64.b64decode(export['archive_base64'])}, meta


def recording_graph(rows):
    from mcp_memory.core import graph as graph_module

    class Result:
        def __init__(self, records):
            self.records = records

        def __aiter__(self):
            async def iterate():
                for record in self.records:
                    yield record
            return iterate()

        async def single(self):
            return self.records[0] if self.records else None

        async def data(self):
            return self.records

    class Session:
        async def run(self, query, **params):
            text = str(query)
            for marker, records in rows:
                if marker in text:
                    return Result(records)
            return Result([])

    service = object.__new__(graph_module.GraphService)

    @asynccontextmanager
    async def session():
        yield Session()

    service.session = session
    return service


async def temporal_rows(memory_id):
    """Real T03 occurrence records (1.6.3+); None where that version has none."""
    try:
        from tests.test_long_temporal_graph import bound, SHA
        from tests.test_long_temporal_extraction import TEXT
        from mcp_memory.core.temporal import canonical_record
        from mcp_memory.core.extractor import ExtractorService
    except ImportError:
        return None
    row = (await bound(object.__new__(ExtractorService), 'doc-temporal', memory_id=memory_id)).occurrences[0]
    return TEXT, SHA, row, canonical_record(row)


async def long_archives(memory, meta, temporal):
    from hivemind_inference import EmbeddingResult, build_embedding_collection_identity
    from tests.fakes.inference_fakes import make_embedding_profile
    from mcp_memory.core.backup import BackupService
    from mcp_memory.core.storage import StorageService
    memory_id = meta['graph_memory']['memory_id']
    storage = StorageService()
    original_key = f'{memory_id}/documents/field-guide.md'
    original = {'id': 'doc-guide', 'memory_id': memory_id, 'uri': f's3://{BUCKET}/{original_key}',
                'filename': 'field-guide.md', 'hash': hashlib.sha256(ORIGINAL).hexdigest(),
                'size_bytes': len(ORIGINAL), 'ingestion_status': 'succeeded', 'chunk_count': 1,
                'ingested_at': NeoTime('2026-10-01T09:00:00')}
    memory.objects[original_key] = (ORIGINAL, 'text/markdown', {})
    documents = [original]
    occurrences = []
    if temporal is not None:
        text, sha, row, record_json = temporal
        text_key = f'{memory_id}/extracted_text/doc-temporal.txt'
        record = {'sha256': hashlib.sha256(text.encode()).hexdigest(), 'encoding': 'utf-8',
                  'converter_id': 'mcp_memory.server._extract_text:md',
                  'converter_version': 'python-3.14.8:v1', 'storage_ref': text_key}
        documents.append({'id': 'doc-temporal', 'memory_id': memory_id, 'uri': '', 'filename': 'timeline.md',
                          'hash': sha, 'ingestion_status': 'succeeded', 'chunk_count': 1,
                          'ingested_at': NeoTime('2026-10-02T09:00:00'), 'extracted_text_json': json.dumps(record)})
        memory.objects[text_key] = (text.encode(), 'text/plain', {})
        occurrences = [{'id': row.occurrence_id, 'doc_id': 'doc-temporal', 'record_json': record_json}]
    entities = [{'e': {'name': 'Mira', 'type': 'Device', 'memory_id': memory_id, 'source_docs': ['doc-guide'],
                       'mention_count': 1, 'created_at': NeoTime('2026-10-01T09:00:00'),
                       'updated_at': NeoTime('2026-10-01T09:00:00')}},
                {'e': {'name': 'Pip', 'type': 'Device', 'memory_id': memory_id, 'source_docs': ['doc-guide'],
                       'mention_count': 1, 'created_at': NeoTime('2026-10-01T09:00:00'),
                       'updated_at': NeoTime('2026-10-01T09:00:00')}}]
    graph = recording_graph([
        ('MATCH (m:Memory {id: $id})', [{'m': {'id': memory_id, 'name': SPACE, 'ontology': 'general',
                                               'created_at': NeoTime('2026-10-01T08:00:00')}}]),
        ('HAS_TEMPORAL_OCCURRENCE', occurrences),
        ('[r:MENTIONS]', [{'doc_id': 'doc-guide', 'entity_name': 'Mira', 'count': 1},
                          {'doc_id': 'doc-guide', 'entity_name': 'Pip', 'count': 1}]),
        ('[r:RELATED_TO]', [{'from_name': 'Mira', 'to_name': 'Pip', 'rel_type': 'CONNECTS', 'weight': 1.0,
                             'description': 'relay link', 'source_doc': 'doc-guide',
                             'created_at': NeoTime('2026-10-01T09:00:00')}]),
        ('MATCH (d:Document', [{'d': d} for d in documents]),
        ('MATCH (e:Entity', entities),
    ])
    profile = make_embedding_profile(expected_dimensions=2)
    result = EmbeddingResult(vectors=((1.0, 0.0),), configured_model=profile.configured_model,
                             resolved_model='resolved-model', model_evidence='provider_reported',
                             effective_dimensions=2)
    identity = build_embedding_collection_identity(memory_id, profile, result).to_mapping()
    points = [{'id': '00000000-0000-4000-8000-000000000001', 'vector': [1.0, 0.0],
               'payload': {'memory_id': memory_id, 'doc_id': 'doc-guide', 'chunk_index': 0,
                           'text': ORIGINAL.decode()}}]
    vectors = SimpleNamespace()

    async def export_collection(mid, **_):
        assert mid == memory_id
        return {'identity': identity, 'points': points}
    vectors.export_collection = export_collection
    holder = SimpleNamespace()

    async def get_memory(mid):
        return SimpleNamespace(id=mid, name=SPACE, ontology='general')
    holder.get_memory = get_memory
    holder.export_memory_data = graph.export_memory_data
    service = BackupService(holder, vectors, storage)
    created = await service.create_backup(memory_id, description='Historical fixture LONG backup')
    light = await service.download_backup(created['backup_id'], include_documents=False)
    full = await service.download_backup(created['backup_id'], include_documents=True)
    manifest = json.loads(memory.objects[f'{service._backup_s3_prefix(memory_id, created["backup_id"].split("/")[1])}'
                                         '/manifest.json'][0])
    return {'long-light': light, 'long-full': full}, manifest


async def generate(source, label, output):
    memory = Memory()
    import boto3
    boto3.client = memory.client
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
    import pytest
    patcher = pytest.MonkeyPatch()
    apply_graph_memory_baseline_env(patcher)
    os.environ['S3_BUCKET_NAME'] = BUCKET
    archives, meta = await core_archives(memory)
    temporal = await temporal_rows(meta['graph_memory']['memory_id'])
    long, manifest = await long_archives(memory, meta, temporal)
    archives.update(long)
    os.makedirs(output, exist_ok=True)
    rows = {}
    for name, blob in sorted(archives.items()):
        path = os.path.join(output, f'{name}-{label}.tar.gz')
        with open(path, 'wb') as handle:
            handle.write(blob)
        rows[os.path.basename(path)] = dict(sha256=hashlib.sha256(blob).hexdigest(), size=len(blob))
    commit = subprocess.run(['git', '-C', source, 'rev-parse', 'HEAD'], capture_output=True, text=True,
                            check=True).stdout.strip()
    with open(os.path.join(source, 'VERSION')) as handle:
        version = handle.read().strip()
    with open(os.path.abspath(__file__), 'rb') as handle:
        generator = hashlib.sha256(handle.read()).hexdigest()
    return dict(label=label, source_commit=commit, source_version=version,
                python=sys.version.split()[0], generator_sha256=generator, space_id=SPACE, bucket=BUCKET,
                memory_id=meta['graph_memory']['memory_id'], embedded_url=EMBEDDED_URL,
                long_format_version=manifest['version'], archives=rows)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', required=True)
    parser.add_argument('--label', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    source = os.path.abspath(args.source)
    environment(source)
    record = asyncio.run(generate(source, args.label, os.path.abspath(args.output)))
    print(json.dumps(record, indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
