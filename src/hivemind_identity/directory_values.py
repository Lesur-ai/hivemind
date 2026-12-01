"""Closed immutable directory configuration, deliberately without authority."""

from dataclasses import dataclass
from datetime import timedelta
import re

from .email import EmailPolicy
from .values import canonical_uuid, choice
from ._directory_validation import (
    deny, domain, https, integer, nested, origin, private_network, sequence,
    text, token_issuer, utc, endpoint_origin,
)

STATES = ("active", "disabled", "tombstoned")
ASYMMETRIC = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512",
              "ES256", "ES384", "ES512", "EdDSA")
SYMMETRIC = ("HS256", "HS384", "HS512")


@dataclass(frozen=True, slots=True, repr=False)
class UserOperatorReference:
    kind: str
    user_id: str

    def __post_init__(self):
        choice(self.kind, ("user",))
        canonical_uuid(self.user_id)


@dataclass(frozen=True, slots=True, repr=False)
class LegacyOperatorReference:
    kind: str
    token_hash: str

    def __post_init__(self):
        choice(self.kind, ("legacy_operator",))
        if type(self.token_hash) is not str or not re.fullmatch("[0-9a-f]{64}", self.token_hash):
            deny("legacy_hash")


@dataclass(frozen=True, slots=True, repr=False)
class BootstrapOperatorReference:
    kind: str
    capability_id: str

    def __post_init__(self):
        choice(self.kind, ("bootstrap",))
        canonical_uuid(self.capability_id)


ACTORS = (UserOperatorReference, LegacyOperatorReference, BootstrapOperatorReference)


@dataclass(frozen=True, slots=True, repr=False)
class ConfigurationProvenance:
    origin: str
    created_by: UserOperatorReference | LegacyOperatorReference | BootstrapOperatorReference
    updated_by: UserOperatorReference | LegacyOperatorReference | BootstrapOperatorReference
    creation_operation_id: str
    last_operation_id: str
    purpose: str

    def __post_init__(self):
        choice(self.origin, ("operator_configured",))
        nested(self.created_by, ACTORS)
        nested(self.updated_by, ACTORS)
        canonical_uuid(self.creation_operation_id)
        canonical_uuid(self.last_operation_id)
        text(self.purpose)


@dataclass(frozen=True, slots=True, repr=False)
class SecretReference:
    store_kind: str
    store_id: str
    secret_id: str
    secret_version_id: str
    purpose: str

    def __post_init__(self):
        choice(self.store_kind, ("encrypted_storage", "vault"))
        for value in (self.store_id, self.secret_id, self.secret_version_id):
            canonical_uuid(value)
        choice(self.purpose, SECRET_PURPOSES)


SECRET_PURPOSES = ("oidc_client_secret", "oidc_client_private_key", "oidc_id_token_symmetric")


@dataclass(frozen=True, slots=True, repr=False)
class EnvSecretReference:
    """#1760 standalone variant: names a process environment variable only.

    A separate type keeps the v3 ``SecretReference`` field set and encoding
    unchanged; the v3 parser never builds this variant.
    """
    store_kind: str
    env_name: str
    purpose: str

    def __post_init__(self):
        choice(self.store_kind, ("env",))
        if type(self.env_name) is not str or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", self.env_name):
            deny("secret_env_name")
        choice(self.purpose, SECRET_PURPOSES)


SECRET_REFERENCES = (SecretReference, EnvSecretReference)


@dataclass(frozen=True, slots=True, repr=False)
class NetworkFetchPolicy:
    allowed_origins: tuple[str, ...]
    allowed_private_networks: tuple[str, ...]
    redirect_limit: int
    timeout_seconds: int
    max_response_bytes: int

    def __post_init__(self):
        sequence(self.allowed_private_networks, private_network, 0, 16)
        sequence(self.allowed_origins, lambda value: origin(value, self.allowed_private_networks), 1, 16)
        integer(self.redirect_limit, 0, 3)
        integer(self.timeout_seconds, 1, 30)
        integer(self.max_response_bytes, 1024, 1048576)


