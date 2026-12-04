"""#1390 local modification: internal operator diagnostic, never a public read."""
from hivemind_inference.operator_config import field_rows, profile_rows, prepare_changes, spec, constant_rows


LONG_LIMITS = {
    f'{__package__}.core.validators': {'MAX_INGEST_SIZE_BYTES': ('Ingestion envelope', 'bytes', 'hard_limit')},
    f'{__package__}.core.chunk_render': {
        'RECORDS_PER_RESPONSE': ('Chunk response records', 'records/response', 'capacity'),
        'BYTES_PER_RESPONSE': ('Chunk response bytes', 'bytes/response', 'hard_limit'),
    },
    f'{__package__}.core.chunk_annotation': {
        'CONTEXT_LIMIT': ('Chunk context', 'characters', 'hard_limit'),
    },
    f'{__package__}.core.temporal': {
        'OCCURRENCES_PER_RELATION': ('Temporal occurrences per relation', 'occurrences/relation', 'capacity'),
        'OCCURRENCES_PER_RESPONSE': ('Temporal occurrences per response', 'occurrences/response', 'capacity'),
        'OCCURRENCE_BYTES_PER_RESPONSE': ('Temporal response', 'bytes/response', 'hard_limit'),
        'LEGACY_SOURCE_BYTES': ('Legacy temporal source read', 'bytes', 'hard_limit'),
        'LEGACY_TEXT_CODEPOINTS': ('Legacy temporal source text', 'characters', 'hard_limit'),
        'LEGACY_SECONDS': ('Legacy temporal resolution', 'seconds', 'timeout'),
    },
    f'{__package__}.core.embedder': {'EMBEDDING_TIMEOUT_SECONDS': ('Embedding deadline', 'seconds/call', 'timeout')},
    f'{__package__}.core.graph': {
        'REINDEX_OCCURRENCE_PAGE': ('Occurrence reindex page', 'occurrences/page', 'batch'),
        'MAX_REINDEX_OCCURRENCES_PER_DOCUMENT': ('Reindexed occurrences', 'occurrences/document', 'capacity'),
        '_DOCUMENT_SOURCE_NORMALIZATION_BATCH_SIZE': ('Source normalization batch', 'documents/batch', 'batch'),
    },
    f'{__package__}.core.reindex': {
        '_EMBED_BATCH_SIZE': ('Embedding reindex batch', 'chunks/call', 'batch'),
        '_MAX_REINDEX_CHUNKS': ('Embedding reindex ceiling', 'chunks', 'capacity'),
    },
    f'{__package__}.core.maintenance': {
        'MAX_REINDEX_SOURCE_DOCUMENTS': ('Reindex source inventory', 'documents', 'capacity'),
        'MAX_REINDEX_SOURCE_TOTAL_BYTES': ('Reindex source bytes', 'bytes', 'hard_limit'),
    },
    f'{__package__}.core.backup': {
        'MAX_ARCHIVE_SIZE_BYTES': ('Compressed archive', 'bytes', 'hard_limit'),
        'MAX_ARCHIVE_EXPANDED_SIZE_BYTES': ('Expanded archive', 'bytes', 'hard_limit'),
        'MAX_ARCHIVE_MEMBER_SIZE_BYTES': ('Archive member', 'bytes/member', 'hard_limit'),
        'MAX_ARCHIVE_MEMBERS': ('Archive members', 'members', 'capacity'),
        'MAX_ARCHIVE_METADATA_SIZE_BYTES': ('Archive metadata', 'bytes', 'hard_limit'),
        'MAX_ARCHIVE_MANIFEST_SIZE_BYTES': ('Archive manifest', 'bytes', 'hard_limit'),
        'MAX_ARCHIVE_JSON_SIZE_BYTES': ('Archive JSON', 'bytes', 'hard_limit'),
    },
    f'{__package__}.core.ontology_validator': {
        'MAX_ONTOLOGY_BYTES': ('Ontology document', 'bytes', 'hard_limit'),
        'MAX_TOTAL_YAML_NODES': ('Ontology YAML nodes', 'nodes', 'capacity'),
        'MAX_ENTITY_TYPES': ('Entity types', 'types', 'capacity'),
        'MAX_RELATION_TYPES': ('Relation types', 'types', 'capacity'),
        'MAX_EXAMPLES_PER_TYPE': ('Examples per type', 'examples/type', 'capacity'),
        'MAX_EXAMPLE_STR_LEN': ('Example length', 'characters', 'hard_limit'),
        'MAX_NAME_LEN': ('Ontology name', 'characters', 'hard_limit'),
        'MAX_VERSION_LEN': ('Ontology version label', 'characters', 'hard_limit'),
        'MAX_DESC_LEN': ('Ontology description', 'characters', 'hard_limit'),
        'MAX_CONTEXT_LEN': ('Ontology context', 'characters', 'hard_limit'),
        'MAX_TYPE_DESC_LEN': ('Type description', 'characters', 'hard_limit'),
        'MAX_SPECIAL_INSTRUCTIONS_LEN': ('Ontology instructions', 'characters', 'hard_limit'),
    },
    f'{__package__}.core.vector_store': {'MAX_QDRANT_COLLECTION_NAME_LENGTH': ('Vector collection name', 'characters', 'hard_limit')},
}


