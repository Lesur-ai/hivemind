"""Current policy uses retained IDs; deterministic storage is not backend proof."""

from types import SimpleNamespace
import json
import pytest


def uid(n):
    return f"00000000-0000-4000-8000-{n:012x}"


def test_reader_rejects_duplicate_raw_before_a_mapper():
    from live_mem.core.auth_runtime import decode_root, RuntimeRefusal
    with pytest.raises(RuntimeRefusal, match='auth_runtime_document'):
        decode_root(b'{"version":2,"version":3}')
    assert decode_root(b'{"version":2,"tokens":[]}')['version'] == 2


# ── #1257 (ACCESS-1a): managed resource actions on the retained snapshot ──

class ManagedRuntime:
    """Current managed rights served by a running Core; ``None`` means refusal."""
    native_route_ready = True

    def __init__(self, rights):
        self.rights = rights
        self.mid = SimpleNamespace(ready=False)

    def managed_actions(self, info, space_id, actions=('read', 'write', 'manage')):
        if self.rights is None:
            raise RuntimeError('auth_runtime_authority')
        return frozenset(self.rights.get(space_id, ())) & set(actions)

    def managed_spaces(self, info):
        if self.rights is None:
            raise RuntimeError('auth_runtime_authority')
        return tuple(sorted(s for s, a in self.rights.items() if 'read' in a))


MANAGED = dict(type='auth17', mode='managed', credential_id=uid(4), token_hash='sha256:' + 'a' * 64,
               agent_id=uid(5), association_revision=0, capability_id=None, client_name=uid(5),
               permissions=[], allowed_resources=[])


@pytest.fixture
def managed_request(monkeypatch):
    from live_mem.auth import context
    from live_mem.core import auth_runtime
    runtime = ManagedRuntime({'team_a': ('read',), 'team_b': ('read', 'write')})
    monkeypatch.setattr(auth_runtime, '_runtime', runtime)
    token = context.current_token_info.set(dict(MANAGED))
    try:
        yield runtime
    finally:
        context.current_token_info.reset(token)


def test_managed_context_reads_current_rights_and_never_writes_globally(managed_request):
    from live_mem.auth import context
    assert context.check_access('team_a') is None and context.check_access('team_b') is None
    # Forbidden and missing spaces are refused identically.
    assert context.check_access('team_c') == {'status': 'error', 'message': "Access denied to space 'team_c'"}
    assert context.check_access('_system')['status'] == 'error'
    assert context.listable_space_ids(context.get_effective_token_info()) == ['team_a', 'team_b']
    # No v2 tier: a handler not opened per space fails closed even where write is granted.
    for check in (context.check_write_permission, context.check_manage_permission, context.check_admin_permission):
        assert check()['status'] == 'error'
    assert context.managed_space_actions('team_b') == {'read', 'write'}
    provider = context.MonoTenantSpaceAllowlistProvider()
    provider.authorize(context.get_effective_token_info(), 'mid_read', 'team_a')
    with pytest.raises(context.PermissionDenied):
        provider.authorize(context.get_effective_token_info(), 'mid_read', 'team_c')
    managed_request.rights = {'team_b': ('read',)}  # next request after a reduction
    assert context.check_access('team_a')['message'] == "Access denied to space 'team_a'"
    assert context.listable_space_ids(context.get_effective_token_info()) == ['team_b']
    managed_request.rights = None  # revoked, runtime not ready, lane denied
    assert context.check_access('team_b')['message'] == "Access denied to space 'team_b'"
    assert context.listable_space_ids(context.get_effective_token_info()) == []
    assert context.managed_space_actions('team_b') == frozenset()


