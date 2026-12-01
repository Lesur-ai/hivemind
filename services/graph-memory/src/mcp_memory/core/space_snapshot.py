"""Derived LONG portion of a frozen space archive; never protocol authority."""
import copy
import hashlib
from datetime import datetime

from hivemind_inference.space_archive import ArchiveError, canonical, require, MAX_JSON
from .backup import _text_records, _document_filenames, _verify_origins, _verify_annotations
from .graph import _automatic_ontology_state
from .ontology_validator import _validate_and_parse_ontology
from .ontology_setup import chosen_definition
from .temporal import import_temporal_state
from .validators import VALID_MEMORY_ID, validate_graph_document_references

FIELDS = {'version', 'memory_id', 'bucket', 'state', 'graph', 'vectors', 'texts', 'ontology'}


def validate_graph_fields(graph, memory_id):
    """Validate the concrete import inputs before any target SDK effect."""
    from .models import Memory, ExtractedEntity
    from hivemind_inference.space_archive import load_json
    try:
        require(type(graph['memory'].get('created_at')) is str, 'backup_graph_invalid')
        Memory.model_validate_json(canonical(graph['memory']), strict=True)
        for key in ('documents','entities','relations','mentions'):
            require(type(graph.get(key, [])) is list and all(type(row) is dict for row in graph.get(key, [])), 'backup_graph_invalid')
        documents, entities = set(), set()
        for doc in graph.get('documents', []):
            require(type(doc.get('id')) is str and doc['id'] not in documents
                    and type(doc.get('filename')) is str, 'backup_graph_invalid')
            documents.add(doc['id'])
            if 'metadata_json' in doc:
                require(type(doc['metadata_json']) is str and type(load_json(doc['metadata_json'].encode())) is dict, 'backup_graph_invalid')
        for row in graph.get('entities', []):
            ExtractedEntity.model_validate_json(canonical(row), strict=True)
            require(row['name'] not in entities and row.get('memory_id',memory_id) == memory_id, 'backup_graph_invalid')
            require(type(row.get('source_docs',[])) is list and all(type(x) is str for x in row.get('source_docs',[])), 'backup_graph_invalid')
            require(type(row.get('mention_count',1)) is int and row.get('mention_count',1) >= 0, 'backup_graph_invalid')
            entities.add(row['name'])
        for row in graph.get('relations', []):
            require(row.get('from_name') in entities and row.get('to_name') in entities
                    and type(row.get('type','RELATED_TO')) is str
                    and type(row.get('weight',1.0)) in (int,float), 'backup_graph_invalid')
            require(row.get('source_doc') is None or type(row['source_doc']) is str, 'backup_graph_invalid')
            require(row.get('description') is None or type(row['description']) is str, 'backup_graph_invalid')
        for row in graph.get('mentions', []):
            require(row.get('doc_id') in documents and row.get('entity_name') in entities
                    and type(row.get('count',1)) is int and row.get('count',1) >= 0, 'backup_graph_invalid')
        for row,fields in [(graph['memory'],('created_at',))] + [
                (row, ('ingested_at',) if key == 'documents' else ('created_at','updated_at') if key == 'entities' else ('created_at',))
                for key in ('documents','entities','relations') for row in graph.get(key,[])]:
            for key in fields:
                if key in row:
                    require(type(row[key]) is str, 'backup_graph_invalid')
                    datetime.fromisoformat(row[key])
    except (ValueError,TypeError,KeyError):
        raise ArchiveError('backup_graph_invalid') from None


async def export_snapshot(graph, vectors, storage, memory_id, ontology_reader):
    """Called only under #1419 read-only capture proof by the internal route."""
    require(type(memory_id) is str and VALID_MEMORY_ID.fullmatch(memory_id))
    memory = await graph.get_memory(memory_id)
    vector_data = await vectors.export_collection(memory_id, max_points=100_000, max_bytes=MAX_JSON)
    if memory is None:
        require(not vector_data['points'], 'backup_long_inconsistent')
        return dict(version=1, memory_id=memory_id, bucket=storage._bucket, state='empty',
                    graph=None, vectors=vector_data, texts={}, ontology=None)
    graph_data = await graph.export_memory_data(memory_id, max_records=100_000, max_bytes=MAX_JSON)
    validate_graph_document_references(graph_data, memory_id, storage._bucket)
    _automatic_ontology_state(graph_data['memory'])
    records = _text_records(graph_data, memory_id)
    texts, size = {}, 0
    for document, record in records.items():
        text = await storage.read_extracted_text(memory_id, document, record)
        size += len(text.encode())
        require(size <= MAX_JSON, 'backup_archive_capacity')
        texts[document] = text
    ontology = await ontology_reader(memory_id)
    require(type(ontology) is dict and ontology.get('status') == 'ok', 'backup_ontology_unavailable')
    result = dict(version=1, memory_id=memory_id, bucket=storage._bucket, state='ready',
                  graph=graph_data, vectors=vector_data, texts=texts, ontology=ontology)
    validate_snapshot(result)
    require(len(canonical(result)) <= MAX_JSON, 'backup_archive_capacity')
    return result


