"""Closed Graph tool classification for installed online maintenance (#1419)."""
from functools import wraps
import inspect

from hivemind_inference.maintenance import MaintenanceError
from hivemind_inference.selective_maintenance import operation

READ_TOOLS = frozenset({
    'memory_list', 'memory_stats', 'memory_embedding_status', 'ingest_job_status', 'ingest_job_list',
    'memory_search', 'question_answer', 'memory_query', 'memory_get_context',
    'admin_list_tokens', 'memory_graph', 'document_list', 'document_get',
    'ontology_list', 'ontology_validate', 'ontology_get', 'ontology_export',
    'storage_check', 'system_about', 'system_health', 'system_whoami',
    'backup_list', 'backup_download',
})
MUTATION_TOOLS = frozenset({
    'memory_create', 'memory_update', 'memory_delete', 'memory_reindex', 'memory_ontology_set',
    'memory_ingest', 'memory_ingest_async', 'memory_ingest_batch_async',
    'ingest_job_cancel', 'admin_create_token', 'admin_revoke_token', 'admin_update_token',
    'document_delete', 'ontology_import', 'ontology_update', 'ontology_delete',
    'storage_cleanup', 'backup_create', 'backup_restore', 'backup_delete',
    'backup_restore_archive',
})


def install(mcp):
    tools = mcp._tool_manager._tools
    if set(tools) != READ_TOOLS | MUTATION_TOOLS or READ_TOOLS & MUTATION_TOOLS:
        raise RuntimeError('maintenance_graph_tool_unclassified')
    for name, tool in tools.items():
        handler = tool.fn
        if getattr(handler, '__selective_admission__', False):
            continue
        signature = inspect.signature(handler)
        kind = 'read' if name in READ_TOOLS else 'mutation'
        @wraps(handler)
        async def guarded(*args, __handler=handler, __signature=signature, __kind=kind, **kwargs):
            bound = __signature.bind(*args, **kwargs)
            scope = bound.arguments.get('memory_id')
            if not scope and type(bound.arguments.get('backup_id')) is str:
                scope = bound.arguments['backup_id'].split('/', 1)[0]
            try:
                async with operation('graph', scope or '*', __kind):
                    return await __handler(*args, **kwargs)
            except MaintenanceError as error:
                return {'status': 'error', 'code': str(error),
                        'message': 'Maintenance admission refused; inspect the current operation.'}
        guarded.__selective_admission__ = True
        tool.fn = guarded