@pytest.mark.parametrize('name,code', [
    ('mid_read', None), ('bank_read', None), ('space_list', None), ('backup_download', None),
    ('short_note', None), ('live_note', None), ('mid_consolidate', None), ('admin_gc_notes', None),
    # #1259: ticketed managed commits reach their gated call; the rest stay refused.
    ('mid_write', None), ('bank_write', None), ('space_update_rules', None), ('space_update', None),
    ('mid_delete', None), ('backup_restore', 'auth17_commit_unqualified'), ('space_delete', 'auth17_commit_unqualified'),
    ('bank_compact', 'auth17_commit_unqualified'), ('backup_create', 'auth17_commit_unqualified'),
    # #1281: qualified Graph mutations reach their gated bridge call.
    ('long_ingest', 'auth17_remote_unqualified'), ('graph_push', None), ('long_push', None),
    ('long_ingest_async', None), ('long_ingest_cancel', None), ('long_reindex', None),
    # Native common-space creation checks current authority in the handler.
    ('space_create', None), ('graph_connect', 'auth17_operator_unqualified'),
    ('token_create', 'auth17_legacy_only'), ('space_invite_token', 'auth17_legacy_only'),
    ('admin_create_token', 'auth17_legacy_only'), ('not_a_tool', 'auth17_unclassified'),
    # #1618: a browser operator may run these three; an agent still may not.
    ('admin_configuration', 'auth17_operator_unqualified'), ('admin_audit_recent', 'auth17_operator_unqualified'),
    ('inference_self_test', 'auth17_operator_unqualified')])
def test_managed_gate_classifies_every_name_and_alias(managed_request, name, code):
    from live_mem.tools.exposure import managed_refusal
    refusal = managed_refusal(name)
    assert (refusal or {}).get('code') == code
    if code is not None:
        assert refusal['status'] == 'error' and name in refusal['message']


def test_managed_gate_ignores_every_other_identity(monkeypatch):
    from live_mem.auth import context
    from live_mem.tools.exposure import managed_refusal
    for info in (dict(type='token', permissions=['read'], allowed_resources=[]),
                 dict(type='auth17-legacy', mode='legacy'), dict(type='auth17', mode='bootstrap'), None):
        token = context.current_token_info.set(info)
        try:
            assert managed_refusal('mid_write') is None
        finally:
            context.current_token_info.reset(token)


@pytest.mark.asyncio
async def test_installed_gate_admits_store_qualified_long_ingest(managed_request):
    """long_ingest reaches Graph only with a current write-level caller binding."""
    from live_mem import server
    managed_request.authority = object()
    tools = server.mcp._tool_manager._tools
    assert tools['bank_write'].fn is tools['mid_write'].fn and tools['live_read'].fn is tools['short_read'].fn
    from live_mem.tools.exposure import registered_exposure_names
    assert all(getattr(tools[n].fn, '__managed_gate__', False) for n in registered_exposure_names())
    reached = []
    from live_mem.auth import context
    async def spy(**kwargs):
        reached.append((kwargs, context.graph_caller()))
        return {'status': 'reached'}
    from live_mem.tools.exposure import install_managed_gate
    gated = tools['long_ingest'].fn
    tools['long_ingest'].fn = spy
    try:
        install_managed_gate(server.mcp)
        result = await tools['long_ingest'].fn(space_id='team_b', documents=[{'source_path': 'a.md', 'content': 'x'}])
    finally:
        tools['long_ingest'].fn = gated
    assert result == {'status': 'reached'}
    assert reached == [({'space_id': 'team_b', 'documents': [{'source_path': 'a.md', 'content': 'x'}]},
                        dict(agent_id=uid(5), credential_id=uid(4), association_revision=0,
                             space_id='team_b', level='write', ingest=False))]


@pytest.mark.asyncio
async def test_ledger_only_long_ingest_remains_remote_unqualified(managed_request):
    from live_mem import server
    from live_mem.tools.exposure import install_managed_gate
    tools = server.mcp._tool_manager._tools
    original = tools['long_ingest'].fn
    reached = []

    async def spy(**kwargs):
        reached.append(kwargs)
        return {'status': 'reached'}

    try:
        tools['long_ingest'].fn = spy
        install_managed_gate(server.mcp)
        result = await tools['long_ingest'].fn(space_id='team_b', documents=[])
    finally:
        tools['long_ingest'].fn = original
    assert result['code'] == 'auth17_remote_unqualified'
    assert reached == []