def validate_snapshot(snapshot):
    """Validate data ownership/text/ontology, independently of target effects."""
    require(type(snapshot) is dict and set(snapshot) == FIELDS)
    require(type(snapshot['version']) is int and snapshot['version'] == 1)
    memory_id, bucket = snapshot['memory_id'], snapshot['bucket']
    require(type(memory_id) is str and VALID_MEMORY_ID.fullmatch(memory_id))
    require(type(bucket) is str and 1 <= len(bucket) <= 255 and '/' not in bucket)
    vector_data = snapshot['vectors']
    require(type(vector_data) is dict and set(vector_data) == {'identity', 'points'}
            and type(vector_data['identity']) is dict and type(vector_data['points']) is list)
    require(type(snapshot['texts']) is dict and all(type(k) is str and type(v) is str
                                                for k,v in snapshot['texts'].items()))
    if snapshot['state'] == 'empty':
        require(snapshot['graph'] is None and snapshot['ontology'] is None
                and not vector_data['points'] and not snapshot['texts'])
        return
    require(snapshot['state'] == 'ready' and type(snapshot['graph']) is dict)
    graph = snapshot['graph']
    require(type(graph.get('memory')) is dict and graph['memory'].get('id') == memory_id)
    validate_graph_document_references(graph, memory_id, bucket)
    validate_graph_fields(graph, memory_id)
    automatic = _automatic_ontology_state(graph['memory'])
    frozen = chosen_definition(graph['memory'])
    import_temporal_state(graph, memory_id)
    ontology = snapshot['ontology']
    require(type(ontology) is dict and ontology.get('status') == 'ok'
            and ontology.get('kind') in ('named','automatic'), 'backup_ontology_invalid')
    if frozen is not None:
        require(ontology.get('kind') == 'named' and ontology.get('content') == frozen, 'backup_ontology_invalid')
    if automatic and automatic['ontology_yaml'] is not None:
        require(ontology.get('kind') == 'automatic', 'backup_ontology_invalid')
    if ontology.get('state') == 'pending':
        require(ontology.get('kind') == 'automatic' and graph['memory'].get('ontology_setup_mode') == 'automatic' and not ontology.get('content')
                and (automatic is None or automatic['ontology_yaml'] is None))
        require(not any(graph.get(key) for key in ('documents','entities','relations','mentions','occurrences'))
                and not vector_data['points'], 'backup_ontology_invalid')
    else:
        require(ontology.get('state') == 'ready' and type(ontology.get('content')) is str)
        report, _ = _validate_and_parse_ontology(ontology['content'])
        require(report.get('valid') is True, 'backup_ontology_invalid')
        if ontology.get('kind') == 'automatic':
            require(automatic is not None and automatic['ontology_yaml'] is not None, 'backup_ontology_invalid')
        if ontology.get('kind') == 'named':
            require(report.get('name') == graph['memory'].get('ontology'), 'backup_ontology_invalid')
        if automatic and automatic['ontology_yaml'] is not None:
            require(automatic['ontology_yaml'] == ontology['content'], 'backup_ontology_invalid')
    records = _text_records(graph, memory_id)
    require(set(snapshot['texts']) == set(records), 'backup_text_missing')
    for document, record in records.items():
        text = snapshot['texts'][document]
        # The native record validator already checks schema/binding. Keep its
        # exact retained byte hash, not a freshly extracted replacement.
        require(hashlib.sha256(text.encode()).hexdigest() == record['sha256'], 'backup_text_invalid')
    _verify_origins(vector_data['points'], records)
    _verify_annotations(memory_id, [p['payload'] for p in vector_data['points']
        if type(p) is dict and type(p.get('payload')) is dict], snapshot['texts'], _document_filenames(graph))


def rebind_reference(memory_id, uri, source_bucket, target):
    """One archived document reference re-emitted for the destination backend.

    The archive carries either ``s3://<source bucket>/<key>`` (S3 capture) or
    ``hivemind-doc:<key>`` (SQLite capture, #2914); both resolve to a key inside
    ``<memory>/documents/`` only. ``target`` is the destination storage, whose
    ``reference_for`` emits its own form, or an S3 bucket name. An S3 archive
    restored on S3 keeps exactly ``s3://<target bucket>/<key>``. Nothing is fetched.
    """
    from hivemind_storage.references import DocumentReferenceResolver, LOGICAL_DOCUMENT_PREFIX
    require(type(uri) is str and (uri.startswith('s3://'+source_bucket+'/')
                                  or uri.startswith(LOGICAL_DOCUMENT_PREFIX)))
    try:
        key = DocumentReferenceResolver(native_bucket=source_bucket).key(memory_id, uri)
    except ValueError:
        raise ArchiveError('backup_archive_invalid') from None
    return 's3://'+target+'/'+key if isinstance(target, str) else target.reference_for(key)


