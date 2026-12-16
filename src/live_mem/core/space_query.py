"""One authorized, bounded catalog view for Portal, MCP and compatibility reads.

Snapshots contain observations, never allow decisions. Ingress still observes
AUTH17's root; this layer re-evaluates retained policy before publishing data.
"""
from __future__ import annotations
from live_mem.auth.context import read_authority

import asyncio
from collections import Counter
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timezone
from functools import cmp_to_key
import json
import secrets
import time

from . import core_catalog
from . import space as contract
from .auth_spaces import space_creators

VERSION = 2
# #2810: the stored label is output only as ``created_by``; never searched, sorted or filtered.
FIELDS = ('display_name', 'description', 'created_at', 'last_consolidation',
          'consolidation_count', 'total_notes_processed')


def authority(ids, *, include_scope=True):
    from ..auth.context import (_get_effective_token_info, current_credential,
                                listable_space_ids, is_native, managed_actions, listing_authority_revision)
    from .local_mode import space_visible
    info = current_credential(_get_effective_token_info())
    scope = listable_space_ids(info) if include_scope and info is not None else None
    return contract._space_listing_digest([info, scope, listing_authority_revision(info),
        [(sid, space_visible(sid), sorted(managed_actions(info, sid))
          if is_native(info) else None) for sid in ids]])


def revision(catalog):
    return (catalog.runtime.reconciliation_token, catalog.runtime.status.state, catalog._healthy)


def lifecycle(catalog):
    # Capture once before collection; warm pages compare only their snapshot IDs.
    return (dict(catalog.lifecycle_epochs), dict(catalog.metadata_epochs), frozenset(catalog.lifecycle_active))


def scoped_revision(state, ids):
    life, metadata, active = state
    return tuple((sid, life.get(sid, 0), metadata.get(sid, 0), sid in active) for sid in ids)


async def lane(space_id):
    from .consolidation_queue import peek_consolidation_queue
    from ..auth.context import _get_effective_token_info, is_native, managed_actions
    from ..tools.bank import _own_lane
    queue = peek_consolidation_queue()
    # An uninitialized queue has no process-local history. Do not start a
    # service or recover historical jobs merely because someone lists spaces.
    value = await queue.get_space_summary(space_id) if queue is not None else dict(
        space_id=space_id, lane_state='idle', running_job=None, queued_count=0,
        queued_job_ids=[], queued_jobs=[], latest_jobs=[], manual_compaction=None)
    info = _get_effective_token_info()
    if is_native(info) and 'manage' not in (await read_authority(managed_actions, info, space_id)):
        value = _own_lane(value, info.get('agent_id'))
    return value


async def rows(catalog, allowed, query, statuses, match_none, personal):
    from .local_mode import space_visible
    from .operational_observers import LongView, observed
    after, result, proofs = '', [], []
    seen, gaps, provisional = set(), set(), set()
    status_counts = Counter()
    while True:
        page = await catalog.query(after=after)
        covered = page.complete if page.coverage_complete is None else page.coverage_complete
        if not covered:
            raise ValueError('listing_unavailable')
        gaps.update(page.lifecycle_gaps)
        sources = page.rows
        if not page.after:
            provisional = gaps - seen - {source.space_id for source in sources}
            if any(not core_catalog.SPACE_ID.fullmatch(sid) for sid in provisional):
                raise ValueError('listing_unavailable')
            # A validated lifecycle notice is an observed candidate ID, not a
            # confirmed space. Keep it explicitly unverified until reconciled.
            sources += tuple(core_catalog.CatalogSpace(sid, None, None, {}, None, None, None, None, 'unknown', None)
                             for sid in sorted(provisional))
        # #2810: one authority read per page resolves every creator reference.
        requests = {source.space_id: request for source in sources if source.incarnation is not None
                    and (allowed is None or source.space_id in allowed)
                    and (request := contract.creator_request(source.metadata)) is not None}
        creators = await read_authority(space_creators, requests) if requests else {}
        for source in sources:
            sid = source.space_id
            seen.add(sid)
            if allowed is not None and sid not in allowed or not space_visible(sid):
                continue
            unknown = source.freshness == 'unknown' or source.incarnation is None or sid in gaps
            # A known ID is still discoverable when its observation cannot be
            # verified. Missing metadata is unknown, never an empty fact.
            metadata_known = source.incarnation is not None
            metadata = source.metadata if metadata_known else {}
            row = {key: metadata.get(key, '' if metadata_known and key in ('description', 'created_at') else None)
                   for key in FIELDS}
            row['space_id'] = sid
            # #2810: "created by" is output only (never searched,
            # sorted or filtered); unknown metadata stays unknown.
            if not metadata_known:
                row['created_by'] = None
            else:
                row.update(contract.created_by_view(metadata, creators.get(sid)))
            is_personal = personal is not None and personal['space_id'] == sid
            if is_personal:
                row.update(display_name=row.get('display_name') or personal['display_name'],
                           owner=personal['owner'], created_by=contract.personal_created_by())
            if sid in provisional:
                row['catalog_presence'] = 'unverified'
            if query and not any(query.casefold() in contract._space_text(row.get(key)).casefold()
                                 for key in ('space_id', 'display_name', 'description')):
                continue
            proofs.append((sid, await read_authority(authority, (sid,), include_scope=False)))
            row.update(space_id=sid, live_notes_count=source.short_count if not unknown and source.freshness == 'fresh' else None,
                       bank_files_count=source.mid_count if not unknown and source.freshness == 'fresh' else None,
                       catalog_freshness='unknown' if unknown else source.freshness,
                       observed_at=source.observed_at if metadata_known else None)
            if unknown:
                # No retained LONG gauge may cross an unverified incarnation.
                long = LongView('unknown', 'catalog_unverified', None, 'unknown', None)
            else:
                long, _ = await observed(sid)
            row['long'] = asdict(long)
            row['long']['observed_at'] = long.observed_at.isoformat() if long.observed_at is not None else None
            row['long']['as_of'] = row['long']['observed_at']
            row['consolidation'] = await lane(sid)
            row['consolidation_status'] = contract._space_listing_status(row['consolidation'])
            status_counts[row['consolidation_status']] += 1
            if match_none or statuses and row['consolidation_status'] not in statuses:
                continue
            if len(result) >= contract._SPACE_SNAPSHOT_MAX_ROWS:
                raise ValueError('listing_capacity_exceeded')
            result.append(row)
        if not page.after:
            for sid, proof in proofs:
                if proof != await read_authority(authority, (sid,), include_scope=False):
                    raise ValueError('cursor_invalid')
            return result, status_counts, tuple(sid for sid, _ in proofs)
        after = page.after


