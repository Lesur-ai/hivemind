# Persistent Portal sessions (#1660)

Local password + TOTP and OIDC share the existing server-side browser session,
secure HttpOnly session cookie, CSRF cookie and native B1 persistence owner.
There is no refresh token service, Google refresh token or operator overlay.

Configure these settings together (seconds; restart to apply):

| Setting | Default | Meaning |
| --- | --- | --- |
| `AUTH_BROWSER_SESSION_SECONDS` | 2592000 (30 days) | Inactivity window |
| `AUTH_BROWSER_SESSION_ABSOLUTE_SECONDS` | 7776000 (90 days) | Immutable absolute cap |

Both accept 300–31536000 seconds. Inactivity must not exceed the cap. New
sessions freeze their cap; configuration changes never extend existing caps.
The current inactivity setting governs subsequent renewal. Without SCIM, an
upstream departure is bounded only by local suspension, the inactivity window
and the absolute cap. JIT does not detect upstream departure immediately.

The bounded activity signal is a trusted pointer, keyboard or input event in a
visible Portal document. Editing text counts, without saving it. The browser
coalesces signals to one POST per five minutes (or one quarter of a shorter
configured timeout). The server serializes tabs on B1 and persists at most one
renewal per six hours (or one quarter of a shorter inactivity window). Inactivity
is measured from the last **persisted sample**. The maximum early-expiry error
is the client plus server interval: six hours five minutes by default, or half
the window for short timeouts. A default 90-day session
needs at most 360 renewal commits. Polling, opening/visibility, passive tabs,
background jobs and role changes do not renew. No per-click durable write or
remote inventory scan is added. Cookie expiration follows the persisted deadline.