@dataclass(frozen=True, slots=True, repr=False)
class StoredEmailPolicy:
    version: int
    provider_guarantee: str | None

    def __post_init__(self):
        integer(self.version, 1, 2)
        if self.version == 1:
            if self.provider_guarantee is not None:
                deny("email_guarantee")
        else:
            text(self.provider_guarantee)


@dataclass(frozen=True, slots=True, repr=False)
class AllowedOidcIssuer:
    oidc_connection_id: str
    issuer: str

    def __post_init__(self):
        canonical_uuid(self.oidc_connection_id)
        token_issuer(self.issuer)


@dataclass(frozen=True, slots=True, repr=False)
class JitAdmissionPolicy:
    jit_policy_id: str
    revision: int
    status: str
    admission_mode: str
    admitted_email_domains: tuple[str, ...]
    provider_population_evidence: str | None
    not_before_utc: str
    not_after_utc: str
    initial_user_status: str
    default_resource_authority: str

    def __post_init__(self):
        canonical_uuid(self.jit_policy_id)
        integer(self.revision)
        choice(self.status, STATES)
        choice(self.admission_mode, ("verified_email_domains", "configured_issuer_population"))
        if self.admission_mode == "verified_email_domains":
            sequence(self.admitted_email_domains, domain, 1, 64)
            if self.provider_population_evidence is not None:
                deny("jit_evidence")
        else:
            sequence(self.admitted_email_domains, domain, 0, 0)
            text(self.provider_population_evidence)
        duration = utc(self.not_after_utc) - utc(self.not_before_utc)
        if not timedelta(0) < duration <= timedelta(days=366):
            deny("jit_window")
        choice(self.initial_user_status, ("active",))
        choice(self.default_resource_authority, ("none",))


@dataclass(frozen=True, slots=True, repr=False)
class ScimLifecycleSource:
    kind: str
    scim_connection_id: str

    def __post_init__(self):
        choice(self.kind, ("scim",))
        canonical_uuid(self.scim_connection_id)


@dataclass(frozen=True, slots=True, repr=False)
class LocalLifecycleSource:
    kind: str

    def __post_init__(self):
        choice(self.kind, ("local",))


@dataclass(frozen=True, slots=True, repr=False)
class JitLifecycleSource:
    kind: str
    policy: JitAdmissionPolicy

    def __post_init__(self):
        choice(self.kind, ("jit",))
        nested(self.policy, (JitAdmissionPolicy,))


@dataclass(frozen=True, slots=True, repr=False)
class ConfigurationRecord:
    display_name: str
    status: str
    revision: int
    created_at_utc: str
    updated_at_utc: str
    provenance: ConfigurationProvenance

    def __post_init__(self):
        self._check_record(standalone=False)

    def _check_record(self, standalone):
        text(self.display_name, 128)
        choice(self.status, STATES)
        integer(self.revision)
        if utc(self.created_at_utc) > utc(self.updated_at_utc):
            deny("timestamp_order")
        if not standalone:
            nested(self.provenance, (ConfigurationProvenance,))


@dataclass(frozen=True, slots=True, repr=False)
class TrustDomainConfiguration(ConfigurationRecord):
    trust_domain_id: str
    email_policy: StoredEmailPolicy
    lifecycle_source: ScimLifecycleSource | JitLifecycleSource | LocalLifecycleSource
    oidc_allowlist: tuple[AllowedOidcIssuer, ...]

    def __post_init__(self):
        ConfigurationRecord.__post_init__(self)
        canonical_uuid(self.trust_domain_id)
        nested(self.email_policy, (StoredEmailPolicy,))
        nested(self.lifecycle_source, (ScimLifecycleSource, JitLifecycleSource, LocalLifecycleSource))
        sequence(self.oidc_allowlist, lambda v: nested(v, (AllowedOidcIssuer,)),
                 0 if type(self.lifecycle_source) is LocalLifecycleSource else 1,
                 0 if type(self.lifecycle_source) is LocalLifecycleSource else 32)

    def email_comparison_policy(self):
        """The configured domain is the sole source of its comparison policy."""
        self.__post_init__()
        return EmailPolicy(self.trust_domain_id, self.email_policy.version,
                           self.email_policy.provider_guarantee)