def test_managed_classification_is_total_and_never_reads_a_mutation():
    from dataclasses import replace as dc_replace
    from live_mem.tools.exposure import TOOL_EXPOSURES, ToolOperation, validate_managed_access
    validate_managed_access()
    with pytest.raises(RuntimeError, match='classification drift'):
        validate_managed_access(TOOL_EXPOSURES + (dc_replace(TOOL_EXPOSURES[0], canonical_name='new_tool'),))
    with pytest.raises(RuntimeError, match='classification drift'):
        validate_managed_access(TOOL_EXPOSURES[1:])
    relabelled = tuple(dc_replace(e, operation=ToolOperation.MUTATION) if e.canonical_name == 'mid_read' else e
                       for e in TOOL_EXPOSURES)
    with pytest.raises(RuntimeError, match='mutation classified as managed read'):
        validate_managed_access(relabelled)


def test_browser_operator_set_is_closed_and_must_stay_operator_class(monkeypatch):
    """#1618: a session can run exactly these deployment-operator tools, and drift fails startup."""
    from live_mem.tools import exposure
    assert exposure.BROWSER_OPERATOR_TOOLS == frozenset({'admin_configuration', 'admin_audit_recent', 'inference_self_test'})
    assert all(exposure.managed_access_for(name) is exposure.ManagedAccess.OPERATOR_UNQUALIFIED
               for name in exposure.BROWSER_OPERATOR_TOOLS)
    assert [exposure.browser_operator_tool(name) for name in
            ('admin_audit_recent', 'mid_read', 'admin_create_token', 'space_auto_consolidation', 'long_connect', 'nope', None)] == \
        [True, False, False, False, False, False, False]
    for widened in ('mid_read', 'admin_create_token', 'not_a_tool'):
        with monkeypatch.context() as patch:
            patch.setattr(exposure, 'BROWSER_OPERATOR_TOOLS', exposure.BROWSER_OPERATOR_TOOLS | {widened})
            with pytest.raises(RuntimeError, match='browser operator'):
                exposure.validate_managed_access()


def test_portal_read_only_allowlist_accepts_a_managed_identity():
    from live_mem.auth.portal_access import portal_read_only_tool_allowed
    assert portal_read_only_tool_allowed(MANAGED, 'space_list')
    assert not portal_read_only_tool_allowed(MANAGED, 'bank_write')
    assert not portal_read_only_tool_allowed(dict(MANAGED, mode='bootstrap', permissions=[]), 'space_list')


def test_managed_queue_lane_without_manage_keeps_only_own_jobs():
    from live_mem.tools.bank import _own_lane
    mine = dict(status='queued', job_id='j1', requested_by=uid(5), agent=uid(5), result=None)
    other = dict(status='running', job_id='j2', requested_by='someone', agent='someone', result={'x': 1})
    failed = dict(status='failed', job_id='j3', requested_by='someone', agent='someone', result={'secret': 1})
    lane = dict(space_id='team_a', lane_state='running', running_job=other, queued_count=1, queued_job_ids=['j1'],
                queued_jobs=[mine], latest_jobs=[failed, mine], manual_compaction=dict(job_id='j4'))
    scoped = _own_lane(lane, uid(5))
    assert scoped['running_job'] == {'status': 'running', 'redacted': True}
    assert scoped['queued_job_ids'] == ['j1'] and scoped['queued_jobs'] == [mine]
    assert scoped['latest_jobs'] == [{'status': 'failed', 'redacted': True}, mine]
    assert scoped['manual_compaction'] is None and scoped['queued_count'] == 1
    assert 'someone' not in json.dumps(scoped) and 'j2' not in json.dumps(scoped)