`expires_at_utc` is the current inactivity deadline; `original_not_after_utc`
is the immutable absolute cap. Rotation copies both; renewal changes only the
first and provenance. An expired session cannot renew. At the cap a new local
password/TOTP or a new verified IdP authentication transaction is required.
Strict connections request `prompt=login`/`max_age=0` and require fresh signed
`auth_time`. Standard SSO keeps its established contract: a new code exchange
and verified token confirm current identity, with `auth_time` optional. Google
cannot be forced to reprompt through these OIDC parameters; its already signed-in
upstream session may satisfy this new transaction. The cap bounds each local
browser lineage, not the upstream provider's web session. This does not claim a
fresh password challenge or MFA assurance; step-up is #1665. New and historical
standard contexts use the same proof semantics. See the
[Google OIDC guide](https://developers.google.com/identity/openid-connect/openid-connect).
Silent renewal makes
no provider call. MCP/OAuth consent freshness and credential/family lifetimes
remain independent.

A persistent browser session does not create a long-lived operation receipt:
command receipts are retained for their seven-day retry window. Browser native
credential issuance with an omitted expiry uses the one-day default, clipped
to current session expiry. Explicit absolute expiries retain the seven-day
limit. Account can request a duration of 1 to 365 whole days for a new API
token issued to the current user's agent. The server measures that duration
from issuance. Renewal does not extend
an existing credential or its rotation lineage.

Every renewal checks the current account, credential/provider, fences and
profile policy. It preserves the same session ID, cookie/CSRF hashes,
authentication evidence, rights and ceilings. Current grants are checked by each
operation as before. Session-bound operation tickets keep their existing
identity and original expiry; a renewal neither extends a ticket nor replays a
mutation. Human SHORT authoring remains unavailable.

## Recover a Portal session

When the Portal cannot verify sign-in, use **Retry** after the connection
returns. A confirmed ended session opens the sign-in form. After local password
and authenticator verification, the Portal reopens the current view in the same
page. If verifying that new session is interrupted, **Retry** checks the session
again without resubmitting the authenticator code.

## Finite session and history budgets

The existing defaults remain eight active sessions per user and 256 deployment
sessions (`AUTH_BROWSER_SESSIONS_PER_USER` / `AUTH_BROWSER_SESSIONS_TOTAL`). These
are ceilings, not a promised population or a history budget. A verified new login
at either ceiling replaces the same user's least-recently-updated active session
atomically. Activity updates that recency. It never evicts another account. A
new user with no own slot at the deployment ceiling still needs an operator to
release capacity. Lowering a configured ceiling does not revoke existing users;
replacement never increases their slot count. Retaining the total ceiling avoids
raising the deployment's existing bounded control-plane exposure by default.

Renewal history uses existing explicit checkpoint retirement. Creation and the
latest renewal proof stay pinned; superseded renewal requests/receipts can retire
independently after seven days plus 30 seconds, while the browser session remains
active. A daily retiring checkpoint therefore leaves at most 33 renewal requests
per continuously active lineage (eight days at four/day, plus the latest), rather
than pinning all 360 for 90 days. For 15 users with one continuously active session
this is at most 495 renewal requests; initial identity, grants, tickets and other
operations consume the remaining deployment-wide 2000-request budget separately.
The 256-session ceiling alone does **not** guarantee that 256 continuously active
sessions fit that budget. Without explicit retiring checkpoints, all 360 remain.
Size concurrent sessions and maintenance cadence against the shared 2000 requests,
4096 inventory objects and 256 generations described in the operator limits.
Completion/emergency reservations and fail-closed capacity admission remain in
force; renewal never performs inventory maintenance or automatic history deletion.
The focused checkpoint proof covers live-session retirement and cold recovery.

## Revoke all sessions

A user selects **Sign out of all sessions** in their account view. An operator
selects **End all sessions** in a user's drawer, opened from the user's row in Users. The operation atomically
revokes every active browser session for that user, including rotation
successors, across local and OIDC. It retains stored data and independent agent
credentials. A late/concurrent activity request cannot revive a revoked row.
A delayed cookie response can retain an unusable cookie; it grants no authority.

An operator revokes one session, with its rotation successors, through the
native reductions route; the target is the explicit session UUID:

```json
{"parent_request_id":"<client UUID>","action":{"tag":"record_revoke","record_kind":"session","record_id":"<session UUID>"}}
```

POST that object to `/api/auth17/native/reductions` with the operator bearer and
reuse the same `parent_request_id` to retry. To end every session of a person,
suspend the user (`principal_reduce`). Use private header/body files for
credentials. The normal current-operator and command-receipt checks apply.

Browser POST `/api/auth17/browser/activity` accepts exactly `session_id` from
GET `/api/auth17/browser/session`; CSRF and same-origin Origin are mandatory.
Binding the signal to that ID prevents activity from a stale tab renewing a
newly switched account. POST `/api/auth17/browser/logout-all` accepts empty JSON
with the same CSRF/origin protection and targets only the authenticated user.
A timeout or 503 is unconfirmed, not logout. A confirmed 403 is reconciled with
current server identity before clearing the Portal.

## Return and draft recovery

Reauthentication retains the current destination. The supported text drafts are
space description, consolidation rules and a new/edited MID file, scoped to the
same user and space. They stay in sessionStorage in the same tab, bounded to eight entries / 2.2 million serialized characters.
A draft is offered for one hour after editing or the authentication-required
transition (which retains the idle tab’s existing text through that round trip).
A browser may refuse storage; it is a convenience, not durable document storage.
No password, TOTP seed/code, recovery code, credential delivery, file upload or
unconfirmed mutation is stored. Another account discards the prior owner's
drafts. Explicit sign-out discards them. Restoring a draft does not save or
replay anything; the user reviews the current server value and explicitly saves.
Browser restart promises sign-in persistence, not tab-draft recovery.
[OIDC step-up](AUTH17_STEP_UP.md) keeps the originating page and its open
form in memory while a separate window confirms the same browser session.

## Upgrade, restart and rollback

Historical sessions retain their original inactivity deadline and absolute cap,
including the eight-hour cap: renewal cannot extend them. One fresh sign-in
adopts the new policy. Pending historical OIDC challenges retain their versioned
limits. New challenges freeze version 4 with both durations; local issuance uses
a versioned nested issue value. Root session records use existing fields.

Server restart replays persisted renewal/revoke-all actions and private login
proofs. No process-local activity cache is authority. Deploy Core and its strict
consumers together as usual. After the first new context, local issue or journal
action is persisted, an older binary cannot read all history and must not run
against it. Roll back to a compatible binary, or perform a separately authorized
coordinated pre-change restore; never delete/retag history to make rollback work.