@dataclass(frozen=True, slots=True, repr=False)
class TokenIssuerRule:
    value: str
    conformance: str
    evidence: str | None

    def __post_init__(self):
        token_issuer(self.value)
        choice(self.conformance, ("discovery_exact", "documented_provider_variant"))
        if self.conformance == "discovery_exact":
            if self.evidence is not None:
                deny("issuer_evidence")
            https(self.value, query=False)
        else:
            text(self.evidence)


@dataclass(frozen=True, slots=True, repr=False)
class DiscoveryEndpoints:
    kind: str
    discovery_url: str

    def __post_init__(self):
        choice(self.kind, ("discovery",))
        https(self.discovery_url)


@dataclass(frozen=True, slots=True, repr=False)
class StaticEndpoints:
    kind: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    userinfo_endpoint: str | None

    def __post_init__(self):
        choice(self.kind, ("static",))
        for url in (self.authorization_endpoint, self.token_endpoint, self.jwks_uri):
            https(url)
        if self.userinfo_endpoint is not None:
            https(self.userinfo_endpoint)


@dataclass(frozen=True, slots=True, repr=False)
class ClaimSelector:
    source: str
    pointer: str

    def __post_init__(self):
        choice(self.source, ("id_token", "userinfo"))
        text(self.pointer, 512)
        parts = self.pointer.split("/")[1:]
        if (not self.pointer.startswith("/") or not 1 <= len(parts) <= 8
                or any(not p or p.isdecimal() or "*" in p or re.search(r"~(?![01])", p) for p in parts)):
            deny("claim_pointer")


@dataclass(frozen=True, slots=True, repr=False)
class VerifiedEmailAttestation:
    kind: str
    selector: ClaimSelector
    encoding: str

    def __post_init__(self):
        choice(self.kind, ("verified_claim",))
        nested(self.selector, (ClaimSelector,))
        choice(self.encoding, ("boolean_true", "string_true"))


@dataclass(frozen=True, slots=True, repr=False)
class DocumentedEmailAttestation:
    kind: str
    evidence: str

    def __post_init__(self):
        choice(self.kind, ("documented_provider_guarantee",))
        text(self.evidence)


@dataclass(frozen=True, slots=True, repr=False)
class ClaimRestriction:
    selector: ClaimSelector
    permitted_values: tuple[str, ...]

    def __post_init__(self):
        nested(self.selector, (ClaimSelector,))
        sequence(self.permitted_values, lambda v: text(v, 256), 1, 16)


@dataclass(frozen=True, slots=True, repr=False)
class OidcClaimPolicy:
    email: ClaimSelector
    display_name: ClaimSelector | None
    email_attestation: VerifiedEmailAttestation | DocumentedEmailAttestation
    required_claims: tuple[ClaimRestriction, ...]

    def __post_init__(self):
        nested(self.email, (ClaimSelector,))
        if self.display_name is not None:
            nested(self.display_name, (ClaimSelector,))
        nested(self.email_attestation, (VerifiedEmailAttestation, DocumentedEmailAttestation))
        sequence(self.required_claims, lambda v: nested(v, (ClaimRestriction,)), 0, 32)
        selectors = [item.selector for item in self.required_claims]
        if len(set(selectors)) != len(selectors):
            deny("claim_duplicate_selector")


