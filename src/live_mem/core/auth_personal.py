"""One retained personal reservation, additive initialization, then confirmation."""
from pathlib import Path
from uuid import uuid4

from .canonical_json import encode
from .control_errors import ControlError


def store_personal_contents(row):
    """Reconstruct the deterministic contents of this personal incarnation."""
    from hashlib import sha256
    from uuid import NAMESPACE_URL, uuid5
    from .bank_template import PERSONAL_BANK, PERSONAL_RULES_SHA256
    from .space import MAX_RULES_SIZE
    from ..config import get_settings
    space = row['space_id']
    try:
        # Text-mode newline conversion would change operator-supplied bytes
        # and make retries compare a different ruleset to its source.
        rules = Path(get_settings().personal_rules_file or 'RULES/personal.memory.bank.md').read_bytes().decode('utf8')
    except (OSError, UnicodeError):
        raise ControlError('control_input') from None
    if not rules.strip() or len(rules) > MAX_RULES_SIZE or len(rules.encode()) > 65536:
        raise ControlError('control_input')
    expected = {space + '/_rules.md': rules, space + '/live/.keep': '', space + '/bank/.keep': ''}
    if sha256(rules.encode()).hexdigest() == PERSONAL_RULES_SHA256:
        expected.update({space + '/bank/' + name: body for name, body in PERSONAL_BANK.items()})
    expected[space + '/_meta.json'] = encode(dict(space_id=space, owner='', owner_user_id=row['owner_user_id'],
        description='Personal memory', created_at=row['created_at'],
        catalog_incarnation=uuid5(NAMESPACE_URL, space + ':' + row['created_at']).hex)).decode()
    return expected


