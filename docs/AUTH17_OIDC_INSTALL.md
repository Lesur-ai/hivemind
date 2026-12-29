# OIDC installation and independent browser sessions

SCIM provisioning and provider certification target 1.8.0.
Directory-owned account restrictions below protect retained records; they do
not advertise a supported 1.7.0 SCIM service. OIDC/controlled JIT and profile
email changes remain in 1.7.0. JIT cannot automatically detect upstream
departures; use explicit local offboarding and bounded session/refresh expiry.

**Keycloak callback metadata:** the 1.7.0 callback accepts `code`/`state`,
optional `iss` and bounded provider metadata such as `session_state`. The query
is limited to 8,192 bytes and 32 fields, including the required fields. Unknown
metadata is ignored; it never supplies identity, permissions, nonce or session
lifetime. Duplicate decoded field names, error-response fields and empty
`code`/`state`/`iss` are refused. Issuer, browser correlation, PKCE and signed
nonce/verified-email checks remain mandatory. Keycloak's “Exclude Session State
From Authentication Response” option is no longer required by this parser.
The earlier isolated OAuth-client proof used that workaround; it is historical
and does not certify the corrected normal-response path. Its separate actual
Keycloak browser/JIT witness and current evidence are tracked under 1.7.0 OIDC,
independently of SCIM.

This path requires the installed prepared v3 runtime and `HIVEMIND_AUTH=on`.
The authority-store mode instead reads its connections from
[`AUTH_OIDC_CONNECTIONS_FILE`](AUTH17_OIDC_CONNECTIONS_FILE.md).
It does not migrate v2 or activate AUTH17 on existing deployments. Imports under
`live_mem` remain the transitional server implementation namespace.
For a genuinely new deployment, [fresh S3 installation](AUTH17_FRESH_INSTALL.md)
produces the real runtime installation, keys and private OIDC store below.
Existing v2 buckets still require guarded migration; never initialize over them.
Set `auth_runtime_oidc_install_file` to a private local version-1 JSON installation:
`deployment_id`, `store_id`, `directory`, `directory_device`, `directory_inode`,
`key_file` and `version`. IDs and directory inode must match the installation.
The directory is mode 0700, files mode 0600; no component may be a symlink.
Create `owner.lock` inside it and supply a separate 32-byte AES key file.
Never place this file, key or private ciphertext in Mesh, artifacts or logs.
Maintenance/native combinations remain refused.

POST HTTPS `/api/auth17/oidc/install` with a current bootstrap or inventoried
legacy operator bearer and closed JSON `parent_request_id`, `domain`,
`connection`, `secrets`. Use the canonical JIT/OIDC shapes. Secrets are an ordered
base64 array matching client authentication then symmetric references,
deduplicated. The server allocates configuration IDs and returns only the
connection ID. Exact retries retain bytes and authority is checked again.

Anonymous admission is bounded to four owned begins and eight live pending
challenges. Private publication uses fsynced staging and immutable links.
Expiry frees only prospective unclaimed capacity, never uncertain/history bytes.
Before identity verification, public begins create only private five-minute flows;
authenticated B1 admission consumes retained shared history.

## Browser sessions

The React Portal at `/` includes the provider sign-in panel. The legacy shell
entry is retired; a leftover `HIVEMIND_PORTAL_SHELL` setting logs a warning and
still serves the React Portal.

