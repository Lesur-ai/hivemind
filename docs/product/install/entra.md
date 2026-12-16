# Sign in with Microsoft Entra ID

Connect Hivemind to your organization's Microsoft Entra ID tenant so that its
members sign in to the Portal with their work account.

Entra ID does not send the `email_verified` claim that Hivemind reads by
default. It sends another signed claim, `xms_edov`, which is true when the
person's address belongs to a domain your tenant has verified. This page
registers the application, asks Entra for that claim and tells Hivemind to
read it. Hivemind calls no directory API and needs no Microsoft Graph
permission beyond the sign-in scopes.

This page gives the Entra-specific parts of
[Sign-in with OIDC](oidc.md). Read that page for provisioning, client-secret
rotation and the session rules.

## Before you start

- A production Hivemind instance ready for OIDC, as listed under
  [Before you start](oidc.md#before-you-start) in the OIDC guide.
- An Entra administrator who can register an application and grant consent
  for the organization.
- Your tenant's custom domain, verified in Entra (for example `example.org`).
  Only addresses of a verified domain can sign in.
- Each person needs an e-mail address in the directory, in that domain.

## Steps

### 1. Register the application in Entra

In the Microsoft Entra admin center, under **App registrations**, create a
new registration:

- **Supported account types**: accounts in this organizational directory
  only (single tenant).
- **Redirect URI**: platform **Web**,
  `https://hivemind.example.org/auth/oidc/callback`.

From the registration's overview, note the **Application (client) ID** and
the **Directory (tenant) ID**. Under **Certificates & secrets**, create a
client secret and keep its value in your secret manager.

### 2. Add the optional claims

Under **Token configuration**, add three optional claims to the **ID**
token: `email`, `xms_edov` and `auth_time`. If one of them is not offered in
the list, add it in the **Manifest** instead:

```json
"optionalClaims": {
  "idToken": [
    { "name": "email", "essential": false, "additionalProperties": [] },
    { "name": "xms_edov", "essential": false, "additionalProperties": [] },
    { "name": "auth_time", "essential": false, "additionalProperties": [] }
  ]
}
```

Keep any optional claim already listed there.

### 3. Grant consent

Hivemind requests three delegated sign-in permissions: `openid`, `email` and
`profile`. Under **API permissions**, make sure they are listed, then select
**Grant admin consent** for your organization. Hivemind does not use
`User.Read`, which Entra adds to new registrations; you can remove it.

### 4. Write the connection

Choose a connection ID as in
[step 2 of the OIDC guide](oidc.md#2-choose-a-connection-id), then write the
connection in the connections file. Replace `<tenant-id>`, `<client-id>` and
`<connection-id>`:

```toml
version = 1

[connections."<connection-id>"]
display_name = "Microsoft"
revision = 1
created_at_utc = "2026-12-15T00:00:00.000000Z"
updated_at_utc = "2026-12-15T00:00:00.000000Z"
issuer = "https://login.microsoftonline.com/<tenant-id>/v2.0"
configured_token_issuers = [{ value = "https://login.microsoftonline.com/<tenant-id>/v2.0", conformance = "discovery_exact" }]
endpoint_source = { kind = "discovery", discovery_url = "https://login.microsoftonline.com/<tenant-id>/v2.0/.well-known/openid-configuration" }
network_policy = { allowed_origins = ["https://login.microsoftonline.com:443", "https://graph.microsoft.com:443"], allowed_private_networks = [], redirect_limit = 0, timeout_seconds = 10, max_response_bytes = 1048576 }

[connections."<connection-id>".client]
client_id = "<client-id>"
redirect_uri = "https://hivemind.example.org/auth/oidc/callback"
token_endpoint_auth_method = "client_secret_basic"
scopes = ["openid", "email", "profile"]
response_type = "code"
pkce_method = "S256"
id_token_signing_algorithms = ["RS256"]

[connections."<connection-id>".claims]
email = { source = "id_token", pointer = "/email" }
display_name = { source = "id_token", pointer = "/name" }
email_attestation = { kind = "verified_claim", selector = { source = "id_token", pointer = "/xms_edov" }, encoding = "boolean_true" }
required_claims = [{ selector = { source = "id_token", pointer = "/tid" }, permitted_values = ["<tenant-id>"] }]
```

Three lines differ from the generic example:

- `email_attestation` reads `xms_edov` in place of `email_verified`.
- `required_claims` accepts tokens of your tenant only.
- `allowed_origins` lists both Microsoft origins: Entra publishes its
  UserInfo endpoint on `graph.microsoft.com`, and Hivemind reads it with the
  sign-in's own token.

### 5. Provision the connection and restart Core

Follow the OIDC guide from
[step 4](oidc.md#4-assign-pending-accounts-optional) to
[step 6](oidc.md#6-configure-core-and-restart-it): assign the accounts
imported from 1.6 or created by the installer, provision the connection with
the client secret, then restart Core. Keep the default strict profile: the
`auth_time` claim of step 2 is what it requires.

#### Allowed e-mail domains

The domains whose members may sign in are not written in the connections
file and there is no Portal screen for them. You give them to the
`oidc provision` command, Core stopped, one `--allowed-domain` per domain,
and the command records them in the authority store with the connection:

```sh
docker compose -f docker-compose.yml -f docker-compose.auth17.yml \
  run --rm --no-deps hivemind \
  python -m live_mem.auth_install_cli oidc provision \
    --store-path /data/core/authority.sqlite \
    --connections-file /data/core/connections.toml \
    --secret-ref <connection-id>=env:OIDC_CLIENT_SECRET \
    --allowed-domain <connection-id>=example.org \
    --allowed-domain <connection-id>=example.com
```

- Name every domain your members' addresses use, and only domains your
  tenant has verified: Entra sends `xms_edov` as false for any other address,
  so listing an unverified domain admits nobody.
- Write each domain in lowercase, without a trailing dot; write an
  internationalized domain in its `xn--` form. The command refuses any other
  spelling with `oidc_provision_input`.
- The match is exact: `example.org` does not admit `team.example.org`. List a
  subdomain on its own when addresses use it.
- The list is checked at a person's first sign-in only, when Hivemind creates
  the account or completes a pending one. A person already linked keeps
  signing in.
- The list is fixed when the connection is first provisioned. Replaying the
  command with a different list is refused with `oidc_row_mismatch`, and this
  version offers no command to change it. Settle the list before the first
  provisioning.

The command's other options are described in
[step 5 of the OIDC guide](oidc.md#5-provision-the-connection).

## Verify

1. Open `https://hivemind.example.org/` in a private browser window and
   select **Continue with Microsoft**.
2. Sign in with an ordinary member of your organization. You return to the
   Portal, signed in, with no access to shared spaces yet.
3. As an operator, open **Platform Ops → Users & Groups → Users**: the new
   account is listed.
4. Sign in with an account whose address is outside the domains you allowed
   in step 5.
   The sign-in ends on **This account cannot be used here**, and no account
   is created.

## Limits

- A person whose address is not in a domain your tenant verified cannot sign
  in: Entra sends `xms_edov` as false for that address.
- A person with no e-mail address in the directory cannot sign in: the token
  carries no `email`.
- A first sign-in creates an account, or completes a pending account
  assigned to this connection. It never attaches Entra to an account that is
  already active: a person whose address belongs to one, for example an
  operator who signs in with a local password, is refused and keeps signing
  in that way. If an operator gives that account another address, the
  person's Microsoft sign-in creates a separate account, with none of the
  first one's access.
- Hivemind links a first sign-in to an account by the address, then
  recognizes the person by the signed subject Entra issues for this
  application. Registering a new application changes that subject: accounts
  already linked are not recognized through the new registration.

## Troubleshoot

| Symptom | Cause | Fix |
| --- | --- | --- |
| Microsoft shows **Need admin approval** or **Approval required** before returning to Hivemind. | Consent is not granted for the organization. | Grant admin consent (step 3). |
| The sign-in is refused, log reason `proof_invalid`. | The token has no `email`, or `xms_edov` is missing or false. | Check the optional claims (step 2) and that the person's address is in a verified domain. |
| The sign-in is refused, log reason `auth_time_missing`. | The token has no `auth_time`. | Add the `auth_time` optional claim (step 2). |
| A member of an allowed domain ends on **This account cannot be used here**, log reason `callback_refused`. | An active account already holds the person's address, or a pending account with that address is not assigned to this connection. | Keep the existing sign-in for an active account (see Limits). Assign a pending account ([step 4 of the OIDC guide](oidc.md#4-assign-pending-accounts-optional)), then restart Core. |
| **Sign-in is unavailable**, log reason `provider_transport`. | A Microsoft origin is missing from `allowed_origins`. | List both origins of step 4. |

The log line and the other reasons are described under
[Troubleshoot](oidc.md#troubleshoot) in the OIDC guide.

## Next

- [Sign-in with OIDC](oidc.md): provisioning, secret rotation, profiles.
- [Identity and access](../administer/identity-access.md): grant access to
  the people who signed in.
- [OAuth MCP connector](oauth-connector.md): let members connect assistants
  with their Hivemind sign-in.
