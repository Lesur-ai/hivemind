"""One definition of current user SHORT/MID objects, independent of backend.

Only Markdown under live/ or bank/, with no private/dot path component.
Manifests, sentinels, provenance, staging, archives and trash are not content.
Received-note telemetry is a separate historical observation.
"""
from __future__ import annotations


def user_memory_file(key: str, prefix: str) -> bool:
    if type(key) is not str or not key.startswith(prefix):
        return False
    relative = key[len(prefix):]
    return (relative.endswith('.md') and all(part and not part.startswith(('.', '_'))
            for part in relative.split('/')))


async def sample_tombstones(storage, space):
    """One bounded canonical page for an hourly fallback, never partial zero."""
    import json
    from .storage import inventory_object_size
    from .hivemind.models import Tombstone
    prefix = f'{space}/_hivemind/tombstones/'
    rows = await storage.list_objects(prefix, max_pages=1)
    if type(rows) is not list or len(rows) > 1000:
        raise ValueError('inventory_bound')
    found = set()
    for row in rows:
        key = row.get('Key') if isinstance(row, dict) else None
        if (type(key) is not str or not key.startswith(prefix) or not key.endswith('.json')
                or not key[len(prefix):-5] or '/' in key[len(prefix):]):
            raise ValueError('inventory_tombstone')
        if inventory_object_size(row) > 65536:
            raise ValueError('inventory_bound')
        raw = await storage.read_exact_bytes(key, max_bytes=65536)
        note = Tombstone(**json.loads(raw))
        if key != prefix + note.note_id + '.json' or note.note_id in found:
            raise ValueError('inventory_tombstone')
        found.add(note.note_id)
    return found
