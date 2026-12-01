"""PUB-1 (#714): source reader and process-wide service of the publication workflow.

Rights and durable state live on the authority store (``publication_store``,
#1732); this module only reads source content for an already authorized request
and hands out the store-backed workflow service. Without an authority store the
service refuses.
"""
from __future__ import annotations

from .publication_values import refuse


def utc_stamp(value):
    """A note's ISO timestamp (``…+00:00``) as the canonical ``…Z`` UTC form, or ``None`` when unreadable."""
    from datetime import datetime, timezone
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    moment = moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment.astimezone(timezone.utc)
    return moment.strftime('%Y-%m-%dT%H:%M:%S.%fZ')


class StorageReader:
    """Reads the personal space's SHORT notes, MID bank files and LONG documents.

    Called only after ``StoreAuthority.source`` proved current source read
    authority; filenames are closed-pattern basenames so no path escapes the
    personal prefix.
    """

    def __init__(self, storage):
        self.storage = storage

    async def note(self, space, filename):
        from .live import _parse_note
        raw = await self.storage.get(f'{space}/live/{filename}')
        parsed = None if raw is None else _parse_note(f'{space}/live/{filename}', raw)
        if parsed is None:
            return None
        origin = {}
        if parsed.get('agent_id'):
            origin['agent_id'] = parsed['agent_id']
        if parsed.get('agent'):
            origin['agent_label'] = str(parsed['agent'])[:200]
        created = utc_stamp(parsed.get('timestamp'))
        if created is not None:
            origin['created_at'] = created
        return {'label': (parsed.get('category') or 'note')[:200], 'text': parsed['content'], 'origin': origin}

    async def passage(self, space, file, start, end):
        raw = await self.storage.get(f'{space}/bank/{file}')
        if raw is None:
            return None
        lines = raw.splitlines()
        if start > len(lines):
            return None
        return '\n'.join(lines[start - 1:end])

    async def document(self, space, document_id):
        from ..tools.exposure import _managed_personal_long_read
        from .engines import get_engine_registry
        engine = get_engine_registry().long_engine()
        result = await _managed_personal_long_read(
            engine.get_document, space, (), dict(space_id=space, document_id=document_id, include_content=True))
        if type(result) is not dict or result.get('status') != 'ok' or type(result.get('content')) is not str:
            return None
        name = str((result.get('document') or {}).get('filename') or 'document').rsplit('/', 1)[-1]
        return {'label': name[:200] or 'document', 'text': result['content'], 'origin': {}}


# ── process-wide service ──────────────────────────────────────────────────────

_stores = {}


def get_publication_service():
    """One workflow store (hence one lock table) per storage; authority follows the live runtime."""
    from .auth_runtime import get_auth_runtime
    from .publication_workflow import Store
    from .storage import get_storage

    storage = get_storage()
    store = _stores.get(id(storage))
    if store is None or store.storage is not storage:
        store = _stores[id(storage)] = Store(storage)
    runtime = get_auth_runtime()
    if getattr(runtime, 'authority', None) is None:
        refuse('publication_authority')  # No authority store: nothing can decide a publication.
    from .publication_store import store_service  # #1732: durable state and rights on the authority store
    return store_service(runtime, store, StorageReader(storage))
