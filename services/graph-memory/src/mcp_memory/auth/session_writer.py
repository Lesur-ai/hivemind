"""#1613: operation-bound human authority carried only by Core's transport.

These bindings contain identifiers, never a browser cookie or an agent token.
Core owns their current authorization and the existing remote commit protocol.
"""

OPERATIONS = {
    'operator_archive_health': frozenset({'memory_embedding_status'}),
    'operator_archive_rebuild': frozenset({'memory_reindex'}),
    'long_push': frozenset({'memory_list', 'memory_create', 'ontology_get', 'document_list', 'document_delete', 'memory_ingest', 'memory_ingest_batch_async'}),
    'long_ingest_async': frozenset({'memory_list', 'memory_create', 'ontology_get', 'memory_ingest_batch_async'}),
    'long_ingest_cancel': frozenset({'ingest_job_cancel'}),
    'long_reindex': frozenset({'memory_reindex'}),
    'long_archive_reindex': frozenset({'memory_reindex'}),
    'long_ontology_set': frozenset({'memory_list', 'memory_create', 'ontology_get', 'memory_ontology_set'}),
    'long_archive_ontology_set': frozenset({'memory_list', 'memory_create', 'ontology_get', 'memory_ontology_set'}),
}
FIELDS = {'operation', 'level'}


def validate(value):
    """Closed operation and level, independently checked again by Core."""
    operation = value['operation']
    if operation == 'operator_archive_health' and value['level'] == 'read':
        return
    if operation == 'operator_archive_health' or operation not in OPERATIONS or value['level'] not in ('write', 'manage'):
        raise ValueError
    if operation in ('operator_archive_rebuild', 'long_reindex', 'long_archive_reindex', 'long_ontology_set', 'long_archive_ontology_set') and value['level'] != 'manage':
        raise ValueError


def owner(caller):
    """Separate ownership namespaces: a person's jobs never impersonate an agent."""
    if caller.get('kind') == 'mid_capture':
        return 'capture:' + caller['capture_sha256']
    return 'user:' + caller['user_id'] if 'session_id' in caller else caller['agent_id']


def session_job_owner(auth):
    """None means management/legacy scope; a string restricts before pagination."""
    if isinstance(auth, dict) and (auth.get('type') == 'auth17-session-bridge'
            or auth.get('type') == 'auth17-bridge' and auth['caller'].get('kind') == 'mid_capture'):
        if auth.get('job_access') != 'manage':
            return owner(auth['caller'])
    return None


def completion(caller, ticket, result):
    """Retain the observed effect while distinguishing a missing Core receipt."""
    if (caller is not None and ('session_id' in caller or caller.get('kind') == 'mid_capture')
            and not getattr(ticket, 'confirmed', False)):
        return {**result, 'status': 'error', 'code': 'auth17_ticket_unavailable',
                'completion_uncertain': True,
                'message': 'The effect may have completed; Core acknowledgement is unavailable. Inspect before repeating.'}
    return result


async def commit_effect(factory, run, outcome):
    """Envelope an existing checkpoint in a Core ticket in its owning task.

    A submitted effect whose result or report is ambiguous stays pending in
    Core. Neither a disconnected waiter nor shutdown may manufacture fencing.
    """
    if factory is None:
        return await run()
    from .native_reader import TicketDenied
    # The queue already owns/drains its worker. Namespace maintenance is tied
    # to that exact task, so moving its backend call into a shielded child
    # would silently discard maintenance ownership. On error/cancellation the
    # ticket remains pending; only a confirmed report may discharge it.
    ticket = factory()
    await ticket.open()
    result = await run()
    if await ticket.settled(outcome) is None:
        raise TicketDenied('auth17_ticket_unavailable')
    return result