**Provider setup (1.7.0).** The Portal has no provider setup form, and the
sign-in panel shows nothing for the deployment operator. The operator's own page,
`/#/first-operator` (no session needed), says that sign-in providers are
configured by the deployment operator in the OIDC connections file, and offers
**Assign the first operator** while no person holds the deployment operator
capability. Configure providers in [`AUTH_OIDC_CONNECTIONS_FILE`](AUTH17_OIDC_CONNECTIONS_FILE.md)
and record them with the offline [`oidc provision`](AUTH17_OIDC_CONNECTIONS_FILE.md#provisioning)
command.

**Standard profile.** The profile is a deployment setting, not a field of the
definition: the operator adds the connection ID to
`AUTH_OIDC_STANDARD_SSO_CONNECTIONS` and restarts Core.
Until then the connection keeps the strict profile, which Google cannot satisfy
(it does not prove a recent sign-in), so its sign-ins are refused.

**Callback failures.** A browser navigation to the callback that cannot
complete shows a same-origin page (Sign-in cancelled, This sign-in cannot be
completed, Sign-in is unavailable, This account cannot be used here) with a
opaque reference that is also logged with its private reason (the #1570 diagnostics), and a Try again / Choose another
account / Return action. Only a request that accepts `text/html` and is a
document navigation gets the page; every other caller keeps the JSON bodies and
status codes above. Provider-supplied text and internal codes are never shown,
and one message covers admission refusals so accounts are not enumerated. A
newer sign-in in another tab replaces the correlation cookie, so the older tab
ends on the expired-attempt page and never authorizes the newer transaction. The
callback never clears that cookie, on failure or on success, because by the
time a response lands it may belong to a newer tab's live attempt; a consumed
attempt cannot be replayed and the cookie expires by itself after five minutes.

**Portal destination.** Before leaving for the provider, the Portal keeps the
current hash route (strict grammar, no secrets) in per-tab `sessionStorage`
for ten minutes and restores it once after sign-in. MCP consent keeps using the
return cookie described above.

**One session (#1592).** One sign-in issues one browser session carrying the
user's current rights, including pre-existing deployment operator rights. There
is no separate operator activation, overlay cookie or operator deadline: the
routes `browser/operator-login` and `browser/operator-logout`, the cookies
`__Host-hivemind_operator(_csrf)` and the session fields `operator_overlay` and
`operator_expires_at_utc` no longer exist. `GET /api/auth17/browser/session`
reports `operator_scope` (`deployment_operator` only while the native operator
flows are usable now), `operator_available` (a current deployment grant exists),
`permissions: ["read"]` (the Portal API tier) and the current inactivity
`expires_at_utc`. It answers without waiting for optional email enrichment.
Routine session rotation was removed from the panel; `POST
/api/auth17/browser/rotate` is unchanged. `POST /api/auth17/browser/logout` ends
the session and expires the session, CSRF, retired overlay and legacy
`livemem_auth`/`livemem_mode_epoch` cookies.

**Portal shell (#1593).** At startup the Portal reads `GET /api/auth17/browser/session`
first. A readable session opens the existing shell directly (Home, or the restored
destination) with no token, no `/api/spaces` probe and no `system_whoami` read;
Spaces, health, Mesh availability and every screen's own data load afterwards and
never gate it. Without a session the startup data probe runs: it opens a local
deployment, and on a deployment with sign-in it answers 401 and the sign-in card
shows.
Sign-in options come from `GET /api/auth17/browser/providers` (active, host-bound
connections from the verified in-memory Root, no storage read). The provider list
and the session are read independently: a session read still pending never hides
an available provider button, and a failed or slow read (bounded to 8 seconds) is
reported with a retry. The shell shows what the session's rights allow: the read
tier screens, identity and access administration (operator-only tabs for a current
deployment operator), and nothing to activate or leave. Outcomes are presented
apart: 401 `browser_session_required` leads to sign-in; 403
`auth17_session_unavailable` is shown as "Not available yet with your sign-in";
`access_denied` is insufficient rights; 503 `auth_runtime_state` is a temporary
service state. One sign-out (`POST /api/auth17/browser/logout`) clears every
protected view. The current inactivity deadline or absolute cap requires sign-in
when the server confirms expiry; a temporary network failure is unconfirmed.

The React login panel can also import a canonical definition with exactly `domain` and `connection`; the operator bearer
and client/private-key and optional distinct symmetric secret are separate
password inputs, sent only to the HTTPS installation route and cleared after
confirmation. The definition uses `AUTH_DIRECTORY_CONFIG_V170.md`, including the
private store's installed IDs and exact secret-version references. No secret
material belongs in that definition, browser storage, logs or screenshots.
Ambiguous installation responses retain the same request ID for an exact retry.
The generic client supports the configured basic/post/client-secret-JWT/private-
key-JWT methods and static or discovery metadata; unsupported configurations
refuse rather than choose a weaker method.

The browser entry prepares a same-origin JSON POST to `/api/auth17/browser/login`
with `connection_id`, then performs top-level navigation to its returned provider
`redirect`. Form-encoded callers retain the 303 response. The JSON preparation
also serves email verification without relaxing CSP `form-action`. The provider must register the exact configured HTTPS callback.
The correlation cookie `__Host-auth17_enrollment` is Secure/HttpOnly/SameSite=Lax,
host-only with `Path=/` as the `__Host-` prefix requires, so another host under
the same parent domain cannot set or replace it; the callback reads no other
cookie name. It is consumed on a top-level GET, never a cross-site POST. The existing JSON
`/api/auth17/enroll/begin` entry still produces only enrollment without a session.
On a strict connection (the default) every browser login requests `prompt=login`
and `max_age=0`, and requires a signed fresh `auth_time`. Standard SSO keeps a
verified new round trip with optional `auth_time`, including persistent sessions
(see [Connection profiles](#connection-profiles-strict-and-standard-sso)).
A valid callback exchanges the code once with S256 and nonce,
retains its exact private witness and consumes it through B1. Subject, issuer,
connection, callback, browser and current domain/user/fences must all match.
An ambiguous code exchange is not retried: start a new login.

The session cookie `__Host-hivemind_session` is Secure, HttpOnly, SameSite=Strict
and Path=/, without Domain. Only its hash is persisted. The distinct Secure
`__Host-hivemind_csrf` cookie is readable to send `X-Hivemind-CSRF`; it is not a
bearer. Mutations require exact same-origin Host/Origin and the session-bound
CSRF value. GET `/api/auth17/browser/session` returns current identity and expiry,
never the cookie. POST `rotate` and `logout` at that prefix require empty JSON
and that header. A lost cookie-delivery response requires a new IdP login; a
retry cannot recover or remint its bearer. Cancellation before B1 delivery
admission creates no session.

Persistent browser lifecycle is specified in [AUTH17_SESSIONS.md](AUTH17_SESSIONS.md):
30-day configurable inactivity, 90-day immutable configurable absolute cap,
activity-only silent renewal and user-scoped revoke-all. Historical sessions
retain their old bounds. MCP OAuth families retain their separate contract.

Authentication never creates a grant. A new JIT user signs in with operator
scope none. An explicit deployment operator grant marks the recipient's
existing browser sessions in the same audited transaction. Those sessions keep
their ordinary access and show a sign-in reminder in the Portal. A fresh
verified sign-in can use the grant. Renewal, cookie rotation and tenant
selection preserve the original sign-in requirement. Every privileged use
checks the current grant. Removing it ends operator use at the next request
and clears the reminder on the next session check.

### Connection profiles: strict and standard SSO

Each OIDC connection uses one of two explicit profiles (#1571):

- **Strict recent IdP authentication** (default, and every existing
  configuration): the behavior above, unchanged. Logins and
  email verification request `prompt=login`/`max_age=0` and require a signed
  `auth_time` inside the login window; a missing or old `auth_time` refuses.
- **Standard SSO**, selected only by listing the connection's ID in
  `AUTH_OIDC_STANDARD_SSO_CONNECTIONS` (JSON list, default `[]`). It suits
  providers such as Google that do not emit `auth_time` by default. An
  already-open provider session may confirm identity, including the use of
  pre-existing operator rights in the one session. Persistent sessions (#1660)
  request signed fresh `auth_time` explicitly to start their absolute cap. No
  MFA claim, Security Bundle, broker or extra factor is introduced. Historical
  standard contexts keep their optional-auth_time interpretation.

Standard SSO still verifies the signed token (issuer, audience, nonce, PKCE,
signature, verified email and configured claim restrictions such as Google's
signed `hd`) and binds the same issuer/subject. Its session records
`authentication_at_utc` as the **verified identity confirmation**: the retained,
hash-bound local verification time of that OIDC round trip. A signed `auth_time`,
when present, stays only in the retained proof; Hivemind never derives one from
the current time or `iat`.

| Standard action | Bound |
| --- | --- |
| Ordinary login | Fresh IdP round trip; persistent session with inactivity and immutable absolute cap, as specified in AUTH17_SESSIONS.md. |
| Operator rights | Carried by the ordinary login while a pre-existing deployment grant is current (#1592); no activation, overlay or separate deadline. |
| MCP consent | Explicit client/resource/action choice after an identity confirmation younger than 10 minutes, otherwise one new OIDC round trip ([#710](AUTH17_OAUTH_MCP.md)). |
| Email change | As below: same issuer/subject, signed verified new address, explicit request. |
| Logout | Ends browser authority; MCP families persist until expiry or revocation. |

A #1571 standard operator overlay retained from before the upgrade is never
accepted again when presented as a cookie, whatever cookie name carries it;
historical evaluation keeps its recorded meaning for replay.

A standard round trip from a browser that already holds a current ordinary
session of the same connection (signing in again from the MCP consent page, or
an email verification) is a reconfirmation: when it returns the same account,
the new session records the new confirmation but keeps the existing lineage's
inactivity deadline. Its fresh authentication starts a new immutable cap. Another account, or a browser whose ordinary session already
ended, gets an independent login with its own lifetime. OAuth consent never
grants an MCP client administrative rights: browser authority never becomes
agent or MCP authority.

Profiles are frozen into each sealed login challenge and into the login journal
record (`standard_browser_login`, `standard_browser_access_login`, also as the
login part of `browser_sign_in`). New flows write context version 3
(`version`, `profile`, `session_seconds`, `confirmation_parent`), which can never
carry an operator activation; retained versions 1 (strict) and 2 (#1571
standard) keep their meaning for replay. Every admission
compares them with current policy: a challenge begun under the other profile
refuses at callback, and standard evidence never satisfies a connection that is
now strict for MCP consent or the privileged Portal routes. Historical audit
checks keep evaluating recorded authority as it was admitted. Removing a connection from the
setting is prospective: new logins become strict and existing ordinary sessions
keep their absolute expiry. Historical sessions, challenges and receipts keep
their original meaning; nothing is rewritten or reinterpreted.

### One sign-in operation and Portal admission (#1592)

**One operation.** The verified callback commits one `browser_sign_in` journal
operation under the flow's own exchange parent: one request, one receipt and one
Root publication carry the exact historical `LoginBegin`, `HumanEnroll` and
login values of that transaction. The provider proof is verified once, before
the commit, and again inside it against the current Root. The cookie is
delivered only after the Root publication and settlement, to exactly one
waiter; a repeated callback refuses and needs a new provider login. First and
returning logins use the same operation. An enrollment-only flow (no login
context) still uses `LoginBegin` and `HumanEnroll`, and a pending pre-upgrade
Root transaction keeps its separate session act, which never carries operator
rights.

**What the sign-in path no longer does.** Browser routes decide on the verified
in-memory Root instead of re-reading the Root and every space. Browser session
commits re-assert the retained space observations when the required-space set
and personal reservations are unchanged, and observe physically otherwise;
space access is still authorized when a space is actually accessed. Retained
capacity is measured exactly at startup, then bounded by every byte this
process submits under the counted journal prefixes. A would-be refusal and any
untracked writer re-measure exactly. The independent pre-condition journal
artifacts of these commits are written concurrently; `condition`, the Root and
settlement keep their order, so an interruption remains the same incomplete
operation that refuses at restart.

**Portal API admission.** On `/api/tool`, `/api/spaces`, `/api/backups/archive`
and `/api/admin/mesh/*`, a request without an `Authorization` header and with
`__Host-hivemind_session` is authenticated by that session as a native identity
(`type: auth17`, `mode: browser`). A state-changing request needs
`X-Hivemind-CSRF` with the session's CSRF value and a same-origin `Origin`.
Rights per space are the session ceiling, its scope and the user's current
grants, re-read on every decision. A right inherited through a project is
frozen on that project at sign-in and reads the spaces currently bound to it.
Native read tools are available. LONG reads reach the embedded Graph through
Core's read-only session bridge: the header `X-Hivemind-Auth17-Session-Caller`
is only ever sent with Core's own transport, and the Graph asks Core
(`/_internal/auth17/tickets/session-read`) to re-check the session's current
read right and the space's memory on every request, and again when a tool call
is dispatched. When the bearer is the Graph's own configured transport token,
that session read, which Core authenticates with it, is also the transport proof;
closing the MCP session (`DELETE /mcp`) proves the transport only and reaches no
memory (#1704). No agent is involved in this session path.

Managed MCP agents use the existing read-only Core bridge. Its `personal-read`
wire route also covers authorized common spaces and their verified MID archive:
Core resolves the current credential, association and agent/owner grants from
the authority store, then proves the exact primary and pinned archive memories.
Graph rechecks that proof before dispatch and grants only read permissions.
The caller binding travels only to the embedded Graph with Core's own transport;
neither that transport alone nor an external LONG credential grants agent access.

The four
MID commit tools (`mid_write`/`bank_write`, `mid_delete`/`bank_delete`,
`space_update`, `space_update_rules`) reach their handler for a session (#1612):
each effect is one commit ticket owned by the person (`CommitSessionTicketValue`,
user fence, no agent, no credential), admitted by the session's current actions
on that space at the tool's own level (write for `space_update`, manage for the
others) and checked again just before the write. A session never writes SHORT
notes, `live/`, journal or trash keys, personal-space rules or a Mesh-enrolled
space; those answer `access_denied` or an explicit refusal. `space_info` returns
`session_actions` for the opened space; `space_list` also includes these current
per-space actions on each browser-visible row. They only shape Portal controls:
Spaces offers consolidation for rows with `manage`, with an explicit all-agent
scope for humans, while the server rechecks the session's current space rights
for every submitted operation. List action metadata is never a global grant or
part of the shared catalog snapshot.
A session that is a deployment operator now (current grant, read on every call) also runs
`admin_configuration`, `admin_audit_recent` and `inference_self_test`; any other
session receives the tool result `code: access_denied` (#1618, see
`AUTH17_PORTAL_ACCESS.md`).
An action that no native identity can perform yet (SHORT authoring is permanently
agent-only; backups, automatic consolidation, manual custom LONG
binding, archive import: #1616, #1649, #1532) and the legacy token
administration, which no caller can run on a v3 registry (use Identity and access),
answer HTTP 403 with `code: auth17_session_unavailable` before
its handler. A rights refusal is `code: access_denied`, and an absent or invalid
session is 401 `browser_session_required`. No token or second sign-in is ever
requested. MCP and native agent routes never admit the browser session. An
explicit `Authorization` header keeps its existing meaning. Common-space creation (by a
current operator or a manager of the session's tenant, #3814) and eligible deletion
(by a current operator with resource authority) use native lifecycle handlers
(#1614); see [native space lifecycle](NATIVE_SPACE_LIFECYCLE.md).

**Mesh controls (#1617).** The existing `/api/admin/mesh/*` HTTP control plane
accepts the same browser session with a current `deployment_operator` scope
and deployment grant, plus explicit current resource rights intersected with
its session ceiling. Source preparation/invitation/approval require read and
manage; target acceptance/enrollment/resync/abandon/orphan recovery require
write and manage. Resume uses the retained local pairing role. Cancel and
member eviction require manage. Direct diagnostics require read; status lists
only readable resources. Preview of an existing target requires write/manage;
a genuinely absent target can be previewed before native creation grants access.
An ordinary resource manager without operator authority, an operator lacking
the action's resource rights, and a revoked operator receive `access_denied`.
Pair actions resolve their space from retained server state, never a caller alias.

The handler rechecks current identity and resource authority after body,
maintenance admission and retained-pair lookup. Session CSRF/Origin, explicit
confirmations, quiescence and recovery evidence remain. Recovery attribution is
`user:<UUID>`, overriding supplied labels. Native action audits contain validated
space/pair identifiers when available, action, user, request ID and outcome;
never codes/secrets or content. Known authorization/service refusals are
`refused`; unexpected interruption is `unconfirmed`. A service refusal can still
leave the existing durable recovery prefix; logs never replace protocol truth.
Unauthenticated/CSRF failures remain with the outer authentication owner.

Admission is the adapter's final current-authority check immediately before the
existing command owner. **Residual revocation window:** an admitted command may
wait for the owner's pair/space locks and execute after a grant is withdrawn.
It retains its safe completion/recovery contract; the adapter neither cancels
that admitted work nor adds checks inside peer protocol locks. Subsequent HTTP
admissions deny on current grants/ceilings. Peer Ed25519 credentials remain
internal and separate from browser authentication. No token entry or operator
re-login is needed.

There is no Mesh persisted-schema migration. Rolling back this adapter disables
native-browser Mesh admission while retaining pairing/membership/recovery data
in its existing format. The earlier single-sign-in journal rollback boundary
still applies. Joining a missing target consumes the common-space lifecycle
owned by #1614: it explicitly commits creator access and the current session
ceiling before returning `created`, which Join recognizes before accepting.
The Mesh capability itself grants no blanket content rights.

**Compatibility and rollback (#1612).** The first MID commit made by a session
stores a session ticket in the user's fence of the retained registry. Older
binaries reject that record shape and fail closed, so after that point keep this
binary or restore a pre-feature registry backup; a restore discards everything
committed after the backup, including later session commits, and is not
lossless. Agent tickets, history and receipts are unchanged and stay readable.
Behavioural rollback only: the four names return to `auth17_session_unavailable`
by reverting the tool gate. Back up the registry before the first session edit.

**Compatibility and rollback.** The first sign-in after upgrade writes the new
journal tag `browser_sign_in` and context version 3. Older binaries reject both
and fail closed, so rolling the binary back after that point requires restoring
this binary (the same one-way boundary as #1571). Old history (three-operation
logins, version 1/2 contexts, overlay sessions) stays readable and replayable.
Pending pre-upgrade logins complete as ordinary sessions; a pending operator
activation is refused and the person signs in once again.

**Compatibility and rollback.** With the default empty setting no new record
shape is written and strict redirects, proofs and journal bytes are unchanged.
After the first standard login, an older binary rejects the new journal tags and
version-2 contexts and fails closed: keep or restore this release rather than
rolling back. Removing the connection from the setting is the supported policy
rollback; it requires no connection disable, user or agent revocation, or
history rewrite.

Ordinary logout terminates the browser session. Rotated/revoked cookies and
consumed callbacks cannot reconnect it. It does not suspend the user, revoke
independent agent/OAuth-family credentials, or alter admitted Graph/Mesh tickets.
Security suspension/revocation still follows the fenced reduction protocol.
A human cookie never enters the legacy admin/MCP bearer path or bypasses
`/api/tool`; ACCESS-1 and OAuth use the typed current-session adapter.

## TLS, proxies and the legacy transition

Native OIDC supports direct HTTPS or an explicitly approved immediate TLS proxy.
Set `AUTH_BROWSER_TRUSTED_PROXIES` to a JSON list of exact peer IPs/CIDRs under
operator control. It defaults to `[]`; private or loopback source addresses do
not implicitly confer trust. The trusted proxy must overwrite a single
`X-Forwarded-Proto: https`, preserve the configured callback Host and reject
unapproved public Host values before forwarding. Composite, duplicate, malformed
or untrusted forwarded transport refuses. No arbitrary forwarded header proves
TLS. The application also checks exact callback Host and browser Origin.

The legacy `/api/login` route opens no session on a deployment with sign-in: it
answers 403 `portal_token_sign_in_unavailable` and sets no cookie. Native/OAuth
legacy ingress helpers retain their existing
private-peer proxy contract; the explicit CIDRs above govern human/browser OIDC
routes. Invalid CIDRs refuse startup. The Compose backend accepts the JSON list.
With Caddy TLS termination, configure its actual backend-facing IP/CIDR. With an
upstream TLS proxy and Caddy HTTP, configure Caddy's trusted upstream proxies to
preserve the original HTTPS indication, and trust only Caddy at the backend.
Do not expose the development HTTP listener as a native OIDC deployment.

A native browser session opens the Portal without a token (#1592, #1593), and it
is how people open the Portal. Agent access tokens are for MCP clients and the
CLI, accepted only in an `Authorization: Bearer` header: the sign-in panel has no
token field. Native callback clears an
existing legacy cookie to avoid a silent mixed identity, and when both cookies are
present the Portal API follows the browser session. Neither cookie revokes the
other's underlying credential; native sessions have independent finite revocation.

## Google installation, refusals and diagnostics

**Both Google issuers.** Google signs ID tokens with an `iss` of either
`https://accounts.google.com` or the bare `accounts.google.com`. Declare both in
the connection's `configured_token_issuers`: the HTTPS form as `discovery_exact`
(it must equal `issuer`) and the bare form as `documented_provider_variant` with
its evidence. The server builds the trust domain's `oidc_allowlist` itself, one
entry per configured issuer; an allowlist supplied in the request is ignored. A
connection with a single issuer behaves as before. A configured spelling that is
not a valid token issuer (a non-HTTPS URL, a host with a path) is refused, and a
token whose `iss` is not configured is rejected by the verifier. Bindings keep the
exact issuer and are never merged across spellings.

**Validation order.** The complete proposed directory (every trust domain,
connection and identifier, with its capacities) is validated before any private
secret is staged or anything durable is written, and again against the current
state when the request commits. An invalid definition answers HTTP 400
`control_input`: nothing was written, the registry lane keeps serving, other
requests are unaffected and no restart is needed. Correct the definition and send
it again with a new `parent_request_id` (the same id with different content is a
conflict; the same id with identical content is an exact retry).

Uncertain or partial writes and corrupted state still fail closed
(`control_recovery_required`) until the existing operator recovery; nothing
resumes a quarantined lane automatically. While the registry cannot serve, the
OIDC callback answers a controlled `503` `control_state` and every other request
is classified as before.

**Correlation reference and private reasons.** Install and callback refusals keep
their public error code and add an opaque `reference` (other `/api/auth17/` routes keep their exact bodies). The server writes one
`WARNING` line per refusal on the `live_mem.auth.oidc` logger:

```text
oidc_refusal route=<install|callback> reason=<code> reference=<reference>
```

Only the route, the reason and the random reference are logged: never a token,
claim, authorization code, state, secret path or authorization URL. Quote the
reference from the response to find the line. The reason is one of:

| Reason | Meaning and action |
| --- | --- |
| `install_definition_invalid` | The request or definition is malformed, has an invalid issuer spelling, or references a private-store secret that does not match. Fix the JSON. |
| `install_composition_invalid` | The allowlist or the whole directory does not compose (issuer not configured, identifier collision, capacity). Fix the definition. |
| `install_conflict` | The identifiers already exist, or the `parent_request_id` was used with different content. Use a new `parent_request_id`. |
| `auth_time_missing` | The provider returned no signed `auth_time`. The runtime is healthy: every browser login requires one (see above) and a standard Google sign-in, for the request Hivemind sends, returned none. This is a sign-in policy refusal, not an outage; changing that policy is outside this installation fix. |
| `auth_time_stale` | The signed `auth_time` is older than this login started. The runtime is healthy; sign in again. |
| `provider_transport` | Discovery, token, keys or user-info could not be fetched from an approved origin. Check network policy and provider status. |
| `proof_invalid` | The ID token failed signature, nonce, audience, issuer or claim checks. |
| `callback_refused` | The callback inputs, browser binding or current policy were refused. |
| `runtime_unavailable` | The runtime or its registry lane cannot serve (`control_state`, `control_recovery_required`, private store). Follow the recovery boundaries below. |
| `unclassified` | A refusal outside this vocabulary. |

**Bundled WAF.** The bundled Coraza configuration carries two exact exclusions of
CRS rule 930120 (OS file access), and nothing else: id `900520` for the argument
names `json.secrets.N` of `POST /api/auth17/oidc/install`, and id `900530` for the
`scope` argument of `GET /auth/oidc/google/callback`. Register exactly that
callback path with Google, because the exclusion is path-exact; another path keeps
full inspection and Google's `scope` echo will be refused again by the WAF.
`code`, `state`, every other argument and every other route remain inspected, and
the OAuth loopback exclusion keeps id `900510`.

## Providers that send no verified-email field

A connection normally proves the address with a signed field such as
`email_verified` (`email_attestation` kind `verified_claim`). Some providers
never send one. For such a provider, when your organization controls its
directory, the connection can declare instead that the provider guarantees
its addresses: `email_attestation` kind `documented_provider_guarantee`, with
a mandatory `evidence` text. The address of a valid token then counts as
verified at sign-in, at step-up and for the address update at sign-in, for
that connection only. Nothing else changes: signature, exact issuer,
audience, nonce, PKCE, required claims, admitted domains, pending-account
assignments, bindings and both profiles apply as for any connection, and an
`email_verified` the provider does send must be true.

Declaring it makes that directory the authority for addresses: whoever can
write the address attribute there can present any address of an admitted
domain at a first sign-in. Accounts already bound or active cannot be taken
this way. When to use it and what you accept are in
[AUTH17_OIDC_CONNECTIONS_FILE.md](AUTH17_OIDC_CONNECTIONS_FILE.md#how-the-providers-address-counts-as-verified)
and [SECURITY.md §3.14](SECURITY.md#314-a-declared-provider-guarantee-makes-the-directory-the-address-authority).

## Provider qualification and recovery boundaries

Google Workspace restrictions must select signed `/hd`; a login hint or email
suffix is not authority. Configure only the documented exact Google issuer
variants, with coherent discovery/client audience; bindings retain exact issuer
and sub and are not merged across variants. JumpCloud must supply a stable sub;
an email change on an existing exact binding does not adopt another account or
rewrite directory profile data. Keycloak realms keep independent issuer/JWKS
and client policy. New email-based first links reject ambiguous, already-bound,
retired, disabled and out-of-domain identities. Pending installed and imported
accounts also require an [explicit connection assignment](AUTH17_OIDC_CONNECTIONS_FILE.md#first-oidc-sign-in-for-pending-accounts):
their own entry, or else the one connection a per-domain rule names for their
address's domain. A rule is read at startup and trusts that provider with
every such account of the domain, operators included.
SCIM-backed users require their current active SCIM binding. Login never
provisions or reactivates them.

MFA is only as strong as the configured provider policy and signed claim rules.
Configure exact `acr`/`amr` requirements only when the provider's actual claim
shape is supported by the canonical selectors; generic array matching is not
silently added. No universal MFA or back-channel logout is claimed. Local logout
is always enforced; remote provider logout remains capability-qualified and
manual where unavailable. IdP outage never authenticates from a stale proof:
new logins fail closed, existing sessions retain only their remaining absolute
lifetime. Independent bootstrap/legacy recovery is available only while an
installed recovery credential remains valid. Fresh native installations have
no legacy operator and their bootstrap expires: after expiry an IdP outage
can leave no supported operator recovery path. Complete the durable-operator
setup in [fresh installation](AUTH17_FRESH_INSTALL.md) before that deadline.
Do not weaken trust configuration to recover a login.

Public admission has four owned discovery tasks and 32 encrypted temporary flows,
each valid for five minutes. Abandoned flows, including uncertain exchange starts,
are automatically expired on the next begin without an operator or a checkpoint.
They never appear in shared Root/control history. A repeated start-only flow
cannot POST its code again. Active owned callbacks prevent concurrent reclamation;
expired results cannot create authority. Separate AEAD scope and sibling `.flows`
directory prevent confusion with permanent evidence. Loss of this disposable cache
requires a new IdP login and cannot break retained Root recovery.

After cryptographic and current identity-policy verification, the sealed admission
envelope binds the exact original challenge, start and proof hashes. All three
permanent witnesses are staged together and published only after LoginBegin B1
reserves their complete capacity. A refusal before submission leaves no permanent
frames. Interrupted submitted effects stay preserved; no absence of an IdP or
private-storage effect is inferred.
A sealed context retains original freshness; Root creation occurs at admission.
Old prepared transactions retain their 32-unverified bound and certified cleanup.
New verified admission-bearing transactions are exempt from that anonymous bound,
even if enrollment later expires or crashes; all retained obligations survive.
Pending verified challenges are limited per issuer/subject/connection to at most
four (or the configured per-user limit, if lower), reserving headroom in the global
eight-pending pool for another identity. Expiry releases prospective capacity only.
Authenticated history still uses existing Root/control/private budgets.

Live browser sessions default to eight per user/binding and 256 per deployment;
configure `AUTH_BROWSER_SESSIONS_PER_USER` and `AUTH_BROWSER_SESSIONS_TOTAL` (the
latter must exceed the former; per-user minimum 2 preserves fresh operator login).
Limits are checked after verified identity and
inside session B1. A user at their own live-session limit is refused before admission and cannot
take every deployment slot. Terminal enrollment without a session owns no live
browser slot; any later BrowserLogin rechecks limits independently. Conservative
completion and retained-history reservations remain separate. Logout/expiry releases a live slot;
rotation preserves the original deadline. Historical byte/object budgets remain
bounded and require operator checkpoint maintenance for authenticated churn.

Checkpoint retirement removes an expired transaction and its complete browser
rotation chain only together with every receipt referencing them, after the
seven-day retry window plus 30 seconds. Retained user-origin receipts, OAuth
consents or other dependencies conservatively keep the cohort. Exact retained
HumanEnroll and BrowserLogin consumers pin their original LoginBegin/enrollment
controls and journal preimages. Cold recovery verifies the same closed selection.
The optional `human_retirement` certificate extension persists on subsequent
checkpoints; old readers fail closed on it, so rollback needs a qualified reader.
#912's separate original-record window may later release additional origin pins;
this implementation does not substitute its full retention qualification.

Private transaction witnesses are reclaimed only after positive certified
retirement of their original journal and absence of retained Root/control
consumers. Unknown or uncertain orphan evidence is preserved. Existing witnesses
without a transaction binding remain conservatively retained (at most the old
32-begin preparation bound); private-store backups and its key remain required.
Run authenticated `POST /api/auth17/oidc/cleanup` with an empty JSON object and
a current operator Bearer after checkpoint collection. Anonymous begin never scans
the permanent store or performs certified cleanup. The cleanup keeps the certified
challenge until last, making interrupted child
cleanup retryable. No Graph cache, missing LIST result, timeout or age alone
supplies deletion authority.

Internal OIDC/browser admissions bind their request and qualified parent to the
current generation before asynchronous work. A generation change rejects a new
queued parent; an exact retained source obligation follows its cataloged route.
B1 independently checks current session/operator or OIDC proof authority. This
metadata never upgrades a browser cookie into a general bearer.

Real JumpCloud, Google and Keycloak certification remains the explicit QA-1
campaign; the two-local-HTTPS-site browser harness proves the runtime protocol,
TLS/cookie boundary and UI, not those external installations. No live deployment
or AUTH17 activation is performed by implementation qualification.

When using `uvicorn --factory`, pass `--no-proxy-headers`; configure other ASGI
launchers equivalently so they preserve the actual socket peer. The built-in
launcher sets `proxy_headers=False`. Application middleware alone evaluates the
explicit immediate proxy CIDRs. Even an already-HTTPS ASGI scope does not make
an untrusted forwarded header acceptable.

A registry/history archive does not contain the private-store key or a private
store backup. Preserve a matching private-store snapshot and key for every
historical registry recovery point you intend to restore. Restoring an older
registry with only the current, reclaimed private store is unsupported and
fails closed; a retained archive alone is not a complete OIDC recovery set.

## Changing an email address

Email is mutable profile metadata; `user_id` and linked `issuer`/`sub` remain
stable. In the Portal, open **Account**, then **Security**, and expand **Change email**.

- **Directory-managed accounts (1.8.0 SCIM target):** the authoritative directory
  updates the already-linked User resource after separate SCIM integration and
  qualification. This provisioning journey is outside 1.7.0. Login
  continues using the existing subject binding and never overwrites the directory
  address, even when the provider returns an older signed email claim.
- **Other accounts:** update and verify the new email with the linked identity
  provider, enter it in **New verified email**, and select **Verify new email**.
  Hivemind starts a new OIDC round trip (on a strict connection a fresh sign-in,
  `prompt=login`, `max_age=0`; on a standard SSO connection a verified identity
  confirmation); the same linked
  account must return that exact normalized, verified address. Typing an address
  alone does not change the profile. A fresh ordinary login can also apply a
  verified address update from the same subject through this transaction.

The profile request uses HTTPS `POST /api/auth17/browser/email-change`, JSON
`{"email":"new@example.org"}`, the current session cookie, exact same Origin
and `X-Hivemind-CSRF`. It returns a provider `redirect` and a bounded HttpOnly
correlation cookie; the UI performs a top-level navigation. No cross-origin
browser fetch or CSP relaxation is required. Form-encoded callers may supply
`email` and `csrf` for a 303 response. Session metadata includes `email_authority`
(`scim` or `profile`), the configured public `email_verifier` issuer and
`email_change_status` (`managed`, `current` or `pending`) when available. This
optional metadata derives from a once-per-issuance cached verified claim, loaded
outside the HTTP event loop; a failed lookup omits the status while valid current
identity remains usable. The cache follows the deployment's live browser-session
budget, independently of longer proof retention. The cached claim never supplies
current authority.
Pending means this session's older claim differs from the current account email,
including a legitimate rename from another session. Current identity and
permission checks remain authoritative.

The displayed email and matching key change together in the existing durable
identity transaction. Collisions are refused without merging users; the retired
address stops matching and cannot automatically reattach an account. A profile
request binds the current user revision, so two competing verifications cannot
silently overwrite one another. An explicit fresh profile verification can
restore an address previously held by the same account; a delayed ordinary
claim cannot. A foreign reserved address remains a conflict. No generic
unmanaged-account operator resolution endpoint is available. The SCIM reservation resolver
belongs to #708 and its separate integration contract; do not treat it as a
generic unmanaged-account recovery API. Normalization follows the trust-domain
policy, without universal plus/dot alias rules.

An ordinary fresh login from an already-bound issuer/sub still authenticates the
same eligible account when its signed email conflicts with an occupied or reserved
address. The existing profile stays unchanged and the panel reports pending
synchronization, allowing a fresh explicit profile verification or operator
assistance. The explicit profile update still refuses conflicts; first-linking a
new subject cannot use this fallback. JIT `verified_email_domains` restricts only
the creation of new accounts. The connection's domain policy also applies to
first links to pending accounts. A later verified update on an exact existing
binding may leave that domain list. It never changes account lifecycle or grants.

Agents, credentials, grants, personal-space bindings and stored authorship remain
unchanged. Verification expiry or refusal retains the current email. A lost or
ambiguous identity-write response requires recovery/status inspection; never
create a replacement user or replay an uncertain provider code. The retained
journal recovers the same atomic identity operation after restart. Historical
identity proofs remain identity evidence; their old email is not a new rename.
Older binaries that reject OIDC-authored email-retirement records cannot serve
this updated registry: a software downgrade must preserve fail-closed recovery,
not remove those records or roll back identity state.

This prepares AUTH-4; no installation activation, live directory mutation or
named-provider certification is implied. Native SCIM provisioning, integration
and provider qualification target 1.8.0.

## Keycloak callback qualification

A separately authorized isolated qualification with Keycloak 26.8.1 and real
Chromium exercised the normal `session_state` response, with a trusted test CA,
production resolver/peer pinning/verifier and actual clock. All three callbacks
contained `code`, `iss`, `session_state` and `state`, without the exclusion
workaround, TLS bypass or HTTP interception.

The verified admitted-domain user signed in; unverified-email and verified
outside-domain users were refused. One user and OIDC binding were created with
zero grants. The unchanged `form-action 'self'`, secure session cookie,
rotation and logout passed. Root storage and unrelated inference were fixtures.
This is a bounded browser/JIT proof, not SCIM, production activation or a
provider-wide or release certification. The earlier OAuth-client proof retains
its original exclusion-workaround limitation.

Operators should verify these same admission, correlation and session behaviors
on their own isolated configuration before activation. Qualification must use
the actual intended source and normal provider response; a fixture-only pass
does not certify a provider.
