# Portal identity and access

1.7.0 functionality, available through the React Portal at `/`.
The legacy shell entry has been retired. A leftover
`HIVEMIND_PORTAL_SHELL` setting logs a warning and still serves React. The native AUTH17 runtime and
OIDC browser authentication must already be installed. People sign in to the
Portal with their own account; agent access tokens are for MCP clients and the
CLI and do not open a Portal session.

## Where it lives

Account, Users & Groups, Tenants and Memory Operations are ordinary Portal screens, with the same chrome,
sidebar, theme and session handling as Spaces or Configuration (#1682). The sign-in
card only signs in.

| Screen | Route | Who sees it |
| --- | --- | --- |
| Account | `#/account` (`personal`, `agents`, `security`, and `groups` / `projects` for a delegated manager) | every signed-in browser session, in the primary navigation |
| Users & Groups | `#/identity` (`users`, `agents`, `groups`, `providers`, `claude-auto-connect`; the former `#/identity/projects` opens Memory Operations) | a deployment operator, in Platform Ops |
| Tenants | `#/operator/tenants` (the former `#/identity/tenants` opens it) | a deployment operator, in Platform Ops |
| Memory Operations | `#/operator/memory` (also the former `#/identity/projects`) | a deployment operator, in Platform Ops |

The **Claude Auto-connect** tab requires a deployment operator session with
active membership in the selected tenant.

Account holds your personal space and granted rights, your own agents and credentials
(an operator manages all agents under Users & Groups), Change email and local
password, authenticator and recovery codes. A person without operator rights who
opens an operator route lands on the nearest Account tab. Direct URLs, reload and
back/forward work; a tab change keeps the open screen, so an unconfirmed request
stays retryable. Rights decide what is shown; the server still decides every call.

On Tenants (#2191) a tenant opens in a drawer: its state and ID, **Rename tenant…** and,
for a tenant other than the one the session works in, **Suspend tenant…**. Members are
managed for the selected tenant only: its drawer lists them and adds, re-roles or removes
one, each with a reason recorded in the audit. Another tenant's drawer shows no members and
offers to switch to it when you belong to it. The tenant switch itself lives in the
sidebar menu, under your name, for anyone who belongs to several tenants or has none
selected yet; choosing one starts a new session in it and reloads the page. It waits for
any change, one-time secret, unconfirmed result or security step in progress, and only
one switch runs at a time, across tabs.

The authority store keeps tenant records, and this screen can create another tenant.
Tenants share the deployment's storage and secrets, and the guarantee of complete tenant
isolation has not yet been audited in depth: we recommend not treating it as airtight in
1.7.

**Tenant member roles.** Each member is a `manager` or a `member`. Membership is what
counts: it lets the person select the tenant for a session, and their groups, owned
agents and personal space in that tenant depend on it. Since 1.7.3 the `manager` role
grants one right that `member` lacks: creating a shared space of the tenant from the Portal
(#3814, see [native space lifecycle](NATIVE_SPACE_LIFECYCLE.md)). Creating, renaming or suspending a tenant and adding,
re-roling or removing a member require a deployment operator grant, whatever the role; a
manager without one is refused. The session read reports `tenant_admin: true` for a
manager and for an operator who is a member, but the Portal shows the **Claude
Auto-connect** tab only to a deployment operator, and its routes check the operator grant,
not the role. The tenant's creator and the installation's first owner are recorded as
`manager`; accounts created by OIDC sign-in, by an operator as local accounts, or by
Claude Auto-connect join as `member`.

Before anyone has signed in, the sign-in card offers local sign-in and the provider
buttons, and nothing for the deployment operator. The person who deployed the server
has their own page, `/#/first-operator`, which needs no session: it holds a pointer to
the OIDC connections file and **Assign the first operator**. It offers that form only
while no person holds the deployment operator capability: the page asks
`GET /api/auth17/browser/first-operator`, which answers `{"open": true}` or
`{"open": false}` and nothing else, when it loads and again after a grant. Once an
operator exists the page shows a short message and a link back to sign-in, no form.
The read is a hint for the page, not a control: the installation capability's routes,
`user-lookups` and `deployment-grants`, are unchanged. If the answer cannot be read
the page shows no form and offers a retry. A session the sign-in card still finds
(a sign-out that could not be confirmed) offers only **Sign out**.

## Sign in and authority

Sign in with a configured identity provider. Account controls, personal memory
reads and owned agent/credential management use that finite server-side session;
they do not require a second bearer or create an invisible agent credential.

Agent access tokens are for MCP clients and the CLI. The server accepts them
only in an `Authorization: Bearer` header, so a token cannot open a Portal
session. The sign-in card has no token field, and `POST /api/login` answers
403 `portal_token_sign_in_unavailable` without setting a cookie.

For a browser session, the **Privilege** column in Spaces shows **Read**,
**Read + write**, or **Manage** for each space. Missing or failed evidence
displays **Unknown** in the list and **Access unknown** in Space detail.

The space creation wizard has no owner field (#2810): a shared space has no
owner, only grants, and the Spaces list has no Owner column, filter or sort.
The server records the creator once, at creation, as a reference: the
signed-in account, or for an API credential the account it belonged to, or
the standalone agent. The Spaces list column **Created by** and the space
detail show that account's or agent's current name, never an e-mail address.
An account without a display name shows a name derived from its e-mail address
(#3311): `jane.doe+test@example.org` shows **Jane Doe**. The part before the
last `@` is cut at the first `+`, split on `.`, `_` and `-`, each piece gets a
capital first letter and the pieces are joined with spaces. The domain and the
full address are never shown, but **the part of a person's address before the
`@` is therefore visible to every reader of the space, agents included**. The
derived name is not stored: a name sent by the identity provider at sign-in, or
set by an operator with **Edit name**, replaces it. **Unnamed account** remains
for an account or agent with nothing usable. Personal spaces show **System** as creator and the user separately as owner. Other states:
- **From legacy Owner field**: the free label kept from 1.6;
- **Restored from an archive**: a restored or imported space, with its
  creator when the archive names an account of this deployment;
- **Default attribution**: the identifiable active operator of the tenant, or **System** when none can be identified.

The column is not searched, sorted or filtered. Nothing can change the value
afterwards, and it grants nothing.
Under **Rules**, **Use instance default** and **Write custom rules** come
before the **Rules library** of public templates. Under **My agents**,
choosing **Read + write + manage** shows what Manage adds over Read + write
and that most agents need only Read + write; the
[space access levels](product/concepts/index.md#space-access-levels) give the
complete comparison.

The authority store checks the current deployment grant and sign-in evidence
when deciding what a browser session can do. After a promotion, existing
sessions keep ordinary access and display a reminder to sign out and sign in
again. The role takes effect in the fresh session. Protected identity, access
and Mesh actions, including grant and membership changes, additionally
need a fresh [step-up confirmation](AUTH17_STEP_UP.md) on the same session
(default 15 minutes), refused with `step_up_required` otherwise. It never
widens rights and creates no second operator session. Resource manage never
grants deployment administration, provider configuration or standalone-agent
creation.

New manager sessions retain an explicit manage ceiling through a versioned login
action. Older sessions keep their original scopes until a new authentication.
Cookie rotation does not widen scopes or extend the absolute session lifetime.
Removing grants, suspending a user, disabling a connection or changing an
association is checked against current authority, including on retries.

## Account, personal memory and connections

The Spaces list shows **Personal space**. Its detail shows the owner's account
display name, or their email if no name is set, read from the authority store. The copy button on the detail
page copies the technical space ID used in the URL.

The personal-space action initializes or reopens the same opaque user-owned
binding. Short and Mid readers derive that binding on the server; the browser
cannot select another owner's storage path. Content is rendered as text.
The server rechecks the binding and current authority after fetching each page.
Short (the recent 50 notes) and Mid are returned as bounded text fragments, with
explicit character offsets and a read-only next-page cursor. A cursor never
selects a storage path. Content can change between requests; restart the reader
after changes. Capacity/state failures are distinct from authorization failures.
Personal means private from other ordinary users; deployment operators retain
their documented access. Suspension preserves data.

In **Account → Agents**, select **Create agent** to add an agent or **Manage**
to open an existing agent's drawer. Under **Grant space access**, the default
grants **Read** on all listed shared spaces. Higher bulk levels require the same
delegable rights on every listed space. Select **Choose spaces** to assign a
level to each space or **No access** to create the agent without grants.
Select **Personal space** explicitly in **Choose spaces** to grant access to it.
While any space or project grant of the new agent uses Manage, the dialog
explains what Manage adds over Read + write, the same way as **Create space**.
The list is fixed at creation. Future spaces need separate grants. After
creation, **Issue API token** opens for the new agent. Select **Later** to
leave the agent without issuing a token. After issuance, use **Show token**
or **Copy token** in the one-time handoff, then select **I have saved it**.

The agent drawer shows the status, a copyable agent ID
and a link to the owner's user record. A user sees their saved display name in
Account when it exists. The owner reference and its details omit the email.
The Agents list counts spaces by their highest effective privilege. In the
drawer, **Space access** shows the owner of a personal space (no owner for a
shared space), effective privilege and the
agent's open SHORT notes. **Read notes** opens Short Memory filtered by the
agent's stable ID, including notes recorded before a rename. Older notes with
no stable author identity remain in the unfiltered Short Memory view.
Use **Add space** or a row's actions to add, change or remove a direct grant.
The browser requires recent identity confirmation, and the selected level
must be within the account's current rights. A project grant can still give
the agent access after a direct grant is removed.

The drawer offers **Rename agent**, token issuance and revocation, and
**Delete agent**. Changing the name can interrupt this agent's in-progress
and queued requests. Check their status before resubmitting failed work.
API tokens use the agent's current access. Deletion requires a fresh
confirmation of the browser session. It removes the agent from Account,
revokes its credentials, OAuth grants and resource access, and retains its
record and stored data.
**Granted rights** summarizes the account's resource rights. The current session
or a credential may have a narrower scope. **Active agent credentials** lists
unexpired, unrevoked credentials for the account's active agents, with client
connection status unknown. OAuth connection lifecycle remains with the MCP
client's qualified connection flow. Ordinary users are directed there
instead of being offered an unsupported access-token revoke operation.

An owned agent can use native MCP `long_ingest_async` with current **Write**
access to a common space, including its first embedded LONG binding and
automatic ontology construction. Its effective access remains the intersection
of the agent's grants and its owner's current rights; no credential capability
flag is needed. The initial binding changes only the derived LONG metadata.
Ontology checkpoints, catalogue freeze and document promotion use the agent's
existing Core commit tickets. Revocation and reduced rights apply to later
admissions and commit checks. Volatile-file opt-in, reindex and other stronger
operations retain their **Manage** requirement. Check returned job outcomes
before resubmitting work whose completion is uncertain.

Email changes reuse the verified profile workflow. Directory-managed fields
remain identified and read-only. Conflicting email keys or synchronization
failures require reconciliation; accounts are never merged by matching a label
or address.

## Administration

Under **Users & Groups → Users**, an operator can create a local account,
inspect an account and its current access, edit its email, and grant or revoke
the deployment operator role. The inventory is scoped to the selected tenant.
An operator grant applies across the deployment. Only active accounts can
receive it. The Users screen omits self-revocation and self-deletion.

Editing an email keeps the same user ID and sign-in bindings. A verified
provider can update the address at the next sign-in. If the account changed
while the form was open, reopen it to use the current revision.
A pending imported or installed account can first sign in with the new
verified address through its [assigned OIDC connection](AUTH17_OIDC_CONNECTIONS_FILE.md#first-oidc-sign-in-for-pending-accounts)
when that connection allows the address domain. Verify the address before
saving.

**Delete user** ends sign-in and revokes sessions, grants and linked
credentials across all tenants. The deleted account remains visible as a
read-only record. The email stays reserved and personal spaces and stored work
are retained.

**Merge…** (`reductions`, tag `user_merge`: `user_id`, `into_user_id`,
`expected_revision`, `expected_into_user_id`) retires an account of the selected tenant, deleting it if
it is not deleted yet, and points its Claude Auto-connect binding at the
dedicated agent of the active account kept. Deletion, binding and the
`user_merge` audit event, whose detail names `into_user_id`, commit in one
transaction. The retired address stays reserved. The operator's own account,
an account still active in another tenant, and a merge already in effect are
refused. Merging a retired account again corrects the choice and revokes the
Claude access of the account named before, running jobs included.
`expected_into_user_id` is the account it is currently merged into, or null, as
`merged_into_user_id` shows it; another value is refused.

Operators can create a standalone agent or associate it with an active user in
the selected tenant. Creation can include one grant on an active common space
or a project in that tenant. The agent and grant commit with the audit event,
whose actor records the creator independently of the association. A linked
agent's effective rights still intersect its owner's. Association changes
invalidate existing credentials and grants; fresh approval and issuance are
required.

Operators can issue a credential for a standalone agent or one they own. The
owner of an agent linked to another user issues its credentials, preserving
that user's control of personal access. The secret is shown once. Operators
also keep **Account → Agents** for self-service. New OIDC
providers are configured in the [server connections file](AUTH17_OIDC_CONNECTIONS_FILE.md).

Groups have direct typed user/agent members. Local and retained directory
origins are visible. Directory-owned user memberships cannot be changed through
the local form. Agents do not inherit deployment-operator powers from group
membership. A resource manager can delegate only authority they currently cover
and cannot use that route to expand their own authority. A group's complete
resource exposure must be covered before its local memberships can be managed.
Scoped managers enter external principal IDs/current agent association revisions
explicitly; this does not grant a global user or credential directory.

Creating a project, creating a group and binding a space to a project (or moving
or unbinding it) are operator actions: an ordinary tenant member, whatever rights
they hold on the space or the project, is refused with `control_authority`
(HTTP 403), and an agent is refused too. Creating a project gives the operator no
grant on it. A project name stays unique within its tenant through the authority
store's constraint: a repeated name is refused and nothing is written, with the
generic `auth_runtime_state` response (HTTP 503) rather than a dedicated reason.
The Portal's user-level project screens and member-created projects are planned
for 1.8.0 (EPIC #2238); an earlier delivery (#2192) was reverted for 1.7.0 (#2237).

Projects, space assignments and resource grants remain distinct from deployment
grants. Current user, group and member/agent rights include active group/project
inheritance, linked-owner intersection and lifecycle/fence denial. They are
limited to visible resources for the viewer’s own principals; other principals
are limited to resources the viewer manages (operators retain their global
view). They explicitly precede any session or credential ceiling; they do not prove permission for a specific operation.
Effective credential rights are shown separately from issued ceilings;
inactive, expired, revoked or currently fenced credentials have no effective
rights. Unrelated resource identifiers are omitted from ordinary inventories.
The inventory builds read indexes for one observed snapshot and passes narrowed
candidate views to the unchanged current ticket policy. Credentials retain their
original ceilings; reauthentication, OAuth family/client binding, linked-owner
and directory lifecycle, group/project/personal rules, fences and local drains
still decide every reported right. Spaces outside an exact credential ceiling
cannot qualify and are skipped. These derived views never enter admission or
persist across inventory calls.

The inventory lists only credentials that can still authenticate: a revoked
credential, or one past its expiry, is not listed and gets no computed rights
(#3290). Daily housekeeping deletes expired OAuth access credentials, which
every token refresh otherwise leaves behind; it keeps one named by a queued or
running job and the one of a connection's current refresh grant.

An agent that is not active (suspended or deleted) stays listed, with an empty
`effective_rights` list and none computed for its credentials: admission
refuses it whatever grants it still holds.

The Portal's whole-document reads share one bound: the application response
ceiling (`RESPONSE_MAX_BYTES`, 524,288 by default) minus a margin of 74,288
bytes, that is 450,000 JSON bytes by default. It follows a changed ceiling, so
these reads never reach the ceiling's own truncation; the Portal treats a body
that the ceiling truncated (`_truncated`, `X-Response-Truncated`) as a size
refusal, never as data. Above that bound the inventory is reduced
instead of refused, and the response says how in `partial`:

```json
"partial": {"cap_bytes": 450000, "reduced": [
  {"collection": "agents", "reduction": "effective_rights_omitted"},
  {"collection": "grants", "reduction": "paged", "returned": 1200, "total": 3100, "next": "<grant_id>"}]}
```

First the derived `effective_rights` lists of `credentials`, `memberships`,
`agents`, `users` and `groups` are left out: the key is absent, never an empty
list. If that is not enough, `grants` is returned in `grant_id` order up to the
bound, and `GET /api/auth17/browser/access?grants_after=<grant_id>` returns the
following page as `{"grants": [...], "grants_next": <grant_id or null>}`, under
the same session admission and the same visibility rules. The Portal reads every
page and shows a notice. One agent's left-out rights are read on demand with
`GET /api/auth17/browser/access?agent_rights=<agent_id>`, which returns
`{"agent_id": ..., "effective_rights": [...]}` as the inventory computes them,
or 403 `control_authority` for an agent this session's inventory does not list;
the agent drawer uses it, and keeps the spaces known from the agent's own
grants listed if that read fails. A complete inventory carries no `partial` field. Only
an inventory that exceeds the bound without any grant is still refused with 503
`control_capacity`; this is a projection limit, not loss of retained access
state. Each over-bound read logs one Core warning with the route, the byte size,
the bound and the size of each list, without identifiers.

Grant and membership reductions use the existing durable deny/drain/finalize
workflow. Scoped human reductions require an independently configured phase
credential. A successful first denial does not imply that all work has drained.
Ordinary browser-session delegation refuses recipients carrying deployment
authority: operator users (direct or through active groups), their linked agents,
deployment-authority groups, and ordinary groups containing such users or agents.
This applies to creation and reductions, including pure retained revalidation,
on both the Space Settings access editor and the `grants` route.
Group-grant removal also requires covering the group's whole resource exposure.
Only an operator gives a group its first resource grant: a manager can share a
resource with a group that already has access somewhere, never with a group that
has none.
Existing managed-agent token delegation (#1258) remains creation-only: within
its current scope it may share with operator recipients, but cannot start grant
or membership reductions. Changing membership of a deployment-authority group
remains operator-only for every delegator. Use the current operator path for
browser edits of protected recipients.
Pending/recovery-required states remain visible, without automatic mutation
retries or claims that missing remote work is complete. Operations affecting the
current operator's own authority may require that independent worker or another
operator. Data deletion and operator recovery remain separate workflows.

SCIM configuration and synchronization journeys target 1.8.0. Existing retained
directory source/lifecycle controls are preserved; this feature does not activate
SCIM or claim its interoperability qualification.

## What an operator sees without a grant (#2194)

A deployment operator holds no right on a space's content by default (EPIC #2188,
decision D3). The operator role itself gives no `read`, `write` or `manage` on any
space: SHORT, MID, LONG, search, rules and space settings tools still require a
grant on the space, as for anyone else. The only exception is the short list of
operational settings in [What an operator changes without a grant](#what-an-operator-changes-without-a-grant-2196). An operator does hold grants like any
creator: creating a space gives them `manage` on it. Creating a project gives
them no right on it. "No content access by default" therefore holds for every
project and for the spaces an operator neither created nor granted themselves.

Without any grant, a browser session whose operator sign-in is current reads the
memory operations of its selected tenant with
`GET /api/auth17/browser/operations` (optional `window=24h|7d|30d`, default `7d`):

- every space that is not retired, common and personal, with its type, status,
  creation time, project binding, and the owner of a personal space;
- every project, and the current grants on each space and project (recipient kind
  and ID, actions); grants of deleted groups and revoked grants are not listed;
- each space's settings held by the authority: MID file threshold and archive
  preference (`null` when the instance default applies), automatic
  consolidation (`source`: `space` or `instance`; effective `threshold`, 0 when
  disabled; the space's `override`, `null` when it inherits, #3721; the list
  makes no object read for it) and any maintenance pause
  (space or tenant, mode, time);
- the opened space's automatic consolidation `state` and `reason` come with its
  `space-setup?space=` read, from the same status the space page shows, read
  again at each opening and never cached; `unavailable` when that read fails
  (#3721);
- for each space, the number of consolidations, compactions and ingestions
  (LONG document and MID-archive projection work) that succeeded, failed or
  partly failed in the window, with the time and category of the last failure.
  A category is a closed machine code, or `unclassified`; error text is never
  returned. A count is `null`, never zero, when that history was not collected
  or cannot be verified; `complete: false` marks a count that may miss
  operations (for example collection started inside the window) or that
  includes an operation whose outcome was lost (LONG job history lost, process
  restarted).

Nothing in it comes from object storage: no note, bank file, rule, description,
search result or LONG document, and no maintenance reason (free text). The
route accepts no other parameter and changes nothing. An ordinary member, an
agent, an operator whose sign-in is pending (promotion not yet followed by a
new sign-in) or whose standard-profile evidence is no longer current, gets 403
`control_authority`; the check is repeated after the counters are read. The
response is refused above the same bound with 503 `control_capacity`, and
Core logs one warning with the route, the size and the bound. The Portal words
this refusal as a size limit, not as an outage.

An operator who needs to read a space's content still grants themselves a right
on it, through the ordinary grant path: that grant is recorded by its own audit
event and shown in the space's or project's accesses here, as is the `manage`
grant an operator received by creating a space. This read does not remove
self-grant, the `manage` a space creator receives, or the imported 1.6 system
operator's access.

A direct space grant (route `grants`) may carry `space_incarnation`, the
space's creation time as the caller read it. The grant is then refused with 403
`control_authority`, and nothing is written, when the space was retired and
recreated under the same ID meanwhile. With or without it, a new grant requires
an active user recipient, or an active agent of the selected tenant whose owner
is the caller, unless the caller is a current operator: an operator may bind a
grant to another member's agent this way (#2294, #2779). Removing an existing
grant stays possible after its recipient became inactive. The native system
route `POST /api/auth17/native/grants` refuses an inactive user, agent or group
recipient the same way.

Two other operator requests (route `reductions`) accept an optional
precondition taken from what the operator saw (#2301). Without it they behave
as before.

- `space_project_rebind` may carry `space_incarnation`. The space's creation
  time must then match, in the same transaction as `expected_binding_id`, so
  that attaching a space that had no project never lands on a space retired and
  recreated under the same ID. A mismatch is refused with 403
  `control_authority` and nothing is written.
- `grant_remove` with `grant_kind` `resource` may carry `expected`:
  `{recipient_kind, recipient_id, resource_kind, resource_id, actions}`, as the
  grant was read. The grant is removed only if the active grant with that ID
  still has exactly these values; otherwise 403 `control_authority`. Without
  `expected`, the server removes the grant's current values. A grant removed and
  granted again reuses its ID, so this refuses removing a replacement at another
  level or for another recipient. It cannot tell apart a replacement with the
  same recipient, resource and level, which the removal then revokes.

## What an operator changes without a grant (#2196)

The same current operator changes three operational settings of a common space
of its selected tenant, still without any grant on it. Guillaume fixed this list
on 2026-11-10; nothing else is reachable this way:

| Setting | Allowed values | Effect |
| --- | --- | --- |
| `mid_file_threshold_bytes` | an integer from 1 to 2^53-1, or `null` for the instance default | MID compaction target per bank file, used by the next compaction |
| `mid_archive_enabled` | `false`, or `null` for the instance policy | `false` stops new MID-to-LONG archive projections; retained captures stay pending. `true` is refused: a space can only opt out of the instance policy |
| `automatic_consolidation` | `"stop"` | writes the space's override `0` (#3721): no new automatic consolidation or follow-up compaction. A run in progress may leave work for the existing manual recovery, as when a manager saves `0` |

Submit `POST /api/auth17/browser/access/actions` with route `space-settings`
and request `{space_id, space_created_at, expected, changes}`. `changes` holds
the settings to change, either MID settings or the automatic stop, not both;
`expected` holds, for the same keys, the values the operator saw in
`GET /api/auth17/browser/operations` (for the stop: `{override}`, the space's
own value or `null` when it inherits, so that a delayed stop never overrides a
setting a manager changed since). `space_created_at` is the space's creation time from the same
read. The route needs a step-up, like the operator's other rights changes.

The change is refused, and nothing is written:

- `403 control_authority` for an ordinary member, an operator whose sign-in is
  pending or whose standard-profile evidence is no longer current, a revoked
  operator, a space of another tenant or one that does not exist, and a personal
  space. An agent has no browser session and is refused before any route;
- `503 control_conflict` when a value no longer matches `expected`, the space
  was recreated under the same ID, is retiring or bound to Mesh (whose spaces
  ignore these MID overrides), or the space's current override is not the one
  named (changed since);
- `400 control_input` for any other key or value, including `true` for the
  archive, enabling or retuning automatic consolidation, a value equal to the
  one seen (a stop of a space already at `0`), or MID settings and the stop in
  one request.

An accepted change, its audit event (`space_mid_policy_set` or
`automatic_policy_stop`, naming the operator, the space and the time) and its
command receipt commit in one store transaction. Retrying the same
`parent_request_id` with the same request returns the first result without
applying it again; reusing it with a different request is refused. The new
values are in the space row and in the operations read; the audit event carries
no values, since the store's audit detail is a closed list this change does not
extend. The change reads no object, creates no grant and leaves the operator
without `read`, `write` or `manage` on the space. Enabling or retuning automatic
consolidation stays with a user holding `manage`, `read` and `write`; the
deployment, not that user, runs automatic consolidation. Rules, description,
ontology, LONG connection, publication policy, bindings, grants, retirement,
maintenance pauses and operations (relaunch, cancel, reindex) are not part of
this list.

A backup records the source's MID settings; restoring it into an existing empty
target still requires the target's settings to match, so a change made there
before the restore makes it refuse with `backup_restore_target`.

### The Memory Operations screen (#2195)

Memory Operations (`#/operator/memory`, Platform Ops) is the Portal screen over the
two routes above, and the only place where an operator manages projects (Guillaume,
2026-11-10; Users & Groups no longer has a Projects and rights tab, and its former
address opens this screen). It lists every space of the selected tenant by project, then the
spaces in no project (personal spaces included). Each row shows the failures recorded
over the selected 24 hours, 7 days or 30 days and the current incident count. Missing
measurements use a dash. The last known positive incident count is labelled when stale. A space opens a drawer:

- **Operations**: failed of total per kind (consolidation, compaction, ingestion), the
  last failure's time and its closed category code. A partial result counts in the
  total, not in the failures. No error text, note, file or link.
- **Access**: the space's project, with **Attach to a project…** or **Change project…**
  (choose, then confirm; `space_project_rebind`), then its direct grants (person, group
  or agent), **Grant access…** (recipient, level, audit purpose) and **Remove…**.
- **Settings**: the three settings of the table above.

Removing an access, changing a space's project, turning the archive off or back to the
instance policy and stopping automatic consolidation are confirmed in an alert dialog
(the question, the consequence, Cancel, then the action). Each dialog sends what it showed
when it opened. A stale setting is refused with `control_conflict`; a stale rebind or
removal is refused with `control_authority`. The confirmation closes with the refusal
in the drawer, and opening the action again uses the current state. A refused form stays
open and keeps its values.

A project row opens a project drawer: the access the project gives (every space in it
gives it too), **Grant access…** and **Remove…** there, and the spaces in the project.
**Create project…** above the list creates one (operator only; as above, creating a
project gives its creator no right on it or on its spaces). These use the routes the former tab used: `projects`, `grants` with a
project resource, `grant_remove`.

A personal space shows its operations only: nothing to grant, remove, attach or change, and no
way to its page. **Open space page** leads to a common space's own page, where the
ordinary space rights apply. Every change goes through the same access action path,
step-up confirmation and unconfirmed-request tracking as Users & Groups.

## Operator settings, diagnostics and legacy credential controls (#1618)

The one browser session carries the deployment-operator capability only while
the user holds a current deployment grant (see the sign-in contract). It then
opens the Audit and Configuration screens from the Portal navigation and runs
exactly three tools, each re-checked against the current Root on every call:

| Control | Tool | Behaviour |
| --- | --- | --- |
| Configuration | `admin_configuration` | Effective settings; presence-only secrets. A draft is an inert `.env` preview: nothing is applied or restarted. |
| Audit | `admin_audit_recent` | The volatile in-process audit ring since the last restart. |
| Deep readiness | `inference_self_test` | The bounded inference readiness check. No Portal control calls it today. |

A session without that capability receives `access_denied` (a tool result, not a
prompt for a token or another sign-in) and no handler effect happens. Removing
the grant applies to the next call with the same cookie. Agents and MCP callers
are unchanged: these tools still answer `auth17_operator_unqualified` to them.

**Compatibility boundaries.** Nothing below is a gap to be filled by a token or a
second login:

- **Token administration** (`admin_create_token`, `admin_list_tokens`,
  `admin_update_token`, `admin_bulk_update_tokens`, `admin_revoke_token`,
  `admin_delete_token`, `admin_purge_tokens`, `token_create`,
  `space_invite_token`) is not available to a session, and cannot work on a v3
  registry for any caller: the legacy token store refuses to read or write it.
  Its supported equivalent is this screen: users, agents, credentials, groups,
  projects and grants. The Space Settings "Access" card opens **Users & Groups**
  for an operator and **Account** otherwise. Managing an agent credential is an
  explicit action there, never a prerequisite to use the Portal. The legacy token
  screens (`#/access`, `#/identity/tokens`) were removed (#1740) and no Portal link
  targets them (#1874). `#/spaces/<id>/access` opens the space's **Access** section.
  On an ordinary space, a signed-in account can inspect and manage direct
  grants to its own active agents up to its current space rights. Space
  managers can also search for other active users and groups in the selected
  tenant and manage their grants. The section shows direct, inherited and
  effective rights separately. Revoking a direct grant can leave project or
  group access in effect. Changes require recent identity confirmation and
  check the current session, grant and delegation ceiling in the authority
  transaction. Group reductions retain the full resource exposure check.
  **Add space access** has a single Recipient box. Focused and empty, it lists
  the caller's agents that have no direct grant; typing filters them and, for a
  space manager only, also searches the tenant's users and groups (two
  characters at least, 20 matches). Each result shows its type ("Your agent",
  "User", "Group") and is chosen with its "Select" button; an identifier appears
  only to tell apart two results with the same name and type. The only other control is the privilege, whose
  default follows the type picked.
  When the caller adds one of its own agents, the privilege defaults to the
  caller's own level on the space, labelled "Same as my account (<level>)";
  lower levels stay selectable, and users and groups still default to Read.
  The grant is a snapshot at that level, not a live link: an owned agent's
  effective rights are always its grants intersected with its owner's, so a
  later reduction of the owner's rights also lowers the agent, while a later
  increase does not raise it. When more than one of the caller's active agents
  has no direct grant, **Add all my agents** grants one chosen level to each of
  them. It sends one ordinary `space.access-grant` request per agent, in turn,
  each with its own request ID, and stops at the first refusal, conflict,
  identity confirmation or unknown outcome. It is not atomic: it then
  refreshes the section and reports how many agents were added ("1 of 3
  agents added") and why it stopped; the remaining agents can be added again
  once the cause is resolved.
  Personal spaces show their privacy notice and the planned selective MID
  publication. Their owner's agents remain managed through **Account → Agents**.
  The stored `space_info.kind` determines which view appears. Unknown kinds
  show a neutral announcement. Agent sessions see sign-in guidance on ordinary
  spaces. Access is omitted in local mode.
- **Automatic consolidation threshold** (`space_auto_consolidation`) uses the
  same Google/OIDC or local session and current per-space manage/read/write
  rights. Saving writes the space's own setting, which names no user; no
  browser cookie or agent credential becomes the worker identity. The
  deployment runs automatic consolidation under the instance policy (#3721):
  every space without its own setting inherits `AUTO_CONSOLIDATION_THRESHOLD`,
  with no consent and no run quota. Settings and the existing Configuration
  space panel expose actual execution and its durable result; `0` stops new
  work. The producer checks the relational authority every polling pass and
  only reads object storage for active, local spaces whose effective threshold
  is above 0, or to observe an already retained uncertain automatic-control
  attempt. A disabled space costs nothing; a space below its threshold costs
  one key-only listing of its SHORT prefix per pass and no object read. At
  most four automatic jobs this producer admitted are
  counted at a time (a fixed bound on this line); after a Core restart, jobs queued before it are not
  counted, so the first passes can admit up to one bound more. Passes
  never overlap: the next one starts 30 seconds after the previous ends. A disabled policy does not authorize settlement or resubmission:
  unresolved audit holds remain blocking until operator settlement. The
  producer waits 30 seconds between passes; a change is discovered on the next
  pass. Candidate selection never replaces fresh policy, incarnation or Mesh
  checks at admission and at every effect. Automatic effect allocation scales
  with the actual note packet and compaction inventory, as a planning preview
  that never refuses a run. Unsupported routes and a policy that no longer admits the space
  remain visibly unavailable/blocked.
  See [maintenance](PORTAL_MAINTENANCE.md) for pending recovery and rollback.
- **Manual LONG binding** (`long_connect`, `long_disconnect`) is excluded from the
  human Portal journey, and no Portal control calls them. A custom Graph binding
  (which takes a Graph credential) and a manual disconnect are not delivered, and
  the absence of either is not a claim that automatic binding provides them.
  Integrated LONG binding and ingestion through the same session (first use of
  a space without a binding, no user-entered Graph token, no second login) is
  delivered separately by #1613; see [Portal LONG](PORTAL_LONG.md).
  Agents and sessions still receive `auth17_operator_unqualified` /
  `auth17_session_unavailable` for these two tools.

**Rollback.** Nothing is persisted or migrated by this change: it is reverted by
reverting the release. No journal tag, registry shape or setting is introduced.

## Credentials and retries

When issuing an agent API token, you can add a single-line description of up
to 256 characters to identify its use. The description appears beside the token
in the Portal and in its details. The browser `credentials` and
`self.credentials` actions and native `POST /api/auth17/native/credentials`
accept optional `description`. The scoped browser inventory returns it as
text or `null`. A token rotation carries the description forward.

In Account, choose 1, 7, 30, 90 or 365 days for a new API token, or enter a
custom whole number from 1 to 365. The server sets the expiry from the issuance
time. The `self.credentials` route accepts `expires_in_days` in place of
`expires` for an agent owned by the current user. Operator issuance keeps its
absolute expiry field and seven-day limit. The historical ledger form also
includes its resource ceiling and capability scopes. An empty ledger ceiling
grants no memory access.
Credential text is returned once, held in the active handoff and cleared on
acknowledgement, dismissal, hiding or session teardown. It is never stored in
localStorage/sessionStorage. Other session switches are disabled during active
issuance/handoff. Sign out stays available, including inside the handoff dialog,
and immediately clears its private child state. If an issuance already entered
the durable lane, logout does not cancel it or re-emit a lost secret. To replace a credential,
issue its replacement, verify the client and then revoke the previous credential; this is not an atomic rotation.

An unconfirmed or pending request keeps its prepared identity for an explicit
same-request retry, without locking logout or other session switches. A definitive
400/403 releases local retry state and refreshes the inventory before the user
submits a corrected request. Refusing an attempt or signing out never cancels
earlier admitted durable work; inspect current state before issuing another.
Transient reads, runtime-state failures and post-admission projection failures
are 503/unconfirmed, never definitive input refusals. An inventory refresh error
preserves an already-delivered secret; actual session loss clears it. Rotation
keeps the unconfirmed parent ID across the remount, without retaining its old
cookie-bound payload. After inspecting current state, the user may explicitly
acknowledge the risk and abandon local tracking. This cancels no durable work and
recovers no secret. The UI does not automatically repeat a mutation or silently
allocate a new request. The client generates the request's `parent_request_id`
once and reuses it on retry; the server answers a retry from its command receipt
and refuses a reused ID with a different payload. An already-issued token
whose plaintext delivery was lost is not re-emitted; inspect/revoke the retained
credential before explicitly issuing another.

## Browser API and delivery

All browser routes enforce exact paths, TLS, current secure-cookie authority
and bounded bodies. Query parameters are accepted on documented read routes.
Control and personal-read requests
authenticate the cookie and header CSRF before buffering/decoding their bodies. Mutations and
personal-content POST reads require same-origin and `X-Hivemind-CSRF`.

- `GET /api/auth17/browser/access`: a positive-list, current-scope inventory.
- `GET /api/auth17/browser/operations`: the operator's content-free read of the
  selected tenant's spaces, projects, accesses, settings and operation counters
  (see [What an operator sees without a grant](#what-an-operator-sees-without-a-grant-2194)).
- `GET /api/auth17/browser/access/agent-space`: use `agent`, `space` and `limit`
  to read current SHORT notes for an owned agent in a readable space. A zero
  limit returns the matching count, plus `owner` for a personal space only. Otherwise, use `next_offset`
  as `offset` to read the next response-sized page. Notes can change between pages.
- `POST /api/auth17/browser/access/space`: read one ordinary space's access
  with `space_id` and the current `session_id`. The answer includes
  `own_level`, the caller's own effective level on the space (the highest of
  `levels`). With an additional `query`, a
  space manager can search for eligible active users and groups in the selected
  tenant. The read uses same-origin and `X-Hivemind-CSRF`.
- `POST /api/auth17/browser/access/actions`: submit
  `{parent_request_id, route, request}` with a client-generated UUID, retaining
  it for an explicit retry of the same request. The `space.access-grant` route
  compares the current browser session, space incarnation, agent revision
  where applicable and observed direct level before writing the requested
  level. A null requested level revokes the direct grant.
- `POST /api/auth17/browser/personal-space/content`: read `short` or `mid`
  through the fixed personal binding, without a caller-supplied space ID. An
  optional `cursor` continues the previous bounded content page; `next_cursor`
  is null at the end.

Results exclude credential hashes, cookie/CSRF hashes, secret references and
private control provenance. Responses use `no-store`. The compiled shell has a
768 KiB exact-path response budget; ordinary API budgets remain unchanged.
See [Portal delivery](PORTAL_BUILD.md) for the pinned package, fonts, CSP,
single-bundle rebuild and rollback contract. A legacy-shell reload does not
undo committed identity changes or make older runtime binaries journal-compatible.

## Persistent session lifecycle (#1660)

[Portal sessions](AUTH17_SESSIONS.md) specifies activity renewal, immutable caps,
self/operator revoke-all, same-user text drafts and restart/rollback. Renewal
keeps each operation ticket’s original session binding and deadline; it creates
no agent, SHORT authoring capability, independent operator login or wider right.

## Human CLI sessions (#1678)

The Python CLI reuses these HTTP routes and current native rights through a
separate browser-authenticated user session. See [CLI user sessions](CLI_USER_SESSIONS.md)
for the bounded one-use handoff, private origin-bound storage, explicit MCP-key
separation, prepared native actions and streamed complete archives. No identity
journal format or operator policy is added.
