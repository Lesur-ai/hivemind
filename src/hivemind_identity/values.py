"""Closed immutable identity values; no persistence or authorization decisions."""

from dataclasses import dataclass, fields
from uuid import UUID, RFC_4122


class IdentityValidationError(ValueError):
    """Safe fixed-code diagnostic: never contains supplied keys or values."""


def canonical_uuid(value: object) -> str:
    if type(value) is not str:
        raise IdentityValidationError("identity_uuid_type")
    try:
        parsed = UUID(value)
    except ValueError:
        raise IdentityValidationError("identity_uuid_invalid") from None
    if str(parsed) != value or parsed.int == 0 or parsed.variant != RFC_4122:
        raise IdentityValidationError("identity_uuid_noncanonical")
    return value


def revision(value: object) -> int:
    if type(value) is not int or value < 0:
        raise IdentityValidationError("identity_revision_invalid")
    return value


def choice(value: object, allowed: tuple[str, ...]) -> str:
    if type(value) is not str or value not in allowed:
        raise IdentityValidationError("identity_vocabulary_invalid")
    return value


_STATUSES = ("pending", "active", "suspended", "deleted")


@dataclass(frozen=True, slots=True)
class UserIdentity:
    """Identity portion only; lifecycle authority/email/provenance are not here."""

    user_id: str
    status: str
    revision: int

    def __post_init__(self):
        canonical_uuid(self.user_id)
        choice(self.status, _STATUSES)
        revision(self.revision)


@dataclass(frozen=True, slots=True)
class ServiceAccountIdentity:
    """Explicit separate principal value, never a synthetic standalone owner."""

    service_account_id: str
    status: str
    revision: int

    def __post_init__(self):
        canonical_uuid(self.service_account_id)
        choice(self.status, _STATUSES)
        revision(self.revision)


@dataclass(frozen=True, slots=True)
class AgentIdentity:
    """Immutable identity portion with an explicit, optional current association."""

    agent_id: str
    status: str
    revision: int
    authority_mode: str
    association_kind: str
    associated_principal_id: str | None
    association_revision: int

    def __post_init__(self):
        canonical_uuid(self.agent_id)
        choice(self.status, _STATUSES)
        revision(self.revision)
        revision(self.association_revision)
        choice(self.authority_mode, ("auth17", "legacy", "operator-internal"))
        choice(self.association_kind, ("none", "user", "service_account"))
        if self.association_kind == "none":
            if self.associated_principal_id is not None:
                raise IdentityValidationError("identity_association_invalid")
        else:
            canonical_uuid(self.associated_principal_id)
            if self.authority_mode != "auth17":
                raise IdentityValidationError("identity_association_mode_invalid")


@dataclass(frozen=True, slots=True)
class MemberReference:
    """A typed group-member reference, not a membership record or grant."""

    member_kind: str
    member_id: str

    def __post_init__(self):
        choice(self.member_kind, ("user", "agent"))
        canonical_uuid(self.member_id)


@dataclass(frozen=True, slots=True)
class IdentitySet:
    """Fully validated identity values only; deliberately not an AUTH17 store."""

    users: tuple[UserIdentity, ...]
    service_accounts: tuple[ServiceAccountIdentity, ...]
    agents: tuple[AgentIdentity, ...]
    member_references: tuple[MemberReference, ...]

    def __post_init__(self):
        collections = (
            (self.users, UserIdentity), (self.service_accounts, ServiceAccountIdentity),
            (self.agents, AgentIdentity), (self.member_references, MemberReference),
        )
        if any(type(rows) is not tuple for rows, _ in collections):
            raise IdentityValidationError("identity_collection_type")
        if sum(len(rows) for rows, _ in collections) > 10_000:
            raise IdentityValidationError("identity_capacity")
        if any(type(row) is not model for rows, model in collections for row in rows):
            raise IdentityValidationError("identity_collection_entry_type")
        for rows, _ in collections:
            for row in rows:
                row.__post_init__()
        users = {row.user_id for row in self.users}
        services = {row.service_account_id for row in self.service_accounts}
        agents = {row.agent_id for row in self.agents}
        if len(users | services | agents) != len(self.users) + len(self.service_accounts) + len(self.agents):
            raise IdentityValidationError("identity_id_duplicate")
        for agent in self.agents:
            targets = users if agent.association_kind == "user" else services
            if agent.association_kind != "none" and agent.associated_principal_id not in targets:
                raise IdentityValidationError("identity_association_dangling")
        references = set()
        for member in self.member_references:
            targets = users if member.member_kind == "user" else agents
            if member.member_id not in targets:
                raise IdentityValidationError("identity_member_dangling")
            key = (member.member_kind, member.member_id)
            if key in references:
                raise IdentityValidationError("identity_member_duplicate")
            references.add(key)


def parse_identity_set(data: object) -> IdentitySet:
    """Reject the whole value set on any corruption; never repairs/drops fields."""
    models = (UserIdentity, ServiceAccountIdentity, AgentIdentity, MemberReference)
    names = ("users", "service_accounts", "agents", "member_references")
    if type(data) is not dict or set(data) != set(names):
        raise IdentityValidationError("identity_set_fields")
    if any(type(data[name]) is not list for name in names):
        raise IdentityValidationError("identity_collection_type")
    if sum(len(data[name]) for name in names) > 10_000:
        raise IdentityValidationError("identity_capacity")
    collections = []
    for name, model in zip(names, models):
        expected = {field.name for field in fields(model)}
        rows = []
        for raw in data[name]:
            if type(raw) is not dict or set(raw) != expected:
                raise IdentityValidationError("identity_value_fields")
            rows.append(model(**raw))
        collections.append(tuple(rows))
    return IdentitySet(*collections)
