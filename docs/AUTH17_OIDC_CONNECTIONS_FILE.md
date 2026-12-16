# OIDC connections file (`AUTH_OIDC_CONNECTIONS_FILE`)

In the authority-store mode, OIDC identity providers are configured by one
deployment-owned TOML file, without the native registry. This page is its
configuration reference (#1760). Startup sequencing, the installer and the
1.6 importer that call this module are described with #1730.

## Who owns what

| Value | Owner |
| --- | --- |
| existence, `issuer`, `client_id`, `status`, `allowed_email_domains`, client `secret_ref` | the authority store row `oidc_connections` (written by the offline provisioning command) |
| endpoints, network policy, client fields, claims, optional ID-token secret | this file, keyed by `connection_id` |
| provider assignments for pending installed or imported users | this file, keyed by `user_id` |
| secret values | the process environment (`env:`) or the sealed store (`sealed:`), never the file or the store |

The file is read once at startup. Changing it, an environment variable or a
sealed version takes effect at the next restart.

## Startup rules

Core refuses to start, with a fixed code and the connection ID only, when a
configured connection:

| Code | Cause |
| --- | --- |
| `oidc_row_missing` | has no store row |
| `oidc_row_disabled` | has a store row whose status is not `active` (remove it from the file after disabling it) |
| `oidc_row_mismatch` | differs from its row on `issuer` or `client_id` |
| `oidc_secret_ref` | has a row `secret_ref` outside the grammar below, or `none` and the client method disagree |
| `oidc_secret_unresolvable` | names an absent or empty environment variable, or a sealed version that is missing, corrupt or of another purpose |
| `oidc_secret_ambiguous` | names a sealed version with an unsettled `.pending` frame, or the file names more than one sealed store |
| `oidc_sealed_store` | needs a sealed store that is not configured, cannot be opened, or belongs to another deployment |
| `oidc_config_file` / `oidc_config_invalid` | the file is unreadable, too large, a symlink, writable by group or others, or not the closed shape below |

An active row without configuration is not an error: the provider list shows
it as unavailable. Refusals never contain a secret, an environment variable
name or a path.

## Secret references

```text
env:<NAME>                                   NAME = [A-Za-z_][A-Za-z0-9_]{0,127}
sealed:<store_id>/<secret_id>/<version_id>   canonical lowercase UUIDs
none                                         row secret_ref of a public client only
```

The row `secret_ref` is the client authentication secret: purpose
`oidc_client_private_key` for `private_key_jwt`, otherwise
`oidc_client_secret`. A `sealed:` reference must resolve to exactly one
committed frame, authenticated against the deployment, store, secret, version
and purpose; a sealed store is only ever used with the authority store's own
deployment ID. A public client (`token_endpoint_auth_method = "none"`) has the
literal row `secret_ref = none`; `none` is refused for any other method, and a
public client with a reference is refused too.

For HS256/HS384/HS512 ID tokens the client secret is used by default
(`private_key_jwt` has none, so it must name one). A distinct secret may be named with `id_token_symmetric_secret` in the client
table; it is resolved with purpose `oidc_id_token_symmetric`.

## File format

The path must be absolute; the file must be a regular file, not a symlink,
not writable by group or others, at most 1 MiB. Keys are closed: an unknown key
refuses startup. TOML has no null, so optional fields are omitted. Quote
timestamps (`"2026-11-03T00:00:00.000000Z"`).

```toml
version = 1

# Core opens the deployment's private OIDC store from its data volume.
# The optional [sealed_store] section is used only by standalone callers that
# do not provide the store to the loader; it is not needed by Core.

[connections."6f1c2a9e-3b4d-4c5e-8f60-718293a4b5c6"]
display_name = "Example IdP"
revision = 1
created_at_utc = "2026-11-03T00:00:00.000000Z"
updated_at_utc = "2026-11-03T00:00:00.000000Z"
issuer = "https://id.example/realm"
configured_token_issuers = [{ value = "https://id.example/realm", conformance = "discovery_exact" }]
endpoint_source = { kind = "discovery", discovery_url = "https://id.example/realm/.well-known/openid-configuration" }
network_policy = { allowed_origins = ["https://id.example:443"], allowed_private_networks = [], redirect_limit = 0, timeout_seconds = 10, max_response_bytes = 1048576 }

[connections."6f1c2a9e-3b4d-4c5e-8f60-718293a4b5c6".client]
client_id = "hivemind-rp"
redirect_uri = "https://memory.example/auth/oidc/callback"
token_endpoint_auth_method = "client_secret_basic"
scopes = ["openid", "email", "profile"]
response_type = "code"
pkce_method = "S256"
id_token_signing_algorithms = ["RS256"]

[connections."6f1c2a9e-3b4d-4c5e-8f60-718293a4b5c6".claims]
email = { source = "id_token", pointer = "/email" }
display_name = { source = "id_token", pointer = "/name" }
email_attestation = { kind = "verified_claim", selector = { source = "id_token", pointer = "/email_verified" }, encoding = "boolean_true" }
required_claims = [{ selector = { source = "id_token", pointer = "/hd" }, permitted_values = ["example.org"] }]
```

The `profile` scope and the `display_name` selector ask the provider for the
person's name, which fills the account's name at sign-in when the account has
none; a name already set is kept. A mapped `display_name` claim is optional at
each sign-in and never refuses it: when the provider sends no usable name, the
person signs in and the account keeps its current name, or stays unnamed.
Hivemind 1.7.0 does not do this and refuses such a sign-in: map `display_name`
only on a later release whose release notes say the claim is optional.

Fields and limits are those of the native configuration values, validated by
the same types; nothing is defaulted:

- record: `display_name`, `revision`, `created_at_utc`, `updated_at_utc`
  (`status` is the row's; provenance and trust domain do not exist here);
- `configured_token_issuers`: 1 to 4 rules, exactly one `discovery_exact`
  equal to `issuer`; `documented_provider_variant` needs `evidence`;
- `endpoint_source`: `discovery` with `discovery_url`, or `static` with
  `authorization_endpoint`, `token_endpoint`, `jwks_uri` and optional
  `userinfo_endpoint`; every endpoint origin must be in `allowed_origins`;
- `network_policy`: `allowed_origins` (1 to 16), `allowed_private_networks`,
  `redirect_limit` (0 to 3), `timeout_seconds` (1 to 30),
  `max_response_bytes` (1 KiB to 1 MiB);
- `client`: `client_id`, `redirect_uri`, `token_endpoint_auth_method`,
  optional `client_assertion_alg`/`client_assertion_kid`, `scopes` (with
  `openid`), `response_type = "code"`, `pkce_method = "S256"`,
  `id_token_signing_algorithms`, optional `id_token_symmetric_secret`;
- `claims`: `email`, optional `display_name`, `email_attestation`,
  `required_claims`.

## How the provider's address counts as verified

Hivemind links a first sign-in to an account by the address in
`claims.email`, so that address must be verified. `claims.email_attestation`
says how Hivemind knows it is.

- `verified_claim`: a field of the ID token or of UserInfo proves the
  address. `selector` names the field and `encoding` its value
  (`boolean_true` for `true`, `string_true` for `"true"`). The field must be
  in the same source and object as the address. A sign-in whose field is
  absent or not true is refused. Use this kind whenever the provider sends
  such a field.
- `documented_provider_guarantee`: you declare that this provider only
  issues addresses it guarantees. `evidence` is mandatory and records why,
  in your words. The address of a valid token then counts as verified
  without a proof field.

```toml
email_attestation = { kind = "documented_provider_guarantee", evidence = "Single-organization directory: only our administrators set the mail attribute, and only addresses of our verified domains can be set" }
```

The guarantee is off unless you write this kind for a connection, and it
applies to that connection only. Use it only for a provider that sends no
proof field and whose directory your organization controls, for example a
single-organization directory where only your administrators set the
address and only addresses of your own verified domains can be set.

Every other check still applies: signature, exact issuer (a token of
another organization of the same provider has another issuer and is
refused), audience, nonce, PKCE, `required_claims`, the connection's
admitted e-mail domains (compared exactly), the rules for pending accounts
and existing bindings, and both sign-in profiles. When the provider does
send `email_verified`, in the token or in UserInfo, it must be `true` or
`"true"`; any other value, `false` included, refuses the sign-in.

By declaring the guarantee you accept that:

- whoever can write the address attribute in that provider's directory can
  present any address of an admitted domain. At a first sign-in this can
  link a pending account assigned to this connection that carries that
  address, or create an account under it;
- an account already bound to a subject keeps that binding, and an active
  account is never linked to a new subject by its address, so neither can be
  taken this way. A bound account's address follows the directory at each
  sign-in, under the usual conflict rules;
- other functions that rely on a verified address trust it too, for example
  matching a Claude-issued identity to an account by e-mail.

Your organization is responsible for its directory. The trust decision is
recorded in [SECURITY.md §3.14](SECURITY.md#314-a-declared-provider-guarantee-makes-the-directory-the-address-authority).

`AUTH_OIDC_CONNECTIONS_FILE` is refused with `HIVEMIND_AUTH=off`. The
standard-SSO profile stays in `AUTH_OIDC_STANDARD_SSO_CONNECTIONS`.

## First OIDC sign-in for pending accounts

To enable first-time OIDC sign-in for a pending installed or imported user,
assign them to the connection you trust to verify their address. Use the
store's existing user ID. The installer returns it as `owner_id`. An operator
can also find it in the user's details under **Users & Groups → Users**.
For a new import where you still need the IDs, follow the
[local enrollment and Portal inventory steps](UPGRADE_1_6_TO_1_7.md#find-imported-user-ids-in-the-portal)
before adding the assignments.
Use canonical lowercase UUIDs for both IDs. Each user has one entry and the
connection must appear in the same file's `connections` table.

```toml
[pending_user_connections]
"ad7e9eec-efd0-4514-b8ad-180a0b191464" = "6f1c2a9e-3b4d-4c5e-8f60-718293a4b5c6"
```

### Assign a whole domain

Instead of one entry per user, you can name the connection trusted for every
pending installed or imported account of an email domain. Each key is a
lowercase domain written as in `--allowed-domain` (an internationalized domain
in its `xn--` form); each value is a connection ID from the same file's
`connections` table:

```toml
[pending_domain_connections]
"example.org" = "6f1c2a9e-3b4d-4c5e-8f60-718293a4b5c6"
```

A domain names one connection, so a second provider that also asserts the
domain cannot link these accounts. The rule matches the exact domain of the
account's address: `example.org` does not cover `team.example.org`. Any other
key or value, or a connection missing from the file, refuses Core startup with
`oidc_config_invalid`.

At a pending account's first OIDC sign-in, Hivemind uses the account's own
`pending_user_connections` entry when it has one, even when the domain rule
names another connection. Otherwise it uses the rule for the account's
domain. Without either, the sign-in is refused. Only pending accounts created
by the installer or a 1.6 import, with no OIDC link yet, are concerned; active
accounts, accounts created in 1.7 and linked accounts never use the rule.

A rule hands every such account of the domain, deployment operators and the
installation owner included, to whoever holds its address at the named
provider. Enable it only when that provider's organization controls who gets
the domain's addresses, including reassigned ones; see
[SECURITY.md](SECURITY.md#313-pending-account-domain-rule-trusts-the-provider-with-address-reassignment).
To take one account out of the rule, complete its
[local setup](AUTH17_LOCAL_CREDENTIALS.md) or give it its own entry naming
another connection; an entry naming the same connection leaves it exposed in
the same way. To stop the rule for the whole domain, remove it. Either change
applies when Core restarts.

### Conditions for both forms

The assigned connection must be active and allow the domain of the account's
verified email. Addresses compare case-insensitively. If two accounts already
have the same address in different cases, only a verified email spelled
exactly as one of them links to it until an operator resolves them (see
`maintenance_cli email-collisions`). Omit the optional table if no pending user needs first-time
OIDC sign-in. For users without an eligible assignment, use
[local setup](AUTH17_LOCAL_CREDENTIALS.md). Existing subject bindings, local
sign-in and JIT creation of new users keep their current policies. Changes to
either table apply at restart. Remove their entries when removing a connection
from the file. Keep the file with the deployment configuration used for restore.

## Provisioning

After installation or 1.6 import, provision every connection in the file while
Core is stopped. Supply one secret reference and at least one allowed email
domain per connection. For example, with the environment variable set in the
operator's private environment:

```sh
python -m live_mem.auth_install_cli oidc provision \
  --store-path /data/core/authority.sqlite --connections-file /data/core/connections.toml \
  --secret-ref CONNECTION_ID=env:OIDC_CLIENT_SECRET \
  --allowed-domain CONNECTION_ID=example.org
```

Use `--secret-ref CONNECTION_ID=none` for a public client. To store a client
secret in the private OIDC store, use `--secret-env CONNECTION_ID=ENV_NAME`
instead; pass the variable's name, never its value, on the command line. The
command writes the sealed reference itself. Repeat the options for each
connection; an identical replay is a no-op and a changed store row is refused.
The immutable row identity comprises issuer, client ID, secret reference,
allowed domains and status. Endpoints and claims remain in the file and are
validated again at each startup; they are not bound by a stored file digest.

The provisioning command uses an audited store transaction. A sealed version
is created once and read back; an identical replay is a no-op and changed
bytes are refused. The private store must belong to the same deployment. An
`env:` reference never stores a value, and `none` declares a public client.
An active connection cannot be changed through this command. After the
audited private-store loss reinitialization disables a sealed connection,
provisioning can re-enable it with the same issuer, client ID and domains and
a new sealed secret. See the recovery procedure in the fresh-install guide.
Installation or import creates the private store; provisioning does not adopt
or recreate a missing one.

After a rotation, provisioning recognizes the current sealed version in this
same store. Supply its current value when replaying `--secret-env`, including
when adding another connection with the complete file; this is still a no-op
for the existing row. Replaying with the old value is refused. A disabled row
cannot be enabled this way: the loss-recovery exception requires a different
private store identity, not merely a different secret version.

## Rotate an installed sealed client secret

With Core stopped, rotate one existing sealed connection without re-provisioning
it or recreating either private store:

```sh
python -m live_mem.auth_install_cli oidc rotate-secret \
  --store-path /data/core/authority.sqlite \
  --secret-env CONNECTION_ID=OIDC_CLIENT_SECRET
```

The variable must already be set in the command's private environment. Never
pass its value as an argument. Both `oidc_client_secret` and
`oidc_client_private_key` are supported. The connection may be active or disabled;
rotation preserves that status, issuer, client ID, domains, bindings and sessions.
It does not enable a disabled connection or switch an `env:`/`none` connection to
sealed storage. The reference must belong to this deployment's private OIDC store.

The command holds the installed private-store locks, seals and reads back a new
version under the same secret ID, then changes only `secret_ref` in one audited
transaction. The `oidc_secret_rotate` event targets the connection; `from_version`
and `to_version` contain the old and new sealed references, and `reason` is the
client secret purpose. No value or variable name enters output, logs or audit.
Only after this commit does it authenticate and retire the exact previous frame.
Core resolves the new value at its next start. An identical replay returns
`{"status": "ok", "rotated": 0}` without another audit event; a new rotation
returns `{"status": "ok", "rotated": 1}`.

A private `oidc/rotation-<connection-id>.json` file pins an interrupted attempt's
references, deployment and purpose, without secret material. It is recovery
metadata, not authority: cleanup requires the matching committed SQL event and
current row. Before commit, Core can still start with the old secret; after
commit, it can start with the new one. Keep the private directory intact and
re-run the same command with the same value to finish; do not delete frames or
the recovery file manually. If an uncommitted replacement is lost or must change,
run the same command with the new desired value. The command proves that the
candidate has no authority event or referencing connection and that this row
still holds the old reference, then retires only that authenticated candidate
before preparing a fresh version. A crash during this discard leaves the old
current secret usable and the retry remains supported. Only the final committed
rotation produces an audit event. An audited or referenced candidate is never
discarded this way. A failed cleanup remains a failed command even though the
committed new secret may already be active.

Fixed refusals include `oidc_rotation_unknown_connection`,
`oidc_rotation_not_sealed`, `oidc_rotation_foreign_store`,
`oidc_rotation_value` (missing/empty or over 1 MiB in UTF-8),
`oidc_rotation_private_store` (missing, unusable or locked by Core),
`oidc_rotation_input`, `oidc_rotation_conflict` (inconsistent recovery evidence),
and `oidc_rotation_shared_secret` (another connection references the old version).
Other unsafe or unreadable private state returns `oidc_rotation_refused`.
Do not use private-store loss recovery for routine rotation. See the
[operator procedure](product/install/oidc.md#rotate-the-client-secret) for provider
ordering and `env:` rotation.
