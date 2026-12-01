"""Core admission for the initial embedded binding of managed LONG Ingest."""


def managed_ingest_caller(space_id):
    """Only Core's currently admitted async Ingest may establish its binding."""
    from ..auth.context import _managed_commit, get_effective_token_info, graph_caller, is_managed
    info, caller = get_effective_token_info(), graph_caller()
    if (not is_managed(info) or caller is None or caller.get('ingest') is not True
            or caller.get('space_id') != space_id or caller.get('level') not in ('write', 'manage')
            or _managed_commit.get() != (space_id, caller['level'])
            or any(caller.get(key) != info.get(key) for key in
                   ('agent_id', 'credential_id', 'association_revision'))):
        return None
    return caller


async def put_managed_ingest_binding(space_id, before, after):
    """Publish only Ingest's initial derived binding through the native MID sink."""
    from ..auth.context import get_effective_token_info
    from ..config import get_settings
    from .auth_runtime import get_auth_runtime
    from .auth_native_values import long_metadata_delta
    from .control_errors import ControlError
    from .write_sink import DirectLocalWriteSink
    caller, runtime = managed_ingest_caller(space_id), get_auth_runtime()
    if (caller is None or runtime is None or type(before) is not dict or type(after) is not dict
            or before.get('graph_memory') is not None or before.get('owner_user_id')
            or {k: v for k, v in before.items() if k != 'graph_memory'}
               != {k: v for k, v in after.items() if k != 'graph_memory'}
            or not long_metadata_delta(before, after, space_id)
            or after['graph_memory']['url'] != get_settings().long_embedded_url):
        raise ControlError('control_authority')
    sink = runtime.mid.write_sink(get_effective_token_info(), space_id, caller['level'],
        DirectLocalWriteSink(storage=runtime.storage, space_id=space_id))
    key = space_id + '/_meta.json'
    sink.expect(key, before)
    await sink.put_json(key, after)
