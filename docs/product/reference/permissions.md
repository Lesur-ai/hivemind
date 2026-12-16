# Permissions

What each access level allows on a space, what the deployment operator role
allows, and how the rights of agents and connected clients are bounded in
Hivemind 1.7.

Hivemind keeps two kinds of rights apart:

- **Rights on a space**: Read, Read + write or Manage, granted per space or
  per project to people, agents and groups.
- **The deployment operator role**: administration of the deployment itself,
  which gives a person no right on the content of a space.

Nothing is granted by signing in or by connecting a client. Every call is
checked against the caller's current rights when it runs, so a removed grant
refuses the calls that follow. Work admitted before the removal can still
finish: removal denies new work first, then waits for admitted work to drain,
and the Portal shows when it is pending.

## Space access levels

The Portal grants one of three levels on a space. Manage includes Read + write,
which includes Read.

| Level | What it allows | Tool name in the specification |
| --- | --- | --- |
| **Read** | Read the space: its notes, its memory bank, its rules and `long` results. | `read` |
| **Read + write** | Also write notes, update the space description, consolidate one's own notes into the memory bank, send the bank to `long` memory and ingest documents. | `write` |
| **Manage** | Also administer the space: replace its rules, consolidate every agent's notes, set automatic consolidation, choose the `long` ontology while its corpus is empty, approve publications into the space and handle its backups. A person with Manage can share the access they hold with other people and agents. | `manage` |

A level says what a caller may do, not which path is open to it. Some actions
are open only to a person signed in to the Portal: setting automatic
consolidation, handling backups, deleting a space. An agent holding the same
level receives an error code for them; [MCP tools](tools.md) lists each case.

