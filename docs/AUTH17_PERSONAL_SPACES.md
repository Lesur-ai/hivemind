# Native personal spaces (ACCESS-2)

Legacy authentication remains a separate mode.
The native runtime must be installed and enabled; MID maintenance and backup
creation additionally require its existing conditional-delete qualification.

## First use and identity

Each active human has one retained personal binding. The server allocates an
opaque `p_<random UUID>` space ID independently of email, display name and
directory labels. Metadata retains immutable `owner_user_id`. Its `owner` key stays an empty
placeholder, so the expected `_meta.json` bytes of a prepared personal space
do not change. The Portal shows **System** as the creator because Hivemind
provisions the space for the user. This is derived during reads, with no
`creator` key in personal metadata. A common space's `owner` key supplies
only the historical label (#2810).
The displayed owner of a personal space comes from the authority store. The binding's `operation_id` is its reservation origin and
survives confirmation and unrelated registry changes.

An authenticated browser calls `POST /api/auth17/browser/personal-space` with
an empty JSON object, its secure session cookie, same-origin header and
`X-Hivemind-CSRF`. No owner or space ID is accepted. This grants that session
only the fixed personal profile below. It does not change operator scope.

A current Claude Auto-connect credential can call `space_personal` without
arguments to finish its member's reserved personal space. An ordinary agent
cannot initialize personal storage. A Claude-created account reserves its
personal space as part of the audited first exchange. The owner's personal
grant becomes effective when storage initialization commits.

Provisioning does **not** expand an existing agent's credential ceiling or
capability flags. The human must explicitly approve the personal resource and
the scopes requested by a linked agent through the owned issuance/OAuth flow.
Generic bootstrap or legacy operators cannot approve personal agent ceilings
or mint their secrets. Personal delegation and credential issuance require the
actual owner's current session; OAuth retains its separate owned consent.
Rotation requires that owner session or possession of the exact parent bearer,
without widening its ceiling or original deadline. An operator cannot obtain a
personal secret through replacement. A credential with an empty ceiling can
locate its user's personal binding but
cannot read or write its content. Neither a group grant nor project membership
overrides personal ownership.

## Personal memory rules

New personal spaces use `PERSONAL_RULES_FILE`; absent/empty selects the shipped
`RULES/personal.memory.bank.md`, independently of `DEFAULT_RULES_FILE`. Its
seven seeded H1/H2 documents are `activeContext.md`, `profile.md`,
`preferences.md`, `activities.md`, `environment.md`, `knowledge.md` and
`journal.md` (bounded history). The rules describe a person across activities;
project internals stay in their own spaces, with pointers in personal memory.
The shipped content fingerprint controls seeding, even at a custom path.
Different custom rules preserve their exact UTF-8 bytes and start an empty bank.
Missing, unreadable or empty configured files refuse before storage writes in
both initialization and reconciliation.

Existing spaces keep their rules and files. The owner can use the existing
personal rules replacement operation (`space_update_rules`) under the personal
profile; this replaces `_rules.md`, without reseeding or migrating bank files.
Review the template and preserve a backup before replacement, then validate
the next consolidation. A preparing prefix created under the former default is
retained and fails closed on mismatch; see the [upgrade warning](DEPLOYMENT.md#quickstart-dev).

Imports use ordinary SHORT notes, one per source entry, with source tags and
an in-content provenance line giving source date, date basis, authorship and
owner confirmation. SHORT admission time is never backdated. Route owner-level
facts here and activity-level details to the activity's own space. Generated
assistant memory has lower authority than an owner statement; unknown-date
conflicts stay under `To Verify`. No importer tool ships with this template.
Secret filtering and resistance to imported instructions are LLM guidance, not
enforcement; approve the processing path and remove secrets before admission.

## Fixed profile

| Operation | Personal authority |
| --- | --- |
| Read/list/search/export and SHORT writes | Current owner, or a currently linked agent with the exact resource ceiling. |
| Document ingestion | Requires personal write. Managed agents cannot ingest into personal LONG on the authority store (#1731). |
| Rules replacement | Personal read/write, using a narrowly typed MID ticket. No generic manage role. |
| Caller-only consolidation | Personal read/write; omitted `agent` stays caller-only. |
| Explicit other/all-agent consolidation | Personal read/write plus explicit `personal-maintenance`; select only current same-user agents, never unclaimed legacy names. |
| Backup create/list/download | The same personal write/read rights; each copied object uses an owned commit ticket. |
| Publication | Distinct `publish` scope. It is not source-human confirmation or target admission: the human owner confirms the exact source snapshot and destination in their browser session before any disclosure ([PUB-1 workflow](AUTH17_PUBLICATION_WORKFLOW.md)). Provisioning performs no publication. Applying an approved revision re-derives the owner's current personal read without any credential; see [AUTH17_PUBLICATION_APPLY](AUTH17_PUBLICATION_APPLY.md). |

Personal access does not authorize invitations, member expansion, Mesh
enrollment, space deletion/transfer or backup restore/delete. Calling the
underlying MCP names or APIs does not bypass these restrictions. Personal
rights are evaluated before ordinary project/group inheritance.

Personal spaces are private from other ordinary users. They are not
cryptographically hidden from a deployment operator who controls storage and
secrets. Personal P does not grant an operator capability; retained-data
inspection, recovery, transfer or deletion remains a separately authorized
operator workflow. Ordinary legacy credentials are not a personal-owner alias.

## Persistence and recovery

The existing B1 writer reserves the user/space binding before any prefix
writes. Initialization holds the ordinary lifecycle lock, verifies existing
preparation bytes, uses conditional additive PUTs and writes `_meta.json` last.
A separate B1 operation confirms the same reservation. Pending bindings do not
authorize content access, including after a physical marker has appeared.
There is no cross-object storage transaction and no compensating deletion.

Concurrent first-use requests reuse the serialized binding. An interruption
after the marker but before confirmation reconciles that exact owner and
space on cold restart. Conflicting or uncertain state is retained and fails
closed as recovery-required. Do not delete a partial prefix, allocate a
replacement binding or reinterpret an absent object as a deletion tombstone.
SCIM provisioning/DELETE integration targets 1.8.0; the retained lifecycle safety
rule still applies. Rename, suspension, reactivation, SCIM DELETE and group removal
do not delete the retained personal space or transfer it to a recycled address.

The created prefix is an ordinary unified SHORT/MID/LONG space. It is not
automatically enrolled in Mesh. LONG remains a derived index; it never supplies
ownership, commit or recovery truth. The first personal LONG write can create
only its deterministic derived namespace, using the deployment's already
prepared internal transport. Each remote creation phase uses a Core ticket;
the binding is then persisted last through a conditional personal MID ticket.
Unverifiable listings, foreign bindings and unavailable transport fail closed.
Ordinary managed spaces retain their existing provisioning refusal.

Personal LONG reads carry a read-only exact caller binding. Core rechecks the
current personal resource on each Graph RPC; direct native Graph discovery
maps the readable personal space to its derived namespace. Read paths never
create a namespace. Namespace creation alone is not successful LLM indexing;
the existing qualified ingestion path and provider configuration still apply.

## Ordinary personal backups

In the Portal, the current personal-space owner can list and download copies
from the space's Settings with read access. Creating a copy also requires write
access. The archive covers SHORT notes and the MID Memory Bank. LONG documents
require operator backup tooling. The server checks the current browser session
and ownership before returning the list or serving the archive.

Backup creation reuses `BackupService` through a bounded native adapter:
at most 512 source objects, 1 MiB per object and 32 MiB of source content.
The Portal keeps the 32 newest completed personal backups for the same owner
and space incarnation. At capacity it verifies the new point, publishes its
final marker, then retires the oldest point under the per-space backup lock.
The oldest point keeps its data if verification fails. If retirement fails
after the replacement is published, creation still succeeds and returns
`rotation_pending`. The point marked for retirement is withheld from reads.
A later creation must finish the same retirement before making another copy.
An uncertain storage effect whose result cannot be verified requires operator
settlement before another creation can proceed. An inconsistent rotation history,
such as an unverified replacement or an oldest point without a proven space
incarnation, also requires operator review.
Compaction preimages and complete archives are protected and do not count
towards this window. They share the bounded inventory of 32,768 objects with
ordinary and incomplete points. Listing and creation fail if that inventory
limit is exceeded.

Managed agents retain the existing create-only backup profile and its cap of
32 stored prefixes. The automatic replacement runs in the Portal owner path.
Each exact-byte copy is a conditional create under a personal commit ticket.
The metadata marker is copied last; a partial personal backup is retained but
withheld from lists and downloads. This is an ordinary bounded backup, not
an atomic multi-object snapshot. Large deployments need separately qualified
operator backup tooling rather than relaxed limits.

Revocation waits for submitted copies and denies subsequent effects. No
timeout is taken as proof that a write did not land. Binary objects retain
their bytes; downloaded metadata uses the existing secret-masking contract.
Manual backup restore/delete stay outside the personal profile even with
confirmation parameters or a `personal-maintenance` flag.
