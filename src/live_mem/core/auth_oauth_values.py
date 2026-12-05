"""Closed AUTH-5a OAuth policy, redirect matching and actions. No I/O or clock."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
import re
from urllib.parse import urlsplit

from hivemind_identity.resource_values import ExactRedirectRule, LoopbackRedirectRule, callback, digest
from hivemind_identity.values import canonical_uuid, choice, IdentityValidationError
from hivemind_identity._directory_validation import https, literal_address, nested, sequence
from .control_errors import ControlError

# Product scopes. ``manage``, capability flags and operator scope are never
# reachable through interactive OAuth consent (AUTH-0 §1, #710 AC8).
SCOPES = {'hivemind:read': ('read',), 'hivemind:write': ('read', 'write')}
CLIENT_KINDS = ('native_public', 'web_public')
POLICY_FIELDS = {'version', 'issuer', 'code_lifetime_seconds', 'access_lifetime_seconds',
                 'family_lifetime_seconds', 'max_active_families', 'max_active_families_per_agent',
                 'static_clients', 'cimd_documents'}
MAX_CIMD_BYTES = 64 * 1024
MAX_DCR_BYTES = 16 * 1024
# Unknown top-level members are ignored (#2295, owner decision 20261110T225754): cimd_document()
# reduces the body to CimdClient and cimd_display_name() reads client_name alone, so nothing else
# from a document reaches authority, display or the client row. The cap matches the strict decoder's
# object capacity (registry_budget).
MAX_CIMD_MEMBERS = 64
# A metadata document is public, so a shared secret in it is disclosed by construction, and its
# publisher expects that secret to protect token requests that Hivemind would answer without it.
CIMD_REFUSED_MEMBERS = frozenset({'client_secret', 'client_secret_expires_at'})
# A document may declare grants Hivemind never issues, such as the hosted Claude connector's
# RFC 7523 jwt-bearer (#2295). They are only syntax-checked here and then dropped: CimdClient has no
# grant field, and /oauth/token dispatches on the request's own grant_type. RFC 6749 §A.10: a
# grant-name or an absolute URI; ASCII only, no whitespace or controls.
CIMD_GRANT_TYPE = re.compile(r'[A-Za-z0-9._-]{1,64}|[A-Za-z][A-Za-z0-9+.-]{0,31}:[!-~]{1,192}')
MAX_CIMD_GRANT_TYPES = 8
CIMD_AUTH_METHOD = re.compile(r'[A-Za-z0-9._~-]{1,64}')
# #3055: the family lifetime and the family quotas have no product ceiling; the operator decides.
# The only limit left on the lifetime is representability: a family's expiry is computed at each code
# exchange (``later(now, lifetime)``) and stored as a four-digit-year UTC stamp, so any exchange made
# before this horizon must stay at or below ``datetime.max``. The check needs no clock.
FAMILY_EXPIRY_HORIZON = datetime(2100, 1, 1)
MAX_FAMILY_LIFETIME_SECONDS = (datetime.max - FAMILY_EXPIRY_HORIZON) // timedelta(seconds=1)


class OAuthFamilyLifetimeUnrepresentable(ControlError):
    """A family lifetime whose expiry cannot be stored; startup names this class in its refusal."""

    def __init__(self):
        super().__init__('control_input')


def refuse():
    raise ControlError('control_input')


def bounded(value, low, high=None):
    if type(value) is not int or value < low or high is not None and value > high:
        refuse()
    return value


@dataclass(frozen=True, slots=True, repr=False)
class CimdDocumentPolicy:
    client_id: str
    client_kind: str

    def __post_init__(self):
        https(self.client_id)
        if urlsplit(self.client_id).path in ('', '/'):
            refuse()
        choice(self.client_kind, CLIENT_KINDS)


@dataclass(frozen=True, slots=True, repr=False)
class DcrClientProfile:
    client_id: str
    redirect_uri: str

    def __post_init__(self):
        canonical_uuid(self.client_id)
        rules_for((self.redirect_uri,), 'web_public')


@dataclass(frozen=True, slots=True, repr=False)
class DcrPolicy:
    tenant_id: str
    clients: tuple[DcrClientProfile, ...]

    def __post_init__(self):
        canonical_uuid(self.tenant_id)
        sequence(self.clients, lambda client: nested(client, (DcrClientProfile,)), 1, 16)
        if (len({client.client_id for client in self.clients}) != len(self.clients)
                or len({client.redirect_uri for client in self.clients}) != len(self.clients)):
            refuse()


@dataclass(frozen=True, slots=True, repr=False)
class OAuthServerPolicy:
    issuer: str
    code_lifetime_seconds: int
    access_lifetime_seconds: int
    family_lifetime_seconds: int
    max_active_families: int
    max_active_families_per_agent: int
    static_clients: bool
    cimd_documents: tuple[CimdDocumentPolicy, ...]
    sha256: str
    dcr: DcrPolicy | None = None

    def __post_init__(self):
        parsed = https(self.issuer, query=False)
        if parsed.path or parsed.query or literal_address(parsed.hostname) is not None or parsed.hostname == 'localhost':
            refuse()
        bounded(self.code_lifetime_seconds, 10, 600)
        bounded(self.access_lifetime_seconds, 300, 86400)
        bounded(self.family_lifetime_seconds, 3600)
        if self.family_lifetime_seconds > MAX_FAMILY_LIFETIME_SECONDS:
            raise OAuthFamilyLifetimeUnrepresentable()
        if self.access_lifetime_seconds > self.family_lifetime_seconds:
            refuse()
        # A per-agent quota above the tenant quota is accepted; the tenant quota is then the one reached first.
        bounded(self.max_active_families, 1)
        bounded(self.max_active_families_per_agent, 1)
        if type(self.static_clients) is not bool:
            refuse()
        sequence(self.cimd_documents, lambda d: nested(d, (CimdDocumentPolicy,)), 0, 16)
        if len({d.client_id for d in self.cimd_documents}) != len(self.cimd_documents):
            refuse()
        if self.dcr is not None:
            nested(self.dcr, (DcrPolicy,))
            if not self.static_clients:
                refuse()
        digest(self.sha256)

    @property
    def resource(self):
        return self.issuer + '/mcp'

    def cimd(self, client_id):
        return next((d for d in self.cimd_documents if d.client_id == client_id), None)


def load_policy(data):
    """Closed operator policy file; any unknown or invalid field refuses startup."""
    from hivemind_identity.strict_json import _decode_registry_document
    from .canonical_json import encode
    if type(data) is not bytes or len(data) > 64 * 1024:
        refuse()
    try:
        raw = _decode_registry_document(data)
        if (type(raw) is not dict or not POLICY_FIELDS <= raw.keys() <= POLICY_FIELDS | {'dcr'} or raw['version'] != 1
                or type(raw['version']) is not int or type(raw['cimd_documents']) is not list):
            refuse()
        documents = []
        for row in raw['cimd_documents']:
            if type(row) is not dict or set(row) != {'client_id', 'client_kind'}:
                refuse()
            documents.append(CimdDocumentPolicy(row['client_id'], row['client_kind']))
        dcr = None
        if 'dcr' in raw:
            entry = raw['dcr']
            if (type(entry) is not dict or set(entry) != {'tenant_id', 'clients'}
                    or type(entry['clients']) is not list or not 1 <= len(entry['clients']) <= 16):
                refuse()
            dcr = DcrPolicy(entry['tenant_id'], tuple(DcrClientProfile(**client) for client in entry['clients']))
        return OAuthServerPolicy(raw['issuer'], raw['code_lifetime_seconds'], raw['access_lifetime_seconds'],
            raw['family_lifetime_seconds'], raw['max_active_families'], raw['max_active_families_per_agent'],
            raw['static_clients'], tuple(documents), sha256(encode(raw)).hexdigest(), dcr)
    except (IdentityValidationError, KeyError, TypeError, ValueError, UnicodeError):
        refuse()


def scope_actions(value):
    """Requested ``scope`` → sorted actions; absent means every supported scope."""
    if value is None:
        return ('read', 'write')
    if type(value) is not str or not 0 < len(value) <= 512 or value != value.strip() or '  ' in value:
        raise ValueError('scope')
    actions = set()
    for item in value.split(' '):
        if item == 'offline_access':
            continue  # A refresh token is always issued and always rotated.
        if item not in SCOPES:
            raise ValueError('scope')
        actions.update(SCOPES[item])
    if not actions:
        raise ValueError('scope')
    return tuple(sorted(actions))


def scope_text(actions):
    return ' '.join(name for name, granted in SCOPES.items() if set(granted) <= set(actions))


def _web_host(hostname):
    return hostname is not None and hostname != 'localhost' and not hostname.endswith('.localhost') and literal_address(hostname) is None


def redirect_rule(uri, kind):
    """Operator/document redirect → closed rule. The kind is declared, never inferred."""
    choice(kind, CLIENT_KINDS)
    parsed = callback(uri)
    if parsed.scheme == 'https':
        if kind == 'web_public' and not _web_host(parsed.hostname):
            refuse()
        return ExactRedirectRule('exact_https', uri)
    if parsed.scheme != 'http' or kind != 'native_public':
        refuse()  # Private schemes are not needed by any retained client.
    host_kind = {'127.0.0.1': 'ipv4', '::1': 'ipv6', 'localhost': 'localhost'}[parsed.hostname]
    if not parsed.path.startswith('/'):
        refuse()
    return LoopbackRedirectRule('native_loopback', host_kind, parsed.path, parsed.query if '?' in uri else None)


def loopback_literal(uri):
    """RFC 8252 §7.3 form: ``http://127.0.0.1/cb`` (no port) → parseable placeholder."""
    parsed = urlsplit(uri)
    if parsed.scheme == 'http' and parsed.port is None and parsed.hostname in ('127.0.0.1', '::1', 'localhost'):
        host = '[::1]' if parsed.hostname == '::1' else parsed.hostname
        if parsed.netloc != host:
            refuse()
        return uri.replace('http://' + host, 'http://' + host + ':1', 1)
    return uri