class Queue:
    """Process-local queue view: one other agent's running job per space."""

    parallelism_model = 'one_worker_per_space'

    def __init__(self):
        self.jobs = {'j-own': dict(status='queued', job_id='j-own', space_id='team_a', agent=uid(5), requested_by=uid(5)),
                     'j-other': dict(status='running', job_id='j-other', space_id='team_a', agent='x', requested_by='x')}

    async def get_space_summary(self, space_id):
        return dict(space_id=space_id, lane_state='running', running_job=self.jobs['j-other'], queued_count=1,
                    queued_job_ids=['j-own'], queued_jobs=[self.jobs['j-own']], latest_jobs=[], manual_compaction=None)

    async def get_job(self, job_id):
        return self.jobs.get(job_id) or {'status': 'not_found', 'message': f"Consolidation job '{job_id}' not found"}


@pytest.mark.asyncio
async def test_managed_queue_tools_scope_jobs_and_hide_unauthorized_ones(managed_request, monkeypatch):
    from live_mem import server
    from live_mem.core import consolidation_queue
    queue = Queue()
    monkeypatch.setattr(consolidation_queue, 'get_consolidation_queue', lambda: queue)
    tools = server.mcp._tool_manager._tools
    managed_request.rights = {'team_a': ('read',)}
    lanes = (await tools['bank_consolidation_queues'].fn(space_ids='team_a'))['lanes']
    assert lanes[0]['running_job'] == {'status': 'running', 'redacted': True}
    assert lanes[0]['queued_job_ids'] == ['j-own']
    managed_request.rights = {'team_a': ('manage', 'read', 'write')}
    lanes = (await tools['bank_consolidation_queues'].fn(space_ids='team_a'))['lanes']
    assert lanes[0]['running_job']['job_id'] == 'j-other'
    status = tools['bank_consolidation_status'].fn
    # Status is a resource read, independent of write and of MID qualification.
    managed_request.mid = SimpleNamespace(ready=False)
    managed_request.rights = {'team_a': ('read',)}  # e.g. after a write→read reduction
    assert (await status(job_id='j-own'))['job_id'] == 'j-own'
    unknown = await status(job_id='j-missing')
    hidden = await status(job_id='j-other')  # another agent's job needs manage
    assert unknown['status'] == hidden['status'] == 'not_found' and 'team_a' not in json.dumps(hidden)
    managed_request.rights = {'team_a': ('manage', 'read')}
    assert (await status(job_id='j-other'))['job_id'] == 'j-other'
    managed_request.rights = {}  # read removed: even its own job is unknown
    assert (await status(job_id='j-own'))['status'] == 'not_found'


