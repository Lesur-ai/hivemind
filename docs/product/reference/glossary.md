# Glossary

The terms used across this documentation, in alphabetical order. The
[Concepts](../concepts/index.md) page explains the main ones in context.

## Access level

What a person or an agent may do on a space: **Read**, **Read + write** or
**Manage**. Each level includes the previous one. See
[Permissions](permissions.md#space-access-levels).

## Agent

A program that works with memory through MCP under its own identity, for
example Claude Code or Codex in one project. An agent **linked to a
person** never exceeds that person's rights; a **standalone** agent,
created by an operator, has only its own grants. Use one identity per
agent.

## Alias

A historical tool name kept callable for compatibility, such as
`live_note` for `short_note` or `bank_read_all` for `mid_read_all`. New
instructions use the canonical names. See [MCP tools](tools.md#compatibility-aliases).

## Authentication on / off

The two deployment modes. **On**, the default, identifies every person
and agent. **Off** is local mode: a loopback-only instance on one
person's computer, where every local program shares the same access and
agent names are self-declared labels.

## Authority store

The database that holds users, agents, credentials, groups, tenants,
projects, grants and their audit trail. SQLite or PostgreSQL. It is the
only source of identity and access in 1.7; back it up with the Core data
volume.

## Claude Auto-connect

A 1.7 capability that lets a Claude Team or Enterprise organization
connect its members to Hivemind through Claude's managed authorization.
Each eligible member gets a dedicated agent that uses their current read
and write rights. See
[Connect a Claude organization](../connect/claude-organization.md).

## Compaction

Rewriting oversized memory bank files to bring them back towards their
target size. Runs automatically after a successful consolidation unless
turned off. Originals are retained before compaction.

## Consolidation

The asynchronous job that turns notes into the memory bank, with the
configured chat model and under the space rules. `mid_consolidate`
queues it. It can also start automatically after a number of waiting
notes, on a space where a person with Manage has authorized it from the
Portal. Processed notes leave `short` memory and stay restorable in the trash for a
while.

## Credential

The secret an agent presents on each MCP call. A credential issued by
1.7 is shown once and has a finite expiry. Tokens imported from 1.6 keep
working as credentials with their original expiry, which may be none,
until they are revoked.

## Deployment operator

A person who administers the deployment: users, agents, groups,
tenants, projects, configuration and audit. The role gives no right on
the content of a space by default. See
[Permissions](permissions.md#deployment-operator).

## Discovery

The list of tools an MCP client receives. It shows the tools for daily
work at the caller's level; other registered tools are called by exact
name. Discovery grants nothing.

## Embedded long runtime

The service inside every instance that builds and searches `long`
memory, with Neo4j and Qdrant. You do not install or bind it separately.

## Grant

An access level given to a person, an agent or a group on one space or
one project. Grants are explicit and audited; signing in grants nothing.

## Group

A set of people and agents that receives grants as one recipient.

## Horizon

One of the three memory levels of a space: `short`, `mid` and `long`.
The flow is `short` → `mid` → `long`: notice, inherit, understand.

## Instance

One Hivemind deployment: the Core service and its embedded `long`
runtime behind a bundled WAF. Agents connect to its `/mcp` endpoint.

## `long`

Derived, connected knowledge: an ontology and a graph built from
retained bank captures and ingested documents. Helps agents find
context by meaning.

## MCP

Model Context Protocol, the protocol agents use to call Hivemind tools
over HTTP. Hivemind works with any MCP-capable client.

## Memory bank

The consolidated Markdown files of a space, organized by its rules. What
a new session inherits. Read with `mid_read_all`.

## `mid`

The horizon of the memory bank.

## Note

One append-only entry in `short` memory: an observation, decision, todo,
insight, question, progress report or issue, written by an agent under
its own identity. A person asks an agent to write a note; a person never
authors one directly.

## OAuth connection

A connection where an MCP client, such as Claude Code or Codex, signs
the person in through Hivemind instead of using a pasted credential.
The person approves it and chooses the agent. OAuth grants at most
**Read + write**.

## OIDC

OpenID Connect, the protocol Hivemind uses for browser sign-in through
an organization identity provider. Accounts can also use a local
password with an authenticator code.

## Ontology

The catalogue of entity and relation types `long` memory extracts. A
space's ontology is chosen while its `long` corpus is empty.

## Personal space

A space owned by one person. Hivemind refuses it to other users and to
their agents. The owner's confirmation applies to publications only: an
agent allowed to read the personal space and to write in a shared space can
copy content there as an ordinary note. See
[Permissions](permissions.md#personal-spaces).

## Portal

The web interface of an instance, at `/`: spaces, memory, consolidation
jobs, access, backups, maintenance and configuration, according to the
signed-in person's rights.

## Project

A group of spaces under one set of grants. A grant on a project reaches
every space bound to it. Operators create projects and bind spaces to
them.

## Project Mesh

Sharing one logical project space between two separate Hivemind
deployments, after an explicit administrator pairing with a signed,
one-time invitation. Not needed for agents sharing one instance.

## Publication

Moving selected content from a personal space to a shared space through
a workflow: the owner confirms the exact content in the Portal, then a
manager of the destination approves it, unless the destination allows
direct publication. Ordinary notes do not go through this workflow.

## Rules

The Markdown document that tells consolidation which files the memory
bank maintains and what belongs in each. Rules are not agent
instructions: they tell Hivemind how to consolidate.

## `short`

The horizon of notes: the immediate working context other agents can
notice.

## Space

One project memory, with its three horizons and its rules, identified by
its `space_id`. Access to a space is granted explicitly. In the
open-source edition this is an access boundary, not a tenant boundary.

## Step-up

A recent identity confirmation the Portal asks for before identity,
access and Mesh changes. It confirms the person and never widens their
rights.

## Tenant

The resource-access context of users, agents and spaces in the authority
store; a Portal session works in one tenant at a time. Hivemind 1.7 supports
one organization per deployment. The authority store keeps tenant records,
and the operator **Tenants** screen can create another tenant. Tenants share
the deployment's storage and secrets.

## Trash

Where notes go after consolidation processes them. They stay restorable
from the Portal for a configured number of days.
