"""The Core personal provisioner can create one derived shell, never manage it."""
import asyncio
from ..auth.native_reader import RemoteCommit, TicketDenied


async def create_personal(caller, memory_id, name, ontology, description, graph, storage):
    refused = {'status': 'error', 'message': 'auth17_bridge_refused'}
    space = caller['space_id']
    if (memory_id != caller['memory_id'] or ontology != 'general'
            or name != f'Hivemind long — {space}'
            or description != f"Embedded long memory for Hivemind space '{space}'"):
        return refused

    async def run():
        from .ontology import get_ontology_manager
        import yaml
        registered = get_ontology_manager().get_registered_ontology('general')
        if registered is None:
            return refused
        # Core verifies the immutable personal binding and exact derived ID
        # inside ticket registration, before either backend is touched.
        first = RemoteCommit(caller, ('read', 'write'), personal=True)
        try:
            await first.open()
        except TicketDenied:
            return refused
        previous = await graph.get_memory(memory_id)
        if previous is not None:
            if await first.fenced() is None:
                return {'status': 'error', 'message': 'auth17_ticket_unavailable'}
            if previous.name != name or previous.description != description or previous.ontology != ontology:
                return refused
            return {'status': 'exists', 'memory_id': memory_id}
        # The existing upload is content addressed: a replay retains the same
        # ontology bytes/key. Never delete that object after a partial create.
        data = yaml.dump(registered, allow_unicode=True, default_flow_style=False).encode()
        uploaded = await storage.upload_document(memory_id=memory_id, filename='_ontology_general.yaml',
            content=data, metadata={'type': 'ontology', 'ontology_name': 'general'})
        if await first.settled({'phase': 'ontology', 'memory_id': memory_id}) is None:
            return {'status': 'error', 'message': 'auth17_ticket_unavailable'}
        second = RemoteCommit(caller, ('read', 'write'), personal=True)
        await second.open()
        memory = await graph.create_memory(memory_id=memory_id, name=name, description=description,
            ontology=ontology, ontology_uri=uploaded['uri'])
        if await second.settled({'phase': 'shell', 'memory_id': memory_id}) is None:
            return {'status': 'error', 'message': 'auth17_ticket_unavailable'}
        return {'status': 'created', 'memory_id': memory.id}

    # A disconnected HTTP waiter never cancels an already submitted effect.
    # Retain this task in the native reader's owned set for shutdown draining.
    from ..auth.native_reader import get_native_reader
    reader = get_native_reader()
    if reader is None or not reader.started or len(reader._checks) >= 2000:
        return refused
    task = asyncio.create_task(run())
    reader._checks.add(task)
    task.add_done_callback(lambda t: (reader._checks.discard(t), None if t.cancelled() else t.exception()))
    try:
        return await asyncio.shield(task)
    except Exception:
        # No fenced report after a backend submission: uncertainty stays pending.
        return {'status': 'error', 'message': 'auth17_personal_creation_incomplete'}