async def store_initialize_personal(runtime, cookie=None, csrf=None, *, claude=None):
    """Finish one store reservation under the physical space lifecycle lock."""
    import hmac
    from hivemind_authority.protocol import Audit
    from .auth_automation import PERSONAL_DEFAULT, store_personal_default
    from .auth_browser import hashed
    from .auth_policy import deny, store_admit, store_managed_identity
    from .auth_spaces import store_prepare_marker, _store_personal_owner_grant
    from .core_catalog import notify_space_lifecycle
    from .hivemind import hive_status_label
    from .locks import get_lock_manager
    from .reservation_guard import assert_direct_local_allowed, assert_space_not_reserved
    from .space import get_space_service

    store, storage = runtime.authority, runtime.storage
    def current(q):
        now = runtime.clock()
        if claude is None:
            identity = store_admit(q, 'session', hashed(cookie), now)
            session = q.resolve('session', hashed(cookie))
            if type(csrf) is not str or not hmac.compare_digest(session['csrf_hash'], hashed(csrf)):
                deny()
            user_id = identity.principal_id
        else:
            oauth = getattr(runtime.native, 'oauth', None)
            if oauth is None:
                deny()
            policy = oauth.policy
            identity = store_managed_identity(q, claude, now, issuer=policy.issuer, audience=policy.resource)
            tenant_view = q.scoped(identity.tenant_id)
            access = tenant_view.get('claude_access', (identity.credential_id,))
            if access is None:
                deny()
            user_id = access['user_id']
        tenant = identity.tenant_id
        tenant_row = None if tenant is None else q.get('tenants', (tenant,))
        if tenant_row is None or tenant_row['status'] != 'active':
            deny()
        scoped = q.scoped(tenant)
        if scoped.get('tenant_members', (tenant, user_id)) is None:
            deny()
        row = scoped.personal_space_for_owner(user_id)
        if row is None:
            deny()
        return identity, dict(row), q.store_version

    async def read():
        if hasattr(store, 'aread'):
            return await store.aread(None, current)
        return store.read(None, current)

    async def transact(version, audit, command):
        if hasattr(store, 'atransact'):
            return await store.atransact(None, version, audit, command)
        return store.transact(None, version, audit, command)

    identity, row, _ = await read()
    space = row['space_id']
    async with get_lock_manager().space_lifecycle(space):
        identity, row, version = await read()
        if row['space_id'] != space:
            deny()
        if await hive_status_label(storage, space) not in ('local_only', 'not_a_space'):
            raise ControlError('control_conflict')
        await assert_space_not_reserved(space)
        await assert_direct_local_allowed(space)
        if row['status'] == 'retired':
            return dict(status='retired', space_id=space)
        if row['status'] == 'active':
            state, _ = await get_space_service().inspect_committed_state(storage, space)
            meta = await storage.get_json(space + '/_meta.json')
            if (state != 'committed' or type(meta) is not dict or meta.get('owner_user_id') != row['owner_user_id']
                    or meta.get('created_at') != row['created_at']):
                raise ControlError('control_recovery_required')
            live_identity, live_row, _ = await read()
            if live_identity != identity or live_row != row:
                deny()
            return dict(status='committed', space_id=space)
        if row['status'] != 'preparing':
            deny()
        expected = store_personal_contents(row)
        marker = space + '/_meta.json'
        prepare_marker = space + '/_prepare/' + row['created_at'] + '.json'
        async def check():
            live_identity, live_row, _ = await read()
            if live_identity != identity or live_row != row:
                deny()
        class GuardedStorage:
            def __getattr__(self, name):
                return getattr(storage, name)
            async def put_create_once(self, key, content, **kwargs):
                if not key.startswith(space + '/'):
                    deny()
                await check()
                return await storage.put_create_once(key, content, **kwargs)
        guarded = GuardedStorage()
        await check()
        await store_prepare_marker(guarded, space, row['created_at'])
        marker_content = encode({'space_id': space, 'created_at': row['created_at']}).decode()
        entries = {item['Key'] for item in await storage.list_objects(space + '/')}
        if entries - (set(expected) | {marker, prepare_marker}):
            raise ControlError('control_recovery_required')
        if marker in entries and not set(expected) <= entries:
            raise ControlError('control_recovery_required')
        for key in entries - {prepare_marker}:
            if await storage.get(key) != expected[key]:
                raise ControlError('control_recovery_required')
        for key, content in expected.items():
            if key not in entries:
                await check()
                if await storage.get(prepare_marker) != marker_content:
                    raise ControlError('control_recovery_required')
                if not await guarded.put_create_once(key, content):
                    raise ControlError('control_recovery_required')
            if await storage.get(key) != content:
                raise ControlError('control_recovery_required')
        state, _ = await get_space_service().inspect_committed_state(storage, space)
        meta = await storage.get_json(marker)
        if (state != 'committed' or type(meta) is not dict or meta.get('owner_user_id') != row['owner_user_id']
                or meta.get('created_at') != row['created_at'] or await storage.get(prepare_marker) != marker_content):
            raise ControlError('control_recovery_required')
        live_identity, live_row, version = await read()
        if live_identity != identity or live_row != row:
            deny()
        now = runtime.clock()
        actor_kind, credential_kind = ('user', 'session') if claude is None else ('agent', 'credential')
        audit = Audit(str(uuid4()), now, actor_kind, identity.principal_id, credential_kind, identity.credential_id,
                      'space_activate', 'space', space, 'success', encode({'reason': PERSONAL_DEFAULT}).decode())
        def activate(q):
            live_identity, live_row, _ = current(q)
            if live_identity != identity or live_row != row:
                deny()
            scoped = q.scoped(row['tenant_id'])
            active = row | {'status': 'active', 'status_changed_at': now}
            scoped.put('spaces', active)
            _store_personal_owner_grant(scoped, active)
            store_personal_default(scoped, active, now)
        try:
            await transact(version, audit, activate)
        finally:
            # The marker is verified and an async transaction can commit before propagating cancellation.
            notify_space_lifecycle(space)
        return dict(status='committed', space_id=space)
