# Manage spaces

Create shared spaces, set their rules, decide who can use them, accept content
published from personal spaces, and know what deleting a space removes.

## Before you start

You need a signed-in Portal session on a Hivemind 1.7.0 instance and the role
each task names. Roles are described in
[Identity and access](identity-access.md#before-you-start); access levels are
compared in [Space access levels](../concepts/index.md#space-access-levels).

| Task | Role it requires |
| --- | --- |
| Create a shared space | Deployment operator, or manager of the tenant |
| Edit a space's rules | **Manage** on the space |
| Grant or remove access on any space of the tenant | Deployment operator, in Memory Operations |
| Grant access within your own rights | **Manage** on the space or project (delegated manager); a recipient holding operator authority needs a deployment operator |
| Give your own agent access | The agent's owner, within their own rights |
| Create a project, attach a space to it | Deployment operator |
| Review content published to a space | **Manage** on the destination space |
| Delete a space | Deployment operator **and** **Manage** on the space; personal and shared Project Mesh spaces cannot be deleted from the Portal |

Two kinds of space exist:

- A **shared space** (shown as common in the operator views) is created by an
  operator and used by the people, groups and agents granted on it.
- A **personal space** belongs to one person. It is private from other
  ordinary users. Its owner can give their own agents access to it, and can
  publish chosen content from it to a shared space. Nobody can grant anyone
  else access to it, attach it to a project or delete it from the Portal.

## Steps

### Create a space

Requires: deployment operator, or manager of the tenant you are signed in to.
An operator gives the manager role in **Platform Ops → Tenants** (see
[Identity and access](identity-access.md)).

1. Open **Spaces** and select **Create space**.
2. A deployment operator also sees **Start from**: keep **An empty space**.
   The other choices import a complete archive (see
   [Memory operations](memory-operations.md#back-up-and-restore-one-space))
   and are for operators only.
3. Enter the **Space ID** and a description. The ID is permanent: an ID that
   was ever used, including by a deleted space, is refused.
4. Under **Rules**, choose **Use instance default**, **Write custom rules**, or
   a template from the **Rules library**.
5. Optionally choose an ontology, then select **Create space**.

You receive **Manage** on the new space (with **Read** and **Write**), and can
open it at once. Nobody else has access until you grant it. If creation is
interrupted, the dialog keeps the values you sent and offers a retry only when
the server says a retry is safe. Retry with exactly the same values.

### Edit the rules

Requires: **Manage** on the space.

Rules tell the consolidation model how to organize the space's medium-term
memory.

1. Open the space, then **Settings → Consolidation rules**.
2. Select **Edit**, change the text, review the changed lines and save.

The next consolidation applies the new rules to every agent's notes. If someone
else saves at the same time, the last save wins.

### Grant or remove access

The space's **Access** tab is informative in 1.7.0: it has no control. Grants
are made from one of three places, depending on your role.

**As a deployment operator, for any person, group or agent of the tenant:**

1. Open **Memory Operations** in Platform Ops.
2. Open the space. Its drawer has three sections: **Operations**, **Access**
   and **Settings**.
3. Under **Access**, select **Grant access…**, choose the **Recipient type**
   (**User**, **Group** or **Agent**), the **Recipient**, the **Access level**
   and an audit purpose, then confirm.
4. To withdraw access, select **Remove…** on the grant and confirm in
   **Remove this access?**.

Granting yourself access is the way an operator reads a space's content. That
grant is audited and listed like any other.

**As a delegated manager who is not an operator:** open
**Account → Projects and rights**, then **Grant resource access** or a
grant's **Remove grant…**. You can only delegate access you currently hold, and
you cannot widen your own. A recipient who holds deployment operator authority
(directly, through a group or as their linked agent) must be changed by an
operator.

**For your own agent:** open **Account → Agents**, select **Manage** on the
agent, then **Add space** or the actions of a row under **Space access**.

Removing a grant denies new access at once. Work already admitted under it
must drain before the removal is complete; the data stays in the space.

### Organize spaces in projects

Requires: deployment operator.

A project groups spaces: every space in a project gives the access granted on
the project, within each recipient's own rights.

1. In **Memory Operations**, select **Create project…** and name it. The name
   must be unique in the tenant. Creating a project gives you no access to it.
2. Open a space and, under **Access**, select **Attach to a project…** (or
   **Change project…** for a space already in one), choose the project and
   confirm.
3. Open the project's row to see **Access given by this project**, grant or
   remove access on the project with **Grant access…** and **Remove…**, and
   list the spaces in it.

Personal spaces cannot be in a project. Project screens for ordinary members
and member-created projects are planned for 1.8.0.

### Accept content published from a personal space

Requires: **Manage** on the destination space.

A person can publish chosen notes and MID passages from their personal space
to a shared space. No publication reaches the destination until the person
has confirmed the exact content and destination in their own browser session.
That confirmation covers publications only: an agent with **Read** on the
personal space and **Write** on the destination can copy content there as an
ordinary note, which no one confirms (see
[Permissions](../reference/permissions.md#personal-spaces)). Then the
destination's policy decides on the publication:

- **Approval** (the default): a manager of the destination approves or
  rejects each submission.
- **Direct**: a submission is applied without review when the submitter
  currently has **Write** on the destination.

By default a destination admits no proposer. A manager sets the mode and up to
64 admitted proposers (people or groups, never agents) with the MCP tool
`publication_policy_set`; a proposer gains no read or write on the space. The
Portal has no page for this policy in 1.7.0. See the
[MCP tool reference](../reference/tools.md).

To review submissions:

1. Open `https://hivemind.example.org/publications` in the same browser where
   you are signed in to the Portal. These publication pages are separate from
   the Portal navigation.
2. Under **Review a space you manage**, enter `<space-id>` and select
   **Review submissions**.
3. Open a submission. You see only that snapshot, which is untrusted data.
4. Select **Approve this snapshot** or **Reject** (with an optional reason).

An approved snapshot is written to the destination's short-term memory as one
note and consolidated normally. If application stops, **Continue applying**
resumes it without duplicating anything.

On 1.7.0 the following publication cases are refused:

- a snapshot that includes a document (`publication_long_unavailable`): only
  notes and MID passages can be applied;
- a destination that is a shared Project Mesh space
  (`publication_route_unsupported`);
- a snapshot too large to display on the review page
  (`publication_capacity`).

### Delete a space

Requires: deployment operator **and** **Manage** on the space.

1. Download a complete backup first if you may need the content again (see
   [Memory operations](memory-operations.md#back-up-and-restore-one-space)).
2. Open the space, then **Settings**, and find **Delete this space** in the
   **Danger zone**.
3. Type the space ID and select **Delete space**.

Deletion removes the space's stored notes and files (its note trash
included), its grants and its project binding. Credentials that were limited to it can no
longer reach it. Its ID stays reserved and cannot be used again: choose a new
ID for a new space. Backups already taken are not deleted with it.

In Hivemind 1.7.0, deletion does not remove the space's long memory. Its
graph and vectors stay in Graph Memory's Neo4j and Qdrant datastores, and its
documents and their extracted text stay in Graph's document storage (the
bucket by default). No space can reach this content again, because the deleted
ID stays reserved. Hivemind 1.7.0 has no Portal or tool action that removes
it.

These spaces cannot be deleted from the Portal: personal spaces, shared
Project Mesh spaces, and a space with writes still pending. Hivemind 1.7.0 has
no "archive space" action. To keep a space's content out of daily use, take a
complete backup and remove the grants, or delete the space after backing it up.

## Verify

- **Spaces** lists the new space. Its **Privilege** column shows each viewer's
  own level: **Read**, **Read + write** or **Manage**. **Unknown** means the
  access could not be read.
- **Memory Operations → space → Access** lists each direct grant and the
  space's project.
- On the publication page, the submission shows its decision and its
  application status (`approved`, `applying`, `completed`, or a refusal reason).
- After deletion, the space is absent from **Spaces** and from Memory
  Operations.

## Troubleshoot

| Symptom | Cause | Fix |
| --- | --- | --- |
| **Create space** is missing | You are neither a deployment operator nor a manager of the tenant you are signed in to | Ask an operator to make you a manager of the tenant in **Platform Ops → Tenants**, then reload the Portal |
| Creating a space with a former ID is refused | Deleted IDs stay reserved | Choose a new ID |
| A project name is refused with `auth_runtime_state` (HTTP 503) | A project with that name already exists in the tenant | Choose another name; nothing was written |
| A grant or project change is refused with `control_authority` | The space changed, or was deleted and recreated, since you opened it | Close the dialog, refresh and act on the current state |
| A delegated grant is refused | The recipient holds operator authority, or you do not cover the access you delegate | Ask an operator |
| A deletion stops as partial | The deletion was interrupted | Retry from the same open dialog. After a reload the space is hidden and the Portal has no retry entry: an operator with **Manage** repeats `space_delete` with `confirm=True` on the same ID |
| A publication is refused with `publication_stale` | The snapshot or destination changed since the page was read | Reload the submission and decide on its current revision |

## Next

- [Memory operations](memory-operations.md)
- [Identity and access](identity-access.md)
- [Backup and restore](../operate/backup-restore.md)
