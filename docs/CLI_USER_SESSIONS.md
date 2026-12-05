# Use your account in the Python CLI

The Python CLI can use the same human identity and current rights as the Portal at `/`.
MCP keys remain the default for scripts. Select the account explicitly with
`--user`; an expired/refused user session never falls back to an environment or
bootstrap key. An explicit `--user --token …` combination is refused.

```bash
export MCP_URL=https://hivemind.example.org
python scripts/mcp_cli.py login
python scripts/mcp_cli.py session
python scripts/mcp_cli.py --user whoami
python scripts/mcp_cli.py --user space list --json
python scripts/mcp_cli.py --user access inventory
python scripts/mcp_cli.py --user shell
python scripts/mcp_cli.py logout
```

`login` opens the browser on the same computer as the CLI. Check the displayed terminal code, sign in through
local password/authenticator or the installed organization provider, then
explicitly authorize that terminal. The browser then confirms through a short-lived
listener on numeric `127.0.0.1` and an OS-assigned port. A shared link opened on
another computer cannot deliver the session to the initiating CLI. This flow
requires the browser and CLI on the same machine; it is not a remote/headless
login. Never paste a password, authenticator code
or browser cookie into the terminal. The new CLI session is separate: signing
out the CLI does not sign out an already connected browser. Shared account
suspension/revocation still applies according to the native server policy.
A live existing CLI session must be logged out before another login; an expired
or revoked credential is cleared only after a Portal read confirms it has ended.
A generic browser 401/403 is not sufficient: a transient control failure can
produce the same refusal. If its state or logout is unconfirmed, the credential
is kept; the server session may still be active until it expires.

This requires HTTPS and an installed, ready native identity runtime. Legacy
bootstrap-only deployments refuse human login; they are not migrated by this
command. The key/MCP workflow still works unchanged there. Current human
credential storage requires POSIX permissions (macOS/Linux). Windows key/MCP
usage is unchanged; no insecure Windows credential-file fallback is supplied.

## Common operations and Portal parity

Normal commands retain their existing names. The `tool` command supplies the
remaining Portal tool surface without copying its business rules or schemas:

```bash
# Arguments are a JSON object in a file; never secret-bearing command history.
python scripts/mcp_cli.py --user tool ontology_list library.json
python scripts/mcp_cli.py --user tool ontology_get ontology.json
python scripts/mcp_cli.py --user tool long_document_list documents.json
python scripts/mcp_cli.py --user tool admin_configuration
python scripts/mcp_cli.py --user tool admin_configuration env-preview.json
python scripts/mcp_cli.py --user access action groups group.json --confirm
```

For example, `library.json` is `{"space_id":""}`, `ontology.json` can be
`{"space_id":"my-space","scope":"document"}`, and `documents.json` is
`{"space_id":"my-space"}`. A configuration draft file is
`{"changes":{"BACKUP_TRANSFER_CONCURRENCY":2}}`: it validates an inert `.env`
preview, applies nothing and restarts nothing. Native action request files use
exactly the Portal API contract, without `parent_request_id` or an envelope:
the CLI obtains those from the server before applying the same request once.
`group.json` can contain `{"display_name":"Engineering","purpose":"Local team"}`.
`access inventory` shows the current scoped objects/capabilities; the server
rechecks authority when the action is applied. A response with `status: unknown`
retains its parent ID and envelope. Inspect the operation before deciding on
recovery; do not repeat an uncertain mutation blindly. Only HTTP400/403 are definite refusals
after preparation; gateway failures and pending results keep their server
fields and an `unknown` status (nonzero exit). Save the JSON result and reuse
the original request file when choosing to retry:

```bash
python scripts/mcp_cli.py --user access action groups group.json --confirm > receipt.json
# Only after inspecting the unconfirmed operation:
python scripts/mcp_cli.py --user access retry group.json receipt.json --confirm
```

The retry never prepares another parent. It checks origin/route/request digest
and sends the same parent/envelope. The receipt contains no request-body
secrets. Current session, grants and native replay guards still decide whether
the same action may proceed.

