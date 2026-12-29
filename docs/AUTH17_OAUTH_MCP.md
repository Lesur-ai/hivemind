# Native OAuth for MCP clients (AUTH-5a #1263, AUTH-5b #1264)

This surface makes Hivemind the OAuth authorization server and protected
resource of its own `/mcp` endpoint, so a person can add the Hivemind URL as a
custom MCP server in Claude Code, Codex or ChatGPT, sign in to Hivemind,
approve the connection on a Hivemind page and use the tools. The hosted
connectors' network requirements are described below.
It is **off by default**: nothing is activated, released or deployed by these
changes. Manually configured bearers (operator-issued native credentials and
legacy tokens) keep their exact behaviour. Transitional imports still use
`live_mem`.

Hivemind never receives a Claude or OpenAI account: the person signs in to
Hivemind using its configured OIDC provider or local credentials. Identity,
consent and issued credentials live in the relational authority store,
not the retired v3 registry.
No marketplace listing exists.

## Enabling the server policy

Set `AUTH_RUNTIME_OAUTH_POLICY_FILE` to a closed JSON document. Any unknown
field, out-of-range value or unreadable file refuses runtime startup; there is
no silent fallback. `HIVEMIND_AUTH=off` refuses the setting.

```json
{
  "version": 1,
  "issuer": "https://hivemind.example.org",
  "code_lifetime_seconds": 60,
  "access_lifetime_seconds": 3600,
  "family_lifetime_seconds": 7776000,
  "max_active_families": 500,
  "max_active_families_per_agent": 16,
  "static_clients": true,
  "cimd_documents": [
    {"client_id": "https://claude.ai/oauth/claude-code-client-metadata", "client_kind": "native_public"},
    {"client_id": "https://claude.ai/oauth/mcp-oauth-client-metadata", "client_kind": "web_public"},
    {"client_id": "https://chatgpt.com/oauth/codex/client.json", "client_kind": "native_public"},
    {"client_id": "https://chatgpt.com/oauth/client.json", "client_kind": "web_public"},
    {"client_id": "https://opencode.ai/oauth/opencode/client.json", "client_kind": "native_public"}
  ]
}
```

These are the recommended values for a new deployment: access tokens of 1 hour
(`3600`), an absolute refresh family of 90 days (`7776000`), 500 active
families per tenant and 16 per agent. Hivemind never rewrites an existing
policy file; an explicit deployment policy keeps its own values within the
bounds below.

| Field | Bounds | Meaning |
| --- | --- | --- |
| `issuer` | HTTPS origin, no path, not loopback | The resource is exactly `issuer + "/mcp"`. |
| `code_lifetime_seconds` | 10–600 | Single-use authorization code. |
| `access_lifetime_seconds` | 300–86400, ≤ family | Access token lifetime, never beyond the family bound. |
| `family_lifetime_seconds` | ≥ 3600, expiry storable | Finite absolute refresh-family bound, fixed at the first exchange. Rotation never extends it; afterwards the user consents again. |
| `max_active_families`, `…_per_agent` | ≥ 1, ≥ 1 | Quotas refused with `temporarily_unavailable`. |
| `static_clients` | boolean | Allows operator-approved pre-registered clients. |
| `cimd_documents` | ≤ 16 exact HTTPS URLs | Client ID Metadata Documents accepted, each with its declared `native_public` or `web_public` kind. |
| `dcr` | Optional, 1–16 unique client IDs and redirects | Earlier way to enable hosted Dynamic Client Registration for one tenant. Served only while no tenant has a profile saved in the Portal; ignored afterwards, with a startup warning. Requires `static_clients: true`. |

`max_active_families` applies per tenant; the other quota applies per agent.
Total store capacity can therefore grow with the number of tenants. Neither
quota nor the family lifetime has an upper bound: the operator chooses them.
A per-agent quota above the tenant quota is accepted, and the tenant quota is
then reached first. The only limit on the family lifetime is that every expiry
computed before 2100 must fit the stored date, which ends in the year 9999;
a larger value refuses startup with `OAuthFamilyLifetimeUnrepresentable` in
the startup log.

Changing these values affects new families only: an existing family keeps the
expiry fixed at its first exchange. A tenant at its quota refuses a new
authorization with `temporarily_unavailable` and never evicts an older family,
so a connection the user abandoned keeps its slot until it expires or is
revoked. With long lifetimes, revoke unused connections rather than waiting.

Every supported client is public: no client secret, PKCE `S256` only. A stolen
refresh token stays usable until rotation detects the theft or the family
expires, so a longer family lifetime lengthens that window. To shorten
sessions, lower `family_lifetime_seconds`. The example
explicitly enables five client identities; retain only the ones the operator
intends to allow. None is built in or implicitly trusted.

Discovery, issued tokens and per-emission admission all bind to this policy.
Removing the file turns OAuth off: routes return 404 and every OAuth-issued
access token is refused (fail closed). Retained OAuth history still validates
at restart, so the rest of the authentication runtime keeps serving.

