"""Closed inactive login/session/OAuth history, without clock or protocol I/O."""

from dataclasses import dataclass
import base64
import re

from .values import canonical_uuid, choice
from .authority_values import AuthorityValue, token_hash
from .resource_values import CapabilityScopes, SoftwareSecretReference, digest, ceiling, secret, callback
from ._directory_validation import deny, text, integer, nested, https, utc


def pkce(method, challenge):
    choice(method, ("S256",))
    if type(challenge) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{43}", challenge):
        deny("software_pkce")
    decoded = base64.urlsafe_b64decode(challenge + "=")
    if len(decoded) != 32 or base64.urlsafe_b64encode(decoded).decode().rstrip("=") != challenge:
        deny("software_pkce")


def finite(row, issued, expires, original=None):
    start, end = utc(issued), utc(expires)
    if start >= end or start < utc(row.created_at_utc) or start > utc(row.updated_at_utc):
        deny("software_time_order")
    if original is not None and end > utc(original):
        deny("software_absolute_bound")
    if row.revoked_at_utc is not None and not start <= utc(row.revoked_at_utc) <= utc(row.updated_at_utc):
        deny("software_revocation_time")


def consumption(row, initial, result):
    choice(row.status, (initial, "consumed", "revoked"))
    consumed = row.consumed_at_utc is not None
    if result is not None:
        canonical_uuid(result)
    if consumed != (result is not None):
        deny("software_consumption_pair")
    if consumed and (not utc(row.issued_at_utc) <= utc(row.consumed_at_utc) <= min(utc(row.expires_at_utc), utc(row.updated_at_utc))
                     or (row.revoked_at_utc is not None and utc(row.consumed_at_utc) > utc(row.revoked_at_utc))):
        deny("software_consumption_time")
    if ((row.status == initial and (consumed or row.revoked_at_utc is not None))
            or (row.status == "consumed" and (not consumed or row.revoked_at_utc is not None))
            or (row.status == "revoked" and row.revoked_at_utc is None)):
        deny("software_consumption_state")


@dataclass(frozen=True, slots=True, repr=False)
class OAuthIssuanceSnapshot:
    client_revision: int
    client_policy_sha256: str
    protocol_client_id: str
    authorization_issuer: str
    resource_uri: str
    audience: str
    selected_redirect_uri: str
    scopes: CapabilityScopes
    resource_ceiling: tuple[object, ...]

    def __post_init__(self):
        integer(self.client_revision)
        digest(self.client_policy_sha256)
        text(self.protocol_client_id, 512)
        https(self.authorization_issuer, query=False)
        https(self.resource_uri)
        text(self.audience, 512)
        callback(self.selected_redirect_uri)
        nested(self.scopes, (CapabilityScopes,))
        ceiling(self.resource_ceiling)


@dataclass(frozen=True, slots=True, repr=False)
class OidcLoginTransactionValue(AuthorityValue):
    kind: str
    transaction_id: str
    oidc_connection_id: str
    expected_authorization_issuer: str
    state_hash: str
    nonce_hash: str
    browser_binding_hash: str
    pkce_method: str
    pkce_challenge: str
    selected_callback_uri: str
    sealed_transaction_ref: SoftwareSecretReference
    issued_at_utc: str
    absolute_expires_at_utc: str
    status: str
    consumed_at_utc: str | None
    revoked_at_utc: str | None
    resulting_session_id: str | None

    @property
    def expires_at_utc(self):
        return self.absolute_expires_at_utc

    def __post_init__(self):
        AuthorityValue.__post_init__(self)
        choice(self.kind, ("oidc_transaction",))
        canonical_uuid(self.transaction_id)
        canonical_uuid(self.oidc_connection_id)
        https(self.expected_authorization_issuer, query=False)
        for value in (self.state_hash, self.nonce_hash, self.browser_binding_hash):
            token_hash(value)
        pkce(self.pkce_method, self.pkce_challenge)
        https(self.selected_callback_uri)
        secret(self.sealed_transaction_ref, "oidc_login_transaction")
        finite(self, self.issued_at_utc, self.absolute_expires_at_utc)
        consumption(self, "pending", self.resulting_session_id)


@dataclass(frozen=True, slots=True, repr=False)
class BrowserSessionAuthorityValue(AuthorityValue):
    kind: str
    session_id: str
    cookie_hash: str
    user_id: str
    oidc_binding_id: str
    oidc_connection_id: str
    issuance_transaction_id: str
    authentication_at_utc: str
    issued_at_utc: str
    original_not_after_utc: str
    expires_at_utc: str
    revoked_at_utc: str | None
    status: str
    csrf_hash: str
    scopes: CapabilityScopes
    resource_ceiling: tuple[object, ...]
    parent_session_id: str | None
    successor_session_id: str | None
    upstream_secret_ref: SoftwareSecretReference | None

    def __post_init__(self):
        AuthorityValue.__post_init__(self)
        choice(self.kind, ("browser_session",))
        for value in (self.session_id, self.user_id, self.issuance_transaction_id):
            canonical_uuid(value)
        if type(self) is BrowserSessionAuthorityValue:
            canonical_uuid(self.oidc_binding_id)
            canonical_uuid(self.oidc_connection_id)
        else:
            if type(self) is not LocalBrowserSessionAuthorityValue or self.oidc_binding_id is not None or self.oidc_connection_id is not None:
                deny("software_local_session")
            canonical_uuid(self.local_credential_id)
            if self.upstream_secret_ref is not None:
                deny("software_local_session")
        token_hash(self.cookie_hash)
        token_hash(self.csrf_hash)
        nested(self.scopes, (CapabilityScopes,))
        ceiling(self.resource_ceiling)
        finite(self, self.issued_at_utc, self.expires_at_utc, self.original_not_after_utc)
        if utc(self.authentication_at_utc) > utc(self.issued_at_utc):
            deny("software_authentication_time")
        choice(self.status, ("active", "rotated", "revoked"))
        for value in (self.parent_session_id, self.successor_session_id):
            if value is not None:
                canonical_uuid(value)
        if ((self.status == "active" and (self.revoked_at_utc is not None or self.successor_session_id is not None))
                or (self.status != "active" and self.revoked_at_utc is None)
                or (self.status == "rotated" and self.successor_session_id is None)):
            deny("software_session_state")
        if self.upstream_secret_ref is not None:
            secret(self.upstream_secret_ref, "oidc_upstream_session")