The [MCP tools](tools.md) page gives the level each tool needs. The
[Concepts](../concepts/index.md#space-access-levels) page explains how to
choose a level for an agent.

Manage on a space never grants deployment administration, provider
configuration or the creation of standalone agents.

### Who can hold a level

| Recipient | How it gets access |
| --- | --- |
| A person | A direct grant on the space, a grant on the space's project, or membership of a group that holds one. |
| An agent linked to a person | Its own grants, limited to what its owner can currently do: the agent never exceeds its owner's rights. |
| A standalone agent | Its own grants only. An operator creates it. |
| A group | Grants on spaces or projects, inherited by its members. Agents do not inherit the deployment operator role through a group. |

Some rules apply to every recipient:

- **Creating a space** in the Portal is for a deployment operator or a
  manager of the tenant, and gives the person who creates it Manage on it. A
  tenant member who is not a manager cannot create a shared space in the
  Portal. An agent may create a space only when it already holds Manage on a
  space or a project.
- **A project grant** reaches every space bound to the project. Removing a
  direct grant on a space does not remove access that a project grant still
  gives.
- **Delegation** stays within what the delegating person currently holds.
  Sharing access never widens the sharer's own rights.
- New grants require an active recipient, in the Portal (including when an
  operator creates the grant) and through the native system API. A person may
  grant access to their
  own agents; a deployment operator may also grant access to another person's
  active agent or a standalone agent. Existing grants to users or agents can
  be removed even after their recipient becomes inactive.

### Personal spaces

A personal space belongs to one person. Hivemind refuses it to anyone other
than its owner and the owner's own agents, and an agent reaches it only when
the owner selects it explicitly. It is not hidden from someone who controls
the deployment's storage and secrets. A deployment operator can also add or
reset local sign-in on the owner's account and sign in as the owner, without
the owner's confirmation or notification; see
[Manage local sign-in for an existing user](../administer/identity-access.md#manage-local-sign-in-for-an-existing-user).

Hivemind does not track where the text of a note comes from. An agent allowed
to read a personal space and to write in a shared space can read content in
the first and write it into the second with an ordinary `short_note`;
Hivemind checks only that the agent may write in the shared space, and asks
no one.

The owner's confirmation belongs to the **publication** workflow only. A
publication reaches a shared space only after the owner has confirmed its
exact content, signed in to the Portal. Ordinary notes never go through that
confirmation.

To limit what an agent can carry between spaces, give the personal space only
to agents the owner trusts with it, give each agent only the shared spaces it
needs, and tell the agent what may be shared. The end-user guide explains this
for the owner in [Your personal space](../use/personal-space.md).

## Deployment operator

A deployment operator administers the deployment. The first operator is
assigned during first-time setup; later ones are granted the role by an
operator under **Users & Groups → Users**. The role applies across the
deployment and takes effect after the person signs in again.

An operator can:

- manage users, agents, credentials, groups, tenants and projects, and bind
  spaces to projects;
- set up Claude Auto-connect for a tenant they belong to (sign-in
  connections themselves are declared in a server file, see
  [OIDC sign-in](../install/oidc.md));
- open the Configuration and Audit screens, and review memory operations
  across the tenant in **Memory Operations**;
- change three operational settings of a common space without any grant on
  it: the memory bank compaction threshold, opting the space out of archiving
  into `long` memory, and stopping its automatic consolidation.

An operator holds **no right on space content by default**. Reading notes,
the memory bank, `long` memory or the rules of a space still needs a grant,
as for anyone else. An operator who needs that access grants it to
themselves through the ordinary path, and the grant is audited. Creating a
space gives the operator Manage on it, as for any creator; creating a project
gives no right on it.

These rules describe a person who holds the operator role. A deployment
upgraded from 1.6 can also have **system operator agents**, created from 1.6
`admin` tokens that had no email. Such an agent keeps the access its token
had in 1.6, which includes the content of every common space; see
[Tokens imported from 1.6](#tokens-imported-from-16).

Identity, access and Mesh changes also need a recent identity confirmation
(**step-up**) in the same browser session. It confirms the person; it never
widens their rights.

The tools specification calls the deployment-wide level `admin`. On a 1.7
deployment that level belongs to the operator role, and the 1.6 token
administration tools are refused for every caller.

## Agent credentials

An agent credential carries the identity of one agent. Its effective rights
are the agent's current grants, limited by its owner's rights for a linked
agent. A credential has a finite expiry chosen when it is issued.

A few tools cannot run with agent credentials and answer with
a stable error code instead of running; [MCP tools](tools.md) lists them.

### Tokens imported from 1.6

Tokens imported from 1.6 keep working as agent credentials:

- a token with an email becomes an agent owned by a pending user, with the
  same per-space rights, and the user receives matching grants;
- a token without an email becomes a standalone system agent;
- an `admin` token becomes an operator grant, in one of the two forms below.

| | `admin` token with an email | `admin` token without an email |
| --- | --- | --- |
| What it becomes | An agent owned by a pending user. | A standalone system agent: the **system operator agent**. |
| Who holds the operator role | The user, once they have signed in. The agent does not hold it. | The agent itself. |
| Common spaces that existed at import | Manage, as one grant per space for the user and one for the agent. | Read, Read + write and Manage on every common space of its tenant. |
| Common spaces created later | No access until someone grants it. | The same access, as soon as the space exists. |
| Personal spaces | Only its owner's, under the rule for [personal spaces](#personal-spaces). | None. |
| How the access is recorded | As grants on each space, which can be changed or removed one by one. | By the agent's operator grant alone. No grant on a space carries it, so it cannot be reduced space by space. |

A system operator agent keeps this access for as long as it is active and
its operator grant stands. Only the import creates such agents: no other
agent can be given this access afterwards.

A 1.6 token created without an expiry keeps working until it is revoked.
After an upgrade, review the imported credentials, starting with the system
operator agents. The import report lists them under `imported_operators`
(see [Upgrade](../operate/upgrade.md#upgrade-from-16-to-17)). A deployment
operator acts on each of them under
**Users & Groups → Agents and credentials**:

- **To end its access**, suspend the agent (**Suspend agent…**). Suspension
  also stops work the agent queued before, such as a consolidation it
  requested. Revoking its credential (**Revoke credential…**) only refuses
  new requests made with that credential: work already queued still runs.
  Hivemind refuses to suspend the last active operator of the deployment: a
  person who holds the operator role must have signed in first.
- **To replace its secret**, issue a new credential for the agent
  (**Issue credential**), move the client to it, then revoke the imported
  one. The new credential has an expiry. The agent keeps the same rights.
- **To narrow what a client can do**, create a standalone agent that holds
  only the grants the client needs, move the client to it, then suspend the
  imported agent.

The steps are in
[Change, rotate or remove an agent](../administer/identity-access.md#change-rotate-or-remove-an-agent).

## MCP clients connected with OAuth

A person can connect an MCP client such as Claude Code or Codex by signing in
and approving the connection. Consent selects or creates an agent linked to
that person. The client receives:

| Scope | Grants |
| --- | --- |
| `hivemind:read` | Read |
| `hivemind:write` | Read and Read + write |

OAuth never grants Manage or the operator role. Access is the smallest of the
requested scopes, the scopes allowed to the client, and the person's and the
agent's current grants. Signing in or registering a client grants no space by
itself.

## Claude Auto-connect

With Claude Auto-connect, a Claude Team or Enterprise organization connects
its members through Claude's managed authorization, which the operator trusts
for one tenant. Which members are eligible, and how to set it up, is in
[Connect a Claude organization](../connect/claude-organization.md#4-check-who-is-admitted).
Each eligible member gets a dedicated agent in the selected tenant, which uses the member's current Read
and Read + write rights in that tenant, bounded by the Claude scope. Changes
to user, group or project grants apply on the next request. Manage and the
operator role are outside the Claude scopes.

A connection with the write scope can also create a space; the member then
holds Read + write on it. Access tokens last at most 15 minutes and Claude
renews them. Removing the member from the tenant, suspending them, disabling
the tenant's Claude trust or revoking a token blocks access.

Claude Auto-connect is a 1.7 capability.

## Local mode without authentication

With authentication off, Hivemind accepts calls from the local machine only
and asks for no credential. Every local program shares the same access to the
common spaces available in local mode; personal and Mesh spaces stay sealed. The agent name a client
sends is a label it chooses, not a verified identity. Use local mode only for
one person's own computer; see
[Local mode](https://github.com/Lesur-ai/hivemind/blob/main/docs/LOCAL_MODE.md).

## Canonical sources

| Contract | Source |
| --- | --- |
| Permission each tool needs, as enforced | [MCP tools specification](https://github.com/Lesur-ai/hivemind/blob/main/docs/MCP_TOOLS_SPEC.md) |
| Tools listed to each level | [MCP exposure inventory](https://github.com/Lesur-ai/hivemind/blob/main/docs/TOOL_EXPOSURE.md) |
| Portal screens, operator rights, grants and delegation | [Portal identity and access](https://github.com/Lesur-ai/hivemind/blob/main/docs/AUTH17_PORTAL_ACCESS.md) |
| OAuth scopes, consent and Claude Auto-connect | [Native OAuth for MCP](https://github.com/Lesur-ai/hivemind/blob/main/docs/AUTH17_OAUTH_MCP.md) |
| Import of 1.6 tokens | [Upgrade from 1.6](https://github.com/Lesur-ai/hivemind/blob/main/docs/UPGRADE_1_6_TO_1_7.md) |
| Identity release scope and limits | [Identity and access in 1.7.0](https://github.com/Lesur-ai/hivemind/blob/main/docs/AUTH17_RELEASE_GUIDE.md) |