| Portal operation | CLI and interactive shell |
| --- | --- |
| Spaces, rules and status | `space …`; `space create ID` uses server bootstrap rules and automatic ontology by default |
| Space display name | `space create ID --display-name "Name"`; `space update ID --display-name "Name"`, or `--display-name ""` to clear it (short form `-n`) |
| Immutable ontology at setup | `space create ID --ontology medical` or `--ontology-file private.yaml`; no update after setup |
| Ontology library, validation and applied/automatic detail | `tool ontology_list/get/validate FILE.json` |
| SHORT reading/search, MID files/consolidation/history | Existing `live …`, `bank …`, `journal …`; history/activity tools through `tool` |
| LONG ingest/query, document catalogue and jobs | Existing `graph …`; `tool long_document_list/get`, `long_ingest_list/status/cancel`, `long_pending_list` with a request file |
| Configuration, `.env` preview and current WAF/proxy observations | `tool admin_configuration [FILE.json]` |
| Recent audit and inference checks | `tool admin_audit_recent [FILE.json]`, `tool inference_self_test [FILE.json]` |
| Personal memory | `personal ensure --confirm`, `personal read short|mid [CURSOR]` (server-selected owner, bounded pages) |
| Local sign-in administration | `access local create|bind|reset|disable FILE.json --confirm` (own reset/disable remains in browser account security) |
| Users, agents, credentials, groups, memberships, projects, grants, lifecycle controls | `access inventory`; `access action ROUTE FILE.json --confirm` / `access retry FILE.json RECEIPT.json --confirm`, including the native `self.*` routes |
| Create an owned agent | `agent create [NAME]` with reviewed initial grants and a Portal token handoff |
| Manual complete backups | `backup create SPACE`, `backup list`, `backup restore ID --confirm`, `backup delete ID --confirm` |
| Binary complete archive transfer | `backup download ID --output FILE.tar.gz`; `backup import ID FILE.tar.gz --confirm` |

The shell accepts the same `tool NAME [FILE.json]`, `access inventory` and
`access action ROUTE FILE.json --confirm` forms. Purely visual charts have no
terminal replica. Human SHORT authorship, legacy token administration, manual
LONG binding and other excluded native capabilities keep the server's explicit
refusal: no hidden agent or legacy administrator is created. Use the existing
MCP-key script workflow for agent-authored notes. An unconfigured LONG catalogue
is not an inspected empty catalogue: inspect the tool's `not_configured` result.

