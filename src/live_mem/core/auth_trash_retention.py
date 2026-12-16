"""System authority of the daily SHORT trash retention pass (#3759).

``SHORT_TRASH_RETENTION_DAYS`` is an instance setting: the system enforces it.
The retention pass deletes expired trash entries under this closed value,
audited as the deployment (``system``/``system``), through the existing MID
commit path (purpose ``trash-retention``, store lease, maintenance pause and
same-transaction audit). Its only admitted effect is the delete of one
``SPACE/trash/<id>.json`` entry (``auth_maintenance.maintenance_scope`` and
``hivemind_authority.audit.system_trash_target``).

No request, job payload or tool constructs this value: only the retention pass
creates it, from the current authority snapshot. It is never persisted.
"""
from dataclasses import dataclass

from hivemind_identity.authority_values import ResourceCeilingValue, space_id
from hivemind_identity.worker_values import CoreWorkerValue
from hivemind_identity._directory_validation import deny, nested, sequence, utc

from .control_errors import ControlError

PURPOSE = 'trash-retention'


@dataclass(frozen=True, slots=True, repr=False)
class TrashRetentionIdentity:
    space_id: str
    space_created_at: str
    purpose: str = PURPOSE

    def __post_init__(self):
        space_id(self.space_id)
        utc(self.space_created_at)
        if self.purpose != PURPOSE:
            deny('control_input')


@dataclass(frozen=True, slots=True, repr=False)
class TrashRetentionTicketRequest:
    space_created_at: str
    resource_scope: tuple[ResourceCeilingValue, ...]
    worker_ref: object
    maintenance_purpose: str = PURPOSE

    def __post_init__(self):
        utc(self.space_created_at)
        sequence(self.resource_scope, lambda r: nested(r, (ResourceCeilingValue,)), 1, 1)
        resource = self.resource_scope[0]
        if resource.resource_kind != 'space' or resource.actions != ('manage', 'read', 'write'):
            deny('control_input')
        nested(self.worker_ref, (CoreWorkerValue,))
        if self.maintenance_purpose != PURPOSE:
            deny('control_input')


def retention_ticket_request(identity, space, instance_id):
    return TrashRetentionTicketRequest(identity.space_created_at,
        (ResourceCeilingValue('space', space, ('manage', 'read', 'write')),), CoreWorkerValue('core', instance_id))


def store_admit_retention(reader, identity, space, selected, *, require_manage=False):
    """Re-check, at every effect, that the system may still purge this space."""
    if (type(identity) is not TrashRetentionIdentity or selected or require_manage
            or identity.space_id != space):
        raise ControlError('control_authority')
    owners = [(tenant, row) for tenant, row in ((tenant, reader.scoped(tenant['tenant_id']).get('spaces', (space,)))
                                                for tenant in reader.scan('tenants')) if row is not None]
    rows = [row for _, row in owners]
    # A suspended tenant stops every caller's effects, the system's included.
    if (len(owners) != 1 or owners[0][0]['status'] != 'active'
            or rows[0]['status'] != 'active' or rows[0]['retired_at'] is not None
            or rows[0]['created_at'] != identity.space_created_at
            or rows[0]['mesh_bound'] or rows[0]['mesh_transition_id'] is not None):
        raise ControlError('control_authority')
