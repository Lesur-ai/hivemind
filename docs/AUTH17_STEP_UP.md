# Step-up confirmation for identity, access and Mesh actions

Prepared 1.7.0 functionality (#1665). The protected actions below require a
**fresh confirmation of your identity on the same session**, through your own
sign-in method, within a short window.

## For people using the Portal

When you choose a protected action without a recent confirmation, the Portal
shows one prompt, *Confirm it is you*. Nothing has been changed at that point.

- **Signed in with an identity provider (OIDC, for example Google or
  Keycloak):** choose *Continue with your identity provider*. Your provider
  opens in a separate window or tab while the Portal keeps the original page,
  form and entries open. On a strict connection the provider asks you to
  authenticate again. On a standard SSO connection an already-open provider
  session confirms your identity (see the limits below). If the browser blocks
  the window, allow pop-ups for Hivemind and try again from the prompt. Cancel
  in the original page to return to the form, and close the provider window
  if it remains open.
- **Signed in with a local account:** enter your current password, then the
  six-digit code from your authenticator app.

After a successful OIDC confirmation for an operator's **Create agent**, the
Portal finishes the creation you already submitted and refreshes the Agents
list. For other actions, close the confirmation message and submit from the
original form or action. If enrollment was paused while joining a Mesh space,
use **Check now** on the same page to recheck approval and continue. Your rights
do not change, and no second session or session cookie is created.

The confirmation ends after the configured window (15 minutes by default), when
you sign out, when the session is rotated or revoked, and when the server
restarts. You then confirm again at the next protected action.

## Protected actions

Every action below is refused with HTTP 403 and the stable code
`step_up_required` until the session holds a current confirmation. The
refusal is decided from the kind of request only, before any resource lookup,
so it reveals nothing about the target. It is distinct from `access_denied`:
a confirmation never grants an action your current rights do not allow.

| Surface | Protected requests |
| --- | --- |
| `POST /api/auth17/browser/access/actions` | routes `reductions` (user, agent or service-account suspension and deletion, group deletion, agent association change, credential/session/grant/membership revocation, provider or OAuth client disable, project rebind, resource reassignment), `agents`, `credentials`, `groups`, `projects`, `members`, `grants`, `deployment-grants`, `space-settings`, and the self-service `self.credentials`, `self.rotations`, `self.revocations`, `self.agents.delete`, `self.agents.space-grant` |
| `POST /api/auth17/browser/local/accounts` | every operator mode: `create`, `bind`, `reset`, `disable` |
| `POST /api/admin/mesh/<action>` with the browser session | every confirmed Mesh mutation (`prepare-source`, `invitation`, `accept`, `approve`, `enroll`, `resync`, `recover-orphaned-reservation`, `abandon`, `resume`, `cancel`, `evict`, `force-evict-member`) |

The legacy route names `approvals`, `memberships` and `providers` still pass
through the step-up guard. The browser endpoint does not serve those commands
and returns `control_input` once the guard is satisfied.

Self-issued agent credentials are protected because a credential outlives the
browser session that issued it. Space operations use the current session and
the rights required by each operation. This covers space creation and deletion,
bank maintenance (including applying compaction and repair), and backup
operations (including deletion and restoration from an uploaded archive).
Archive imports recheck current authority after the upload. Operations that
ask you to explicitly confirm the action still require that confirmation.

Ordinary self-service includes creating an owned agent without issuing a
credential, provisioning your personal space, updating your own email, and
rotating or ending your session. These use the signed-in session as well.

Recoveries and OAuth client registration have no browser-session path; they
stay with operator bearer credentials. The native API
(`/api/auth17/native/*`) and MCP (`/mcp`) never accept the browser session
cookie, so they cannot be used to bypass this rule; their bearer credentials
have their own lifetimes and are not affected.

A Python CLI user session (#1678, [CLI user sessions](CLI_USER_SESSIONS.md))
is a separate browser-authenticated session: a confirmation made in the Portal
does not cover it, and the CLI has no step-up command yet. Its protected
requests are refused with `step_up_required`, which the CLI reports unchanged;
run those actions from the Portal.

## API

- `GET /api/auth17/browser/session` adds `step_up`:
  `{"method": "oidc" | "local", "window_seconds": 900, "confirmed_until_utc": <UTC or null>}`.
  Reading it never confirms or extends anything.
- `POST /api/auth17/browser/step-up` (empty JSON, `X-Hivemind-CSRF`, same
  origin) starts the provider round trip for an OIDC session and answers
  `{"redirect": ..., "flow_id": ...}` with the short-lived flow correlation
  cookie. The callback confirms the session named when the flow began and
  redirects to `/?step_up_return=<flow_id>` without setting any session cookie.
  The flow ID only correlates that successful return; it authorizes nothing.
  A local session is refused here.
- Local sessions use `POST /api/auth17/browser/local/start` with
  `{"email", "password", "operation": "stepup"}` and the session CSRF header,
  then `POST /api/auth17/browser/local/finish` with `{"code"}` and the pending
  challenge CSRF header. The answer is
  `{"status": "ok", "step_up": {"confirmed_until_utc": ...}}`; the session
  cookies are unchanged. The usual failure budget and one-use codes apply.
- Guarded browser routes answer `{"error": "step_up_required"}`. Mesh answers
  `{"status": "error", "code": "step_up_required", ...}`.

## Rules the server enforces

- The confirmation is bound to the exact session id, its user and its sign-in
  method. An OIDC confirmation must come from the same connection, provider
  binding, issuer and subject; a local one from the session's own local
  credential. Another account, method or session confirms nothing.
- The window runs from the proof's own authentication time (the signed
  `auth_time` on a strict connection, the verified identity confirmation on a
  standard SSO connection, the factor verification for local accounts), never
  from when the answer was processed, and never beyond the session's expiry.
  A late callback or a session renewal cannot extend it.
- A session rotated, signed out or revoked between the start of a step-up and
  its answer is not confirmed, and a new or rotated session does not inherit an
  earlier confirmation. Activity renewal of the same session preserves that
  confirmation's original deadline; it neither clears nor extends it.
- A strict OIDC step-up requests `prompt=login` and `max_age=0` and requires a
  signed `auth_time` after the flow began.
- Confirmations live in the serving process only (one per active session, at
  most `AUTH_BROWSER_SESSIONS_TOTAL`). A restart drops them; nothing about them
  is persisted.

## Operator setting

| Setting | Default | Bounds |
| --- | --- | --- |
| `AUTH_BROWSER_STEP_UP_SECONDS` | 900 (15 minutes) | 60 – 3,600 seconds |

A shorter window asks more often; a longer one leaves an unattended browser
able to act for longer. Changes apply to confirmations made after a restart.

## Limits and compatibility

- **Standard SSO** (`AUTH_OIDC_STANDARD_SSO_CONNECTIONS`) confirms identity
  from an open provider session. It does not prove fresh password entry or
  MFA. A browser left signed in at the provider can therefore pass this
  step-up silently; keep sensitive operator accounts on a strict connection
  when that matters.
- A local step-up commits the consumed authenticator step in the native
  journal (local credential mode `stepup`). After the first local step-up,
  binaries older than this feature cannot read that journal; roll back only by
  restoring a backup taken before it, like other 1.7.0 identity changes.
- The Portal keeps the action open in the original page's memory. The provider
  window carries only its flow identifier. The original page checks for a
  matching return within five minutes and verifies the current confirmation on
  the same session, user and tenant. Operator **Create agent** consumes the
  submitted request once with its original request ID, and the server checks
  current rights again. Cancellation, an unrelated return or a missing
  confirmation does not create an agent. Reloading or closing the original
  page ends its pending continuation.
