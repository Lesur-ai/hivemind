"""Inactive resource and software policy values; no authority is admitted."""

from dataclasses import dataclass
import re
from urllib.parse import urlsplit, parse_qsl, unquote

from .values import canonical_uuid, choice
from .authority_values import AuthorityValue, AUTHORITY_ACTORS, ResourceCeilingValue, space_id
from ._directory_validation import deny, text, integer, nested, sequence, https

RESOURCE_STATES = ("active", "revoking", "removed")


def digest(value):
    if type(value) is not str or not re.fullmatch(r"[0-9a-f]{64}", value):
        deny("software_digest")


def actions(value, minimum=1):
    sequence(value, lambda a: choice(a, ("read", "write", "manage")), minimum, 3)
    if tuple(sorted(value)) != value:
        deny("software_action_order")


def ceiling(value):
    sequence(value, lambda r: nested(r, (ResourceCeilingValue,)), 0, 128)
    if len({(r.resource_kind, r.resource_id) for r in value}) != len(value):
        deny("software_ceiling_duplicate")


@dataclass(frozen=True, slots=True, repr=False)
class CapabilityScopes:
    actions: tuple[str, ...]
    capability_flags: tuple[str, ...]
    operator_scope: str

    def __post_init__(self):
        actions(self.actions, 0)
        sequence(self.capability_flags, lambda f: choice(f, ("ingest", "personal-maintenance", "publish")), 0, 3)
        if tuple(sorted(self.capability_flags)) != self.capability_flags:
            deny("software_scope_order")
        choice(self.operator_scope, ("none", "deployment_operator"))


@dataclass(frozen=True, slots=True, repr=False)
class SoftwareSecretReference:
    store_kind: str
    store_id: str
    secret_id: str
    secret_version_id: str
    purpose: str

    def __post_init__(self):
        choice(self.store_kind, ("encrypted_storage", "vault"))
        for value in (self.store_id, self.secret_id, self.secret_version_id):
            canonical_uuid(value)
        choice(self.purpose, ("oauth_client_secret", "oidc_login_transaction", "oidc_upstream_session", "oidc_admission_proof", "oidc_exchange_start", "local_credential"))


def secret(value, purpose):
    nested(value, (SoftwareSecretReference,))
    if value.purpose != purpose:
        deny("software_secret_purpose")


@dataclass(frozen=True, slots=True, repr=False)
class ProjectAuthorityValue(AuthorityValue):
    project_id: str
    display_name: str
    status: str

    def __post_init__(self):
        AuthorityValue.__post_init__(self)
        canonical_uuid(self.project_id)
        text(self.display_name, 256)
        choice(self.status, ("active", "suspended", "deleted"))


@dataclass(frozen=True, slots=True, repr=False)
class SpaceProjectAuthorityValue(AuthorityValue):
    binding_id: str
    space_id: str
    project_id: str
    status: str

    def __post_init__(self):
        AuthorityValue.__post_init__(self)
        canonical_uuid(self.binding_id)
        canonical_uuid(self.project_id)
        space_id(self.space_id)
        choice(self.status, RESOURCE_STATES)


@dataclass(frozen=True, slots=True, repr=False)
class ResourceGrantAuthorityValue(AuthorityValue):
    grant_id: str
    recipient_kind: str
    recipient_id: str
    resource_kind: str
    resource_id: str
    actions: tuple[str, ...]
    status: str

    def __post_init__(self):
        AuthorityValue.__post_init__(self)
        canonical_uuid(self.grant_id)
        canonical_uuid(self.recipient_id)
        choice(self.recipient_kind, ("user", "agent", "service_account", "group"))
        choice(self.resource_kind, ("space", "project"))
        canonical_uuid(self.resource_id) if self.resource_kind == "project" else space_id(self.resource_id)
        actions(self.actions)
        choice(self.status, RESOURCE_STATES)


