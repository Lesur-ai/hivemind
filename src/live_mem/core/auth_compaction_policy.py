"""The instance policy's maintenance identity: automatic consolidation and the compaction after it.

The deployment, not a person, runs automatic maintenance (#3721). Its effects are
admitted under this closed value and audited as the deployment
(``system``/``system``, with the worker fence), through the existing
purpose-bound maintenance path (``MaintenanceStorage``, ``maintenance_scope``,
store lease and same-transaction audit):

- purpose ``consolidate``: an automatic consolidation the producer admitted when
  the space reached its effective threshold (the space's override, otherwise
  ``AUTO_CONSOLIDATION_THRESHOLD``);
- purpose ``compact``: the compaction that follows a successful consolidation,
  whoever started it, under ``MID_AUTO_COMPACT`` (#2287). The caller lends it no
  right and gains none.

No request, tool or job payload constructs this value. The durable queue builds
it for an automatic job and stores only its subject (space, incarnation,
purpose); ``job_identity.restore_job_identity`` rebuilds it only for an
automatic ``note_threshold`` consolidation job. Every effect re-checks the
policy and the space (``store_admit_policy``).
"""
from dataclasses import dataclass

from hivemind_identity.authority_values import ResourceCeilingValue, space_id
from hivemind_identity.worker_values import CoreWorkerValue
from hivemind_identity._directory_validation import deny, nested, sequence, utc

from .control_errors import ControlError

POLICY_PURPOSES = ('consolidate', 'compact')


@dataclass(frozen=True, slots=True, repr=False)
class PolicyMaintenanceIdentity:
    space_id: str
    space_created_at: str
    purpose: str = 'compact'

    def __post_init__(self):
        space_id(self.space_id)
        utc(self.space_created_at)
        if self.purpose not in POLICY_PURPOSES:
            deny('control_input')


@dataclass(frozen=True, slots=True, repr=False)
class PolicyMaintenanceTicketRequest:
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
        if self.maintenance_purpose not in POLICY_PURPOSES:
            deny('control_input')


def policy_ticket_request(identity, space, instance_id):
    return PolicyMaintenanceTicketRequest(identity.space_created_at,
        (ResourceCeilingValue('space', space, ('manage', 'read', 'write')),), CoreWorkerValue('core', instance_id),
        identity.purpose)


def effective_threshold(reader, tenant_id, space):
    """The space's automatic consolidation threshold and its source (``space`` or ``instance``).

    The override row counts only for the space's current incarnation; a row left by an earlier
    incarnation of the same ID is inert, so that space inherits the instance setting.
    """
    from ..config import get_settings
    q = reader.scoped(tenant_id)
    row = q.get('spaces', (space,))
    override = q.get('space_auto_consolidation', (tenant_id, space))
    if row is not None and override is not None and override['space_incarnation'] == row['created_at']:
        return override['threshold'], 'space'
    from .auth_automation import instance_threshold
    return instance_threshold(get_settings()), 'instance'


def store_admit_policy(reader, identity, space, selected, *, require_manage=False):
    """Re-check, at every effect, that the instance policy still covers this space."""
    from ..config import get_settings
    if (type(identity) is not PolicyMaintenanceIdentity or selected or require_manage
            or identity.space_id != space
            or identity.purpose == 'compact' and not get_settings().mid_auto_compact):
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
    if identity.purpose == 'consolidate' and effective_threshold(reader, owners[0][0]['tenant_id'], space)[0] <= 0:
        # Disabled by the space or by the instance: the next effect of a running job stops here.
        raise ControlError('control_authority')


async def policy_identity(space, purpose='compact'):
    """The instance policy's identity for the current incarnation of ``space``."""
    from hivemind_authority.loader import offload_read
    from .auth_runtime import get_auth_runtime
    runtime = get_auth_runtime()
    if getattr(runtime, 'authority', None) is None:
        raise ControlError('control_authority')
    snapshot = await offload_read(runtime.authority, runtime.authority_snapshot)
    rows = [row for row in snapshot.tables['spaces'] if row['space_id'] == space]
    if len(rows) != 1:
        raise ControlError('control_authority')
    return PolicyMaintenanceIdentity(space, rows[0]['created_at'], purpose)


async def policy_compaction_identity(space):
    """The follow-up compaction identity (#2287)."""
    return await policy_identity(space, 'compact')
