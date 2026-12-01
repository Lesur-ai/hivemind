"""LONG v2 records: bounded records and a private, disposable validation index.

The index is never protocol truth or a resumable job. It exists only while a
fully owned capture/import validates all references before target effects.
"""
import hashlib
import sqlite3

from hivemind_inference.space_archive import canonical, load_json, require, MAX_JSON
from hivemind_inference.space_archive_files import size, space
from .space_snapshot import validate_snapshot, validate_graph_fields, rebound_graph, rebind_reference
from .backup import _text_records, _verify_origins, _verify_annotations
from .temporal import import_temporal_state, legacy_document_lifecycle
from .validators import validate_graph_document_references

KINDS = ('documents','entities','relations','mentions','occurrences','vectors')
HEADER = {'version','memory_id','bucket','state','memory','ontology','identity'}


def line(kind, value):
    data = canonical(dict(kind=kind, value=value)) + b'\n'
    require(len(data) <= MAX_JSON, 'backup_record_capacity')
    return data


def records(path):
    with path.open('rb') as source:
        while raw := source.readline(MAX_JSON+1):
            require(len(raw) <= MAX_JSON and raw.endswith(b'\n'), 'backup_record_capacity')
            row = load_json(raw)
            require(type(row) is dict and set(row) == {'kind','value'})
            yield row['kind'], row['value']


def skeleton(header):
    memory = header['memory']
    graph = None if memory is None else dict(memory=memory, documents=[], entities=[], relations=[], mentions=[])
    return dict(version=1, memory_id=header['memory_id'], bucket=header['bucket'],
                state=header['state'], graph=graph, ontology=header['ontology'], texts={},
                vectors=dict(identity=header['identity'], points=[]))


async def export_records(path, graph, vectors, storage, memory_id, ontology_reader):
    """The endpoint owns the frozen read root for this entire iteration."""
    memory = await graph.get_memory(memory_id)
    first = await vectors.export_snapshot_page(memory_id)
    iterator = graph.export_memory_records(memory_id) if memory is not None else None
    props = None
    if iterator is not None:
        kind, props = await anext(iterator)
        require(kind == 'memory')
    header = dict(version=2, memory_id=memory_id, bucket=storage._bucket,
                  state='empty' if props is None else 'ready', memory=props,
                  ontology=await ontology_reader(memory_id) if props is not None else None,
                  identity=first['identity'])
    validate_snapshot(skeleton(header))
    counts = {kind:0 for kind in KINDS}
    with path.open('wb') as output:
        output.write(line('header', header))
        if iterator is not None:
            try:
                async for kind, value in iterator:
                    if kind == 'documents':
                        record = _text_records({'documents':[value]}, memory_id).get(value['id'])
                        text = await storage.read_extracted_text(memory_id, value['id'], record) if record else None
                        value = dict(document=value, text=text)
                    space(path.parent, MAX_JSON)
                    output.write(line(kind, value)); counts[kind] += 1
            finally:
                await iterator.aclose()
        page, count, last = first, 0, None
        while True:
            require(page['identity'] == first['identity'] and page['count'] == first['count'], 'backup_long_inconsistent')
            require(props is not None or not page['points'], 'backup_long_inconsistent')
            require(page['points'] or page['next'] is None, 'backup_long_inconsistent')
            for point in page['points']:
                require(count < first['count'], 'backup_long_inconsistent')
                space(path.parent, MAX_JSON)
                output.write(line('vectors', point)); count += 1
            offset = page['next']
            if offset is None: break
            require(offset != last, 'backup_long_inconsistent')
            last = offset
            page = await vectors.export_snapshot_page(memory_id, offset)
        require(count == first['count'], 'backup_long_inconsistent')
        counts['vectors'] = count
        output.write(line('end', counts))