@pytest.mark.asyncio
async def test_managed_graph_call_binds_exactly_its_caller_space_level_and_scope(managed_request):
    """#1281: the gate forwards one exact binding; levels and spaces are enforced before forwarding the ingestion marker."""
    from live_mem import server
    from live_mem.auth import context
    from live_mem.tools.exposure import install_managed_gate
    managed_request.authority = object()
    tools = server.mcp._tool_manager._tools
    seen = []
    async def spy(**kwargs):
        seen.append((context.graph_caller(), context.check_write_permission(), context.check_manage_permission()))
        return {'status': 'ok'}
    async def gated_call(name, **kwargs):
        original = tools[name].fn
        tools[name].fn = spy
        try:
            install_managed_gate(server.mcp)
            return await tools[name].fn(**kwargs)
        finally:
            tools[name].fn = original
    caller = dict(agent_id=uid(5), credential_id=uid(4), association_revision=0, space_id='team_b')
    assert (await gated_call('long_ingest_cancel', space_id='team_b', job_id='j'))['status'] == 'ok'
    bound, write_check, manage_check = seen.pop()
    # Write is admitted for exactly this call; manage is not.
    assert bound == dict(caller, level='write', ingest=False) and write_check is None and manage_check['status'] == 'error'
    assert context.graph_caller() is None
    assert (await gated_call('long_ingest', space_id='team_b', documents=[]))['status'] == 'ok'
    assert seen.pop()[0] == dict(caller, level='write', ingest=False)
    assert (await gated_call('long_ingest', space_id='team_b', documents=[], include_volatile=True))['message'] == "Access denied to space 'team_b'"
    assert seen == []  # Volatile ingest retains its manage floor.
    denied = {'status': 'error', 'message': "Access denied to space 'team_a'"}
    assert await gated_call('long_ingest_cancel', space_id='team_a', job_id='j') == denied
    assert (await gated_call('long_reindex', space_id='team_b'))['message'] == "Access denied to space 'team_b'"
    assert (await gated_call('graph_push', space_id='team_b', include_volatile=True))['message'] == "Access denied to space 'team_b'"
    assert (await gated_call('long_ingest_async', space_id='team_a', documents=[])) == denied
    assert seen == []
    assert (await gated_call('long_ingest_async', space_id='team_b', documents=[]))['status'] == 'ok'
    assert seen.pop()[0] == dict(caller, level='write', ingest=True)
    # A current manager cancels at the manage level (owner-or-manage); a writer at write.
    managed_request.rights = {'team_a': ('read',), 'team_b': ('read', 'write', 'manage')}
    assert (await gated_call('long_ingest', space_id='team_b', documents=[], include_volatile=True))['status'] == 'ok'
    assert seen.pop()[0] == dict(caller, level='manage', ingest=False)
    assert (await gated_call('long_ingest_cancel', space_id='team_b', job_id='j'))['status'] == 'ok'
    assert seen.pop()[0] == dict(caller, level='manage', ingest=False)
    managed_request.native_route_ready = False
    assert (await gated_call('long_ingest_cancel', space_id='team_b', job_id='j'))['code'] == 'auth17_remote_unqualified'
    # Any other identity runs the handler without a binding.
    token = context.current_token_info.set(dict(type='token', permissions=['write'], allowed_resources=[]))
    try:
        assert (await gated_call('long_ingest_cancel', space_id='team_b', job_id='j'))['status'] == 'ok'
        assert seen.pop()[0] is None
    finally:
        context.current_token_info.reset(token)


def test_bridge_header_needs_the_resolved_embedded_memory(monkeypatch):
    from live_mem.core.graph_bridge import GraphMemoryClient
    from live_mem.auth.context import graph_caller_scope
    from live_mem.config import get_settings
    monkeypatch.setattr(get_settings(), 'long_embedded_url', 'http://gm.internal/mcp')
    monkeypatch.setattr(get_settings(), 'long_embedded_token', 'internal-test-only')
    client = GraphMemoryClient('http://gm.internal/mcp', 'internal-test-only')
    assert 'X-Hivemind-Auth17-Caller' not in client._headers
    with graph_caller_scope({'agent_id': uid(5)}):
        with pytest.raises(ConnectionError):
            client._headers
    with graph_caller_scope({'agent_id': uid(5), 'memory_id': 'hm-x'}):
        assert json.loads(client._headers['X-Hivemind-Auth17-Caller']) == {'agent_id': uid(5), 'memory_id': 'hm-x'}


@pytest.mark.asyncio
async def test_managed_backup_gate_keeps_explicit_refusal_when_runtime_unavailable(managed_request, monkeypatch):
    from live_mem import server
    from live_mem.core import auth_runtime
    from live_mem.core.auth_policy import RuntimeRefusal
    def denied(*args):
        raise RuntimeRefusal('auth_runtime_authority')
    # Exercise the installed gate, including a ready-looking runtime whose
    # current snapshot is denied. No handler may turn this into safe_error.
    for runtime in (None, SimpleNamespace(native_route_ready=False),
                    SimpleNamespace(native_route_ready=True, mid=SimpleNamespace(ready=True), _managed=denied)):
        monkeypatch.setattr(auth_runtime, '_runtime', runtime)
        for target in ('ordinary', 'unknown', 'foreign_personal', ''):
            result = await server.mcp._tool_manager._tools['backup_create'].fn(space_id=target)
            assert result.get('code') == 'auth17_commit_unqualified', result
            assert "'backup_create'" in result['message']
