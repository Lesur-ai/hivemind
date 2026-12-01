"""Creation-time DirectLocal MID policy, owned by the space incarnation."""

from hivemind_authority.loader import offload_read
from hivemind_authority.protocol import same_instant

from .control_errors import ControlError


async def mid_overrides(space_id, *, created_at=None):
    from .auth_runtime import get_auth_runtime

    runtime = get_auth_runtime()
    authority = getattr(runtime, 'authority', None)
    if authority is None:
        return None, None
    snapshot = await offload_read(authority, runtime.authority_snapshot)
    row = next((space for space in snapshot.tables['spaces'] if space['space_id'] == space_id), None)
    if row is None or row['mesh_bound'] or row['kind'] != 'common':
        return None, None
    size, archive = row['mid_file_threshold_bytes'], row['mid_archive_enabled']
    if size is None and archive is None:
        return None, None
    if row['status'] != 'active' or created_at is not None and not same_instant(row['created_at'], created_at):
        raise ControlError('control_conflict')
    return size, None if archive is None else bool(archive)


async def projection_eligibility(settings, space_id, *, created_at=None):
    from .mid_archive import archive_eligibility

    eligibility = archive_eligibility(settings, space_id)
    if eligibility != 'eligible':
        return eligibility
    _, archive = await mid_overrides(space_id, created_at=created_at)
    return 'space_disabled' if archive is False else 'eligible'