@dataclass(frozen=True, slots=True, repr=False)
class PersonalSpaceAuthorityValue(AuthorityValue):
    binding_id: str
    user_id: str
    space_id: str
    provisioning_state: str
    operation_id: str

    def __post_init__(self):
        AuthorityValue.__post_init__(self)
        for value in (self.binding_id, self.user_id, self.operation_id):
            canonical_uuid(value)
        space_id(self.space_id)
        choice(self.provisioning_state, ("pending", "committed", "recovery-required"))


@dataclass(frozen=True, slots=True, repr=False)
class ManualDeploymentSource:
    kind: str

    def __post_init__(self):
        choice(self.kind, ("manual",))


@dataclass(frozen=True, slots=True, repr=False)
class ScimDeploymentSource:
    kind: str
    scim_connection_id: str
    scim_group_resource_id: str
    mapping_id: str
    mapping_revision: int
    mapping_policy_sha256: str

    def __post_init__(self):
        choice(self.kind, ("scim_mapping",))
        canonical_uuid(self.scim_connection_id)
        text(self.scim_group_resource_id, 512)
        canonical_uuid(self.mapping_id)
        integer(self.mapping_revision)
        digest(self.mapping_policy_sha256)


@dataclass(frozen=True, slots=True, repr=False)
class DeploymentGrantAuthorityValue(AuthorityValue):
    deployment_grant_id: str
    target_kind: str
    target_id: str
    capability: str
    issuing_operator: object
    source: object
    status: str

    def __post_init__(self):
        AuthorityValue.__post_init__(self)
        canonical_uuid(self.deployment_grant_id)
        choice(self.target_kind, ("user", "group"))
        canonical_uuid(self.target_id)
        choice(self.capability, ("deployment_operator",))
        nested(self.issuing_operator, AUTHORITY_ACTORS)
        nested(self.source, (ManualDeploymentSource, ScimDeploymentSource))
        choice(self.status, RESOURCE_STATES)


def callback(value):
    text(value, 2048)
    if any(c.isspace() for c in value) or "\\" in value:
        deny("software_callback")
    try:
        parsed = urlsplit(value)
        if parsed.username is not None or parsed.password is not None or "#" in value:
            deny("software_callback")
        if parsed.scheme == "https":
            https(value)
        elif parsed.scheme == "http":
            if parsed.hostname not in ("127.0.0.1", "::1", "localhost") or parsed.port is None or not 1 <= parsed.port <= 65535:
                deny("software_loopback")
            host = "[::1]" if parsed.hostname == "::1" else parsed.hostname
            if not value.startswith("http://") or parsed.netloc != host + ":" + str(parsed.port):
                deny("software_loopback")
        elif not re.fullmatch(r"[a-z][a-z0-9+\-]*(?:\.[a-z0-9+\-]+)+", parsed.scheme):
            deny("software_private_scheme")
        if ";" in unquote(parsed.query) or any(k.lower() in ("password", "client_secret", "access_token", "id_token")
                                              for k, _ in parse_qsl(parsed.query, keep_blank_values=True)):
            deny("software_callback_query")
        if not value.startswith(parsed.scheme + ":"):
            deny("software_callback")
        return parsed
    except (ValueError, UnicodeError):
        deny("software_callback")


@dataclass(frozen=True, slots=True, repr=False)
class ExactRedirectRule:
    kind: str
    uri: str

    def __post_init__(self):
        choice(self.kind, ("exact_https", "native_private_scheme"))
        parsed = callback(self.uri)
        if (self.kind == "exact_https") != (parsed.scheme == "https") or parsed.scheme == "http":
            deny("software_redirect_kind")


@dataclass(frozen=True, slots=True, repr=False)
class LoopbackRedirectRule:
    kind: str
    host_kind: str
    path: str
    query: str | None

    def __post_init__(self):
        choice(self.kind, ("native_loopback",))
        choice(self.host_kind, ("ipv4", "ipv6", "localhost"))
        text(self.path, 2048)
        if not self.path.startswith("/") or any(c in self.path for c in "?#\\"):
            deny("software_loopback_path")
        if self.query is not None:
            text(self.query, 2048)
            if "#" in self.query:
                deny("software_loopback_query")
        callback("http://localhost:1" + self.path + ("?" + self.query if self.query is not None else ""))


