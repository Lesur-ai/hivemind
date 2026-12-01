"""Closed token record values; no v2 reader, migration or current authority."""
from dataclasses import dataclass

from .authority_values import AuthorityValue, ManagedAgentCredentialValue, AUTHORITY_ACTORS, token_hash, space_id
from .values import canonical_uuid, choice
from ._directory_validation import deny, integer, nested, sequence


def opaque(value):
    if type(value) is not str or len(value) > 4096:
        deny("registry_legacy_text")
    try:
        value.encode("utf-8")
    except UnicodeError:
        deny("registry_legacy_text")


@dataclass(frozen=True, slots=True, repr=False)
class LegacyTokenPayload:
    hash: str
    name: str
    email: str
    permissions: tuple[str, ...]
    space_ids: tuple[str, ...]
    created_at: str
    expires_at: str | None
    last_used_at: str | None
    revoked: bool
    source_present_fields: tuple[str, ...]

    def __post_init__(self):
        token_hash(self.hash)
        for value in (self.name, self.email, self.created_at):
            opaque(value)
        for value in (self.expires_at, self.last_used_at):
            if value is not None:
                opaque(value)
        sequence(self.permissions, lambda v: choice(v, ("read", "write", "manage", "admin")), 0, 4)
        sequence(self.space_ids, space_id, 0, 2000)
        if "admin" in self.permissions and self.space_ids:
            deny("registry_legacy_admin_scope")
        if type(self.revoked) is not bool:
            deny("registry_legacy_bool")
        defaults = {"name": "", "email": "", "created_at": "", "expires_at": None,
                    "last_used_at": None, "revoked": False}
        sequence(self.source_present_fields, lambda v: choice(v, tuple(defaults)), 0, 6)
        if self.source_present_fields != tuple(sorted(self.source_present_fields)):
            deny("registry_legacy_presence_order")
        if any(getattr(self, key) != default for key, default in defaults.items()
               if key not in self.source_present_fields):
            deny("registry_legacy_absent_default")


@dataclass(frozen=True, slots=True, repr=False)
class ManagedTokenValue(ManagedAgentCredentialValue):
    capability_flags: tuple[str, ...]
    oauth_family_id: str | None

    def __post_init__(self):
        ManagedAgentCredentialValue.__post_init__(self)
        sequence(self.capability_flags, lambda v: choice(v, ("ingest", "personal-maintenance", "publish")), 0, 3)
        if self.capability_flags != tuple(sorted(self.capability_flags)):
            deny("registry_flags_order")
        if self.oauth_family_id is not None:
            canonical_uuid(self.oauth_family_id)


def legacy_fields(value, kind):
    AuthorityValue.__post_init__(value)
    choice(value.kind, (kind,))
    for identifier in (value.credential_id, value.principal_id, value.owner_id, value.inventory_operation_id):
        canonical_uuid(identifier)
    choice(value.principal_kind, ("agent",))
    choice(value.owner_kind, ("agent",))
    if value.owner_id != value.principal_id:
        deny("registry_legacy_owner")
    nested(value.issued_by, AUTHORITY_ACTORS)
    integer(value.expected_association_revision)
    choice(value.issued_association_kind, ("none",))
    if value.issued_associated_principal_id is not None:
        deny("registry_legacy_association")
    nested(value.legacy_payload, (LegacyTokenPayload,))


@dataclass(frozen=True, slots=True, repr=False)
class LegacyTokenValue(AuthorityValue):
    kind: str
    credential_id: str
    principal_kind: str
    principal_id: str
    owner_kind: str
    owner_id: str
    issued_by: object
    expected_association_revision: int
    issued_association_kind: str
    issued_associated_principal_id: str | None
    inventory_operation_id: str
    legacy_payload: LegacyTokenPayload

    def __post_init__(self):
        legacy_fields(self, "legacy")


@dataclass(frozen=True, slots=True, repr=False)
class InternalTokenValue(LegacyTokenValue):
    role: str
    transport_inventory_id: str

    def __post_init__(self):
        legacy_fields(self, "operator-internal")
        choice(self.role, ("internal-long",))
        canonical_uuid(self.transport_inventory_id)
        if set(self.legacy_payload.permissions) != {"read", "write"} or self.legacy_payload.space_ids:
            deny("registry_internal_scope")