def rules_for(uris, kind):
    if type(uris) is not tuple or not 1 <= len(uris) <= 16 or len(set(uris)) != len(uris):
        refuse()
    try:
        rules = tuple(redirect_rule(loopback_literal(u) if type(u) is str else u, kind) for u in uris)
    except (IdentityValidationError, KeyError, ValueError):
        refuse()
    if len(set(rules)) != len(rules):
        refuse()
    return rules


def redirect_allowed(rules, kind, uri):
    """Exact match; loopback ignores only the concrete port (RFC 8252 §7.3)."""
    try:
        parsed = callback(uri)
    except IdentityValidationError:
        return False
    for rule in rules:
        if type(rule) is ExactRedirectRule:
            if rule.uri == uri:
                return True
            continue
        host = {'ipv4': '127.0.0.1', 'ipv6': '::1', 'localhost': 'localhost'}[rule.host_kind]
        if (kind == 'native_public' and parsed.scheme == 'http' and parsed.hostname == host
                and parsed.port is not None and parsed.path == rule.path
                and (parsed.query if '?' in uri else None) == rule.query):
            return True
    return False


def code_verifier(value):
    """RFC 7636 S256 challenge of a syntactically valid verifier, else ``None``."""
    if type(value) is not str or not re.fullmatch(r'[A-Za-z0-9._~-]{43,128}', value):
        return None
    import base64
    return base64.urlsafe_b64encode(sha256(value.encode('ascii')).digest()).rstrip(b'=').decode()