LONG_FIELDS = {
    'graph_storage_backend': spec('Document backend', 'Storage', 'Startup selection; changing it requires an explicit data transition.', editable=False),
    'graph_sqlite_path': spec('Local document database', 'Storage', 'Graph-owned private file, separate from Core; startup-only.', editable=False),
    'graph_sqlite_deployment_id': spec('Local document deployment identity', 'Storage', 'Immutable ownership binding of the Graph document database.', editable=False),
    'graph_sqlite_create': spec('Fresh local initialization', 'Storage', 'Explicit initial creation only; not a recovery fallback.', kind='switch', editable=False),
    'graph_sqlite_busy_timeout_ms': spec('Local document lock wait', 'Storage', 'Bounded lock-wait budget.', unit='milliseconds', kind='timeout', editable=False),
    'graph_legacy_s3_buckets': spec('Legacy document bucket names', 'Storage', 'Reference-mapping names for migrated data; never fetched.', editable=False),
    's3_endpoint_url': spec('S3 endpoint', 'Storage', 'Document storage origin only.', origin_only=True),
    's3_access_key_id': spec('S3 access credential', 'Storage', 'Configured presence only.', secret=True),
    's3_secret_access_key': spec('S3 secret credential', 'Storage', 'Configured presence only.', secret=True),
    's3_bucket_name': spec('S3 bucket', 'Storage', 'Document bucket; changing it does not migrate data.'),
    's3_region_name': spec('S3 region', 'Storage', 'Document storage region.'),
    'hivemind_tokens_s3_key': spec('Token authority object', 'Security', 'Core-owned authoritative registry.'),
    'hivemind_auth_core_url': spec('Core authority origin', 'Security', 'Native rendezvous origin only.', origin_only=True),
    'hivemind_auth_deployment_id': spec('Deployment identity', 'Security', 'Native deployment binding.'),
    'hivemind_auth_transport_token': spec('Core transport credential', 'Security', 'Configured presence only.', secret=True),
    'hivemind_auth_env_file': spec('Core binding file', 'Security', 'Installer-written binding on the Core volume, mounted read-only; contents are never exposed.', editable=False),
    'graph_auth_mode': spec('Authentication mode', 'Security', 'Declared at startup: native requires the Core binding; legacy is the unsupported 1.6 opt-in.', editable=False),
    'storage_backend': spec('Object backend', 'Storage', 'Same startup selection as Core; sqlite reads Core authority through its machine listener.', editable=False),
    'hivemind_core_internal_url': spec('Core machine origin', 'Security', 'Unpublished Core authority listener used with sqlite.', origin_only=True, editable=False),
    'llmaas_api_url': spec('Legacy endpoint field', 'Inference', 'Compatibility only; resolved profile is authoritative.', state='inactive', origin_only=True),
    'llmaas_api_key': spec('Legacy credential field', 'Inference', 'Compatibility only.', state='inactive', secret=True),
    'llmaas_model': spec('Legacy model field', 'Inference', 'Compatibility only.', state='inactive'),
    'llmaas_max_tokens': spec('Legacy output field', 'Inference', 'Compatibility only.', state='inactive'),
    'llmaas_temperature': spec('Legacy temperature field', 'Inference', 'Compatibility only.', state='inactive'),
    'llmaas_embedding_model': spec('Legacy embedding field', 'Inference', 'Compatibility only.', state='inactive'),
    'llmaas_embedding_dimensions': spec('Legacy dimensions field', 'Inference', 'Compatibility only.', state='inactive'),
    'extraction_max_text_length': spec('Extraction input ceiling', 'LONG', 'Maximum text admitted for extraction.', unit='characters', kind='hard_limit'),
    'extraction_chunk_size': spec('Extraction batch', 'LONG', 'Text per extraction model request.', unit='characters/call', kind='batch'),
    'documentary_observations': spec('Documentary observations', 'LONG', 'Extract cited observations on new documentary imports.', kind='switch'),
    'temporal_occurrence_extraction': spec('Temporal extraction', 'LONG', 'Experimental temporal occurrence extraction.', kind='switch'),
    'qdrant_url': spec('Qdrant origin', 'Storage', 'Deployment-owned endpoint; canonical Compose pins this key. This generator does not edit it.', origin_only=True, editable=False),
    'qdrant_collection_prefix': spec('Collection prefix', 'Storage', 'Prefix of vector collection names.'),
    'chunk_size': spec('Semantic chunk target', 'LONG', 'Target semantic chunk size.', unit='tokens', kind='advisory'),
    'chunk_overlap': spec('Chunk overlap', 'LONG', 'Overlap between adjacent chunks.', unit='tokens', kind='batch'),
    'rag_score_threshold': spec('RAG score filter', 'LONG', 'Optional model-dependent relevance filter; unset means no cutoff.', kind='trigger'),
    'rag_chunk_limit': spec('RAG results', 'LONG', 'Maximum vector chunks returned.', unit='chunks', kind='capacity'),
    'neo4j_uri': spec('Neo4j origin', 'Storage', 'Deployment-owned endpoint; canonical Compose pins this key. This generator does not edit it.', origin_only=True, editable=False),
    'neo4j_user': spec('Neo4j user', 'Storage', 'Database account name.'),
    'neo4j_password': spec('Neo4j credential', 'Storage', 'Configured presence only.', secret=True),
    'neo4j_database': spec('Neo4j database', 'Storage', 'Graph database name.'),
    'mcp_server_port': spec('Launcher port setting', 'Server', 'Launcher-owned: CLI overrides this Settings field (the image passes --port 8002). Actual HTTP port is observed separately.', editable=False, state='not_observed'),
    'mcp_server_host': spec('Launcher address setting', 'Server', 'Launcher-owned: CLI may override this Settings field. The local HTTP connection address is observed separately.', editable=False, state='not_observed'),
    'mcp_server_debug': spec('Launcher debug setting', 'Server', 'Launcher-owned: CLI may override this Settings field. Actual middleware diagnostics are observed separately.', kind='switch', editable=False, state='not_observed'),
    'mcp_server_name': spec('Service name', 'Server', 'Deployment-owned identity; canonical Compose pins this key. This generator does not edit it.', editable=False),
    'mcp_request_max_bytes': spec('MCP body ceiling', 'Server', 'LONG raw application envelope.', unit='bytes', kind='hard_limit'),
    'admin_bootstrap_key': spec('Bootstrap credential', 'Security', 'Configured presence only.', secret=True),
    'proxy_url': spec('External proxy origin', 'Server', 'External egress only; credentials and path withheld.', origin_only=True),
    's3_backup_prefix': spec('Backup prefix', 'Storage', 'Document backup object prefix.'),
    'backup_retention_count': spec('Backup retention', 'Storage', 'Per-memory archives; 0 is unlimited.', unit='archives/memory', kind='retention'),
    'max_document_size_mb': spec('Document ceiling', 'LONG', 'Decoded document size ceiling.', unit='MiB/document', kind='hard_limit'),
    'extraction_timeout_seconds': spec('Extraction timeout', 'LONG', 'Deadline for one extraction model call.', unit='seconds/call', kind='timeout'),
    's3_upload_timeout_seconds': spec('S3 upload timeout', 'Storage', 'Upload request deadline.', unit='seconds', kind='timeout'),
    'neo4j_query_timeout_seconds': spec('Neo4j query timeout', 'Storage', 'Query deadline.', unit='seconds', kind='timeout'),
    'ingest_max_history': spec('Ingestion history', 'LONG', 'Finished job history in process memory.', unit='jobs', kind='capacity'),
    'ingest_max_queued_per_memory': spec('Ingestion queue', 'LONG', 'Queued jobs per memory.', unit='jobs/memory', kind='capacity'),
    'ingest_max_queued_bytes': spec('Queued decoded input', 'LONG', 'Global decoded bytes queued before refusal.', unit='bytes', kind='capacity'),
}