## Endpoints

| Route | Contract |
| --- | --- |
| `GET /.well-known/oauth-protected-resource[/mcp]` | RFC 9728: `resource`, the single `authorization_servers` entry, `scopes_supported`. |
| `GET /.well-known/oauth-authorization-server` | RFC 8414: code and refresh grants, plus JWT bearer when the Claude web CIMD client is configured. `S256` only, `none` client authentication, `client_id_metadata_document_supported`, RFC 9207 `iss`. Includes `registration_endpoint` when at least one DCR profile is usable. |
| `POST /mcp` without a valid bearer | `401` with `WWW-Authenticate: Bearer resource_metadata="…/.well-known/oauth-protected-resource/mcp", scope="hivemind:read hivemind:write"`, plus `error="invalid_token"` when a bearer was presented. |
| `GET /oauth/authorize` | Consent page on the #707 browser session (below). Errors found before the client and its redirect are validated render a page and never redirect. |
| `POST /oauth/authorize` | The page's own form: Allow returns `303` to the client redirect with `code`, `state` and `iss`; Deny returns `error=access_denied`. |
| `POST /oauth/token` | `application/x-www-form-urlencoded`, HTTPS (or the approved trusted proxy). `authorization_code` with exact `redirect_uri`, `client_id` and PKCE `code_verifier`; `refresh_token` with rotation. RFC 6749 errors (`invalid_grant`, `invalid_request`, `invalid_target`, `invalid_scope`, `unsupported_grant_type`, `temporarily_unavailable`). |
| `POST /oauth/revoke` | RFC 7009. Revokes an interactive token family or the presented Claude Auto-connect access token. Unknown tokens or another client's tokens answer `200` without effect. |
| `POST /oauth/register` | Opt-in RFC 7591 JSON registration over HTTPS for an exact configured hosted callback. Returns `201` and the eligible public client's metadata. |
| `POST /api/auth17/native/oauth-clients` | Imported 1.6 system operator agent only (native route contract with a client-generated `parent_request_id`): `client_kind`, `redirect_uris`, `scope`. Creates a static public client. |
| `POST /api/auth17/browser/access/actions`, route `oauth-clients` | Current deployment operator's browser session with a fresh step-up, in the selected tenant (#2645): `{"parent_request_id", "route": "oauth-clients", "request": {"client_kind", "redirect_uris", "scope"}}` with the session's CSRF header. Creates the same static public client. The Portal's **OAuth clients** screen sends it. |
| `GET /api/auth17/browser/oauth-clients` | Current deployment operator's browser session, selected tenant (#2655). The tenant's OAuth clients, the hosted registration status as discovery computes it, and the recent refused registrations. A member is refused. |
| `POST /api/auth17/browser/access/actions`, route `oauth-dcr` | Current deployment operator's browser session with a fresh step-up (#2655): `{"parent_request_id", "route": "oauth-dcr", "request": {"op", "expected_revision", "client_id"?}}`. One change to the selected tenant's complete stored profile: `add` a client (its callback is read from the store), `remove` a client's entry, `off`, or `import` the policy file's profile (the answer's `left_out` names the entries Hivemind cannot keep). A stale `expected_revision` is refused. Audited as `oauth_dcr_profile_set`. |

Responses carry `Cache-Control: no-store`. At the token endpoint, a
`client_secret`, an `Authorization` header or client assertion is refused:
Hivemind supports public clients with `none` authentication. Authorization-code
clients use PKCE. A CIMD document
may advertise other methods, but only a client that also supports `none` is
accepted, under the negotiation rule below.

## Consent page (AUTH-5b)

The page is served by Hivemind itself, without script, on the default Portal
sign-in card (design contract: `DESIGN/hivemind/ADMIN_CONSOLE_DESIGN.md`
§2.3.3.1). It requires, in this order:

1. **The issuer origin.** Session cookies are host-bound: the page only serves
   requests whose `Host` is the policy issuer; another host gets a `403` page.
2. **A valid client request.** `client_id` (CIMD URL or pre-registered ID),
   exact redirect, PKCE `S256`, resource and scopes are validated by the AUTH-5a
   authority before anything else; the page never redirects an invalid client
   or redirect (RFC 6749 §4.1.2.1). Before sign-in no tenant is known: the
   request must be accepted by at least one active tenant, and consent checks
   it again against the tenant of the session.
3. **A #707 browser session with a recent identity proof.** On a strict
   connection that is a signed IdP authentication; on a standard SSO connection
   (#1571) a verified identity confirmation, which is not proof of fresh human
   authentication. Without a usable session (no session cookie, a session
   that is unknown, expired or revoked, or a missing or mismatched CSRF
   cookie), when that proof is older than
   `CONSENT_AUTHENTICATION_SECONDS` (600 s), or when standard evidence meets a
   connection that is now strict, the page offers its available sign-in methods.
   A local account can use **Sign in with email** with its password and TOTP,
   including on a server without OIDC. A stale local session can sign in again
   from a consent page or an expired consent submission. The Portal keeps the
   bounded continuation in a same-origin URL fragment and reopens the original
   authorization GET. The OAuth handler validates the request again and the
   person explicitly approves the fresh consent form.
   A strict login asks the IdP for a fresh authentication (`prompt=login`,
   `max_age=0`); a standard login is one new OIDC round trip that, for the same
   account, keeps the browser session's existing deadline. Both return to the same request through a
   short-lived `__Host-hivemind_return` cookie (only an `/oauth/authorize?…`
   path is accepted, and only if the serialized cookie stays within 4,000
   bytes, below the browsers' 4,096-byte limit; a longer request is refused
   with `too_long` before the login rather than lost after it) and a same-origin continue page, so the `SameSite=Strict`
   session reaches the consent page after the cross-site IdP redirect.
4. **A double-submit CSRF value.** The form carries the session's CSRF cookie
   value, whose hash must match the session; the POST also needs the exact
   `Origin`.

The page shows the signed-in email, the client (its CIMD `client_name` and URL,
or "pre-registered by your operator"), where the answer returns (for loopback:
"an application on this computer (port N)"), the requested access (never
administration), the spaces the connection may use (checked by default) and the
agent to act as: a new linked agent (default name `MCP client`), or an existing
agent linked to the same user, which keeps only its own access. Signing out of
the Portal does not disconnect the application; revoke its OAuth family to
disconnect it.

The store consent transaction also enforces freshness: a code never expires
later than `session.authentication_at + 600 s` or the session's expiry. Every
new connection, including a reconnection after family expiry, requires recent
identity evidence and explicit Allow; a returning login never consents
automatically. OAuth grants no administration rights, even when the person is
an operator. Double submission of one rendered page cannot mint a second code.

The page sends its own CSP (`default-src 'none'`, no script) whose
`form-action` names the exact redirect origin on consent, or the configured
IdP origin on reauthentication: browsers apply `form-action` to the redirects of a form submission.
A provider whose authorization endpoint is not on its issuer origin needs that
origin added there. `Referrer-Policy: same-origin` (not `no-referrer`, which
makes browsers send `Origin: null` on the page's own forms).

### Behind the bundled WAF

`waf/Caddyfile` keeps the page's own CSP for `/oauth/authorize` only and
removes CRS rules 931100 and 934110 for the single argument `redirect_uri` on
`/oauth/authorize` and `/oauth/token`: they read the native clients' loopback
redirects as attacks and returned `403` (verified on the pinned WAF image,
2026-10-25). Hivemind never contacts `redirect_uri`; it compares it exactly to
the client's registered rules. Everything else stays inspected. A `[::1]`
redirect is still blocked by other CRS rules; the supported clients use
`localhost` and `127.0.0.1`.

## Scopes and consent bounds

`hivemind:read` grants `read`; `hivemind:write` grants `read` and `write`.
`offline_access` is accepted and ignored (a rotating refresh token is always
issued). OAuth never grants `manage`, capability flags or operator scope.

Consent uses the authenticated browser session and selected tenant. It
selects an existing agent linked to the same active user, with its exact ID and
expected association revision, or explicitly creates a new linked agent through
the existing same-user path. Another user's agent or a standalone agent is
refused; consent never detaches an agent. Access is bounded by the requested
scopes, the client's allowed scopes, and the user's and agent's current grants
in that tenant. Login and client registration alone grant no space access.

## Redirects and client registration

- Exact string match for HTTPS redirects. Web clients never redirect to
  loopback, IP-literal or `localhost` hosts.
- Native loopback rules (`http://127.0.0.1`, `http://[::1]`, `http://localhost`)
  match any concrete port with the exact path and query (RFC 8252 §7.3; the
  `localhost` form is required by Claude Code). No prefix, wildcard or fragment.
- The client kind is declared by the operator (static route or CIMD policy
  entry), never inferred from a URL; a document `application_type` must agree.
- CIMD documents are fetched only from listed URLs through the pinned, bounded
  transport (no private networks, no redirect, 5 s, 64 KiB, identity encoding).
  Their `client_id` must equal the URL. The document hash is pinned on the client row; a changed document
  creates a new audited client revision during the next consent.
- **Public-method negotiation (#2299):** when a document supplies
  `token_endpoint_auth_methods_supported`, it must be a list of 1–8 distinct
  method names containing `none`. Each name is 1–64 ASCII letters, digits or
  `._~-`. Hivemind selects `none`, the only method its authorization-server
  metadata advertises. The optional singular `token_endpoint_auth_method`
  is a legacy preference: it is syntax-checked with the same bounds but does
  not override the common method. ChatGPT's preference for `private_key_jwt`
  therefore does not prevent public PKCE. Without the plural field, explicit
  singular `none` is still required; omission or a confidential-only method
  is refused. An invalid plural field cannot fall back to singular `none`.
  This follows [OpenAI's client-registration contract](https://developers.openai.com/plugins/build/auth#client-registration).
  Signing metadata such as `jwks_uri` and `token_endpoint_auth_signing_alg` is
  ignored under the rule below: no JWKS fetch or assertion verification is
  enabled, and no new authentication mode is stored.
- Members Hivemind does not use are ignored (#2295): a document is not refused
  for carrying them, and they are never stored, displayed or used to decide the
  client kind, redirects, grants or authentication. Only the validated
  `client_id`, kind, redirects and document hash reach the client row; the
  consent page shows `client_name` and the URL. Bounds: at most 64 top-level
  members, and a document carrying `client_secret` or
  `client_secret_expires_at` is refused, since a secret published in a public
  document protects nothing. Strict JSON decoding is unchanged (duplicate
  members, floats and excessive depth are refused, in any member). Editing an
  ignored member still changes the document hash, hence the client revision.
- A document's `grant_types` must contain `authorization_code`. It may also
  declare grants Hivemind does not issue, such as the hosted Claude apps'
  `urn:ietf:params:oauth:grant-type:jwt-bearer` (#2295): each entry must be a
  well-formed grant name or absolute URI, with at most 8 distinct entries.
  Declared grants confer nothing: they are not stored, the token endpoint still
  answers `unsupported_grant_type` to anything but `authorization_code` and
  `refresh_token`, and discovery still advertises only those two.

### Enable hosted Dynamic Client Registration

A hosted connector such as ChatGPT or Mistral Vibe Work can register itself
with `POST /oauth/register`. Hivemind answers with one of the tenant's static
`web_public` clients, chosen by the exact callback the connector sends. A
deployment operator sets this up in the Portal, under **Users & Groups ›
OAuth clients**, in the tenant the connector should reach. Each change asks
for a fresh step-up and is audited.

1. Under **Clients**, choose **Create client**: kind **Web**, the connector's
   exact callback, and the scope ceiling.
2. Under **Hosted registration**, choose **Add profile…** and pick that
   client. Discovery advertises `registration_endpoint` on the next request;
   Core does not restart.
3. If a connector is refused, **Refused registrations** shows the callback
   it sent, its name and its user agent. Choose **Create client for this
   callback…** on that row, then add the client to the profile.

**Refused registrations** keeps the last 16 refusals in Core's memory until
Core restarts, with printable text only and no address. The screen keeps its
answer within the Portal's read size: long lists continue with **Show more
clients**, and older refusals or extra callbacks it leaves out are counted.
At very small `RESPONSE_MAX_BYTES` values it shows the status alone, says how
many profile entries and clients it leaves out, and then offers only **Turn off
hosted registration**. A connector is only
refused, and therefore listed, while a profile is served: with no profile,
discovery advertises no registration endpoint and connectors do not try. Take
the first connector's callback from its own documentation or settings.

Rules:

- `static_clients: true` in the OAuth policy file stays required. With
  `false`, no profile can be added and registration is not served.
- One tenant serves hosted registration at a time, because a request is
  matched on its callback alone. Adding a profile is refused while another
  tenant serves it; that tenant's operator turns it off first. Two tenants
  with a profile saved at once (written outside the Portal) serve nothing.
- A profile entry is usable only while its client is active, static, `web`,
  and has exactly that one callback. The screen names the reason for each
  unusable entry, and discovery stops advertising registration when no
  entry is usable.
- A stored profile holds at most 16 entries, each with a callback of at most
  512 printable ASCII characters, and its stored form is at most 16,384
  characters. Quotes and backslashes count twice there, so 16 long callbacks
  full of them may not fit: adding a client that would exceed the size is
  refused, and Hivemind keeps the profile as it was.
- Registration returns the public client ID without creating or modifying
  any authority record. The response identifies the `none` authentication
  method and the code and refresh grants. A requested scope must match the
  client's scope ceiling. The usual login, consent and PKCE checks govern
  issuance, and the consent screen names the client by its callback host.
- **Remove…** on an entry, or **Turn off hosted registration…**, stops new
  registrations at once. Existing connections keep working: disable the
  client (**Disable…** under **Clients**) to revoke its grants, refresh
  families and access tokens, or revoke a single OAuth family.

The profile lives in the authority store (schema 6), in table
`oauth_dcr_profiles`. A deployment that used the policy file's `dcr` object
keeps it working after the upgrade: the screen shows that profile as **From
the policy file**. **Save to Hivemind** stores it from the file Core holds,
leaving out, and naming, the entries Hivemind cannot keep; the profile can then
be edited here. **Turn off hosted registration…** also works on a file profile. From the first profile
saved in any tenant, the file's `dcr` is ignored and Core logs a warning at
startup; remove the key from the file. When both exist, the stored profile
always serves. The switch is one-way: a stored profile is never deleted, and
turning hosted registration off keeps Hivemind as the source. Going back to the
file means restoring an authority snapshot taken before the first save.
**Save to Hivemind** shows how many file entries it would leave out (a callback
Hivemind cannot keep, a client that is missing or disabled, or, in file order,
an entry that would make the stored profile exceed its size, shown as **Does
not fit in the stored profile**); those stop being served. It is refused if the file or its clients changed since the screen was
read. Core reads the policy file only at startup. Restoring an authority snapshot
restores the profile it contains; an entry whose client the snapshot lacks
or has disabled is shown unusable and is not served.

For automation, the screen's two calls are documented in the endpoint table
above: route `oauth-clients` creates a client and route `oauth-dcr` adds or
removes one profile entry, turns the profile off or imports the file profile,
both on `POST /api/auth17/browser/access/actions` with a browser session and a
fresh step-up.

Expose `POST /oauth/register` through the same trusted HTTPS ingress as the
other OAuth endpoints. The bundled WAF gives this route a separate budget of
30 requests per minute per peer. Configure an equivalent rate limit if you
use a different ingress. The server limits JSON bodies to 16 KiB and bounds
body collection and concurrent requests.

The local HTTP contract tests cover exact profile selection and registration.
Before relying on a connector's profile, check it on your own deployment:
a second independent connection, refresh, per-user revocation, client disable
and rotation.

## Lifecycle, replay and recovery

- Client creation, consent, exchange, refresh and family revocation mutate the
  authority store and append their audit event in the same transaction.
  Each emission checks current client policy, resource/audience, scopes and
  user/agent authority; parsing an old snapshot never authorizes it.
- A consumed refresh token presented again revokes its family and linked
  credentials in an audited transaction; a reused code revokes its
  family only when the replay proves the exact redirect and the PKCE verifier,
  so a party holding just the code cannot end the legitimate session.
- `/oauth/revoke` resolves the presented token and client, then atomically
  revokes the family, its refresh rows and linked OAuth access credentials.
  Unknown tokens or tokens belonging to another client have no effect.
- A consolidation or another queued job belongs to the agent, not to the access
  token that requested it (#2925). It keeps running after that token expires or
  is refreshed, while the grant family (standard client) or the member binding,
  organization trust and client (Claude Auto-connect) stay valid. Rights are
  checked again at each start and checkpoint, within the token's scope.
  Revoking the token or its family, disabling or revising the client, or
  revising the trust, binding or agent stops it with `authorization_revoked`
  (unlike a static agent credential, whose revocation leaves its queued jobs to
  the agent);
  a family past its end stops it with `authorization_expired`. See the
  [durable worker](DURABLE_WORKER.md).
- Token secrets are returned once, not retained in command receipts. If a
  successful exchange/refresh response is lost, retrying the consumed secret
  triggers replay handling; a new consent is required. Store failures return
  `temporarily_unavailable`. There is no legacy journal, reserved mutation lane
  or #777 checkpoint prerequisite in this runtime.

## Registration modes (#1264)

| Mode | Claude Code 2.1.286 | Codex CLI 0.162.1 |
| --- | --- | --- |
| CIMD | Used automatically: `https://claude.ai/oauth/claude-code-client-metadata`, redirect `http://localhost:<port>/callback`. | Used automatically (`auto`, or `--oauth-client-registration cimd`): `https://chatgpt.com/oauth/codex/client.json`, redirect `http://127.0.0.1:<port>/callback`. |
| Pre-registered | `claude mcp add … --client-id <id> --callback-port <port>` with an operator static client. | `codex mcp add … --oauth-client-id <id>` with an operator static client. |
| DCR | No native DCR profile. | `--oauth-client-registration dcr` has no native DCR profile. |

List both CIMD URLs in `cimd_documents` (`native_public`) to offer them. A
static client for both CLIs uses `redirect_uris`
`["http://localhost/callback", "http://127.0.0.1/callback"]` (any port).

OpenCode publishes its own document, which Hivemind accepts as
`native_public` (the document declares `application_type: native`, so
`web_public` is refused):

| Document | Kind to declare | Redirects (any port) |
| --- | --- | --- |
| `https://opencode.ai/oauth/opencode/client.json` | `native_public` | `http://127.0.0.1/callback`, `http://localhost/callback`, `http://127.0.0.1/mcp/oauth/callback` |

OpenCode uses this document when the server offers CIMD and its
`oauth.redirect_uri` setting is not set. Setting `redirect_uri` makes it
fall back to Dynamic Client Registration, which Hivemind does not offer. With
an operator static client, the client ID goes in OpenCode's `oauth.client_id`,
without `client_secret`; the static client above, with its `/callback`
redirects, fits it.

The hosted Claude apps (claude.ai, Claude Desktop, mobile) use a different
document, accepted since #2295 (see the connector guide below):

| Document | Kind to declare | Redirect |
| --- | --- | --- |
| `https://claude.ai/oauth/mcp-oauth-client-metadata` | `web_public` | `https://claude.ai/api/mcp/auth_callback` (exact) |

Declare it `web_public`, as in the example policy above. The kind is never
inferred: the document carries no `application_type`, so Hivemind would also
accept it under `native_public`, but that declaration is wrong for a client
whose callback is Anthropic's web endpoint.

## Client guides

**Claude Code (local CLI).** The machine running Claude Code reaches Hivemind
directly; the OAuth callback is a loopback port on that machine.

```bash
claude mcp add --transport http hivemind https://hivemind.example.org/mcp
claude mcp login hivemind     # opens the browser: sign in, then Allow
claude mcp get hivemind       # Status: ✔ Connected
claude mcp logout hivemind    # revokes the tokens at Hivemind (RFC 7009)
```

`--no-browser` prints the URL and accepts the redirect URL pasted back (SSH or
headless machines). A private CA is trusted with `NODE_EXTRA_CA_CERTS`.

**Codex CLI (local).** `codex mcp add hivemind --url https://hivemind.example.org/mcp`
detects OAuth and starts the sign-in; `codex mcp login hivemind [--no-browser]`
repeats it. Codex 0.162.1 `codex mcp logout` only deletes its local credentials;
it does not call the revocation endpoint (see revocation below). In `codex exec`
with `approval_policy = "never"`, allow the Hivemind tools explicitly
(`mcp_servers.hivemind.tools.<tool>.approval_mode = "approve"`). A private CA is
trusted with `CODEX_CA_CERTIFICATE`.

**ChatGPT hosted connector (#2299).** Allowlist
`https://chatgpt.com/oauth/client.json` as `web_public`. Its published callback
is exactly `https://chatgpt.com/connector_platform_oauth_redirect`. Hivemind
advertises `authorization_response_iss_parameter_supported: true` and returns
its exact issuer in successful and denied authorization redirects, enabling
OpenAI's stable callback mode. Compare the exact client ID and redirect shown
by OpenAI's MCP management page; do not add wildcard redirects. If the page
shows callback-specific URLs instead, investigate discovery/issuer validation
before changing the allowlist. See [OpenAI authentication](https://developers.openai.com/plugins/build/auth#protect-callbacks-with-issuer-identification).

The hosted connector uses the web document above; Codex configured directly
on a local host uses `https://chatgpt.com/oauth/codex/client.json` as
`native_public`, with loopback callbacks. Neither entry substitutes for the
other. In both cases OAuth tokens identify the Hivemind user and owned agent,
not an OpenAI account supplied to Hivemind.

A hosted connector also needs a usable
network path and browser login; network configuration and deployment are
separate work. See [OpenAI connection options](https://developers.openai.com/plugins/deploy/connect-chatgpt).

**Claude custom connector (claude.ai, Claude Desktop, mobile).** These
connectors are brokered by Anthropic's cloud. With the dialog's default
("Use Claude's published identity"), Claude identifies itself with the CIMD
`https://claude.ai/oauth/mcp-oauth-client-metadata` and its callback is
exactly `https://claude.ai/api/mcp/auth_callback`. The operator lists that URL
in `cimd_documents` with `"client_kind": "web_public"`; no client ID or secret
is entered in Claude. A `web_public` static client with that redirect remains
the alternative for a client ID entered by hand.

Anthropic's servers, not the person's machine, call Hivemind's `/mcp`,
`/.well-known/*`, `/oauth/token` and `/oauth/revoke`. Those routes must be
reachable from Anthropic's published egress range over HTTPS with a publicly
trusted certificate. Only `/oauth/authorize` (sign-in and consent) is loaded by
the person's browser. A loopback or private-network URL that works for Claude
Code does not work there. Anthropic documents its requirements in
[Connector authentication](https://claude.com/docs/connectors/building/authentication.md).

Since #2295 Hivemind accepts that document and serves the code flow to that
client.

**Manually configured bearer (unchanged).** An operator-issued native
credential still works as a static header without OAuth, e.g.
`claude mcp add-json … '{"type":"http","url":"…/mcp","headers":{"Authorization":"Bearer ${HIVEMIND_TOKEN}"}}'`
or `codex mcp add … --bearer-token-env-var HIVEMIND_TOKEN`.

### Revocation and expiry

- `claude mcp logout` revokes the refresh and access tokens (RFC 7009); the
  whole family is closed.
- An operator can close any family server-side:
  `POST /api/auth17/native/reductions` with
  `{"action":{"tag":"record_revoke","record_kind":"oauth_grant","record_id":"<family_id>"}}`.
  The client then gets `401 invalid_token` and `invalid_grant` on refresh and
  asks for a new sign-in.
- A family ends at its absolute bound whatever the rotations; the client must
  obtain fresh identity evidence and consent again.
- A JIT user who leaves the IdP cannot sign in again, but families already
  issued stay valid until they are revoked or reach their bound: there is no
  immediate directory revocation without SCIM (#708).

### Errors people see

| Situation | What happens |
| --- | --- |
| Client not allowed (unlisted CIMD URL, unknown static ID) | Page "This connection cannot be completed", reference `invalid_client`; no redirect. |
| Invalid or unregistered redirect, bad PKCE, wrong resource or scope | Same page with `invalid_request`, `invalid_target` or `invalid_scope`; no redirect. |
| No usable session (none, unknown, expired or revoked, or a missing or mismatched CSRF cookie), or IdP sign-in (strict) or identity confirmation (standard SSO) older than 10 minutes | Sign-in page; after login the person returns to the same request. Submitting the consent form without a usable session still shows `session`. |
| No session and no usable sign-in method | Page with `providers`; no redirect. |
| Request too long to resume after sign-in (return cookie would exceed 4,000 bytes, e.g. a ~3,000-character `state`) | Page with `too_long` before any IdP login; a fresh session can still answer it directly. |
| Consent form that could not be posted back (worst case: every space checked, longest agent choice, maximal name) above 32 KiB | Page with `too_long` instead of a consent that could not be submitted. |
| The user has no space | Consent page explains it; Allow is disabled. |
| Deny | Redirect with `error=access_denied` (the client reports a refused authorization). |
| Access token expired | The client refreshes silently. |
| Family revoked or expired | `401 invalid_token` on `/mcp` with the RFC 9728 challenge, `invalid_grant` on refresh; the client asks to sign in again. |
| DCR requested without an eligible hosted profile | Discovery omits `registration_endpoint` when no profile is eligible. A registration request for an unmatched callback returns `invalid_redirect_uri`. |

## Qualification record (#1264, 2026-10-25)

Isolated local bench: Keycloak 26.8.1 realm with a public PKCE client (JIT,
verified `example.org` email), Hivemind from the PR source with fixture Root
storage, a disposable CA trusted only by the clients and the runner, names
`core1264.localhost` and `idp1264.localhost`. Clients: Claude Code 2.1.286 and
Codex CLI 0.162.1 on macOS. Proven: add, IdP sign-in, consent, loopback code,
token exchange, real `short_note` calls by both models through their linked
agents, refresh after the 300 s access lifetime, Claude Code logout revocation,
operator revocation observed by Codex, pre-registered clients for both, DCR
refusal, manually configured bearer for both, family expiry followed by a fresh
IdP sign-in, and JIT departure (see the PR for the dated evidence). Not proven:
the Claude cloud connector (its document is accepted since #2295, still
without a live connection), ChatGPT hosted connectors, the current
authority-store runtime, production images, RC or provider certification.

## ChatGPT CIMD local evidence (#2342, port of #2299, 2026-11-11)

The offline ChatGPT fixture includes the live document's plural capabilities,
legacy `private_key_jwt` preference, signing metadata and extra grant. The
values test accepts it while preserving Codex/Claude cases and rejecting
malformed or confidential-only declarations. The existing store consent
scenario exercises ChatGPT as `web_public`: exact callback and issuer,
metadata digest pinning, consent, public code exchange, tenant isolation and
refusal of client assertions, secrets and unsupported grants. These are local
SQLite/ASGI witnesses on this RC with fixture browser sessions and CIMD fetches,
not a live OpenAI or IdP login. Anonymous OIDC sign-in is available through
#2354; the design-system page changes from main (#2307) are not included.
PostgreSQL and hosted end-to-end qualification are
not established by this evidence.

## Claude Auto-connect setup

1. Upgrade the [authority store](DEPLOYMENT.md#authority-store-upgrade-to-schema-7)
   to the current schema and configure the Claude web CIMD client in the OAuth server
   policy. Serve OAuth discovery, the token endpoint and MCP over HTTPS.
2. In Claude Team or Enterprise, add the deployment's MCP URL as a custom
   connector. Open **Managed authorization**, choose **Claude-issued** and
   copy the issuer URL for the organization.
3. Sign in to Hivemind as a deployment operator with active membership in
   the intended tenant, select it, and open **Platform Ops → Users &
   Groups → Claude Auto-connect**. Enter the issuer URL and confirm your
   identity when prompted. Copy **Tenant ID** to the Claude setup so the
   assertion names the intended tenant.
   Then declare the tenant's [Claude Auto-connect domains](#claude-auto-connect-domains).
4. Active accounts imported from Hivemind 1.6 and active local accounts created
   by an operator can connect without a prior OIDC sign-in. Newly imported
   accounts start pending. To activate one without OIDC, an operator starts
   [local password and TOTP setup](AUTH17_LOCAL_CREDENTIALS.md#portal-sign-in)
   for the existing account and the member completes it. The email in the
   signed assertion must match the address recorded for the member in the
   selected tenant. Changing that address revokes outstanding Claude access.
   Installer-created and OIDC accounts use the email verified by their
   Hivemind OIDC binding. A member with a new email can be provisioned
   automatically when Claude sends the explicit tenant ID. Hivemind binds
   that account to the Claude issuer and subject and reserves its private
   personal space. The member can initialize it with `space_personal`.
   Each eligible member gets a dedicated `claude-auto-connect` agent in the
   selected tenant. Later exchanges reuse it.
   A deployment operator can [merge an account](AUTH17_PORTAL_ACCESS.md) into
   another active account of the tenant. An assertion with the retired
   account's address, and its Claude subject when one was bound to it, is then
   admitted as the surviving account's dedicated agent. That account must
   still be able to sign in to Hivemind by itself, and the merged address must
   be in the tenant's Claude domains.
5. Run Claude's connection test. From an eligible Claude account, exercise
   an allowed tool and confirm that an ungranted space is refused. The
   [Claude setup guide](https://claude.com/docs/connectors/building/enterprise-managed-auth)
   documents the current custom-connector flow.

The token endpoint accepts the RFC 7523 JWT bearer grant from the configured
Claude web client. Its access tokens have `expires_in` of at most 900 seconds.
Claude renews with a fresh assertion. Claude credentials inherit the member's current read and write permissions in
that tenant, bounded by the OAuth scope. Changes to user, group or project
grants take effect on the next request. Deployment operator and manage
permissions are outside the Claude scopes. A write-scoped Auto-connect
credential can also call `space_create`. Creation grants the member read and
write access to the new space. Subsequent calls use the tenant-scoped
`space_id` returned by creation.
The grant yields an access token only. Hivemind protects the dedicated agent
from deletion, suspension and owner reassignment because its identity is stable
across connections. Operators can remove the member or disable tenant trust.
Removing a tenant member invalidates their existing tokens. After a member
returns, access requires a new assertion and uses only current grants. Grants
shown for ordinary agent credentials do not describe a Claude token's inherited
rights.

Disabling or replacing issuer trust, removing the member from the tenant,
suspending the member, and locally revoking a token block access in
Hivemind. Claude organization removal stops new assertions. Outstanding access
expires within the issued token lifetime. An audited snapshot recovery that
rolls back authority also invalidates prior Claude-issued access and fences
assertions issued before the recovery boundary.

### Claude Auto-connect domains

A Claude-issued assertion proves only that the trusted organization assigned
the address to one of its seats; Hivemind does not otherwise check that the
member owns it. Each tenant therefore keeps its own list of e-mail domains
that Claude Auto-connect admits. An assertion whose address is not in an
exactly listed domain neither matches an existing account nor creates one,
whatever the account's origin. A subdomain is not covered by its parent. An
empty list, or a tenant that never had one, admits nobody. The check is
repeated on every request: removing a domain ends the access of its members
immediately. An assertion that carries `email_verified` with any value other
than `true` is refused.

The list is separate from the OIDC connections' allowed domains. An operator
reads and sets it offline with Core stopped, against SQLite or PostgreSQL
(`--postgres-dsn-file` and `--postgres-schema`):

```bash
python -m live_mem.core.maintenance_cli claude-domains \
  --store-path /path/to/authority.sqlite --tenant <tenant-id>
python -m live_mem.core.maintenance_cli claude-domains \
  --store-path /path/to/authority.sqlite --tenant <tenant-id> \
  --domain example.org --domain example.com --confirm-core-stopped
python -m live_mem.core.maintenance_cli claude-domains \
  --store-path /path/to/authority.sqlite --tenant <tenant-id> --clear --confirm-core-stopped
```

The first command prints the current list. `--domain` replaces the whole
list and accepts lowercase A-label domains only, as `oidc provision` does
(write an internationalized domain as `xn--…`). `--clear` empties it. At most
64 domains are kept. Each change is one audited `claude_domains_set` event;
refusals print `claude_domains` (invalid list) or `claude_domains_tenant`
(unknown tenant).


## Known limits

- Active-family quotas do not bound all retained OAuth history in the
  relational store. Expiry and revocation do not delete rows; plan retention
  and storage capacity separately. The retired #777 registry-retention design
  does not describe this runtime.
- The OIDC callback accepts bounded non-authoritative provider metadata,
  including normal Keycloak `session_state` (#1315), independently of SCIM.
  Its 8,192-byte/32-field bounds and duplicate/error rejection preserve the
  existing issuer, browser, PKCE and nonce checks. The earlier OAuth client
  qualification above enabled “Exclude Session State From Authentication
  Response”; it remains historical evidence, not proof of the normal callback.
  See the [OIDC guide](AUTH17_OIDC_INSTALL.md#keycloak-callback-qualification)
  for the separate browser/JIT witness and qualification limits.
