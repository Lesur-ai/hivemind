"""Authorization evidence retained by complete and historical space backups."""

import json
import re
from datetime import datetime, timezone

from hivemind_authority.loader import offload_read
from hivemind_authority.protocol import normalize_instant, same_instant


def matches_metadata(meta, space, current=None):
    if (type(meta) is not dict or meta.get('space_id') != space['space_id']
            or not same_instant(meta.get('created_at'), space['created_at'])):
        return False
    if current is None:
        return True
    if not matches_metadata(current, space):
        return False
    # An archive import keeps the source's created_at but issues a new local
    # catalog incarnation. A timestamp alone cannot identify that restore.
    captured = meta.get('catalog_incarnation')
    expected = current.get('catalog_incarnation')
    if current.get('catalog_restore_origin') is not None or captured is not None and expected is not None:
        return type(expected) is str and captured == expected
    return True


def matches_attempt(attempt, backup_id, space):
    if (type(attempt) is not dict or attempt.get('authority') != 'store'
            or attempt.get('backup_id') != backup_id
            or attempt.get('tenant_id') != space['tenant_id']
            or attempt.get('space_id') != backup_id.split('/', 1)[0] or attempt.get('space_id') != space['space_id']
            or not same_instant(attempt.get('space_created_at'), space['created_at'])):
        return False
    if attempt.get('kind') == 'restore':
        return True  # The import attempt precedes activation by design.
    generation = attempt.get('space_active_since')
    if generation is not None:
        return same_instant(generation, space['status_changed_at'])
    try:
        return normalize_instant(attempt.get('timestamp')) >= space['status_changed_at']
    except (TypeError, ValueError, OverflowError):
        return False


def matches_recovery(meta, space, stamp, current):
    if current is not None:
        return matches_metadata(meta, space, current)
    # Without a live marker the authority row and the capture time must
    # both agree. A complete import can preserve the source's created_at.
    try:
        captured = datetime.strptime(stamp[:19], '%Y-%m-%dT%H-%M-%S').replace(tzinfo=timezone.utc)
        return (matches_metadata(meta, space)
                and normalize_instant(captured.isoformat()) >= space['status_changed_at'])
    except (TypeError, ValueError, OverflowError):
        return False


async def matches_restore(storage, runtime, attempt, space):
    """Import progress belongs to its local preparation or activated origin."""
    digest = attempt.get('request_sha256')
    if type(digest) is not str or not re.fullmatch('[a-f0-9]{64}', digest):
        return False
    if space['status'] == 'preparing':
        from .store_space_restore import preparation
        event = await offload_read(runtime.authority, runtime.authority.read, None, lambda q: preparation(q, space))
        return event is not None and json.loads(event['detail']).get('object_digest') == digest
    meta = await storage.get_json(f"{space['space_id']}/_meta.json")
    return (matches_metadata(meta, space) and type(meta.get('catalog_restore_origin')) is dict
            and meta['catalog_restore_origin'].get('backup_ref') == 'sha256:' + digest)
