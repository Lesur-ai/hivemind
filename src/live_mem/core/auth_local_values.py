"""Closed local-credential transitions in the existing native journal."""
from dataclasses import dataclass
import re
from hivemind_identity.values import canonical_uuid, choice
from hivemind_identity._directory_validation import integer, nested, text, utc
from hivemind_identity.authority_values import token_hash
from hivemind_identity.resource_values import SoftwareSecretReference, secret, digest


@dataclass(frozen=True, slots=True, repr=False)
class LocalSessionIssue:
    session_id: str
    cookie_hash: str
    csrf_hash: str
    authentication_at_utc: str
    expires_at_utc: str
    operator_scope: str
    manage: int

    def __post_init__(self):
        canonical_uuid(self.session_id)
        token_hash(self.cookie_hash)
        token_hash(self.csrf_hash)
        utc(self.authentication_at_utc)
        utc(self.expires_at_utc)
        choice(self.operator_scope, ('none', 'deployment_operator'))
        integer(self.manage, 0, 1)


@dataclass(frozen=True, slots=True, repr=False)
class PersistentLocalSessionIssue(LocalSessionIssue):
    original_not_after_utc: str

    def __post_init__(self):
        LocalSessionIssue.__post_init__(self)
        if not utc(self.authentication_at_utc) < utc(self.expires_at_utc) <= utc(self.original_not_after_utc):
            raise ValueError('local_session_bound')


@dataclass(frozen=True, slots=True, repr=False)
class ReclaimLocalSessionIssue(PersistentLocalSessionIssue):
    replaced_session_id: str

    def __post_init__(self):
        PersistentLocalSessionIssue.__post_init__(self)
        canonical_uuid(self.replaced_session_id)


@dataclass(frozen=True, slots=True, repr=False)
class LocalUpdate:
    credential_id: str
    user_id: str
    mode: str
    expected_revision: int
    email: str
    status: str
    state_ref: SoftwareSecretReference
    state_sha256: str
    new_user_fence_id: str | None
    domain_id: str | None
    session: LocalSessionIssue | None
    admission_proof: str

    def __post_init__(self):
        canonical_uuid(self.credential_id)
        canonical_uuid(self.user_id)
        for value in (self.new_user_fence_id, self.domain_id):
            if value is not None:
                canonical_uuid(value)
        choice(self.mode, ('create', 'bind', 'reset', 'disable', 'enroll', 'start', 'failed',
                           'signin', 'recover', 'replace', 'password', 'codes', 'stepup'))
        integer(self.expected_revision, 0)
        text(self.email, 320)
        choice(self.status, ('setup', 'active', 'disabled'))
        secret(self.state_ref, 'local_credential')
        digest(self.state_sha256)
        if type(self.admission_proof) is not str or not re.fullmatch(r'[0-9a-f]{56}', self.admission_proof):
            raise ValueError('local_admission_proof')
        if self.session is not None:
            nested(self.session, (LocalSessionIssue, PersistentLocalSessionIssue, ReclaimLocalSessionIssue))
