"""Closed inactive authority values; historical validity is not admission."""

from dataclasses import dataclass
import re

from .values import canonical_uuid, choice, AgentIdentity, UserIdentity, ServiceAccountIdentity
from .email import EmailPolicy, normalize_email
from .directory_values import ACTORS, ScimLifecycleSource, LocalLifecycleSource
from ._directory_validation import deny, integer, text, utc, nested, sequence, token_issuer, https

PRINCIPAL_STATES = ("pending", "active", "suspended", "deleted")
BINDING_STATES = ("active", "disabled", "tombstoned")


@dataclass(frozen=True, slots=True, repr=False)
class AgentActorReference:
    kind: str
    agent_id: str

    def __post_init__(self):
        choice(self.kind, ("agent",))
        canonical_uuid(self.agent_id)


@dataclass(frozen=True, slots=True, repr=False)
class OidcConnectionActorReference:
    kind: str
    oidc_connection_id: str

    def __post_init__(self):
        choice(self.kind, ("oidc_connection",))
        canonical_uuid(self.oidc_connection_id)


AUTHORITY_ACTORS = ACTORS + (AgentActorReference,)
PROVENANCE_ACTORS = AUTHORITY_ACTORS + (OidcConnectionActorReference,)


@dataclass(frozen=True, slots=True, repr=False)
class AuthorityProvenance:
    created_by: object
    updated_by: object
    creation_operation_id: str
    last_operation_id: str
    purpose: str

    def __post_init__(self):
        nested(self.created_by, PROVENANCE_ACTORS)
        nested(self.updated_by, PROVENANCE_ACTORS)
        canonical_uuid(self.creation_operation_id)
        canonical_uuid(self.last_operation_id)
        text(self.purpose)


@dataclass(frozen=True, slots=True, repr=False)
class AuthorityValue:
    revision: int
    created_at_utc: str
    updated_at_utc: str
    provenance: AuthorityProvenance

    def __post_init__(self):
        integer(self.revision)
        if utc(self.created_at_utc) > utc(self.updated_at_utc):
            deny("timestamp_order")
        nested(self.provenance, (AuthorityProvenance,))
        if any(type(a) is OidcConnectionActorReference for a in
               (self.provenance.created_by, self.provenance.updated_by)):
            from . import transient_values
            allowed = (UserAuthorityValue, OidcBindingAuthorityValue, RetiredEmailKeyAuthorityValue,
                       transient_values.OidcLoginTransactionValue, transient_values.BrowserSessionAuthorityValue)
            if type(self) not in allowed:
                deny("oidc_actor_context")


@dataclass(frozen=True, slots=True, repr=False)
class EmailKeyValue:
    trust_domain_id: str
    normalization_policy_version: int
    canonical_email: str

    def __post_init__(self):
        canonical_uuid(self.trust_domain_id)
        integer(self.normalization_policy_version, 1, 2)
        if normalize_email(self.canonical_email, self.comparison_policy()).key[2] != self.canonical_email:
            deny("email_key_canonical")

    def comparison_policy(self):
        return EmailPolicy(self.trust_domain_id, self.normalization_policy_version,
                           "historical comparison only" if self.normalization_policy_version == 2 else None)

    def key(self):
        return (self.trust_domain_id, self.normalization_policy_version, self.canonical_email)


@dataclass(frozen=True, slots=True, repr=False)
class JitUserLifecycle:
    kind: str
    jit_policy_id: str

    def __post_init__(self):
        choice(self.kind, ("jit",))
        canonical_uuid(self.jit_policy_id)


@dataclass(frozen=True, slots=True, repr=False)
class LocalAuthoritySource:
    kind: str

    def __post_init__(self):
        choice(self.kind, ("local",))


@dataclass(frozen=True, slots=True, repr=False)
class ScimMembershipSource:
    kind: str
    scim_connection_id: str
    scim_group_resource_id: str
    scim_user_resource_id: str

    def __post_init__(self):
        choice(self.kind, ("scim",))
        canonical_uuid(self.scim_connection_id)
        text(self.scim_group_resource_id)
        text(self.scim_user_resource_id)