A human `whoami` read tier is not a claim that all resource rights are read-only.
Use the current access inventory; each operation rechecks its own resource and
operator authority. New persistent-session or step-up policies belong to their
native owners (#1660/#1665); native refusal codes are preserved. This change
neither renews a user session by itself nor bypasses a fresh-authentication guard.

## Create an owned agent

Run `agent create NAME` with `--user` or inside the signed-in interactive shell.
Choose all currently delegable shared spaces, select individual spaces with
different levels, or choose no access. Select your personal space explicitly
with `--grant` or the interactive Choose option. Selected mode also accepts an
optional project grant. The interactive default is Read across available shared
spaces, or No access when there are none. Review the named grants before
confirming. An all-spaces request covers the reviewed list. Future spaces need
a separate grant.

For scripts, prepare and review the exact request before submitting it with the
same server and account.

```bash
python scripts/mcp_cli.py --user agent create Assistant --all-spaces --prepare > agent.json
python scripts/mcp_cli.py --user agent create --request agent.json --confirm --json > receipt.json
```

Use `--grant SPACE:LEVEL` repeatedly for selected spaces, `--project
PROJECT:LEVEL` for optional project access, or `--no-access` for an empty grant
list. The levels are `read`, `write` (Read + write), and `manage` (Read + write
+ manage). Use `--level` with `--all-spaces` to select a level available on at least one
shared space. The remaining shared spaces receive Read.

A confirmed receipt includes the agent ID, initial grants, the
`agent issue-token` command and the Account → Agents page. If creation is
unconfirmed, save the receipt and inspect Account → Agents.
`prepared_request` contains the exact submitted payload. Use that request
and the receipt with `access retry` when the receipt includes retry metadata.

## Issue an API token for an owned agent

Run `agent issue-token AGENT_ID` with `--user` or inside the signed-in
interactive shell. Choose 1, 7, 30, 90 or 365 days, or a custom whole number
between 1 and 365. The default is one day. Review the agent and duration,
then choose **Continue in Portal** or **Later**. The agent remains available
for issuance later from Account → Agents.

Open the Account → Agents link using the account that owns the agent.
Select the named agent, open **Issue API token**, and choose the reviewed
duration. Complete any requested fresh authentication and return to
**Issue API token** to submit. Save the token from the Portal's one-time
delivery dialog.

For an explicit non-interactive handoff, use
`agent issue-token AGENT_ID --days 45 --portal --json`. The result contains
the agent, duration and Portal link. `portal_confirmation_required` means
that the handoff is ready and issuance remains in the Portal.

## Complete backups

In user mode, creation requests one full SHORT/MID/LONG backup per space. It
returns an asynchronous operation/attempt. `accepted` or `preparing` is not a
completed snapshot; inspect `backup list` until its state is complete. Existing
freeze/recovery, empty-target restore and current permission guards remain on
the server. There is no scheduling or automatic retention.

Binary downloads/imports use `/api/backups/archive` in chunks of at most 1 MiB.
A download is published only after its declared size is received, is private
(mode 0600), and never replaces an existing path. An existing/symlink destination
is refused before any HTTP transfer; atomic publication retains the race guard. The returned SHA-256 describes
the received bytes; it is not an independent server signature. Interrupted
files are removed. Upload acceptance remains a restore operation to inspect,
not proof of completed restoration. Import owner errors/partial/recovery
receipts remain visible; a gateway 5xx is an unconfirmed result, not a refusal. Key/MCP downloads retain their existing
JSON compatibility mode; that path is not suitable for multi-GiB archives.

## Credential and handoff boundary

Credentials are stored only under the per-user `hivemind/cli-sessions` app
configuration directory: one SHA-256-named JSON file per normalized HTTPS
origin. Directory mode 0700, file mode 0600, current owner, no symbolic links or
hard-linked credential files, atomic replacement. Stored values are only the
origin, session cookie and CSRF secret. No password, token key or cached rights
are stored. Do not copy these files to another machine/user.

The server's pending login map is temporary, capped at 32 requests, expires
within five minutes and is lost on restart. At capacity the oldest request
without a native local challenge, in-flight verification or admitted delivery
is evicted first. If none is available, the oldest password-only/TOTP challenge
can be evicted; first-use or recovery enrollment, in-flight verification and
authenticated delivery remain protected. A password alone cannot pin every slot.
Anonymous requests cannot reserve all slots indefinitely; a burst
can interrupt an unverified attempt, which must be restarted explicitly. The private terminal verifier is
sent only in HTTPS request bodies. The public request URL/code is not enough
to fetch a session. Exchange also requires a one-use confirmation proof returned
through this CLI's local listener, protected by a private callback state and exact
numeric Host. The CLI waits locally for that browser confirmation instead of
polling during sign-in. A pre-admission HTTP429 on exchange receives a bounded
delay; transport loss/5xx never starts another login silently. The listener logs
no query and never receives a password or session credential. Browser proof,
CSRF and a fresh local/OIDC verification bind
the delivery. CLI OIDC flows frame the existing HTTP-only correlation cookie
with the request ID; the adapter restores the original nonce only for its
matching live request. A late callback after expiry/restart is refused instead
of becoming a normal browser login; the sealed flow and identity journal keep
their existing formats; the normal Portal session is never exported. Confirmation and
exchange recheck the live native session. Concurrent exchanges return the
session at most once. If a response is lost, restart login explicitly: the CLI
does not retry an uncertain exchange. A login abandoned before delivery follows
the existing native session expiry/capacity policy; there is no new Root cleanup
or persistence mechanism.