def snapshot(settings, inference, changes=None, *, ingress=None):
    entries = field_rows(settings, LONG_FIELDS, 'long')
    profiles = profile_rows(inference, 'long')
    keys = {row['key'] for row in profiles}
    result = dict(status='ok', service='long',
        entries=[row for row in entries if row['key'] not in keys] + profiles
            + constant_rows(LONG_LIMITS, 'long') + process_flag_rows() + ingress_rows(ingress))
    for row in result['entries']:
        if row['key'] in ('MCP_SERVER_PORT', 'MCP_SERVER_HOST', 'MCP_SERVER_DEBUG'):
            row['source'] = 'launcher'
    if changes is not None:
        result['draft'] = prepare_changes(settings, LONG_FIELDS, inference, changes)
    return result


def ingress_rows(ingress):
    ingress = ingress or {}
    server = ingress.get('server')
    valid = isinstance(server, (tuple, list)) and len(server) == 2
    host = server[0] if valid and type(server[0]) is str else None
    port = server[1] if valid and type(server[1]) is int else None
    debug = ingress.get('debug') if type(ingress.get('debug')) is bool else None
    rows = []
    for key, label, value, source in (
        ('long.http.host', 'Local HTTP address', host, 'asgi_server'),
        ('long.http.port', 'Local HTTP port', port, 'asgi_server'),
        ('long.middleware.debug', 'Middleware diagnostics', debug, 'auth_middleware'),
    ):
        rows.append(dict(spec(label, 'Server', 'Observed owning HTTP consumer for this request; not a public ingress or an exportable .env assignment.',
            editable=False, kind='switch' if key.endswith('debug') else 'setting'),
            key=key, service='long', source=source, scope='request',
            state='active' if value is not None else 'not_observed', value=value,
            default=None, default_known=False, value_type=type(value).__name__))
    return rows