@dataclass(frozen=True, slots=True, repr=False)
class DcrRegistrationMetadata:
    redirect_uris: tuple[str, ...]
    grant_types: tuple[str, ...]
    response_types: tuple[str, ...]
    token_endpoint_auth_method: str | None
    scope: str | None


def dcr_registration_metadata(body):
    """Decode RFC 7591 metadata before matching an operator-approved hosted client."""
    from hivemind_identity.strict_json import _decode_registry_document, registry_budget

    try:
        if type(body) is not bytes or not 0 < len(body) <= MAX_DCR_BYTES:
            raise ValueError
        value = _decode_registry_document(body)
        registry_budget(value)
    except ValueError:
        raise ValueError('invalid_client_metadata') from None
    if type(value) is not dict or not {
        'client_id', 'client_secret', 'client_secret_expires_at', 'registration_access_token', 'registration_client_uri',
    }.isdisjoint(value):
        raise ValueError('invalid_client_metadata')

    uris = value.get('redirect_uris')
    if type(uris) is not list or any(type(uri) is not str for uri in uris):
        raise ValueError('invalid_redirect_uri')
    redirects = tuple(uris)
    try:
        rules_for(redirects, 'web_public')
    except ControlError:
        raise ValueError('invalid_redirect_uri') from None

    grants = value.get('grant_types', ['authorization_code'])
    responses = value.get('response_types', ['code'])
    for names in (grants, responses):
        if (type(names) is not list or not 1 <= len(names) <= 8
                or any(type(name) is not str or not 1 <= len(name) <= 256
                       or not re.fullmatch(r'[!-~]+(?: [!-~]+)*', name) for name in names)
                or len(set(names)) != len(names)):
            raise ValueError('invalid_client_metadata')
    # Preserve omission for the admission policy. An omitted method does not mean public OAuth.
    method = value.get('token_endpoint_auth_method')
    if 'token_endpoint_auth_method' in value and (type(method) is not str or not CIMD_AUTH_METHOD.fullmatch(method)):
        raise ValueError('invalid_client_metadata')
    scope = value.get('scope')
    if ('scope' in value and (type(scope) is not str or not 1 <= len(scope) <= 512
                             or not re.fullmatch(r'[!#-\[\]-~]+(?: [!#-\[\]-~]+)*', scope))):
        raise ValueError('invalid_client_metadata')
    return DcrRegistrationMetadata(redirects, tuple(grants), tuple(responses), method, scope)


