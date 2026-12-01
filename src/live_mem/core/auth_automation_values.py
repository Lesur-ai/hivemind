"""Automatic consolidation's exact input values; no browser worker credential."""
from dataclasses import dataclass

from hivemind_identity.authority_values import ResourceCeilingValue, space_id
from hivemind_identity.directory_values import UserOperatorReference
from hivemind_identity.worker_values import CoreWorkerValue
from hivemind_identity.values import canonical_uuid
from hivemind_identity._directory_validation import deny, integer, nested, sequence, utc


@dataclass(frozen=True, slots=True, repr=False)
class AutomaticPolicyConfigure:
    policy_id: str
    authorization_id: str
    user_id: str
    space_id: str
    space_created_at: str
    threshold: int | None
    expected_authorization_id: str | None

    def __post_init__(self):
        for identifier in (self.policy_id, self.authorization_id, self.user_id):
            canonical_uuid(identifier)
        if self.expected_authorization_id is not None:
            canonical_uuid(self.expected_authorization_id)
        if self.authorization_id == self.expected_authorization_id:
            deny('control_input')
        space_id(self.space_id)
        utc(self.space_created_at)
        if self.threshold is not None:
            integer(self.threshold, 0)


@dataclass(frozen=True, slots=True, repr=False)
class AutomaticIdentity:
    user_id: str
    authorization_id: str
    space_id: str
    space_created_at: str
    purpose: str = 'consolidate'

    def __post_init__(self):
        canonical_uuid(self.user_id)
        canonical_uuid(self.authorization_id)
        space_id(self.space_id)
        utc(self.space_created_at)
        if self.purpose not in ('consolidate', 'compact'):
            deny('control_input')


@dataclass(frozen=True, slots=True, repr=False)
class AutomationTicketRequest:
    user_id: str
    authorization_id: str
    space_created_at: str
    resource_scope: tuple[ResourceCeilingValue, ...]
    worker_ref: object
    maintenance_purpose: str = 'consolidate'

    def __post_init__(self):
        canonical_uuid(self.user_id)
        canonical_uuid(self.authorization_id)
        utc(self.space_created_at)
        sequence(self.resource_scope, lambda r: nested(r, (ResourceCeilingValue,)), 1, 1)
        resource = self.resource_scope[0]
        if resource.resource_kind != 'space' or resource.actions != ('manage', 'read', 'write'):
            deny('control_input')
        nested(self.worker_ref, (CoreWorkerValue,))
        if self.maintenance_purpose not in ('consolidate', 'compact'):
            deny('control_input')

    @property
    def actor(self):
        return UserOperatorReference('user', self.user_id)

    @property
    def credential_ref(self):
        return None
