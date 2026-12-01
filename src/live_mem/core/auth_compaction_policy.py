"""Instance-policy authority for the compaction that follows a consolidation (#2287).

After a successful consolidation that processed notes, the instance policy
(``MID_AUTO_COMPACT`` and the space's MID threshold) compacts the bank. The
caller that started the consolidation does not lend its rights to this
follow-up and gains none: the effects are admitted under this closed value,
audited as the deployment (``system``/``system``), through the existing
purpose-bound maintenance path (``MaintenanceStorage``, ``maintenance_scope``
purpose ``compact``, store lease and same-transaction audit).

No request, job payload or tool constructs this value: only the consolidation
queues create it, under the consolidation lock, after the consolidation's own
result is recorded. It is never persisted or restored.
"""
from dataclasses import dataclass

from hivemind_identity.authority_values import ResourceCeilingValue, space_id
from hivemind_identity.worker_values import CoreWorkerValue
from hivemind_identity._directory_validation import deny, nested, sequence, utc

from .control_errors import ControlError


@dataclass(frozen=True, slots=True, repr=False)
class PolicyCompactionIdentity:
    space_id: str
    space_created_at: str
    purpose: str = 'compact'

    def __post_init__(self):
        space_id(self.space_id)
        utc(self.space_created_at)
        if self.purpose != 'compact':
            deny('control_input')


@dataclass(frozen=True, slots=True, repr=False)
class PolicyCompactionTicketRequest:
    space_created_at: str
    resource_scope: tuple[ResourceCeilingValue, ...]
    worker_ref: object
    maintenance_purpose: str = 'compact'

    def __post_init__(self):
        utc(self.space_created_at)
        sequence(self.resource_scope, lambda r: nested(r, (ResourceCeilingValue,)), 1, 1)
        resource = self.resource_scope[0]
        if resource.resource_kind != 'space' or resource.actions != ('manage', 'read', 'write'):
            deny('control_input')
        nested(self.worker_ref, (CoreWorkerValue,))
        if self.maintenance_purpose != 'compact':
            deny('control_input')


def policy_ticket_request(identity, space, instance_id):
    return PolicyCompactionTicketRequest(identity.space_created_at,
        (ResourceCeilingValue('space', space, ('manage', 'read', 'write')),), CoreWorkerValue('core', instance_id))


def store_admit_policy(reader, identity, space, selected, *, require_manage=False):
    """Re-check, at every effect, that the instance policy still covers this space."""
    from ..config import get_settings
    if (type(identity) is not PolicyCompactionIdentity or selected or require_manage
            or identity.space_id != space or not get_settings().mid_auto_compact):
        raise ControlError('control_authority')
    owners = [(tenant, row) for tenant, row in ((tenant, reader.scoped(tenant['tenant_id']).get('spaces', (space,)))
                                                for tenant in reader.scan('tenants')) if row is not None]
    rows = [row for _, row in owners]
    # A suspended tenant stops every caller's effects, this policy's included.
    if (len(owners) != 1 or owners[0][0]['status'] != 'active'
            or rows[0]['status'] != 'active' or rows[0]['retired_at'] is not None
            or rows[0]['created_at'] != identity.space_created_at
            or rows[0]['mesh_bound'] or rows[0]['mesh_transition_id'] is not None):
        raise ControlError('control_authority')


async def policy_compaction_identity(space):
    """The follow-up identity for the current incarnation of ``space``."""
    from hivemind_authority.loader import offload_read
    from .auth_runtime import get_auth_runtime
    runtime = get_auth_runtime()
    if getattr(runtime, 'authority', None) is None:
        raise ControlError('control_authority')
    snapshot = await offload_read(runtime.authority, runtime.authority_snapshot)
    rows = [row for row in snapshot.tables['spaces'] if row['space_id'] == space]
    if len(rows) != 1:
        raise ControlError('control_authority')
    return PolicyCompactionIdentity(space, rows[0]['created_at'])