def target_references(target):
    """The resolver that validates references after rebinding to ``target``."""
    return target if isinstance(target, str) else target.references


def rebound_graph(snapshot, target):
    """Only validated owned document references are rebound; no archive-directed fetch."""
    validate_snapshot(snapshot)
    if snapshot['state'] == 'empty':
        return None
    graph = copy.deepcopy(snapshot['graph'])
    for document in graph.get('documents', []):
        uri = document.get('uri')
        if uri in (None, ''):
            continue  # Legacy metadata-only document (validators.py): no S3 reference.
        document['uri'] = rebind_reference(snapshot['memory_id'], uri, snapshot['bucket'], target)
    # Preserve the exact applied catalogue even for legacy named definitions
    # whose old global library was not part of the space namespace.
    ontology = snapshot['ontology']
    if ontology.get('kind') == 'named' and ontology.get('state') == 'ready':
        graph['memory']['ontology_setup_mode'] = 'named'
        graph['memory']['ontology_setup_yaml'] = ontology['content']
        graph['memory']['ontology_uri'] = None
    chosen_definition(graph['memory'])
    validate_graph_document_references(graph, snapshot['memory_id'], target_references(target))
    return graph


async def preflight_snapshot(snapshot, graph, vectors, storage):
    validate_snapshot(snapshot)
    memory_id = snapshot['memory_id']
    require(await graph.get_memory(memory_id) is None, 'backup_restore_target')
    current = await vectors.export_collection(memory_id, max_points=100_000, max_bytes=MAX_JSON)
    require(not current['points'], 'backup_restore_target')
    await vectors.preflight_import(memory_id, snapshot['vectors']['identity'], snapshot['vectors']['points'])
    return rebound_graph(snapshot, storage)


async def restore_snapshot(snapshot, graph, vectors, storage):
    """Source objects have already been restored/verified under the held cut.

    Caller retains the admitted mutation root; an error after any target effect
    must leave the restore recovery-required. Never publish Core activation here.
    """
    data = await preflight_snapshot(snapshot, graph, vectors, storage)
    if data is None:
        return dict(state='empty', documents=0, vectors=0)
    for document, record in _text_records(data, snapshot['memory_id']).items():
        require(await storage.read_extracted_text(snapshot['memory_id'], document, record)
                == snapshot['texts'][document], 'backup_text_invalid')
    counters = await graph.import_memory_data(data)
    count = await vectors.import_collection(snapshot['memory_id'], snapshot['vectors']['points'],
                                            identity=snapshot['vectors']['identity'])
    require(count == len(snapshot['vectors']['points']), 'backup_restore_incomplete')
    return dict(state='restored', graph=counters, vectors=count)


async def empty_projection_target(graph, vectors):
    """A global restore cut is admissible only on an empty recovery service."""
    from .graph import _DOCUMENT_SCHEMA_MIGRATION_ID, _DOCUMENT_SCHEMA_MIGRATION_VERSION
    async with graph.session() as session:
        result = await session.run(
            "MATCH (n) WHERE NOT coalesce(labels(n) = ['HivemindSchemaMigration'] "
            "AND n.id = $migration_id AND n.version = $migration_version, false) "
            "RETURN 1 AS populated LIMIT 1",
            migration_id=_DOCUMENT_SCHEMA_MIGRATION_ID, migration_version=_DOCUMENT_SCHEMA_MIGRATION_VERSION)
        require(await result.single() is None, 'backup_restore_target')
    state = await vectors.test_connection()
    require(type(state) is dict and state.get('status') == 'ok'
            and type(state.get('collections')) is int and state['collections'] == 0, 'backup_restore_target')


async def empty_memory_target(graph, vectors, memory_id):
    """Native destination cut: Core's B1 registry owns the destination identity,
    so only this memory must be virgin (no node, no stored vector)."""
    require(type(memory_id) is str and VALID_MEMORY_ID.fullmatch(memory_id))
    async with graph.session() as session:
        result = await session.run(
            "MATCH (n) WHERE n.memory_id = $memory_id OR (n:Memory AND n.id = $memory_id) "
            "RETURN 1 AS populated LIMIT 1", memory_id=memory_id)
        require(await result.single() is None, 'backup_restore_target')
    page = await vectors.export_snapshot_page(memory_id)
    require(type(page) is dict and page.get('count') == 0 and not page.get('points'), 'backup_restore_target')
