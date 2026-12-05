// Guided Google setup (#1572). Pure functions: no storage, no network, no logging.
// Only client_id, client_secret and redirect_uris are read from the imported file.
// Every endpoint, issuer and origin below is a constant of Google's published
// OpenID Connect metadata, so an edited export cannot redirect trust elsewhere.

export const GOOGLE_ISSUER = 'https://accounts.google.com';
export const CALLBACK_PATH = '/auth/oidc/google/callback';
// The server setting that selects the standard SSO profile (#1571). It is a deployment setting
// listing connection ids, not a field of the definition, so setup can only tell the operator.
export const STANDARD_SSO_SETTING = 'AUTH_OIDC_STANDARD_SSO_CONNECTIONS';

const GOOGLE_ENDPOINTS = {
  authorization_endpoint: 'https://accounts.google.com/o/oauth2/v2/auth',
  token_endpoint: 'https://oauth2.googleapis.com/token',
  jwks_uri: 'https://www.googleapis.com/oauth2/v3/certs',
  userinfo_endpoint: 'https://openidconnect.googleapis.com/v1/userinfo',
};
const GOOGLE_ORIGINS = ['https://accounts.google.com:443', 'https://oauth2.googleapis.com:443',
  'https://www.googleapis.com:443', 'https://openidconnect.googleapis.com:443'];
const CONSUMER_DOMAINS = new Set(['gmail.com', 'googlemail.com']);
const MAX_FILE_BYTES = 64 * 1024;
const JIT_DAYS = 365;

const refuse = (reason, message) => ({ ok: false, reason, message });

// Returns { ok: true, clientId, clientSecret, redirectUris } or { ok: false, reason, message }.
// Messages are fixed text: they never contain a value from the file.
export function parseGoogleClient(text) {
  if (typeof text !== 'string' || text.length > MAX_FILE_BYTES) {
    return refuse('too_large', 'This file is too large to be a Google client file. Download it again from Google Cloud.');
  }
  let value;
  try { value = JSON.parse(text); } catch (_) {
    return refuse('invalid', 'This file is not valid JSON. Download the OAuth client file again from Google Cloud and choose it without editing it.');
  }
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    return refuse('invalid', 'This file is not a Google OAuth client file.');
  }
  if (value.type === 'service_account' || 'private_key' in value) {
    return refuse('service_account', 'This is a service account key, not a sign-in client. In Google Cloud, create an OAuth client ID of type “Web application” and download that JSON instead.');
  }
  if ('installed' in value) {
    return refuse('desktop', 'This is a Desktop app client. Hivemind needs a client of type “Web application”. Create one in Google Cloud under APIs & Services, then Credentials.');
  }
  if ('connection' in value || 'domain' in value) {
    return refuse('hivemind_definition', 'This looks like a Hivemind provider definition. Use “Advanced: generic OIDC definition” below for it, or choose the Google client file here.');
  }
  const web = value.web;
  if (!web || typeof web !== 'object' || Array.isArray(web)) {
    return refuse('unknown', 'This is not a Google “Web application” client file. Download it from Google Cloud under APIs & Services, then Credentials.');
  }
  const { client_id: clientId, client_secret: clientSecret, redirect_uris: redirectUris } = web;
  if (typeof clientId !== 'string' || !/^[0-9A-Za-z._-]{1,200}\.apps\.googleusercontent\.com$/.test(clientId)) {
    return refuse('client_id', 'The client ID in this file is missing or is not a Google client ID.');
  }
  if (typeof clientSecret !== 'string' || clientSecret.length < 1 || clientSecret.length > 512) {
    return refuse('client_secret', 'This file has no client secret. Download the client file again, or create a new secret for the client in Google Cloud.');
  }
  if (!Array.isArray(redirectUris) || redirectUris.some(uri => typeof uri !== 'string')) {
    return refuse('redirect_uris', 'The redirect URIs in this file are missing or malformed.');
  }
  return { ok: true, clientId, clientSecret, redirectUris: redirectUris.slice(0, 20) };
}

// The name a person knows: Google for its documented issuer, else the issuer host.
export function providerName(issuer) {
  try {
    const host = new URL(issuer).hostname;
    return host === 'accounts.google.com' ? 'Google' : host;
  } catch (_) { return 'your identity provider'; }
}

export function callbackUri(origin) { return `${origin}${CALLBACK_PATH}`; }

// Whether the callback to copy is already registered in the imported client.
export function callbackRegistered(redirectUris, origin) { return redirectUris.includes(callbackUri(origin)); }

// Returns { ok: true, domain } (lower case) or { ok: false, message }.
export function parseWorkspaceDomain(raw) {
  const domain = String(raw ?? '').trim().toLowerCase();
  if (!domain) return { ok: false, message: 'Enter the Google Workspace domain whose accounts may sign in, for example example.org.' };
  if (CONSUMER_DOMAINS.has(domain)) {
    return { ok: false, message: 'Personal Gmail accounts have no Workspace domain. Enter your organization’s domain.' };
  }
  if (!/^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/.test(domain)) {
    return { ok: false, message: 'Enter a plain domain name such as example.org, without “@”, spaces or a path.' };
  }
  return { ok: true, domain };
}