@dataclass(frozen=True, slots=True, repr=False)
class OidcRelyingPartyClient:
    client_id: str
    redirect_uri: str
    token_endpoint_auth_method: str
    authentication_secret: SecretReference | None
    client_assertion_alg: str | None
    client_assertion_kid: str | None
    id_token_symmetric_secret: SecretReference | None
    scopes: tuple[str, ...]
    response_type: str
    pkce_method: str
    id_token_signing_algorithms: tuple[str, ...]

    def __post_init__(self):
        text(self.client_id, 512)
        https(self.redirect_uri, query=False)
        choice(self.response_type, ("code",))
        choice(self.pkce_method, ("S256",))
        def scope(v):
            text(v, 128)
            if not re.fullmatch(r"[\x21\x23-\x5b\x5d-\x7e]+", v):
                deny("scope")
        sequence(self.scopes, scope, 1, 32)
        if "openid" not in self.scopes:
            deny("scope_openid")
        sequence(self.id_token_signing_algorithms, lambda v: choice(v, ASYMMETRIC + SYMMETRIC), 1, 8)
        method = choice(self.token_endpoint_auth_method, (
            "none", "client_secret_basic", "client_secret_post", "client_secret_jwt", "private_key_jwt"))
        secret = self.authentication_secret
        if method == "none":
            if secret is not None:
                deny("client_secret")
        else:
            nested(secret, SECRET_REFERENCES)
            purpose = "oidc_client_private_key" if method == "private_key_jwt" else "oidc_client_secret"
            if secret.purpose != purpose:
                deny("client_secret_purpose")
        if method == "private_key_jwt":
            choice(self.client_assertion_alg, ("RS256", "PS256", "ES256", "EdDSA"))
            if self.client_assertion_kid is not None:
                text(self.client_assertion_kid, 128)
        elif method == "client_secret_jwt":
            choice(self.client_assertion_alg, ("HS256",))
            if self.client_assertion_kid is not None:
                deny("client_assertion")
        elif self.client_assertion_alg is not None or self.client_assertion_kid is not None:
            deny("client_assertion")
        symmetric = any(a in SYMMETRIC for a in self.id_token_signing_algorithms)
        if symmetric:
            nested(self.id_token_symmetric_secret, SECRET_REFERENCES)
            # v3 rule for purpose oidc_client_secret, unchanged; since #1760 a
            # distinct reference may be dedicated to ID-token verification.
            purpose = self.id_token_symmetric_secret.purpose
            if purpose not in ("oidc_client_secret", "oidc_id_token_symmetric"):
                deny("id_token_secret_purpose")
            if (purpose == "oidc_client_secret" and method.startswith("client_secret")
                    and self.id_token_symmetric_secret != secret):
                deny("id_token_secret_mismatch")
        elif self.id_token_symmetric_secret is not None:
            deny("id_token_secret")


@dataclass(frozen=True, slots=True, repr=False)
class OidcConnectionConfiguration(ConfigurationRecord):
    oidc_connection_id: str
    trust_domain_id: str
    issuer: str
    configured_token_issuers: tuple[TokenIssuerRule, ...]
    endpoint_source: DiscoveryEndpoints | StaticEndpoints
    network_policy: NetworkFetchPolicy
    client: OidcRelyingPartyClient
    claims: OidcClaimPolicy

    def __post_init__(self):
        # #1760 standalone configuration (store mode, no registry): no
        # provenance and no trust domain, always both together. The v3
        # parser and directory composition keep requiring both.
        standalone = self.provenance is None and self.trust_domain_id is None
        self._check_record(standalone)
        canonical_uuid(self.oidc_connection_id)
        if not standalone:
            canonical_uuid(self.trust_domain_id)
        https(self.issuer, query=False)
        sequence(self.configured_token_issuers, lambda v: nested(v, (TokenIssuerRule,)), 1, 4)
        exact = [v.value for v in self.configured_token_issuers if v.conformance == "discovery_exact"]
        if exact != [self.issuer] or len({v.value for v in self.configured_token_issuers}) != len(self.configured_token_issuers):
            deny("issuer_exact")
        nested(self.endpoint_source, (DiscoveryEndpoints, StaticEndpoints))
        nested(self.network_policy, (NetworkFetchPolicy,))
        nested(self.client, (OidcRelyingPartyClient,))
        nested(self.claims, (OidcClaimPolicy,))
        endpoints = self.endpoint_source
        urls = ((endpoints.discovery_url,) if type(endpoints) is DiscoveryEndpoints else
                (endpoints.authorization_endpoint, endpoints.token_endpoint, endpoints.jwks_uri, endpoints.userinfo_endpoint))
        if any(url is not None and endpoint_origin(url) not in self.network_policy.allowed_origins for url in urls):
            deny("endpoint_origin")
        selectors = [self.claims.email, self.claims.display_name]
        selectors += [c.selector for c in self.claims.required_claims]
        if type(self.claims.email_attestation) is VerifiedEmailAttestation:
            selectors.append(self.claims.email_attestation.selector)
        if (type(endpoints) is StaticEndpoints and endpoints.userinfo_endpoint is None
                and any(s is not None and s.source == "userinfo" for s in selectors)):
            deny("userinfo_endpoint")