@dataclass(frozen=True, slots=True, repr=False)
class UserAuthorityValue(AuthorityValue):
    user_id: str
    status: str
    display_email: str
    email_key: EmailKeyValue
    trust_domain_id: str
    lifecycle_source: object

    def __post_init__(self):
        AuthorityValue.__post_init__(self)
        UserIdentity(self.user_id, self.status, self.revision)
        canonical_uuid(self.trust_domain_id)
        nested(self.email_key, (EmailKeyValue,))
        nested(self.lifecycle_source, (ScimLifecycleSource, JitUserLifecycle, LocalLifecycleSource))
        # Exact display syntax/policy is validated by the configured domain.
        if type(self.display_email) is not str or len(self.display_email) > 4096:
            deny("email_display")


@dataclass(frozen=True, slots=True, repr=False)
class ServiceAccountAuthorityValue(AuthorityValue):
    service_account_id: str
    status: str
    operator_creator: object
    purpose: str

    def __post_init__(self):
        AuthorityValue.__post_init__(self)
        ServiceAccountIdentity(self.service_account_id, self.status, self.revision)
        nested(self.operator_creator, ACTORS)
        text(self.purpose)


@dataclass(frozen=True, slots=True, repr=False)
class AgentAuthorityValue(AuthorityValue):
    agent_id: str
    status: str
    authority_mode: str
    display_name: str
    association_kind: str
    associated_principal_id: str | None
    association_revision: int
    provisioning_actor: object
    provisioning_purpose: str

    def __post_init__(self):
        AuthorityValue.__post_init__(self)
        AgentIdentity(self.agent_id, self.status, self.revision, self.authority_mode,
                      self.association_kind, self.associated_principal_id, self.association_revision)
        integer(self.association_revision)
        text(self.display_name, 128)
        nested(self.provisioning_actor, AUTHORITY_ACTORS)
        text(self.provisioning_purpose)


@dataclass(frozen=True, slots=True, repr=False)
class GroupAuthorityValue(AuthorityValue):
    group_id: str
    display_name: str
    status: str
    authority_source: object

    def __post_init__(self):
        AuthorityValue.__post_init__(self)
        canonical_uuid(self.group_id)
        text(self.display_name, 128)
        choice(self.status, PRINCIPAL_STATES)
        nested(self.authority_source, (LocalAuthoritySource, ScimLifecycleSource))


@dataclass(frozen=True, slots=True, repr=False)
class MembershipAuthorityValue(AuthorityValue):
    membership_id: str
    group_id: str
    member_kind: str
    member_id: str
    source: object
    status: str

    def __post_init__(self):
        AuthorityValue.__post_init__(self)
        for value in (self.membership_id, self.group_id, self.member_id):
            canonical_uuid(value)
        choice(self.member_kind, ("user", "agent"))
        choice(self.status, ("active", "revoking", "removed"))
        nested(self.source, (LocalAuthoritySource, ScimMembershipSource))
        if self.member_kind == "agent" and type(self.source) is not LocalAuthoritySource:
            deny("membership_agent_source")


@dataclass(frozen=True, slots=True, repr=False)
class OidcBindingAuthorityValue(AuthorityValue):
    binding_id: str
    oidc_connection_id: str
    issuer: str
    issuer_namespace: str
    subject: str
    user_id: str
    status: str

    def __post_init__(self):
        AuthorityValue.__post_init__(self)
        for value in (self.binding_id, self.oidc_connection_id, self.user_id):
            canonical_uuid(value)
        token_issuer(self.issuer)
        https(self.issuer_namespace, query=False)
        text(self.subject, 255)
        if not self.subject.isascii():
            deny("subject")
        choice(self.status, BINDING_STATES)


@dataclass(frozen=True, slots=True, repr=False)
class ScimBindingAuthorityValue(AuthorityValue):
    binding_id: str
    scim_connection_id: str
    resource_kind: str
    resource_id: str
    principal_id: str
    external_id: str | None
    status: str

    def __post_init__(self):
        AuthorityValue.__post_init__(self)
        for value in (self.binding_id, self.scim_connection_id, self.principal_id):
            canonical_uuid(value)
        choice(self.resource_kind, ("user", "group"))
        text(self.resource_id)
        if self.external_id is not None:
            text(self.external_id)
        choice(self.status, BINDING_STATES)


@dataclass(frozen=True, slots=True, repr=False)
class RetiredEmailKeyAuthorityValue(AuthorityValue):
    reservation_id: str
    email_key: EmailKeyValue
    former_user_id: str
    status: str

    def __post_init__(self):
        AuthorityValue.__post_init__(self)
        canonical_uuid(self.reservation_id)
        canonical_uuid(self.former_user_id)
        nested(self.email_key, (EmailKeyValue,))
        choice(self.status, ("reserved", "resolved"))