const utc = date => date.toISOString().replace(/\.(\d{3})Z$/, '.$1000Z');

// The canonical { domain, connection } installation definition. `actor` is the
// operator reference returned by the server; ids are client-generated UUIDs
// (the server allocates the final domain/connection/JIT ids itself).
export function buildGoogleDefinition({ clientId, domain, origin, storeId, actor, now = new Date(), uuid = () => crypto.randomUUID() }) {
  const operation = uuid();
  const provenance = { origin: 'operator_configured', created_by: actor, updated_by: actor,
    creation_operation_id: operation, last_operation_id: operation, purpose: 'explicit operator configuration' };
  const common = name => ({ display_name: name, status: 'active', revision: 0,
    created_at_utc: utc(now), updated_at_utc: utc(now), provenance });
  const connectionId = uuid();
  const trustDomainId = uuid();
  const notBefore = new Date(now.getTime() - 5 * 60000);
  const claim = pointer => ({ source: 'id_token', pointer });
  const secretReference = { store_kind: 'encrypted_storage', store_id: storeId, secret_id: uuid(),
    secret_version_id: uuid(), purpose: 'oidc_client_secret' };
  return {
    domain: { ...common(`Google Workspace (${domain})`), trust_domain_id: trustDomainId,
      email_policy: { version: 1, provider_guarantee: null },
      oidc_allowlist: [{ oidc_connection_id: connectionId, issuer: GOOGLE_ISSUER }],
      lifecycle_source: { kind: 'jit', policy: { jit_policy_id: uuid(), revision: 0, status: 'active',
        admission_mode: 'verified_email_domains', admitted_email_domains: [domain], provider_population_evidence: null,
        // Start slightly in the past so a browser clock ahead of the server does not delay admission.
        not_before_utc: utc(notBefore), not_after_utc: utc(new Date(notBefore.getTime() + JIT_DAYS * 86400000)),
        initial_user_status: 'active', default_resource_authority: 'none' } } },
    connection: { ...common('Google'), oidc_connection_id: connectionId, trust_domain_id: trustDomainId,
      issuer: GOOGLE_ISSUER,
      configured_token_issuers: [
        { value: GOOGLE_ISSUER, conformance: 'discovery_exact', evidence: null },
        // Google documents both exact token issuer values; the server accepts both since #1570.
        { value: 'accounts.google.com', conformance: 'documented_provider_variant',
          evidence: 'Google OIDC documented exact token issuer variant' }],
      endpoint_source: { kind: 'static', ...GOOGLE_ENDPOINTS },
      network_policy: { allowed_origins: GOOGLE_ORIGINS, allowed_private_networks: [], redirect_limit: 0,
        timeout_seconds: 10, max_response_bytes: 1048576 },
      client: { client_id: clientId, redirect_uri: callbackUri(origin), token_endpoint_auth_method: 'client_secret_basic',
        authentication_secret: secretReference, client_assertion_alg: null, client_assertion_kid: null,
        id_token_symmetric_secret: null, scopes: ['openid', 'email', 'profile'], response_type: 'code', pkce_method: 'S256',
        id_token_signing_algorithms: ['RS256'] },
      claims: { email: claim('/email'), display_name: claim('/name'),
        email_attestation: { kind: 'verified_claim', selector: claim('/email_verified'), encoding: 'boolean_true' },
        required_claims: [{ selector: claim('/hd'), permitted_values: [domain] }] } },
  };
}

export const encodeSecret = text => btoa(Array.from(new TextEncoder().encode(text), byte => String.fromCharCode(byte)).join(''));

// Operator-actionable text for a refused or unconfirmed installation. `status` is
// the HTTP status, or 0 when no response was received. `retain` says whether the
// prepared request must be kept for an exact retry: only a definitive refusal
// (nothing was written) releases it; 503 and unknown outcomes may have written.
export function installFailure(status) {
  if (status === 401 || status === 403) {
    return { retain: false, message: 'The operator token was not accepted. Paste a current operator token and try again.' };
  }
  if (status === 400) {
    return { retain: false, message: 'The server refused this configuration. Check the Workspace domain and choose the Google client file again.' };
  }
  if (status === 404) {
    return { retain: false, message: 'This server cannot set up sign-in from the Portal. Operator: update Hivemind and finish the identity installation described in docs/AUTH17_OIDC_INSTALL.md.' };
  }
  if (status === 503) {
    return { retain: true, message: 'The server is not ready for sign-in setup, or the result is unknown. Operator: check the identity installation in docs/AUTH17_OIDC_INSTALL.md and restart Hivemind if needed, then retry. The same request is reused, so it cannot be installed twice.' };
  }
  return { retain: true, message: 'The installation was not confirmed. Retry: the same request is reused, so it cannot be installed twice.' };
}
