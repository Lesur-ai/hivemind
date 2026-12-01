"""The one closed MID-capture operation carried by the existing Core bridge."""
import base64
import hashlib
import re

FIELDS = {'kind', 'space_id', 'preimage_id', 'capture_sha256', 'memory_id'}
TOOLS = frozenset({'memory_list', 'memory_create', 'memory_embedding_status', 'ontology_get', 'document_get',
                   'document_list', 'ingest_job_list', 'ingest_job_status', 'memory_ingest_batch_async'})


def validate_reference(value):
    if (type(value) is not dict or set(value) != FIELDS or value.get('kind') != 'mid_capture'
            or type(value['space_id']) is not str or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', value['space_id'])
            or type(value['preimage_id']) is not str
            or not re.fullmatch(re.escape(value['space_id']) + r'/\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-[a-f0-9]{32}', value['preimage_id'])
            or type(value['capture_sha256']) is not str or not re.fullmatch('[a-f0-9]{64}', value['capture_sha256'])
            or type(value['memory_id']) is not str or not 1 <= len(value['memory_id']) <= 64):
        raise ValueError
    return value


def permitted(auth, params):
    """Compare requests to Core's verified corpus; no independent Graph authority."""
    try:
        name, args = params['name'], params.get('arguments') or {}
        proof = auth['capture']
        primary, archive = proof['memory_ids']
        if name not in TOOLS or type(args) is not dict:
            return False
        if name == 'memory_list':
            return not args
        if name == 'memory_create':
            return args == proof['creations'].get(args.get('memory_id'))
        if name == 'ingest_job_status':
            return args.get('expected_memory_id') == archive
        memory = args.get('memory_id')
        if name == 'ontology_get':
            return memory in (primary, archive) and not args.get('name')
        if memory != archive:
            return False
        if name in ('document_list', 'ingest_job_list', 'memory_embedding_status'):
            return True  # Existing memory and capture-owner filters apply.
        expected = {doc['source_path']: doc for doc in proof['documents']}
        if name == 'document_get':
            return (args.get('source_path') in expected and not args.get('include_content')
                    and not args.get('document_id'))
        if args.get('replace_existing', False) is not False or args.get('ontology') not in (None, 'auto'):
            return False
        documents = args.get('documents')
        if type(documents) is not list or not documents or any(type(doc) is not dict for doc in documents):
            return False
        paths = [doc.get('source_path') for doc in documents]
        if len(set(paths)) != len(paths) or not set(paths) <= expected.keys():
            return False
        if args.get('ontology') == 'auto' and paths != list(expected):
            return False  # Bootstrap always uses the same complete ordered corpus.
        for doc in documents:
            before = expected[doc['source_path']]
            raw = base64.b64decode(doc['content_base64'], validate=True)
            if (len(raw) != before['size_bytes'] or hashlib.sha256(raw).hexdigest() != before['sha256']
                    or any(doc.get(key) != before[key] for key in ('filename', 'sha256', 'metadata'))
                    or doc.get('source_modified_at') is not None
                    or set(doc) - {'filename', 'source_path', 'sha256', 'metadata', 'content_base64', 'source_modified_at'}):
                return False
        return True
    except (KeyError, TypeError, ValueError):
        return False
