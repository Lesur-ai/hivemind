# Local password and TOTP accounts (#1597)

Local accounts and OIDC work concurrently on the same native installation. They
share users, grants, browser cookies, Portal admission, rotation, activity renewal and absolute expiry
and logout. No IdP, SMTP, signup, extra operator login or legacy token is required
for a local account. The Portal presents both methods on one sign-in page
(see [Portal sign-in](#portal-sign-in)); the backend interface below is
available independently. Imports under `live_mem`
remain transitional, as documented in `DESIGN/hivemind/SOURCE_CONTEXT.md`.

## Installation and the first local operator

Use the existing [trusted fresh installation](AUTH17_FRESH_INSTALL.md) or the
[1.6 to 1.7 upgrade](UPGRADE_1_6_TO_1_7.md). Core keeps the private encrypted
evidence store for both authentication methods in the authority database's
directory on the Core volume; back it up with that volume. No OIDC connection
needs to be installed. There is no local/OIDC mode switch.

1. Obtain the person's one-use `access` secret offline. A fresh installation
   prints it for the owner as `local_setup`. For any other existing user, such
   as an imported 1.6 operator, stop Core and run
   [`local setup --user`](AUTH17_FRESH_INSTALL.md#create-the-store-and-select-the-destination)
   with their email, then restart Core. The result contains the `user_id` and
   the `access` secret, valid for 24 hours. It creates no grant. Transfer that
   secret privately to the person; the operator never chooses their password.
2. If that user does not already hold `deployment_operator`, grant it
   explicitly with `POST /api/auth17/native/deployment-grants`, sending a
   client-generated UUID as `parent_request_id` and reusing it on retry, or
   with the *Assign the first operator* form of the Portal's `/#/first-operator`
   page. Account creation, email
   matching and login never grant operator authority.
3. The person calls `local/enroll` with `access` and their own password, installs
   the returned TOTP provisioning URI in one authenticator, and confirms a code
   with `local/finish`. Only confirmation issues the normal browser session.
   The first response delivers eight recovery codes once; retain them privately.
   The resulting session has the previously granted operator rights, checked
   against the current grant on each privileged use.
4. Provision a second independently controlled operator before the installation
   capability expires. Its expiry is unchanged. Do not edit registry files or
   extend bootstrap authority to recover an account.

All paths below require HTTPS and an exact same-origin `Origin` on POST. For
operator automation, keep headers and JSON bodies in mode-0600 files and use
`curl --header @/absolute/private/headers --data-binary @/absolute/private/body`;
never put bootstrap secrets, passwords or recovery material in shell arguments,
command history, issue comments or logs. Capture one-time responses privately.
`/api/auth17/browser/local/accounts` (`create`, `bind`, `reset`, `disable`)
accepts only a signed-in operator's browser session: its cookie,
`X-Hivemind-CSRF` and a current [step-up](AUTH17_STEP_UP.md) confirmation. A
request that carries an `Authorization` header is refused with `403`, whatever
the bearer, including an imported 1.6 system operator's.

## Portal sign-in

The Portal sign-in page (#1598) shows the local form (email, password) and one
button per configured provider at the same time. Neither waits for or hides the
other: the local form appears as soon as the session read settles, a slow or
unreachable provider list only shows its own status with a retry, and a server
that answers the provider read with an error (legacy-only or runtime not ready)
keeps the previous behavior. Both methods finish with the same page reload that
the provider return performs, so the shell boots from the one browser session,
restores the remembered destination once and offers one sign-out.

- **Returning sign-in.** Email and password, then one code. The code field takes an
  authenticator code or a recovery code (paste, autofill and password managers
  work). "Use a different account" returns to the first step; the password is
  never kept. A recovery code leads to a new authenticator setup, never to a
  session by itself.
- **First use.** The operator hands over the one-use setup access privately. The
  person pastes it, chooses a password, scans the QR code or types the setup key,
  confirms one code and saves the eight recovery codes, which are shown once. The
  session exists from the confirmation; the recovery codes stay on screen until the
  person confirms they are saved. A lost or expired setup access needs a new one
  from an operator (see **Users** below).
- **Account security.** Signed-in people with an active local credential can change
  the password, replace the authenticator or regenerate recovery codes, under
  **Account**, **Security** (`#/account/security`, #1682). Each asks
  for the current password and a fresh code. If both the authenticator and the
  recovery codes are lost, an operator must reset the access.
- **Users.** The existing Users tab of Identity and access (`#/identity/users`, operators) gains a *Sign-in methods* column
  (`sign_in.local`: `setup`, `active`, `disabled` or absent; `sign_in.external`: the
  number of active OIDC bindings) in the shared `access` view. A pending setup is
  shown as *Local setup pending*, not as signed-in access: `setup` means a setup
  access that is unused, not revoked and not expired; it carries no identifier,
  expiry or secret. Operators create a local
  user, **add local sign-in** to an existing user (explicit `bind`), reset or
  disable it. An operator cannot reset or disable their own local access from the
  list. The setup access appears once in a dialog that states the trust boundary
  below; an email conflict (`409`) creates or links nothing.
- **Pending users (#1939).** A user stays `pending` until their first completed
  sign-in: accounts imported from 1.6, and local users created here who have not
  finished setup. Their row offers the same local actions as an active user's;
  suspended and deleted users get none. A pending user without a local credential
  gets **Add local sign-in**, the same `bind` and one-time hand-over; this is
  also the way to issue a new setup access once a previous one was lost or has
  expired (24 hours), whether the user was imported or created here. While a setup
  access is still valid, the row shows *Local setup pending* and offers **Replace
  setup access…** instead, whose confirmation states that the access already
  handed over stops working. `bind` revokes any unused setup access of the user and
  the list can be stale (another operator may have issued one since it was read),
  so the Portal sends `bind` from a row, active or pending, only after the operator
  acknowledges that effect. It never uses `reset` to replace a setup, because
  `reset` would erase a credential the person completed in the meantime, whereas
  `bind` is then refused. The first completed sign-in makes the user `active`;
  grants are unchanged and no operator capability is added.

A deployment without any OIDC connection serves `/session`, `/access`, rotation and
logout to local sessions; an OIDC session without an active connection is still
refused.

## Closed backend interface

All paths in this table start with `/api/auth17/browser/local/`; all are POST
with `Content-Type: application/json`. Responses are `Cache-Control: no-store`.
Unknown fields, query strings and malformed transport or credential input are
refused before entering owned mutation work. Invalid input does not quarantine
the shared authentication lane; corrupt private state still fails closed.

| Path | JSON input | Result |
| --- | --- | --- |
| `accounts` | `mode:create`, `account:{email}` | Operator-only new user and one-use setup access. With a browser session, every `accounts` mode also needs a current [step-up](AUTH17_STEP_UP.md). |
| `accounts` | `mode:bind`, `account:{email,user_id}` | Operator-only explicit addition of local credentials to an existing active or pending user without a local credential. Revokes that user's previous unused setup access. |
| `accounts` | `mode:reset`, `account:{user_id}` | Operator-only new setup access; invalidates old password, TOTP, recovery codes, pending challenges and local sessions. |
| `accounts` | `mode:disable`, `account:{user_id}` | Operator-only local credential disable and local-session revocation. |
| `enroll` | `{access,password}` | One-use setup consumption; returns `stage:enroll`, seed and provisioning URI. No session. |
| `start` | `{email,password}` | Returns `stage:totp`. No session. |
| `start` | `{email,password,operation}` with `operation:replace` or `codes` | Current same-user browser session plus its CSRF required; starts factor confirmation for TOTP replacement or recovery-code regeneration. |
| `start` | `{email,password,operation:password,new_password}` | Same reproof, then changes the password. |
| `start` | `{email,password,operation:stepup}` | Same reproof for the session's own local credential. `finish` confirms that session for [protected actions](AUTH17_STEP_UP.md) without issuing or revoking a session. |
| `finish` | `{code}` | Confirms TOTP or consumes a recovery code. See the recovery boundary below. |

Passwords have 12–1024 characters and at most 4096 UTF-8 bytes. Argon2id uses
[argon2-cffi's memory-hard salted default profile](https://argon2-cffi.readthedocs.io/en/stable/api.html). One email is the local
identifier. Addresses compare case-insensitively, and the domain is normalized with IDNA. There is no username alias.

`enroll`/`start` set a separate five-minute pending cookie
`__Host-hivemind_local` (Secure, HttpOnly, SameSite=Strict, Path=/) and a readable
`__Host-hivemind_local_csrf`. Send the latter in `X-Hivemind-CSRF` to `finish`.
The pending cookie cannot authorize any Portal API. One pending challenge per
local account is retained; a new one invalidates its predecessor. Expiry,
credential errors, exhausted budgets, reused codes and disabled identities are
refused without creating a normal session. The public credential failure is
`local_auth_refused`; identifier conflicts are `409 local_identifier_conflict`;
unservable critical state is `503 local_auth_unavailable`.

[PyOTP](https://pyauth.github.io/pyotp/) verifies a six-digit code in the
current 30-second UTC interval or an adjacent interval, regardless of the
server's configured time zone. A durable counter watermark prevents reuse of
that interval or earlier ones. The same native mutation lane atomically consumes
the code and publishes the session. Each account permits at most eight failed verifications per
five-minute window, durably across restart and challenge replacement. That
window covers sign-in only. Step-up, recovery-code renewal, password change and
second-factor replacement need a live session of the account and have their own
budget of eight failed verifications per five-minute window, kept in memory like
step-up confirmations and cleared by a successful proof: failures without that
session never count against it,
and a sign-in lockout never blocks it. Anonymous
queued password work is bounded to four. Unknown identifiers receive a dummy
Argon2 verification. Existing proxy limits remain applicable.

These are bounded protections, not constant-time account-state hiding or NIST
certification. Online guessing can continue at the window rate, and someone
who knows an email can repeatedly exhaust that account's sign-in window, though
not the step-up of a session already signed in. Setup,
disabled and exhausted accounts can be distinguished from unknown identifiers
by timing. Four anonymous tasks can saturate local sign-in; Argon2 verification
holds the shared control lane and queues other mutations. Each local request
also scans the bounded private-store inventory under its mutex for committed
supersession cleanup, adding work proportional to its retained frame count.
Plan proxy admission and existing certified history maintenance accordingly.

Successful authentication sets the same `__Host-hivemind_session` and
`__Host-hivemind_csrf` cookies as OIDC. `GET /api/auth17/browser/session` returns
the same capabilities and expiry, with `connection_id:null`,
`email_authority:local`, `email_verifier:null` for local proof. Existing
`/rotate` and `/logout` work unchanged. Current grants, user status, group and
subject fences remain authoritative; no permission is inferred from email.
MCP agent consent and native command receipts retain their existing owners.

## Changes, recovery and disable

A recovery code is random, stored only as a hash, and usable once. It is accepted
only after password verification. Consuming one revokes local sessions and
returns a new TOTP enrollment challenge; **it never issues a password-only
session**. Confirm the new authenticator before normal access. Confirmation
replaces the recovery set. Lose the challenge or all factors: contact an existing
operator for a reset, then set a password and confirm a new TOTP again.

Password change, authenticator replacement and code regeneration require the
current same-user session, password and a fresh factor. Confirmation revokes
affected local sessions and replaces the current one without extending its
original deadline. Replacing an authenticator preserves the old credential until
the new seed is confirmed. An abandoned replacement leaves the old authenticator
usable; its already-consumed code cannot be reused.

Reset and local disable preserve the user's grants and unrelated OIDC bindings
and OIDC sessions. Global user suspension/deletion through the existing identity
administration disables both authentication methods. Resetting a local credential
does not reactivate a globally suspended user.

Deployment operators are trusted identity administrators: `bind` and `reset`
return a one-use setup capability to the acting operator. Whoever holds it can
set a password and enroll TOTP, then authenticate with the target user's current
grants and personal-space access. There is no independent owner confirmation
or SMTP notification. Transfer it privately and restrict operator membership
accordingly. This authority does not come from matching email or signing in;
the existing operator grant is explicitly checked, and its actor is retained
in ordinary audit metadata without the setup secret.

Never implicitly merge by email. Creation conflicts with an existing identifier;
`bind` requires the exact existing `user_id` and its email. OIDC admission also
refuses a local identifier collision instead of creating a duplicate user or
attaching a new external subject. To add local authentication to an OIDC person,
use explicit `bind`. Two already-created principals are not merged by this API.

## Persistence, backup and compatibility

The existing registry's mixed software/session collection now also accepts a
closed `local_credential` variant. It contains only user/identifier/status and an
immutable encrypted-state reference/digest. A local browser session is the same
browser record with `local_credential_id` and null OIDC references, never a fake
provider. The journal uses a closed `local_update` action; no public raw-action
endpoint can supply local proof. One server-owned transition updates the private
state reference and, when appropriate, the shared browser session atomically.
An opaque AES-GCM admission tag in the journal authenticates the complete
public transition (including its state digest) and actor/parent/time metadata,
bound to this installation and private-store key. It contains no credential
material. Replay verifies that tag and the existing pure effects without
requiring superseded secret state. Changing a journal session instruction
cannot reuse an admission tag. Startup separately requires every current
credential frame and its digest/envelope to validate before serving. The
existing LONG read bridge carries a null OIDC binding for a local session; Core still proves that session and its current grants.

Passwords are never retained. Password hashes, TOTP seeds, setup/recovery hashes,
watermarks, failure budgets and pending proofs live in immutable AES-GCM frames
under the existing private-store owner and key. Frame durability precedes
conditional Root publication. Public registry/history/receipts and ordinary logs
contain no plaintext credential material. Deliberate one-time setup, seed and
recovery delivery is limited to the routes above. Lost session delivery requires
a fresh sign-in; committed bearer secrets are not re-emitted.

Follow the existing [private-store backup and recovery boundary](AUTH17_OIDC_INSTALL.md):
a registry/history archive or per-space backup **does not** contain the private
store and key. Preserve a matching encrypted private-store snapshot and key for
each supported registry recovery point. This feature adds no backup service or
restoration protocol. Missing/corrupt private frames fail closed; uncertain
publication remains recovery-required under the existing native journal rules.
Keep the inode/path-bound installation intact. Do not restore an older registry
alone or delete frames to free capacity.

Private frames retain the existing bounded name/byte budgets. Each local
credential retains one current frame after a completed transition; publication
briefly needs both the old and new versions. After positive Root publication,
the exact committed predecessor is retired by the existing private-store owner.
Interrupted post-commit cleanup reruns before local work and at startup: an
exact retained committed receipt/request, a higher current credential revision
and a valid successor frame are required. Unknown or uncommitted frames are
never deleted from age or absence. Publication/deletion uncertainty remains
fail-closed under existing native recovery. No general recovery protocol or
new storage owner is introduced. Public receipts, requests and browser sessions
remain subject to existing capacity and certified history-retention limits;
private reclamation does not retire any of those records.

Old OIDC users need no migration or local credential and keep their exact
historical fieldsets and replay semantics. Before the first local write, ordinary
old-reader compatibility is unchanged. After a local domain, credential, session
or `local_update` is written, older binaries fail closed: use this reader or a
newer compatible one. Restore only a complete matching recovery set through the
existing authorized procedure; do not downgrade by editing the registry.

Persistent cookie, inactivity/cap settings, revoke-all, draft recovery and rollback
are shared with OIDC: see [Portal sessions](AUTH17_SESSIONS.md).