def space_id(value):
    if type(value) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", value):
        deny("space_id")


@dataclass(frozen=True, slots=True, repr=False)
class ResourceCeilingValue:
    resource_kind: str
    resource_id: str
    actions: tuple[str, ...]

    def __post_init__(self):
        choice(self.resource_kind, ("space", "project"))
        if self.resource_kind == "project":
            canonical_uuid(self.resource_id)
        else:
            space_id(self.resource_id)
        sequence(self.actions, lambda a: choice(a, ("read", "write", "manage")), 1, 3)


def credential_times(value, issued):
    start = utc(issued)
    if not utc(value.created_at_utc) <= start <= utc(value.updated_at_utc):
        deny("issuance_order")
    if not start < utc(value.expires_at_utc) <= utc(value.original_not_after_utc):
        deny("expiry_order")
    if value.revoked_at_utc is not None:
        if not start <= utc(value.revoked_at_utc) <= utc(value.updated_at_utc):
            deny("revocation_order")


def token_hash(value):
    if type(value) is not str or not re.fullmatch(r"sha256:[0-9a-f]{64}", value):
        deny("credential_hash")


@dataclass(frozen=True, slots=True, repr=False)
class ManagedAgentCredentialValue(AuthorityValue):
    hash: str
    credential_id: str
    kind: str
    principal_kind: str
    principal_id: str
    owner_kind: str
    owner_id: str
    issued_by: object
    issued_association_kind: str
    issued_associated_principal_id: str | None
    expected_association_revision: int
    resource_ceiling: tuple[ResourceCeilingValue, ...]
    operator_scope: str
    issued_at_utc: str
    original_not_after_utc: str
    expires_at_utc: str
    revoked_at_utc: str | None

    def __post_init__(self):
        AuthorityValue.__post_init__(self)
        token_hash(self.hash)
        for value in (self.credential_id, self.principal_id, self.owner_id):
            canonical_uuid(value)
        choice(self.principal_kind, ("agent",))
        choice(self.owner_kind, ("agent",))
        if self.owner_id != self.principal_id:
            deny("credential_owner")
        nested(self.issued_by, AUTHORITY_ACTORS)
        kinds = {"standalone-agent": "none", "user-agent": "user", "service-account-agent": "service_account"}
        choice(self.kind, tuple(kinds))
        choice(self.issued_association_kind, ("none", "user", "service_account"))
        if kinds[self.kind] != self.issued_association_kind:
            deny("issuance_kind")
        if self.issued_association_kind == "none":
            if self.issued_associated_principal_id is not None:
                deny("issuance_association")
        else:
            canonical_uuid(self.issued_associated_principal_id)
        integer(self.expected_association_revision)
        sequence(self.resource_ceiling, lambda r: nested(r, (ResourceCeilingValue,)), 0, 128)
        targets = [(r.resource_kind, r.resource_id) for r in self.resource_ceiling]
        if len(set(targets)) != len(targets):
            deny("ceiling_duplicate")
        choice(self.operator_scope, ("none", "deployment_operator"))
        if self.operator_scope != "none" and self.kind != "user-agent":
            deny("operator_scope")
        credential_times(self, self.issued_at_utc)


@dataclass(frozen=True, slots=True, repr=False)
class ProvisioningCredentialAuthorityValue(AuthorityValue):
    hash: str
    credential_id: str
    kind: str
    agent_id: str
    scim_connection_id: str
    issued_by: object
    actions: tuple[str, ...]
    original_not_after_utc: str
    expires_at_utc: str
    revoked_at_utc: str | None

    def __post_init__(self):
        AuthorityValue.__post_init__(self)
        token_hash(self.hash)
        for value in (self.credential_id, self.agent_id, self.scim_connection_id):
            canonical_uuid(value)
        choice(self.kind, ("scim-provisioner",))
        nested(self.issued_by, ACTORS)
        allowed = tuple(f"{kind}.{action}" for kind in ("users", "groups")
                        for action in ("read", "create", "replace", "patch", "delete"))
        sequence(self.actions, lambda a: choice(a, allowed), 1, 10)
        credential_times(self, self.created_at_utc)