@dataclass(frozen=True, slots=True, repr=False)
class LocalBrowserSessionAuthorityValue(BrowserSessionAuthorityValue):
    """Same browser lifecycle, with an explicit local credential instead of OIDC."""
    local_credential_id: str


BROWSER_SESSION_MODELS = (BrowserSessionAuthorityValue, LocalBrowserSessionAuthorityValue)


@dataclass(frozen=True, slots=True, repr=False)
class LocalCredentialAuthorityValue(AuthorityValue):
    """Private state is never part of an ordinary registry/history response."""
    kind: str
    credential_id: str
    user_id: str
    email: str
    status: str
    state_ref: SoftwareSecretReference
    private_operation_id: str
    state_sha256: str

    def __post_init__(self):
        AuthorityValue.__post_init__(self)
        choice(self.kind, ("local_credential",))
        for value in (self.credential_id, self.user_id, self.private_operation_id):
            canonical_uuid(value)
        text(self.email, 320)
        from .email import normalize_email, EmailPolicy
        if normalize_email(self.email, EmailPolicy(self.user_id)).key[2] != self.email:
            deny("software_local_email")
        choice(self.status, ("setup", "active", "disabled"))
        secret(self.state_ref, "local_credential")
        if self.state_ref.secret_id != self.credential_id:
            deny("software_local_credential")
        digest(self.state_sha256)


@dataclass(frozen=True, slots=True, repr=False)
class OAuthEmissionAuthorityValue(AuthorityValue):
    agent_id: str
    expected_association_revision: int
    issued_association_kind: str
    issued_associated_principal_id: str
    client_record_id: str
    issuance: OAuthIssuanceSnapshot
    revoked_at_utc: str | None

    def __post_init__(self):
        AuthorityValue.__post_init__(self)
        for value in (self.agent_id, self.issued_associated_principal_id, self.client_record_id):
            canonical_uuid(value)
        integer(self.expected_association_revision)
        choice(self.issued_association_kind, ("user",))
        nested(self.issuance, (OAuthIssuanceSnapshot,))


@dataclass(frozen=True, slots=True, repr=False)
class OAuthCodeAuthorityValue(OAuthEmissionAuthorityValue):
    kind: str
    grant_id: str
    code_hash: str
    consent_session_id: str
    pkce_method: str
    pkce_challenge: str
    issued_at_utc: str
    expires_at_utc: str
    status: str
    consumed_at_utc: str | None
    resulting_family_id: str | None

    def __post_init__(self):
        OAuthEmissionAuthorityValue.__post_init__(self)
        choice(self.kind, ("code",))
        canonical_uuid(self.grant_id)
        canonical_uuid(self.consent_session_id)
        token_hash(self.code_hash)
        pkce(self.pkce_method, self.pkce_challenge)
        finite(self, self.issued_at_utc, self.expires_at_utc)
        consumption(self, "issued", self.resulting_family_id)


@dataclass(frozen=True, slots=True, repr=False)
class OAuthRefreshFamilyValue(OAuthEmissionAuthorityValue):
    kind: str
    family_id: str
    root_code_id: str
    issued_at_utc: str
    original_not_after_utc: str
    status: str
    replay_token_id: str | None
    replay_detected_at_utc: str | None

    def __post_init__(self):
        OAuthEmissionAuthorityValue.__post_init__(self)
        choice(self.kind, ("refresh_family",))
        canonical_uuid(self.family_id)
        canonical_uuid(self.root_code_id)
        finite(self, self.issued_at_utc, self.original_not_after_utc)
        choice(self.status, ("active", "revoked", "replay-detected"))
        if ((self.status == "active") != (self.revoked_at_utc is None)
                or (self.status == "replay-detected") != (self.replay_token_id is not None and self.replay_detected_at_utc is not None)
                or ((self.replay_token_id is None) != (self.replay_detected_at_utc is None))):
            deny("software_family_state")
        if self.replay_token_id is not None:
            canonical_uuid(self.replay_token_id)
            if not utc(self.issued_at_utc) <= utc(self.replay_detected_at_utc) <= utc(self.updated_at_utc):
                deny("software_replay_time")


@dataclass(frozen=True, slots=True, repr=False)
class OAuthRefreshTokenValue(AuthorityValue):
    kind: str
    grant_id: str
    hash: str
    family_id: str
    parent_token_id: str | None
    issued_at_utc: str
    original_not_after_utc: str
    expires_at_utc: str
    status: str
    consumed_at_utc: str | None
    revoked_at_utc: str | None
    replacement_token_id: str | None

    def __post_init__(self):
        AuthorityValue.__post_init__(self)
        choice(self.kind, ("refresh_token",))
        canonical_uuid(self.grant_id)
        canonical_uuid(self.family_id)
        token_hash(self.hash)
        if self.parent_token_id is not None:
            canonical_uuid(self.parent_token_id)
        finite(self, self.issued_at_utc, self.expires_at_utc, self.original_not_after_utc)
        consumption(self, "active", self.replacement_token_id)
