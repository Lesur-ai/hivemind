"""Change the existing extraction definition only while its corpus is unused."""
import hashlib
import json
import re

from .maintenance import MaintenanceAdmissionError, get_maintenance_coordinator
from .ontology_setup import chosen_definition
from .ontology_validator import _validate_and_parse_ontology


CHOICE_FIELDS = ('ontology', 'ontology_setup_mode', 'ontology_setup_yaml',
                 'ontology_setup_id', 'automatic_ontology_json')


def selection_etag(snapshot):
    value = {key: snapshot.get(key) for key in CHOICE_FIELDS}
    value['created_at'] = snapshot['created_at'].isoformat()
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


async def _usage(snapshot, vectors, memory_id):
    if snapshot.get('empty') is False:
        return 'used'
    if snapshot.get('empty') is not True:
        return 'unknown'
    collection = await vectors.get_collection_info(memory_id)
    if collection.get('state') == 'missing':
        return 'empty'
    count = collection.get('points_count')
    if collection.get('state') == 'ready' and type(count) is int and count >= 0:
        return 'empty' if count == 0 else 'used'
    return 'unknown'


async def selection_status(graph, vectors, queue, memory_id):
    """Presentation only; mutation repeats these checks under exclusive admission."""
    try:
        snapshot = await graph.ontology_selection_snapshot(memory_id)
        if snapshot is None:
            raise ValueError('memory missing')
        chosen_definition(snapshot)
        usage = await _usage(snapshot, vectors, memory_id)
        idle = await queue.is_idle_for_memory(memory_id)
        return dict(usage=usage, can_change=usage == 'empty' and idle is True,
                    selection_etag=selection_etag(snapshot))
    except Exception:
        return dict(usage='unknown', can_change=False)


async def set_empty_ontology(graph, vectors, queue, memory_id, *,
                             expected_selection, mode, content, commit_ticket=None):
    """One conditional Graph effect, fenced by the existing Core ticket."""
    if not isinstance(expected_selection, str) or not re.fullmatch('[0-9a-f]{64}', expected_selection):
        return dict(status='error', code='ontology_selection_changed')
    if mode == 'automatic' and content is None:
        name = 'general'
    elif mode == 'named' and isinstance(content, str):
        validation, _ = _validate_and_parse_ontology(content)
        if not validation.get('valid') or re.fullmatch('auto_[0-9a-f]{16}', validation.get('name', '')):
            return dict(status='error', code='invalid_ontology')
        name, content = validation['name'], validation['yaml_content']
    else:
        return dict(status='error', code='invalid_ontology')
    try:
        async with get_maintenance_coordinator().maintenance(
                memory_id, idle_check=lambda: queue.is_idle_for_memory(memory_id)):
            snapshot = await graph.ontology_selection_snapshot(memory_id)
            if snapshot is None or selection_etag(snapshot) != expected_selection:
                return dict(status='error', code='ontology_selection_changed')
            chosen_definition(snapshot)
            usage = await _usage(snapshot, vectors, memory_id)
            if usage != 'empty':
                return dict(status='error', code='ontology_in_use' if usage == 'used' else 'ontology_usage_unavailable')
            if commit_ticket is not None:
                await commit_ticket.open()
            changed = await graph.set_empty_ontology(memory_id, expected=snapshot,
                mode=mode, name=name, content=content)
            if not changed:
                if commit_ticket is not None:
                    await commit_ticket.fenced()
                return dict(status='error', code='ontology_selection_changed')
            if commit_ticket is not None:
                await commit_ticket.settled(dict(memory_id=memory_id, phase='ontology_selection',
                    mode=mode, selection_sha256=hashlib.sha256((content or 'automatic').encode()).hexdigest()))
            return dict(status='ok')
    except MaintenanceAdmissionError:
        return dict(status='error', code='ontology_busy')
