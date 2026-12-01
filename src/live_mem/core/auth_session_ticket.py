"""The operation-scoped commit request of a signed-in browser session (#1612).

A session ticket is the user's own, never an agent's: it names the user, the
session and its OIDC/local binding, and the exact space actions of one durable
effect. Rights are not carried here; every admission and last check re-reads
the session and the user's current grants. Nothing in this module grants.
"""
from dataclasses import dataclass

from hivemind_identity._directory_validation import nested, sequence
from hivemind_identity.authority_values import ResourceCeilingValue
from hivemind_identity.worker_values import CoreWorkerValue, GraphWorkerValue, MeshWorkerValue
from hivemind_identity.reference_values import CredentialReferenceValue
from hivemind_identity.directory_values import UserOperatorReference
from hivemind_identity.values import canonical_uuid
from hivemind_identity._directory_validation import deny


@dataclass(frozen=True, slots=True, repr=False)
class SessionTicketRequest:
    user_id: str
    session_id: str
    binding_id: str | None  # OIDC binding; None for a local password+TOTP session (#1597)
    resource_scope: tuple[ResourceCeilingValue, ...]
    worker_ref: object

    def __post_init__(self):
        for value in (self.user_id, self.session_id):
            canonical_uuid(value)
        if self.binding_id is not None:
            canonical_uuid(self.binding_id)
        sequence(self.resource_scope, lambda r: nested(r, (ResourceCeilingValue,)), 0, 128)
        keys = [(r.resource_kind, r.resource_id) for r in self.resource_scope]
        if len(set(keys)) != len(keys):
            deny('control_scope_duplicate')
        nested(self.worker_ref, (CoreWorkerValue, GraphWorkerValue, MeshWorkerValue))

    @property
    def actor(self):
        return UserOperatorReference('user', self.user_id)

    @property
    def credential_ref(self):
        return CredentialReferenceValue('session', self.session_id)


def is_session_request(request):
    return type(request) is SessionTicketRequest


LEVEL_ACTIONS = {'write': ('read', 'write'), 'manage': ('manage', 'read', 'write')}


@dataclass(frozen=True, slots=True, repr=False)
class SessionIdentity:
    """The signed-in person behind one gated mutation call, at one commit level.

    Identity fields only (the same as the Portal browser identity); the level
    is the tool's own (``MANAGED_COMMIT_LEVELS``). It never carries rights.
    """
    user_id: str
    session_id: str
    binding_id: str | None
    level: str

    def __post_init__(self):
        for value in (self.user_id, self.session_id):
            canonical_uuid(value)
        if self.binding_id is not None:
            canonical_uuid(self.binding_id)
        if self.level not in LEVEL_ACTIONS:
            deny('control_input')

    @property
    def actions(self):
        return LEVEL_ACTIONS[self.level]

    @classmethod
    def of(cls, info, level):
        return cls(info.get('user_id'), info.get('session_id'), info.get('binding_id'), level)
