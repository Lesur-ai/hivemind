# MCP tools

Every MCP tool Hivemind 1.7 registers, grouped by memory horizon and purpose,
with the access each one needs. Parameters, return shapes and error codes live
in the [MCP tools specification](https://github.com/Lesur-ai/hivemind/blob/main/docs/MCP_TOOLS_SPEC.md);
this page does not repeat them.

## How to read this page

Hivemind 1.7 registers 84 tools under their own names and 13 shorter
compatibility aliases, 97 names in all. The generated
[exposure inventory](https://github.com/Lesur-ai/hivemind/blob/main/docs/TOOL_EXPOSURE.md)
is the exact list for the release; this page follows it.

The **Access** column names the level a caller needs on the space the tool
acts on, as the Portal shows it:

| Access | Meaning |
| --- | --- |
| Any | Any authenticated caller; no space right is checked. |
| Read | **Read** on the space. |
| Write | **Read + write** on the space. |
| Manage | **Manage** on the space. |
| Operator | A deployment operator: a person signed in to the Portal with the operator role, or the system operator agent imported from 1.6. |

The system operator agent imported from 1.6 also passes the Read, Write and
Manage levels on every common space of its tenant, without a grant on the
space; see [Tokens imported from 1.6](permissions.md#tokens-imported-from-16).

The levels are explained in [Permissions](permissions.md). Every call is
checked against the caller's current rights when it runs: a tool that appears
in a client's list grants nothing by itself, and a tool missing from the list
is still refused or allowed by the same check.

**Discovery versus registration.** A client's tool list shows only the tools
meant for daily agent work at that agent's level. The other tools stay
registered and can be called by exact name, subject to the same checks.

**Agent credentials.** Some tools cannot run with an agent
credential issued by a 1.7 deployment, including credentials imported from
1.6. They answer with a stable error code instead of running. The tables mark
them *Not for agents* and give the code; where a person can do the same from
the Portal, the row says so.

**Deployment readiness.** For agents and Portal sessions, the tools that write
the memory bank (`space_update`, `space_update_rules`, `mid_write`,
`mid_delete`, `mid_consolidate`) need the bank storage check that Core runs at
startup to have passed; otherwise they answer `auth17_commit_unqualified`.
Agent calls to the `long` write tools need Core's native bridge to the embedded
`long` runtime; otherwise they answer `auth17_remote_unqualified`.

## Service and identity

| Tool | Access | Purpose |
| --- | --- | --- |
| `system_about` | Any | Service version, capabilities and the tools visible to the caller. |
| `system_health` | Any | Service and dependency health. |
| `system_whoami` | Read | The calling identity, its rights and its spaces. Use it to check a new connection. |

## Spaces

| Tool | Access | Purpose |
| --- | --- | --- |
| `space_list` | Read | The spaces the caller can see. |
| `space_info` | Read | One space: type, description, counts and state. |
| `space_rules` | Read | The space's consolidation rules. |
| `space_summary` | Read | Rules, memory bank and statistics in one call. |
| `space_create` | See note | Create a common space. The creator receives access to it. |
| `space_personal` | Own account | Initialize or reopen the caller's own personal space. Agents linked to a person only. |
| `space_update` | Write | Change the space's description or display name. |
| `space_update_rules` | Manage | Replace the rules. Affects future consolidation only. |
| `space_auto_consolidation` | Manage | Set or stop automatic consolidation for the space. Needs a person signed in with **Manage**, from the Portal: *not for agents* (`auth17_user_session_required`). |
| `space_export` | Read | Export the whole space as an archive. |
| `space_delete` | Manage | Delete a space. Destructive. *Not for agents* (`auth17_commit_unqualified`); a person with Manage deletes it from the Portal. |

`space_create` is available to an agent that holds **Manage** on at least one
space or project, and to a Claude Auto-connect connection that has the write
scope. Other agents are refused. People create spaces in the Portal.

## Short memory: notes

| Tool | Access | Purpose |
| --- | --- | --- |
| `short_note` | Write | Append a note: observation, decision, todo, insight, question, progress or issue. The author is the calling identity. |
| `short_read` | Read | Read recent notes, with optional filters. |
| `short_search` | Read | Search notes by text. |
| `short_trash_list` | Read | List notes that consolidation consumed and that are still restorable. |
| `short_trash_read` | Read | Read one note from the trash. |
| `short_trash_restore` | Write | Put a trashed note back. *Not for agents* (`auth17_commit_unqualified`); available from the Portal. |

`short_note` checks that the caller may write in the destination space. It
cannot tell where the text comes from. An agent that can read one space and
write in another can copy content between them, including from a personal
space. See [Permissions](permissions.md#personal-spaces).

In native authenticated mode, a note larger than 1 MiB is refused with
`short_capacity`. The number of notes waiting for consolidation never refuses a
write: consolidation works through any backlog in successive runs.

## Mid memory: the memory bank

| Tool | Access | Purpose |
| --- | --- | --- |
| `mid_read_all` | Read | Every bank file in one call. The usual start-of-session read. |
| `mid_read` | Read | One bank file. |
| `mid_list` | Read | The bank's file list. |
| `mid_consolidate` | Write | Queue consolidation of the caller's own notes into the bank. Consolidating other agents' notes needs **Manage**. |
| `journal_query` | Read | The space's consolidation history. |
| `bank_consolidation_status` | Read | The state of consolidation jobs. Check it only when asked; the job runs on its own. |
| `bank_consolidation_queues` | Read | Pending consolidation work per space. |
| `bank_stale_spaces` | Read | Spaces whose notes wait for consolidation. |

Maintenance tools, not part of an agent's daily work:

| Tool | Access | Purpose |
| --- | --- | --- |
| `mid_write` | Manage | Write a bank file directly. An operator action. |
| `mid_delete` | Manage | Delete a bank file. Destructive. |
| `bank_compact` | Manage | Compact oversized bank files. *Not for agents* (`auth17_commit_unqualified`); available from the Portal. |
| `bank_repair` | Manage | Fix bank file naming problems: invisible characters, stray prefixes, duplicates. *Not for agents* (`auth17_commit_unqualified`); available from the Portal. |
| `mid_archive_retry` | Manage | Retry a pending bank archive into long memory. *Not for agents* (`auth17_commit_unqualified`); available from the Portal. |

## Long memory: connected knowledge

| Tool | Access | Purpose |
| --- | --- | --- |
| `long_query` | Read | Search the space's long memory by meaning. |
| `long_status` | Read | Whether long memory is bound and ready for the space. |
| `long_push` | Write | Send the current bank to long memory. Binds long memory on first use. Including volatile bank files needs **Manage**. |
| `long_ingest_async` | Write | Ingest a document as a background job. Binds long memory and builds the ontology on first use. The volatile-file option needs **Manage**. |
| `long_ingest_status` | Read | The state of one ingestion job. |
| `long_ingest_list` | Read | Ingestion jobs of the space. |
| `long_ingest_cancel` | Write | Cancel one's own ingestion job. Cancelling another caller's job needs **Manage**. |
| `long_pending_list` | Read | Bank captures waiting for long memory. |
| `long_document_list` | Read | Documents in the space's long memory. |
| `long_document_get` | Read | One document's record. |
| `long_ingest` | Write | Ingest a document in the same call. *Not for agents* (`auth17_remote_unqualified`): agents use `long_ingest_async`. |
| `ontology_list` | Read | Available ontologies. |
| `ontology_get` | Read | One ontology, or the one a space applies. |
| `ontology_validate` | Read | Check an ontology definition. |
| `long_ontology_set` | Manage | Choose the ontology while the space's long memory is still empty. The first choice for the bank archive also needs a person signed in to the Portal: agents receive `auth17_user_session_required`. |
| `long_reindex` | Manage | Rebuild the space's long-memory index. |
| `long_archive_reindex` | Manage | Rebuild the index of archived bank captures. |
| `long_connect` | — | Manual binding to long memory. Not used on a 1.7 deployment: refused to agents (`auth17_operator_unqualified`) and to Portal sessions. |
| `long_disconnect` | — | Remove a manual binding. Refused to agents (`auth17_operator_unqualified`) and to Portal sessions. |

Long memory is derived knowledge for discovery; see [Concepts](../concepts/index.md#the-three-horizons).

## Publication from a personal space

These tools move selected content from a person's personal space into a
shared space. The person confirms the exact content in the Portal before it is
submitted; no tool confirms in their place. Unless the destination allows
direct publication, a manager of the destination then approves it. This
confirmation belongs to the publication workflow only: it does not stop an
agent from copying content with `short_note` (see the note under
[Short memory](#short-memory-notes)).

Access depends on the side of the publication, not on one space level:

- **Source side**: an agent linked to the person who owns the personal space.
  `publication_draft`, `publication_revise`, `publication_submit` and
  `publication_cancel` need **Read + write** on that personal space;
  `publication_get` and `publication_list` need **Read**. A connection limited
  to reading neither sees nor runs the four that change a publication.
  Standalone agents are refused.
- **Destination side**: **Manage** on the destination space, in the same
  tenant.

| Tool | Who may call it | Purpose |
| --- | --- | --- |
| `publication_draft` | Source | Start a publication from selected notes, bank passages or documents of the personal space. |
| `publication_revise` | Source | Change a publication before it is applied. Every confirmation and approval is invalidated. |
| `publication_submit` | Source | Submit a confirmed publication. The destination's policy must admit the person or one of their groups as a proposer. In direct mode, the submitting agent also needs **Read + write** on the destination, and the publication is applied at once. |
| `publication_cancel` | Source | Withdraw a publication before it is applied. |
| `publication_get` | Source or destination | One publication: the source view for its owner's agent, the submitted snapshot for a destination manager (`role` `target`). |
| `publication_list` | Source or destination | The person's own publications, or the submitted ones of a destination the caller manages. |
| `publication_review` | Destination | Approve or reject the submitted snapshot. The agent that drafted or submitted it cannot approve it. Approval applies it at once. |
| `publication_apply` | Source or destination | Resume an interrupted application. Recovery after a failure needs **Manage** on the destination. |
| `publication_policy_get` | Destination | Read the destination's approval mode and admitted proposers. |
| `publication_policy_set` | Destination | Set the approval mode (`approval` or `direct`) and the admitted proposers. |

On a 1.7 deployment, applying a publication that contains a document is
refused (`publication_long_unavailable`), and the destination must be a space
of the same deployment, not a Mesh space.

## Backups

| Tool | Access | Purpose |
| --- | --- | --- |
| `backup_list` | Read | Backups of a space. |
| `backup_download` | Read | Download a backup archive. |
| `backup_create` | Write | Create a backup. *Not for agents* (`auth17_commit_unqualified`); available from the Portal. |
| `backup_restore` | Manage | Restore a backup. Destructive. *Not for agents* (`auth17_commit_unqualified`); available from the Portal. |
| `backup_delete` | Manage | Delete a backup. Destructive. *Not for agents* (`auth17_commit_unqualified`); available from the Portal. |

People create, restore and delete backups from the Portal; see
[Back up and restore](../operate/backup-restore.md).

## Activity

The Portal uses these read tools for its activity views.

| Tool | Access | Purpose |
| --- | --- | --- |
| `space_activity_summary` | Read | Activity counts for spaces. |
| `space_activity_operations` | Read | Memory operations over time. |
| `space_hourly_summaries` | Read | Hourly summaries, when the operator enables them. |
| `space_hourly_sources` | Read | The notes behind one hourly summary. |

## Deployment operator

| Tool | Access | Purpose |
| --- | --- | --- |
| `admin_configuration` | Operator | Effective settings, secrets shown as present or absent only. Behind **Platform Ops → Configuration**. |
| `admin_audit_recent` | Operator | Recent in-process audit events since the last restart. Behind the Audit screen. |
| `inference_self_test` | Operator | A bounded check that the chat and embedding providers answer. |
| `admin_gc_notes` | Operator | Clean up orphaned notes older than a set age, by consolidating or deleting them. Destructive; dry run unless confirmed. On a 1.7 deployment, only the system operator agent imported from 1.6 can run it; Portal sessions cannot. |

The first three run only from a deployment operator's Portal session; agents receive `auth17_operator_unqualified`.

## 1.6 token administration

These tools manage the 1.6 token registry. They are still registered, but a
1.7 deployment keeps identities in its authority store and refuses them for
every caller. Manage users, agents, credentials and grants in the Portal
instead; see [Identity and access](../administer/identity-access.md).

`admin_create_token`, `admin_list_tokens`, `admin_update_token`,
`admin_bulk_update_tokens`, `admin_revoke_token`, `admin_delete_token`,
`admin_purge_tokens`, `token_create`, `space_invite_token`.

## Compatibility aliases

Thirteen historical names call the same implementation as their canonical
name. They are registered and callable but never listed to clients. Use the
canonical name in new instructions.

| Alias | Canonical name |
| --- | --- |
| `live_note`, `live_read`, `live_search` | `short_note`, `short_read`, `short_search` |
| `bank_read`, `bank_read_all`, `bank_list`, `bank_consolidate` | `mid_read`, `mid_read_all`, `mid_list`, `mid_consolidate` |
| `bank_write`, `bank_delete` | `mid_write`, `mid_delete` |
| `graph_push`, `graph_status`, `graph_connect`, `graph_disconnect` | `long_push`, `long_status`, `long_connect`, `long_disconnect` |

The frozen mapping is in the
[tool mapping](https://github.com/Lesur-ai/hivemind/blob/main/docs/TOOL_MAPPING.md).

## What an agent sees in its tool list

An agent credential on a 1.7 deployment lists:

- `system_about`, `system_health`, `system_whoami`, `space_list`,
  `space_info`, `space_rules`, `space_summary`, `short_read`, `short_search`,
  `short_trash_list`, `short_trash_read`, `mid_list`, `mid_read`,
  `mid_read_all`, `journal_query`, `bank_consolidation_queues`,
  `bank_consolidation_status`, `bank_stale_spaces`, `long_query` and
  `long_status`;
- `short_note` and `long_push`, and `mid_consolidate` once the memory bank is
  ready;
- `space_create`, when the agent may create spaces;
- `space_personal` and the publication tools, for an agent linked to a person;
- `admin_gc_notes`, for the system operator agent imported from 1.6.

Other tools, such as `long_ingest_async` or the long-memory reads, are
called by exact name. In local mode without authentication, every local program sees the same
list; see [Permissions](permissions.md#local-mode-without-authentication).
