# Identity and access in 1.7.0: operator and user guide

This guide is the entry point for the 1.7.0 identity, access and personal
publication features. It states what is supported, the limits operators must
plan for, how to offboard someone, and how existing deployments migrate. Each
section links to the detailed guide that owns the contract.

## What 1.7.0 provides

| Area | 1.7.0 | Detailed guide |
| --- | --- | --- |
| Human sign-in | Generic OIDC relying party with controlled just-in-time (JIT) account creation, and local accounts that sign in with email, password and an authenticator (TOTP) code. An operator creates each local account; both methods share one Portal sign-in page and the same browser sessions. | [OIDC installation](AUTH17_OIDC_INSTALL.md), [local accounts](AUTH17_LOCAL_CREDENTIALS.md) |
| MCP clients | Hivemind is its own OAuth authorization server for `/mcp`: Claude Code and Codex CLI connect as custom MCP servers. | [Native OAuth for MCP](AUTH17_OAUTH_MCP.md) |
| Users, agents, groups, grants | Local administration in the Portal and native routes; linked and standalone agents. | [Portal access](AUTH17_PORTAL_ACCESS.md) |
| Personal space | One opaque native personal space per user. | [Personal spaces](AUTH17_PERSONAL_SPACES.md) |
| Personal publication | Submit and approve selected personal content for a target space. Approval, or submission under a destination's direct policy, applies the revision at once; **Continue applying** (Portal) or `publication_apply` (MCP) resumes an interrupted application. Only notes to a destination this deployment writes directly are applied: a revision carrying a document is refused (`publication_long_unavailable`), and so is a Project Mesh destination (`publication_route_unsupported`). | [Workflow](AUTH17_PUBLICATION_WORKFLOW.md#application), [apply](AUTH17_PUBLICATION_APPLY.md) |
| Email change | Verified profile change without recreating the account. | [OIDC installation](AUTH17_OIDC_INSTALL.md#changing-an-email-address) |
| Fresh install | Authority-store installation. | [Fresh installation](AUTH17_FRESH_INSTALL.md) |
| Existing deployments | Offline one-time import of the 1.6 token registry into the authority store, with a reviewed dry run. | [Upgrade from 1.6](UPGRADE_1_6_TO_1_7.md) |

### Not in 1.7.0

- **SCIM provisioning** for every provider: native SCIM endpoints, directory
  synchronization and outbound provisioner certification move to 1.8.0.
  Retained SCIM records and guards protect existing state; they do not offer a
  provisioning service. Do not advertise native SCIM or a provisioner.
- **Automatic offboarding from the directory.** See
  [Offboarding](#offboarding-is-explicit-and-local).
- **Dynamic Client Registration (DCR)** for MCP clients. Use CIMD or a
  pre-registered client.
- **Several organizations per deployment, or an audited tenant isolation
  guarantee.** The authority store keeps tenant records, and the operator
  **Tenants** screen can create another tenant. Tenants share the
  deployment's storage and secrets, and the guarantee of complete tenant
  isolation has not yet been audited in depth: we recommend not treating it as
  airtight in 1.7. See [Portal access](AUTH17_PORTAL_ACCESS.md#where-it-lives).
- **A universal MFA or back-channel logout claim.** MFA is only as strong as
  the provider policy and the configured claim rules.

## Providers and clients

**Identity providers.** The OIDC client is generic. The provider this guide is
written for is **Keycloak** (26.8.1, normal callback with `session_state`,
verified-email JIT admission). Google
(consumer or Workspace) and JumpCloud follow the same generic contract; see the
provider notes in the [OIDC guide](AUTH17_OIDC_INSTALL.md#provider-qualification-and-recovery-boundaries).
Validate your own provider configuration
in an isolated environment before activation.

**MCP clients.** The OAuth flow is written for Claude Code 2.1.286 and
Codex CLI 0.162.1 (see the
[OAuth guide](AUTH17_OAUTH_MCP.md#qualification-record-1264-2026-10-25)). A manually configured bearer
(operator-issued native credential or imported 1.6 token) keeps working unchanged.

**Cloud reachability.** Claude Code and Codex CLI run locally and reach
Hivemind directly; their OAuth callback is a loopback port on the user's
machine, so a private-network URL with a trusted CA works. The **Claude custom
connector** (claude.ai, Claude Desktop, mobile) is brokered by Anthropic's
cloud: Hivemind must be reachable from the public Internet over HTTPS with a
publicly trusted certificate, and the operator registers a `web_public`
client.

## Lifetimes and capacity limits

Native browser sessions, native agent credentials and OAuth refresh families
have a finite absolute lifetime; neither rotation nor activity extends it.
**Imported 1.6 bearers are the exception:** the import keeps each token's
expiry, so a 1.6 token created without `expires_at` keeps working until it is
revoked. Inventory and revoke them explicitly.

| Credential | Default | Bounds | Setting |
| --- | --- | --- | --- |
| Browser session (Portal): inactivity window, renewed by Portal activity | 30 days (2,592,000 s) | 300 s – 365 days (31,536,000 s), never above the absolute cap | `AUTH_BROWSER_SESSION_SECONDS` |
| Browser session (Portal): absolute cap, never extended | 90 days (7,776,000 s) | 300 s – 365 days (31,536,000 s), not below the inactivity window | `AUTH_BROWSER_SESSION_ABSOLUTE_SECONDS` |
| Step-up confirmation for destructive and operator actions ([#1665](AUTH17_STEP_UP.md)) | 15 min, never beyond the session | 60 s – 1 h | `AUTH_BROWSER_STEP_UP_SECONDS` |
| OAuth authorization code | policy value | 10 – 600 s | `code_lifetime_seconds` in `AUTH_RUNTIME_OAUTH_POLICY_FILE` |
| OAuth access token | policy value (recommended 1 h) | 300 s – 24 h, never beyond its family | `access_lifetime_seconds` |
| OAuth refresh family | policy value (recommended 90 days) | at least 1 h, no upper bound other than a storable expiry | `family_lifetime_seconds` |
| Native agent credential | 1 day when no expiry is given (in the Portal, never beyond the current session) | an explicit expiry of at most 7 days, or 1 – 365 whole days for a token you issue to your own agent under Account; always finite | Portal or native route |
| Sign-in age for OAuth consent: IdP authentication (strict), identity confirmation (standard SSO) or local sign-in | 10 min | fixed | — |

- A browser session ends when no Portal activity renews it within the
  inactivity window, and in any case at its absolute cap, counted from the
  session's establishment (see [Portal sessions](AUTH17_SESSIONS.md)). For a
  strict OIDC connection the first inactivity window counts from the
  provider's signed authentication time. No browser refresh bearer exists;
  after expiry the person signs in again, through the IdP or with their local
  account.
- Connections stay strict unless listed in `AUTH_OIDC_STANDARD_SSO_CONNECTIONS`
  (see [connection profiles](AUTH17_OIDC_INSTALL.md#connection-profiles-strict-and-standard-sso)).
  Standard SSO accepts an open provider session as identity confirmation; it is
  not proof of fresh authentication or MFA.
- There is no separate operator session. A deployment operator signed in
  through standard SSO keeps operator rights for the ordinary browser session
  lifetime above, and loses them if the connection is no longer listed as
  standard SSO. Destructive and operator actions separately require a current
  step-up confirmation (row above), which never ends the session.
- A refresh family ends at its absolute bound whatever the rotations; the
  client then asks the person to sign in again, through the IdP or with their
  local account, and to consent again. OAuth clients are public (no client
  secret, PKCE `S256`), so a stolen refresh token stays usable until rotation
  detects the theft or the family expires: a longer family lifetime lengthens
  that window, and lowering `family_lifetime_seconds` shortens sessions.
- Live browser sessions default to 8 per user and 256 per deployment
  (`AUTH_BROWSER_SESSIONS_PER_USER`, `AUTH_BROWSER_SESSIONS_TOTAL`). Live OAuth
  families are limited by the policy file: `max_active_families` (at least 1,
  recommended 500) and `max_active_families_per_agent` (at least 1,
  recommended 16), with no upper bound. A tenant at its quota refuses new
  authorizations and never evicts an older family.

**MCP transport sessions.** Hivemind uses the MCP Python SDK 2.3 Streamable
HTTP defaults without overriding them:

- A stateful session with no request in flight and no open stream for
  **1,800 seconds** (30 minutes) is closed. Its ID then answers `404` and the
  client must initialize a new session. A call that is still running is not
  interrupted by this timeout.
- At most **10,000** stateful sessions are open at once. A request that would
  open another receives `503`; existing sessions are unaffected.

These transport sessions carry no authority of their own: every call is
authenticated by its bearer and rechecked against current rights. They are not
made unlimited. A client may react to the `404` by reconnecting silently or by
showing an error.

**Administrative limits.**

- The Portal access inventory is bounded to 450,000 JSON bytes. Above that
  bound it leaves out the derived rights lists and returns its grants in pages;
  it is refused (`503 control_capacity`) only when it exceeds the bound without
  any grant.
- Expired OAuth access credentials are deleted by daily housekeeping. OAuth
  codes, families and refresh grants are not swept yet; plan registry capacity
  before activation.
- A fresh installation creates a pending first owner whose one-use local
  setup code is valid for 24 hours. Complete the owner's local enrollment and
  first sign-in before relying on an identity provider, or an IdP outage can
  leave no supported operator path.

## Offboarding is explicit and local

JIT creates an account at first sign-in; it does **not** learn when a person
leaves the identity provider. Disabling someone upstream only stops new
sign-ins. Credentials already issued stay valid until they are revoked or reach
their absolute bound. Without SCIM (1.8.0) there is no automatic directory
revocation.

When someone leaves, an operator must act in Hivemind:

1. **Suspend the user.** Portal → Users → *Suspend* (fresh operator session
   required). The user's sessions and linked agents lose access. Their personal
   space and stored data are retained. Unrelated standalone agents are not
   affected, and linked agents are never converted into standalone agents.
2. **Close OAuth connections** that must end immediately, if any remain:
   `POST /api/auth17/native/reductions` with `record_revoke` on the
   `oauth_grant` family (see [revocation](AUTH17_OAUTH_MCP.md#revocation-and-expiry)).
3. **Revoke imported bearers** the person held or shared. The 1.6 import
   turned each token with an email into an agent owned by that user, so
   suspending the user removes those agents' access. A token without an email
   became a standalone system agent: suspend it explicitly under
   **Users & Groups → Agents and credentials** (**Suspend agent…**).
   Suspension also stops work the agent already queued. Revoking its
   credential with `record_revoke` and `record_kind: "credential"` on
   `POST /api/auth17/native/reductions` only refuses new requests made with
   that credential.
4. **Review standalone agents** the person created or operated. Their
   administrative creator leaving does not revoke them; suspend them
   explicitly if they should stop. Revoking their credentials alone leaves
   work they already queued running.
5. **Disable the IdP user** upstream, so no new sign-in or JIT link can occur.
   A suspended or deleted Hivemind user is never reactivated through JIT.

Removing a grant or a group membership uses the same durable deny-then-drain
workflow. A first successful denial does not prove that every admitted
operation has drained; check the pending state in the Portal.

Logging out ends one browser session only. It does not suspend the user or
revoke their agents' credentials.

## Migrating an existing deployment

A 1.6 deployment upgrades once, offline, by importing its token registry into
the authority store with `python -m live_mem.upgrade_cli import-v2`, as
described in [Upgrade from 1.6](UPGRADE_1_6_TO_1_7.md):

1. Stop every 1.6 Core and Graph process and back up the deployment.
2. Run the **dry run** and review its report: pending users, imported operator
   agents, space count, orphan spaces and unresolved SHORT receipts.
3. **Apply** the same report. Each token with an email becomes an owned agent
   of a pending user with the same grants; a token without an email becomes a
   standalone system agent. Bearer secrets keep working for MCP. The registry
   is archived to `_system/archive/tokens-1.6.json` and never read again.

Limits to plan for:

- The import is one-way. Recovery after activation is a verified authority
  snapshot restored into an empty store; there is no rollback to 1.6.
- Native v3 development registries are not migrated; reinstall them.
- Keep the deployment-bound private OIDC and local-authentication stores with
  the authority database for every recovery point.

For a new deployment, follow [Fresh installation](AUTH17_FRESH_INSTALL.md);
never initialize over an existing 1.6 bucket.

## Local mode without authentication

`HIVEMIND_AUTH=on` remains the default. The opt-in `HIVEMIND_AUTH=off` mode is
confined to a loopback entry and uses no credentials:

- every local caller shares one common profile: access is shared, not
  per-person;
- attribution is **declared** by the caller and can be spoofed; it is
  provenance, not authentication;
- data protected under `on` is never opened implicitly, IAM data is never
  converted into open data, and declared history never becomes authenticated
  history.

The local web entry opens without a login form and permanently displays
"Local mode — no authentication". Agent onboarding supplies only the MCP
URL and an optional `X-Hivemind-Agent` declaration; without that header the
shared attribution is `local`.

Mode changes require the [offline inventory, backup and controlled-restart
procedure](LOCAL_MODE.md#change-mode-offline). Changing configuration alone
cannot convert existing storage. Only explicitly selected ordinary spaces can
be exposed; personal and Mesh spaces stay sealed. Interrupted operations resume
the retained operation, and declared history stays declared after returning to
authenticated mode.

## For users

- **Sign in** to the Portal with your organization's identity provider, or
  with the email, password and authenticator code of a local account an
  operator created for you. A first provider sign-in may create your account
  if your verified email domain is admitted. You get no rights until someone
  grants them.
- **Connect Claude Code or Codex:** add the Hivemind `/mcp` URL as a custom MCP
  server, sign in, and choose or create the agent on the consent page. See the
  [client guides](AUTH17_OAUTH_MCP.md#client-guides).
- **Sign in again** when your Portal session ends, after a period without
  activity or at its absolute cap, or when a connection reaches its absolute
  lifetime. This is expected; an absolute lifetime cannot be extended.
- **Your personal space** is private to you. A publication reaches another
  space only after you confirm its exact content as the source owner, to a
  destination you are allowed to use. That confirmation covers the publication
  workflow only: an agent allowed to read your personal space and to write a
  shared space can copy what it reads into that space with an ordinary note.
  Give that combination only to an agent you trust with your personal content.
- **Disconnecting:** `claude mcp logout` revokes the connection at Hivemind.
  Codex CLI 0.162.1 `codex mcp logout` only deletes the local credentials; ask
  an operator to revoke the connection if it must end immediately.
