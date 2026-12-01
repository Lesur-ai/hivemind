"""The operation-scoped commit request of one managed agent credential.

It names the agent, its credential and association revision, and the exact
space actions of one durable effect. Rights are not carried here: every
admission and last check re-reads the authority store. Nothing in this module
grants.
"""
from dataclasses import dataclass

from hivemind_identity._directory_validation import deny, integer, nested, sequence
from hivemind_identity.authority_values import ResourceCeilingValue
from hivemind_identity.values import canonical_uuid
from hivemind_identity.worker_values import CoreWorkerValue, GraphWorkerValue, MeshWorkerValue


@dataclass(frozen=True, slots=True, repr=False)
class TicketRequest:
    agent_id: str
    credential_id: str
    expected_association_revision: int
    resource_scope: tuple[ResourceCeilingValue, ...]
    worker_ref: object

    def __post_init__(self):
        canonical_uuid(self.agent_id)
        canonical_uuid(self.credential_id)
        integer(self.expected_association_revision)
        sequence(self.resource_scope, lambda r: nested(r, (ResourceCeilingValue,)), 0, 128)
        keys = [(r.resource_kind, r.resource_id) for r in self.resource_scope]
        if len(set(keys)) != len(keys):
            deny('control_scope_duplicate')
        nested(self.worker_ref, (CoreWorkerValue, GraphWorkerValue, MeshWorkerValue))