def process_flag_rows():
    import os
    from .auth.s3_token_validator import get_s3_token_validator
    from .core import storage
    rows = []
    for key, label, value, source, default, kind in (
        ('LOCALHOST_AUTH_BYPASS', 'Localhost authentication bypass', os.getenv('LOCALHOST_AUTH_BYPASS', 'false').lower() == 'true', 'request_environment', False, 'switch'),
        ('S3_SIGNATURE_MODE', 'Token registry S3 signature mode', get_s3_token_validator().signature_mode, 'token_validator', 'dual', 'setting'),
        ('long.storage.signature_mode', 'Document S3 signature mode', storage._storage_service.signature_mode if storage._storage_service else None, 'storage_client', None, 'setting'),
    ):
        rows.append(dict(spec(label, 'Security' if kind == 'switch' else 'Storage',
            'Actual owning consumer; read-only diagnostic. An uninitialized storage client is not observed.', kind=kind, editable=False),
            key=key, service='long', source=source, scope='instance', state='active' if value is not None else 'not_observed',
            value=value, default=default, default_known=default is not None, value_type=type(value).__name__))
    return rows


async def internal_authorized(settings, token, *, reader=None, validator=None):
    """Prove the existing reserved transport; no cookie, bootstrap or admin bypass."""
    from .auth.native_reader import configured
    if not token:
        return False
    if configured(settings):
        if reader is None:
            return False
        await reader.check(None, _startup=True, transport=token)
        return True
    if reader is not None and not getattr(reader, 'local', False):
        await reader.legacy_ready()
    # #1433: locally, validate_token below observes Core with this exact bearer.
    if validator is None:
        return False
    info = await validator.validate_token(token, internal_only=True)
    return bool(info and info.client_name == 'internal-long'
        and set(info.permissions) == {'read', 'write'} and not info.memory_ids)


async def diagnostic(middleware, scope, receive, send):
    """One bounded internal read/preview, handled before normal MCP bypasses."""
    import json
    from .auth.native_reader import BRIDGE_HEADER, get_native_reader
    from .auth.s3_token_validator import get_s3_token_validator
    from .core.inference_runtime import get_inference_runtime
    from starlette.requests import Request
    from starlette.responses import JSONResponse
    from hivemind_inference.operator_config import DraftRefused
    try:
        token, source = middleware._extract_token_with_source(scope)
        headers = dict(scope.get('headers', []))
        if (source != 'header' or BRIDGE_HEADER in headers
                or scope['method'] not in ('GET', 'POST')
                or not await internal_authorized(middleware._settings, token,
                    reader=get_native_reader(), validator=get_s3_token_validator())):
            return await middleware._send_error(send, 403, 'configuration_refused')
        changes = None
        if scope['method'] == 'POST':
            # The declared body guard also bounds the private preview route.
            body = bytearray()
            async for chunk in Request(scope, receive).stream():
                body.extend(chunk)
                if len(body) > middleware._settings.mcp_request_max_bytes:
                    raise DraftRefused('request_too_large')
            changes = json.loads(body)
            if type(changes) is not dict:
                raise DraftRefused('invalid_changes')
        result = snapshot(middleware._settings, get_inference_runtime().config, changes,
            ingress={'server': scope.get('server'), 'debug': middleware.debug})
        # A callback may have revoked the transport while the body was read.
        if not await internal_authorized(middleware._settings, token,
                reader=get_native_reader(), validator=get_s3_token_validator()):
            return await middleware._send_error(send, 403, 'configuration_refused')
        response = JSONResponse(result, headers={'Cache-Control': 'no-store'})
        return await response(scope, receive, send)
    except Exception:
        # Never echo token, settings, JSON input, URL or exception text.
        return await middleware._send_error(send, 400, 'configuration_refused')