class LongIndex:
    def __init__(self, path, workspace):
        self.path = path
        self.database = workspace.new()
        self.db = sqlite3.connect(self.database, check_same_thread=False)
        self.db.execute('PRAGMA cache_size=-2048')
        self.db.execute('PRAGMA journal_mode=OFF')
        self.db.execute('CREATE TABLE records(kind TEXT, id TEXT, value BLOB, PRIMARY KEY(kind,id))')
        self.header = None

    def close(self):
        self.db.close()

    def get(self, kind, identifier):
        row = self.db.execute('SELECT value FROM records WHERE kind=? AND id=?', (kind,str(identifier))).fetchone()
        require(row is not None, 'backup_graph_reference_invalid')
        return load_json(bytes(row[0]))

    def values(self, kind):
        cursor = self.db.execute('SELECT value FROM records WHERE kind=? ORDER BY rowid', (kind,))
        for row in cursor:
            yield load_json(bytes(row[0]))

    def _insert(self, kind, identifier, value):
        data = canonical(value)
        space(self.path.parent, len(data)*2+4096)
        try:
            self.db.execute('INSERT INTO records VALUES (?,?,?)', (kind,str(identifier),data))
        except sqlite3.IntegrityError:
            require(False, 'backup_graph_duplicate')

    def validate(self, *, expected_memory):
        iterator = records(self.path)
        kind, header = next(iterator)
        require(kind == 'header' and type(header) is dict and set(header) == HEADER)
        require(type(header['version']) is int and header['version'] == 2 and header['memory_id'] == expected_memory)
        validate_snapshot(skeleton(header)); self.header = header
        memory, sid = header['memory'], header['memory_id']
        counts = {kind:0 for kind in KINDS}; position = -1; ended = False
        for kind, value in iterator:
            require(not ended)
            if kind == 'end':
                require(type(value) is dict and value == counts and all(type(n) is int for n in value.values()))
                ended = True; continue
            require(memory is not None and kind in KINDS and type(value) is dict)
            index = KINDS.index(kind); require(index >= position); position = index
            # A pending automatic ontology cannot smuggle populated LONG.
            require(header['ontology'].get('state') != 'pending', 'backup_ontology_invalid')
            if kind == 'documents':
                require(set(value) == {'document','text'} and type(value['document']) is dict)
                doc, text = value['document'], value['text']
                graph = dict(memory=memory, documents=[doc], entities=[], relations=[], mentions=[])
                validate_graph_document_references(graph, sid, header['bucket']); validate_graph_fields(graph, sid)
                record = _text_records(graph, sid).get(doc['id'])
                require((record is None and text is None) or (type(text) is str and
                    hashlib.sha256(text.encode()).hexdigest() == record['sha256']), 'backup_text_invalid')
                graph.update(temporal_schema_version=1, occurrences=[])
                import_temporal_state(graph, sid)
                identifier = doc['id']
            elif kind == 'entities':
                validate_graph_fields(dict(memory=memory, entities=[value]), sid)
                for doc in value.get('source_docs', []): self.get('documents', doc)
                identifier = value['name']
            elif kind == 'relations':
                entities = [self.get('entities', value['from_name'])]
                if value['to_name'] != value['from_name']: entities.append(self.get('entities', value['to_name']))
                validate_graph_fields(dict(memory=memory, entities=entities, relations=[value]), sid)
                if value.get('source_doc') is not None: self.get('documents', value['source_doc'])
                identifier = counts[kind]
            elif kind == 'mentions':
                doc = self.get('documents', value['doc_id'])['document']
                ent = self.get('entities', value['entity_name'])
                validate_graph_fields(dict(memory=memory, documents=[doc], entities=[ent], mentions=[value]), sid)
                identifier = canonical([value['doc_id'], value['entity_name']]).decode()
            elif kind == 'occurrences':
                doc = self.get('documents', value['source_ref']['doc_id'])['document']
                import_temporal_state(dict(documents=[doc], temporal_schema_version=1, occurrences=[value]), sid)
                identifier = value['occurrence_id']
            else:
                # Identity and concrete vector shape are checked by VectorStore
                # preflight below; retained text/annotation linkage is checked now.
                payload = value.get('payload'); require(type(payload) is dict)
                document = self.get('documents', payload['doc_id'])
                doc, text = document['document'], document['text']
                graph = {'documents':[doc]}
                _verify_origins([value], _text_records(graph, sid))
                _verify_annotations(sid, [payload], {doc['id']:text} if text is not None else {}, {doc['id']:doc['filename']})
                identifier = canonical(value['id'].lower() if type(value['id']) is str else value['id']).decode()
            self._insert(kind, identifier, value); counts[kind] += 1
        require(ended)
        self.db.commit()
        return header

    async def preflight(self, graph, vectors):
        sid = self.header['memory_id']
        require(await graph.get_memory(sid) is None, 'backup_restore_target')
        page = await vectors.export_snapshot_page(sid)
        require(page['count'] == 0, 'backup_restore_target')
        await vectors.preflight_import(sid, self.header['identity'], [])
        for batch in self.batches('vectors'):
            await vectors.preflight_import(sid, self.header['identity'], batch)

    def batches(self, kind):
        batch, total = [], 0
        for value in self.values(kind):
            length = len(canonical(value))
            if batch and (len(batch) >= 100 or total+length > 8*1024*1024):
                yield batch; batch, total = [], 0
            batch.append(value); total += length
        if batch: yield batch

    async def restore(self, graph, vectors, storage):
        sid = self.header['memory_id']
        if self.header['state'] == 'empty': return dict(state='empty', documents=0, vectors=0)
        rebound = rebound_graph(skeleton(self.header), storage)
        await graph._import_memory_page(rebound, create=True)
        counters = {kind:0 for kind in KINDS}
        for kind in KINDS:
            if kind == 'vectors':
                counters[kind] = await vectors.restore_snapshot_pages(sid, self.header['identity'], self.batches(kind))
                continue
            for value in self.values(kind):
                data = dict(memory=rebound['memory'])
                temporal = lifecycle = None
                if kind == 'documents':
                    doc, text = dict(value['document']), value['text']
                    if text is not None:
                        record = _text_records({'documents':[doc]}, sid)[doc['id']]
                        require(await storage.read_extracted_text(sid, doc['id'], record) == text, 'backup_text_invalid')
                    if doc.get('uri') not in (None, ''):  # legacy metadata-only document
                        doc['uri'] = rebind_reference(sid, doc['uri'], self.header['bucket'], storage)
                    data.update(documents=[doc], temporal_schema_version=1, occurrences=[])
                    temporal = import_temporal_state(data, sid)
                elif kind == 'occurrences':
                    doc = self.get('documents', value['source_ref']['doc_id'])['document']
                    temporal = import_temporal_state(dict(documents=[doc], temporal_schema_version=1, occurrences=[value]), sid)
                    temporal = (temporal[0], [])
                else: data[kind] = [value]
                await graph._import_memory_page(data, temporal=temporal, lifecycle=lifecycle)
                counters[kind] += 1
        return dict(state='restored', **counters)