async def query(service, *, allowed_space_ids=None, include_counts=True, limit=50,
                cursor='', query='', sort='name', order='asc',
                audience=None, include_long=False, statuses=None, match_none=False,
                compatibility=False):
    c = contract
    if (type(limit) is not int or not 1 <= limit <= 100 or type(query) is not str or len(query) > 256
            or type(match_none) is not bool
            or sort not in ('name', 'created_at', 'last_consolidation', 'short', 'mid', 'long')
            or order not in ('asc', 'desc')
            or (statuses is not None and (type(statuses) is not list or len(statuses) > len(c._SPACE_LIST_STATUSES)
                or any(type(status) is not str or status not in c._SPACE_LIST_STATUSES for status in statuses)))):
        return c._space_listing_error('invalid_argument')
    if type(cursor) is not str or len(cursor) > 2048:
        return c._space_listing_error('cursor_invalid')
    statuses = sorted(set(statuses or []))
    read_personal_count = not compatibility and (include_long or sort == 'long')
    binding = c._space_listing_digest([VERSION, audience, None if allowed_space_ids is None else sorted(set(allowed_space_ids)), query.casefold(),
                                      statuses, match_none, sort, order, read_personal_count])
    try:
        payload = c._decode_space_cursor(cursor, binding, time.time()) if cursor else None
    except ValueError:
        return c._space_listing_error('cursor_invalid')
    cache = getattr(service, '_listing_snapshots', None)
    if cache is None:
        service._listing_snapshots = cache = c._SpaceListingSnapshots()
    cache.prune()
    active = cache.entries.get(payload.get('snapshot')) if payload else None
    if payload and active is None:
        return c._space_listing_error('cursor_invalid')
    catalog = core_catalog.get_core_catalog()
    if catalog is None:
        return c._space_listing_error('listing_unavailable')

    async def prepare():
        nonlocal active
        personal_id = None
        async with asyncio.timeout(c._SPACE_LIST_TIMEOUT), cache.readers:
            captured_revision = revision(catalog)
            captured_lifecycle = lifecycle(catalog)
            # Capture authority before the first database/queue await, then
            # include all candidates when rechecking per-space manage rights.
            before = (await read_authority(authority, ()))
            if active is not None:
                if (active['catalog'] is not catalog or active['revision'] != captured_revision
                        or active['authority'] != (await read_authority(authority, active['ids']))
                        or active['lifecycle'] != scoped_revision(captured_lifecycle, active['ids'])):
                    raise ValueError('cursor_invalid')
            else:
                started = time.monotonic()
                from ..auth.context import _get_effective_token_info, current_credential, is_browser, listable_space_ids
                from .auth_portal import browser_personal_space_presentation
                info = current_credential(_get_effective_token_info())
                current_scope = (await read_authority(listable_space_ids, info)) if info is not None else None
                allowed = None if allowed_space_ids is None else set(allowed_space_ids)
                if current_scope is not None:
                    allowed = set(current_scope) if allowed is None else allowed.intersection(current_scope)
                # The existing authority revision fences this projection and
                # its cursor, including display-name and email changes.
                personal = await read_authority(browser_personal_space_presentation, info) if is_browser(info) else None
                values, status_counts, ids = await rows(catalog, allowed, query, statuses, match_none, personal)
                if read_personal_count and personal is not None:
                    personal_id = personal['space_id']
                if (before != (await read_authority(authority, ())) or captured_revision != revision(catalog)
                        or scoped_revision(captured_lifecycle, ids) != scoped_revision(lifecycle(catalog), ids)):
                    raise ValueError('cursor_invalid')
                active = dict(id=secrets.token_hex(16), caller=c._space_listing_digest(audience),
                    catalog=catalog, revision=captured_revision, lifecycle=scoped_revision(captured_lifecycle, ids),
                    ids=ids, authority=(await read_authority(authority, ids)),
                    rows=values, started=started, status_counts=status_counts)
        return before, personal_id

    async def optional_graph_read(read):
        # The bridge bounds each batch and retains completed readings on a
        # timeout. Saturation skips enrichment without queueing behind Graph.
        if cache.graph_readers.locked():
            return {}
        async with cache.graph_readers:
            return await read()

    async def collect():
        before, personal_id = await prepare()
        if personal_id is not None:
            personal_row = next((row for row in active['rows'] if row['space_id'] == personal_id
                                 and row['catalog_freshness'] != 'unknown'), None)
            if personal_row is not None:
                from .graph_bridge import get_graph_bridge
                counts = await optional_graph_read(
                    lambda: get_graph_bridge().document_counts([personal_id], personal_session=True))
                reading = counts.get(personal_id)
                if reading is not None:
                    personal_row['long'] = dict(reading, observed_at=reading['as_of'], freshness='fresh')
        if not payload:
            size = len(json.dumps([active['rows'], active['ids'], active['status_counts']], default=str).encode())
            if size > c._SPACE_SNAPSHOT_MAX_BYTES:
                return c._space_listing_error('listing_capacity_exceeded')
            active['bytes'] = size
        status_counts = active['status_counts']
        matches = list(active['rows'])
        matches.sort(key=cmp_to_key(lambda a, b: c._compare_space_keys(
            c._space_listing_key(a, sort), c._space_listing_key(b, sort), order)))
        total = len(matches)
        if payload:
            anchor = next((i for i, row in enumerate(matches) if row['space_id'] == payload['s']), None)
            if anchor is None or c._space_key_digest(c._space_listing_key(matches[anchor], sort)) != payload['k']:
                return c._space_listing_error('cursor_invalid')
            matches = matches[anchor + 1:]
        result_rows = deepcopy(matches if compatibility else matches[:limit])
        if include_long and not compatibility:
            from ..auth.context import get_effective_token_info, get_local_caller, is_browser
            if is_browser(get_effective_token_info()) or get_local_caller() is not None:
                from .graph_bridge import get_graph_bridge
                visible_ids = [row['space_id'] for row in result_rows if row['catalog_freshness'] != 'unknown']
                vaults = await optional_graph_read(
                    lambda: get_graph_bridge().vault_counts(visible_ids)) if visible_ids else {}
                for row in result_rows:
                    state = 'unknown' if row['catalog_freshness'] == 'unknown' else 'unavailable'
                    row['vault'] = vaults.get(row['space_id'], {'state': state, 'documents': None})
        for row in result_rows:
            if not include_counts:
                row.pop('live_notes_count', None)
                row.pop('bank_files_count', None)
            if not include_long:
                row.pop('long', None)
        async with asyncio.timeout(c._SPACE_LIST_TIMEOUT):
            # Authority reads may suspend. Check the local lifecycle after them,
            # then publish without another suspension.
            if (before != (await read_authority(authority, ())) or active['authority'] != (await read_authority(authority, active['ids']))
                    or core_catalog.get_core_catalog() is not catalog
                    or active['revision'] != revision(catalog)
                    or active['lifecycle'] != scoped_revision(lifecycle(catalog), active['ids'])
                    or not 0 <= time.monotonic() - active['started'] < c._SPACE_SNAPSHOT_TTL
                    or payload and cache.entries.get(active['id']) is not active):
                return c._space_listing_error('cursor_invalid')
            next_cursor = None
            if not compatibility and len(matches) > limit:
                row = matches[limit - 1]
                next_cursor = c._encode_space_cursor(dict(v=1, d=binding, t=payload['t'] if payload else time.time(),
                    s=row['space_id'], k=c._space_key_digest(c._space_listing_key(row, sort)), snapshot=active['id']))
                if not payload:
                    cache.add(active)
            return dict(status='ok', spaces=result_rows, total=total, next_cursor=next_cursor,
                limit=limit, sort=sort, order=order, ordering_version=VERSION,
                snapshot_max_age_seconds=c._SPACE_SNAPSHOT_TTL,
                observed_at=datetime.now(timezone.utc).isoformat(),
                status_options=[dict(status=status, count=status_counts[status]) for status in c._SPACE_LIST_STATUSES])
    try:
        return await collect()
    except TimeoutError:
        return c._space_listing_error('listing_timeout')
    except ValueError as error:
        return c._space_listing_error(str(error) if str(error) in ('listing_unavailable', 'listing_capacity_exceeded', 'cursor_invalid')
                                      else 'listing_unavailable')
    except Exception:
        return c._space_listing_error('listing_unavailable')
