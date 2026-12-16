"""Explicit operating bounds, read from their owning version constants.

This inventory deliberately excludes test/certification budgets, format
versions, crypto algorithm widths, and protocol identifiers. It is not a scan
of arbitrary numbers or of installation documents.
"""
from hivemind_inference.operator_config import constant_rows


CORE_LIMITS = {
    'live_mem.core.consolidator': {
        '_REWRITE_MIN_RATIO': ('Minimum retained rewrite ratio', 'ratio', 'advisory'),
        '_REWRITE_MIN_ABSOLUTE_BYTES': ('Rewrite ratio evaluation floor', 'bytes', 'trigger'),
        '_COMPACTION_TARGET_PERCENT': ('Compaction target', '% of file threshold', 'advisory'),
        '_DEDUP_MERGE_VISIBLE_BODY_TOKENS': ('Dedup visible body budget', 'tokens', 'hard_limit'),
        '_S3_OBJECT_KEY_MAX_UTF8_BYTES': ('Object key ceiling', 'UTF-8 bytes', 'hard_limit'),
        '_NORMAL_JSON_FENCE_PREFIX_MAX_CHARS': ('Model JSON fence prefix', 'characters', 'hard_limit'),
    },
    'live_mem.core.auth_authorship': {
        'MAX_SOURCES': ('Native provenance per proof', 'sources/proof', 'hard_limit'),
        'MAX_SOURCE_BYTES': ('Native provenance source', 'bytes/source', 'hard_limit'),
    },
    'live_mem.core.consolidation_journal': {
        'RECORD_BYTES': ('Journal record', 'bytes/record', 'hard_limit'),
        'OUTPUT_BYTES': ('Journal output', 'bytes/response', 'hard_limit'),
        'PENDING_LIMIT': ('Pending journal records', 'records', 'capacity'),
        'SCAN_LIMIT': ('Journal scan page', 'records/page', 'batch'),
        'SCAN_BYTES': ('Journal scan bytes', 'bytes/page', 'hard_limit'),
    },
    'live_mem.core.auth_mid': {'LIMIT': ('Native MID object', 'bytes/object', 'hard_limit')},
    'live_mem.core.auth_short': {'MAX_SHORT_PATHS': ('Native SHORT paths', 'paths', 'capacity')},
    'live_mem.core.short_capacity': {'MAX_NOTE_BYTES': ('Native SHORT note (one MID object; no backlog limit)', 'bytes/note', 'hard_limit')},
    'live_mem.core.auth_runtime': {'MAX_AUTHENTICATION_TASKS': ('Authentication tasks', 'tasks', 'capacity')},
    'live_mem.core.auth_oidc_flows': {
        'MAX_FLOWS': ('OIDC flows', 'flows', 'capacity'),
        'MAX_BEGIN_TASKS': ('Login start tasks', 'tasks', 'capacity'),
    },
    'live_mem.core.auth_oauth': {
        'CONSENT_AUTHENTICATION_SECONDS': ('OAuth consent authentication age', 'seconds', 'expiry'),
    },
    'live_mem.core.auth_oauth_values': {'MAX_CIMD_BYTES': ('OAuth client document', 'bytes', 'hard_limit')},
    'live_mem.core.auth_personal_backup': {
        'MAX_BACKUP_BYTES': ('Personal backup', 'bytes', 'hard_limit'),
        'MAX_BACKUP_OBJECTS': ('Personal backup objects', 'objects', 'capacity'),
        'MAX_PERSONAL_BACKUPS': ('Personal backups', 'backups', 'retention'),
        'MAX_BACKUP_INVENTORY': ('Personal backup inventory', 'entries', 'capacity'),
    },
    'live_mem.core.mid_archive_projection': {'_RETRY_TIMEOUT_SECONDS': ('MID archive manual retry deadline', 'seconds', 'timeout')},
    'live_mem.core.mid_archive': {
        'RETRY_CEILING_SECONDS': ('MID archive retry delay ceiling', 'seconds', 'retry'),
        'PAID_RETRY_CEILING_SECONDS': ('MID archive retry delay ceiling after a paid inference failure', 'seconds', 'retry'),
    },
    'live_mem.core.graph_bridge': {
        '_GRAPH_VIEW_MAX_NODES': ('Graph view nodes', 'nodes/response', 'capacity'),
        '_GRAPH_VIEW_MAX_EDGES': ('Graph view edges', 'edges/response', 'capacity'),
        '_REINDEX_MAX_SOURCE_DOCUMENTS': ('Reindex document inventory', 'documents', 'capacity'),
        '_REINDEX_MAX_SOURCE_CHUNKS': ('Reindex chunk inventory', 'chunks', 'capacity'),
        '_REINDEX_CLIENT_TIMEOUT_SECONDS': ('Reindex client deadline', 'seconds', 'timeout'),
    },
    'hivemind_inference.profiles': {'MAX_CHAT_GENERATION_TOKENS': ('Supported generation ceiling', 'tokens/call', 'hard_limit')},
    'hivemind_inference.retry': {
        'MAX_ATTEMPTS': ('Inference request attempts', 'attempts', 'retry'),
        'MAX_RETRY_AFTER_SECONDS': ('Inference Retry-After ceiling', 'seconds', 'timeout'),
    },
    'live_mem.mesh.config': {'MESH_INVITATION_TTL_SECONDS': ('Mesh invitation lifetime', 'seconds', 'expiry')},
    'live_mem.mesh.transport': {
        'BOOTSTRAP_CHUNK_MAX_BYTES': ('Mesh bootstrap frame', 'bytes/frame', 'hard_limit'),
        'RESPONSE_HEADER_MAX_FIELDS': ('Mesh response headers', 'fields', 'capacity'),
        'RESPONSE_HEADER_MAX_WIRE_BYTES': ('Mesh response header envelope', 'bytes', 'hard_limit'),
        'HEADER_NAME_MAX_BYTES': ('Mesh header name', 'bytes/name', 'hard_limit'),
        'HEADER_VALUE_MAX_BYTES': ('Mesh header value', 'bytes/value', 'hard_limit'),
        'REQUEST_HEADER_MAX_FIELDS': ('Mesh request headers', 'fields', 'capacity'),
        'REQUEST_HEADER_MAX_WIRE_BYTES': ('Mesh request header envelope', 'bytes', 'hard_limit'),
    },
}


def fixed_rows(service):
    return constant_rows(CORE_LIMITS, service)
