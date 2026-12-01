"""Backup-specific browser authority, never a global legacy permission bridge."""
from hivemind_inference.space_archive import ArchiveError

TOOLS = frozenset({'backup_create', 'backup_list', 'backup_download', 'backup_delete', 'backup_restore'})


def refusal(space_id, action='read', *, operator=False, _identity=None, store_mode=False):
    from .context import get_effective_token_info, is_browser, ACCESS_DENIED
    from ..core.auth_runtime import get_auth_runtime
    info = get_effective_token_info() if _identity is None else _identity
    if not is_browser(info):
        return None
    denied = dict(status='error', code=ACCESS_DENIED,
                  message='Backup operation requires current '+('operator authority and ' if operator else '')
                          +action+' access to this space.')
    runtime = get_auth_runtime()
    if not store_mode or runtime is None:
        # Browser backup paths not routed through the store (#1762) stay refused.
        return denied
    try:
        if action not in runtime.browser_actions(info, space_id):
            return denied
        if operator and not runtime.browser_operator(info):
            return denied
    except Exception:
        return denied
    return None


def require_authority(space_id, action='read', *, operator=False, _identity=None, store_mode=False):
    if refusal(space_id, action, operator=operator, _identity=_identity,
               store_mode=store_mode) is not None:
        raise ArchiveError('backup_authority_refused')


class GuardedStorage:
    """Re-prove current browser authority before each ordinary storage call.

    The existing service owns locks/cancellation/settlement. A lost grant blocks
    later calls without rolling back already issued effects or deleting evidence.
    """
    def __init__(self, inner, space_id, action, identity, operator=False, store_mode=False, prove=None):
        self.inner, self.space_id, self.action, self.operator = inner, space_id, action, operator
        self.store_mode = store_mode
        # Owned snapshot work can outlive the HTTP context, but never its rights.
        self.identity = dict(identity)
        # A caller-supplied proof replaces the grant-only check; it must be at
        # least as strict (#1994: browser delete also re-proves the space row).
        self.prove = prove

    def _check(self):
        if self.prove is not None:
            self.prove()
            return
        require_authority(self.space_id, self.action, operator=self.operator,
                          _identity=self.identity, store_mode=self.store_mode)

    def __getattr__(self, name):
        value = getattr(self.inner, name)
        if not callable(value) or name.startswith('_'):
            return value
        def guarded(*args, **kwargs):
            self._check()
            return value(*args, **kwargs)
        return guarded

    async def delete_many(self, keys):
        count = 0
        for offset in range(0, len(keys), 1000):
            self._check()
            count += await self.inner.delete_many(keys[offset:offset+1000])
        return count


def storage_for(space_id, action, *, operator=False, store_mode=False, prove=None):
    from ..core.backup import get_storage
    from .context import get_effective_token_info, is_browser
    storage = get_storage()
    info = get_effective_token_info()
    return (GuardedStorage(storage, space_id, action, info, operator, store_mode, prove)
            if is_browser(info) or prove is not None else storage)


def restore_refusal(space_id):
    """An uploaded archive targets an explicit new-space operator lifecycle.

    Source read is enforced at download. The destination reservation owner
    refuses any existing, deleted, foreign or unavailable destination; an
    archive cannot supply a grant, a session ceiling or a local binding.
    """
    from .context import get_effective_token_info, is_browser, ACCESS_DENIED
    info = get_effective_token_info()
    if not is_browser(info):
        return None
    try:
        from ..core.auth_runtime import get_auth_runtime
        from ..core.store_space_restore import admit_operator
        admit_operator(get_auth_runtime(), info, space_id)
        return None
    except Exception:
        pass
    return dict(status='error', code=ACCESS_DENIED,
                message='Archive restore requires current operator authority and an eligible new destination.')


class NativeRestore:
    """Private adapter to #1614's one B1 common-space lifecycle owner."""
    def __init__(self, info, space_id, request_sha256):
        from ..core.auth_runtime import get_auth_runtime
        self.runtime = get_auth_runtime()
        self.info, self.space_id, self.digest = dict(info), space_id, request_sha256
        self.binding_id = None

    def arguments(self):
        return dict(space_id=self.space_id, binding_id=self.binding_id, request_sha256=self.digest)

    async def reserve(self):
        owner = getattr(self.runtime.native, 'spaces', None)
        if owner is None or not hasattr(owner, 'reserve_empty'):
            raise ArchiveError('backup_profile_unavailable')
        result = await owner.reserve_empty(self.info, space_id=self.space_id, request_sha256=self.digest)
        if result.get('status') != 'reserved' or type(result.get('binding_id')) is not str:
            raise ArchiveError(result.get('code') or 'backup_restore_target')
        self.binding_id = result['binding_id']
        self.check()

    def physical_scope(self):
        from ..core.locks import get_lock_manager
        return get_lock_manager().space_lifecycle(self.space_id)

    def check(self):
        self.runtime.native.spaces.check_empty_reservation(self.info, **self.arguments())

    async def activate(self):
        # The backup engine holds no space-lifecycle lock here. The owner
        # reacquires lifecycle -> B1, validates the physical local marker and
        # commits the explicit creator grant/current-session ceiling itself.
        result = await self.runtime.native.spaces.activate_empty(self.info, **self.arguments())
        if result.get('status') != 'created':
            raise ArchiveError('backup_native_activation_refused')