def cimd_document(entry, body):
    """Validate one fetched client ID metadata document against its policy entry."""
    from hivemind_identity.strict_json import _decode_registry_document
    nested(entry, (CimdDocumentPolicy,))
    if type(body) is not bytes or not 0 < len(body) <= MAX_CIMD_BYTES:
        refuse()
    try:
        value = _decode_registry_document(body)
    except (IdentityValidationError, ValueError, UnicodeError):
        refuse()
    if (type(value) is not dict or not 0 < len(value) <= MAX_CIMD_MEMBERS or not CIMD_REFUSED_MEMBERS.isdisjoint(value)
            or value.get('client_id') != entry.client_id):
        refuse()
    preferred = value.get('token_endpoint_auth_method')
    if ('token_endpoint_auth_method' in value
            and (type(preferred) is not str or not CIMD_AUTH_METHOD.fullmatch(preferred))):
        refuse()
    if 'token_endpoint_auth_methods_supported' in value:
        supported = value['token_endpoint_auth_methods_supported']
        if (type(supported) is not list or not 0 < len(supported) <= 8
                or any(type(m) is not str or not CIMD_AUTH_METHOD.fullmatch(m) for m in supported)
                or len(set(supported)) != len(supported) or 'none' not in supported):
            refuse()
        # ChatGPT's singular field prefers private_key_jwt. The plural field is its
        # capability set: intersect it with our only method, none, without enabling
        # assertions, fetching signing keys or persisting another authentication mode.
    elif preferred != 'none':
        refuse()  # Legacy documents need explicit public auth; omission is not none.
    grants = value.get('grant_types', ['authorization_code'])
    # Type checks come first so that set() never sees an unhashable entry.
    if (type(grants) is not list or not 0 < len(grants) <= MAX_CIMD_GRANT_TYPES
            or any(type(g) is not str or not CIMD_GRANT_TYPE.fullmatch(g) for g in grants)
            or len(set(grants)) != len(grants) or 'authorization_code' not in grants):
        refuse()  # Hivemind only issues codes, so a client that cannot use them is refused.
    if value.get('response_types', ['code']) != ['code']:
        refuse()
    application = value.get('application_type')
    if application is not None and application != {'native_public': 'native', 'web_public': 'web'}[entry.client_kind]:
        refuse()
    name = value.get('client_name')
    if name is not None and (type(name) is not str or not 0 < len(name) <= 128):
        refuse()
    uris = value.get('redirect_uris')
    if type(uris) is not list or any(type(u) is not str for u in uris):
        refuse()
    uris = tuple(uris)
    rules_for(uris, entry.client_kind)
    return CimdClient(entry.client_id, entry.client_kind, uris, sha256(body).hexdigest())


def cimd_display_name(body):
    """Display-only ``client_name`` of an already validated document; never authority."""
    from hivemind_identity.strict_json import _decode_registry_document
    name = _decode_registry_document(body).get('client_name')
    return name if type(name) is str and 0 < len(name) <= 128 and name.isprintable() else None


def _actions(value):
    sequence(value, lambda a: choice(a, ('read', 'write')), 1, 2)
    if value != tuple(sorted(set(value))):
        refuse()


@dataclass(frozen=True, slots=True, repr=False)
class CimdClient:
    document_uri: str
    client_kind: str
    redirect_uris: tuple[str, ...]
    metadata_sha256: str

    def __post_init__(self):
        CimdDocumentPolicy(self.document_uri, self.client_kind)
        rules_for(self.redirect_uris, self.client_kind)
        digest(self.metadata_sha256)


@dataclass(frozen=True, slots=True, repr=False)
class OAuthClientRegister:
    """Approved static public client created by a current deployment operator."""
    client_record_id: str
    client_kind: str
    redirect_uris: tuple[str, ...]
    actions: tuple[str, ...]
    policy_sha256: str
    resource: str

    def __post_init__(self):
        https(self.resource)
        canonical_uuid(self.client_record_id)
        choice(self.client_kind, CLIENT_KINDS)
        rules_for(self.redirect_uris, self.client_kind)
        _actions(self.actions)
        digest(self.policy_sha256)


OAUTH_MODELS = (OAuthClientRegister,)