@dataclass(frozen=True, slots=True, repr=False)
class ClientMetadataSource:
    kind: str
    metadata_sha256: str
    document_uri: str | None
    registration_operation_id: str | None

    def __post_init__(self):
        choice(self.kind, ("static", "cimd", "dcr"))
        digest(self.metadata_sha256)
        if self.kind == "cimd":
            https(self.document_uri)
        elif self.document_uri is not None:
            deny("software_metadata_uri")
        if self.kind == "dcr":
            canonical_uuid(self.registration_operation_id)
        elif self.registration_operation_id is not None:
            deny("software_metadata_operation")


@dataclass(frozen=True, slots=True, repr=False)
class PublicClientVerification:
    jwks_uri: str
    jwks_sha256: str
    keyset_version: str
    allowed_algorithms: tuple[str, ...]

    def __post_init__(self):
        https(self.jwks_uri)
        digest(self.jwks_sha256)
        canonical_uuid(self.keyset_version)
        sequence(self.allowed_algorithms, lambda a: choice(a, ("RS256", "PS256", "ES256", "EdDSA")), 1, 4)
        if tuple(sorted(self.allowed_algorithms)) != self.allowed_algorithms:
            deny("software_algorithm_order")


@dataclass(frozen=True, slots=True, repr=False)
class OAuthClientAuthorityValue(AuthorityValue):
    client_record_id: str
    protocol_client_id: str
    status: str
    registration_mode: str
    client_kind: str
    auth_method: str
    auth_secret_ref: SoftwareSecretReference | None
    public_verification: PublicClientVerification | None
    redirect_rules: tuple[object, ...]
    resources: tuple[str, ...]
    allowed_scopes: CapabilityScopes
    pkce_method: str
    metadata_source: ClientMetadataSource
    operator_registration_policy_sha256: str

    def __post_init__(self):
        AuthorityValue.__post_init__(self)
        canonical_uuid(self.client_record_id)
        text(self.protocol_client_id, 512)
        choice(self.status, ("active", "disabled", "tombstoned"))
        choice(self.registration_mode, ("static", "cimd", "dcr"))
        choice(self.client_kind, ("web_public", "web_confidential", "native_public", "native_confidential"))
        choice(self.auth_method, ("none", "client_secret_basic", "client_secret_post", "private_key_jwt"))
        if (self.client_kind in ("web_public", "native_public")) != (self.auth_method == "none"):
            deny("software_client_auth")
        if self.auth_method in ("client_secret_basic", "client_secret_post"):
            secret(self.auth_secret_ref, "oauth_client_secret")
        elif self.auth_secret_ref is not None:
            deny("software_public_secret")
        if self.auth_method == "private_key_jwt":
            nested(self.public_verification, (PublicClientVerification,))
        elif self.public_verification is not None:
            deny("software_public_verification")
        sequence(self.redirect_rules, lambda r: nested(r, (ExactRedirectRule, LoopbackRedirectRule)), 1, 128)
        if self.client_kind in ("web_public", "web_confidential") and any(r.kind != "exact_https" for r in self.redirect_rules):
            deny("software_native_redirect")
        sequence(self.resources, lambda r: https(r), 1, 128)
        nested(self.allowed_scopes, (CapabilityScopes,))
        choice(self.pkce_method, ("S256",))
        nested(self.metadata_source, (ClientMetadataSource,))
        if self.metadata_source.kind != self.registration_mode:
            deny("software_metadata_mode")
        if self.registration_mode == "cimd" and self.metadata_source.document_uri != self.protocol_client_id:
            deny("software_metadata_client_id")
        digest(self.operator_registration_policy_sha256)
