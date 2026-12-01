# Core space catalog (OP2 / 1.7.0)

Core owns one `CoreCatalog` worker over the instance-local
[operational store](OPERATIONAL_STORE.md). It starts after operational storage
and authentication, before Analytics, on both object backends and with Analytics
disabled. Shutdown stops it before closing operational/object storage. No
second database, optional product mode, request initializer or daemon is added.

`live_mem` remains a transitional import namespace. Existing public Spaces and
tool inventory paths remain until OP6; LONG/jobs producers are OP3, Analytics
intake is OP4, and Analytics query/index replacement is OP5. Since OP5 (#1491)
Analytics' space inventory (read surface, hourly summaries, snapshot sampler,
LONG observer) is a paged `query` view: fresh or retained rows supply
`created_at`, unknown rows are unverified and unpublished spaces are absent;
Analytics performs no root/metadata scan. Other consumers migrate in OP6.

## Lifecycle and authority

`_meta.json` remains the creation marker. New creations carry a random local
`catalog_incarnation`. Ordinary restore publishes metadata last and replaces
this identity even when backup `created_at` is identical. Complete archive
restore does the same, under its actual owned mutation scope. Unsafe restore also
replaces it; existing RESYNC/UNSAFE boundaries remain mandatory. Mesh imports
mint a target-local identity in the existing metadata merge. The field stays
outside the shared metadata allowlist; normal metadata round trips retain it.
All restore paths require a valid metadata marker in the same copy inventory;
a readable but unlisted marker is refused before effects. Legacy backups without
`_meta.json` now refuse before any effect (`backup_metadata_invalid`): without
that marker they cannot durably record the current authorizer. No marker is
fabricated and no response-only attribution exception remains. This deliberately
corrects the previous payload-only restore behavior. Missing, malformed or null
markers refuse before any copy, Analytics generation or unsafe forward effect.
Legacy spaces use a `legacy:` identity derived from canonical `created_at`
until their next lifecycle replacement; unusable legacy identity is unknown.

Restoration openly declares that the backup supplies the restored content claim:
local `catalog_restore_origin.source` is `backup`, with `backup_ref` (ordinary
backup ID, or SHA-256 of the exact uploaded archive), capture time when supplied,
authorization time, and private `authorized_by`. The source/ref/times are public
in space-info, catalog metadata and restore attempts. Current manage/admin
authority on the space is required to read attribution through space-info or
backup-list; the catalog always contains only the public projection, including
on reads of older retained rows. Ordinary exports/downloads redact attribution;
complete immutable archive downloads require manage/admin before read and at
publication only when the archive contains private authorizer attribution.
Verified archives without attribution remain reader-downloadable; bytes are
never rewritten. Canonical metadata and privileged restore responses retain the
full authorizer. It replaces archived
attribution: the current request-aware actor is captured before detaching a job,
never inferred from the archive's owner or previous authorizer. No credential
secret, token hash or session ID is recorded. A legacy credential records its
name and registered owner email from the real v2 registry lookup keyed by the
in-request hash, plus a stable domain-separated opaque credential reference.
The hash is never persisted. Renames do not change this reference. A bootstrap
key is explicitly `bootstrap`, distinct from a token named admin; a local declaration
is `local_declared`, not an authenticated human. Missing attribution is explicitly
`unattributed`, never a fabricated user. These existing profiles do not prove
which person physically used a shared credential. Native/browser restoration is
not granted by this metadata. Missing/unreadable/revoked v2 registry evidence
refuses attribution capture before restoration effects.
The provenance is retained through metadata round trips, excluded from Mesh
shared fields, and cleared with a new Mesh-import incarnation. Each subsequent
restore replaces it. Backup capture time is a source claim, not fresh observation
time, and neither archived ownership nor provenance grants authority. Current
gauges still require canonical reconciliation; backup contents never certify
themselves as current history.

Deletion writes local `_catalog_transition.json` before its first payload
removal, under existing locks and admission checks. This is per-space crash
evidence, not a global journal or protocol authority; concurrent metadata edits
cannot erase it. Failure refuses before payload removal, never rolls back a
deletion. The receipt remains while original payload remains. After payload
absence is confirmed it is removed before the final metadata-marker deletion;
a crash in that last window leaves missing canonical prerequisites and cannot
be certified. Failed receipt retirement preserves the marker and explicit
partial/retry result. Reported original-payload deletion counts stay unchanged.
Ordinary backups may retain the receipt as interruption evidence; it is neither
user memory nor Mesh shared content. Partial-delete responses explicitly report
the catalog as unverified. All restore paths skip this old-incarnation receipt
while minting the new identity, so it cannot poison a restored space.

Mutation scopes cover create/delete/restore, metadata/rules edits, SHORT writes,
including native personal-space creation and its control confirmation,
direct/native MID effects, consolidation/compaction, SHORT trash restore, Mesh
import, applied commits and replicated/reaped SHORT notes. Native owned commit
tasks retain their own scope through caller cancellation. GC/current-note
removal uses the same sinks; retention limited to trash, archives or backups
does not affect current gauges. Existing locks, Mesh full-mesh all-ACK,
queue/token/term/fencing/staging/manifest/`BANK_COMMIT`, rights and operator
recovery checks keep their authority.

Scopes invalidate verification synchronously before awaiting effects and again
when the operation settles, including partial outcomes. They perform no
inventory I/O, do not await publication and never retry business operations.
The next catalog read returns new verified state or explicitly stale retained
values (unknown if no usable earlier observation exists).
Publication failure cannot turn a committed business result into failure,
rollback or silent replay. Graph, Analytics and catalog never decide commit,
permissions, local visibility, recovery or deletion.

### Durable worker jobs

Scopes, `active` and the space locks exist per process, and the catalog only
exists in Core. In `hivemind-worker` a scope does nothing, so Core follows
consolidation, compaction and GC jobs from the authority store instead. The
`jobs` row is the signal: there is no new table, message or worker write.

Each reconciliation records a mark of the space's jobs. It moves on a claim, a
retry, a terminal state or a lease expiry, including a non-terminal failure
requeued after effects, and not on a heartbeat or progress update. The
`core.jobs` sweep reads the same row set it already reads for the lane and calls
`CoreCatalog.observe_jobs`. A moved mark invalidates the space once. Admitting a
job also moves it, at the cost of one reconciliation.

- **Bound.** A terminal commit invalidates the row within one sweep cycle: 2 s per
  100 spaces. The new verified row follows after one reconciliation of that space
  (30-second budget). This needs no repair pass.
- **During a job.** Within the same sweep cycle of the claim, the row turns `stale`,
  so the list reports null SHORT/MID counts. It stays `stale` while a live lease
  holds the job. A reconciliation, including a repair pass, reads the jobs before
  and after its inventories and refuses to certify a leased job or a moved mark.
  The Analytics sampler applies the same check.
- **Failure.** A failed or partial job moves the mark like a successful one, and
  the reconciliation then certifies what the space really contains.
- **Lost signal.** The repair pass stays the safety net: a missed sweep, a stopped
  observer or a failed reconciliation converges on the next pass. A crashed
  worker holds a space only until its lease expires.

The list's read path still reads only OP1, and a stable mark costs no canonical
read. Authorization and incarnation rules are unchanged.

## User memory and corrected counts

`memory_inventory.user_memory_file` is the common classifier: a user SHORT/MID
file is a `.md` object under respectively `live/` or `bank/`, with no empty,
dot-prefixed or underscore-prefixed path component. Nested user directories are
supported. Sentinels (`.keep`), `_origin/`, dot files, manifests, `_meta.json`,
other JSON/binary artifacts and internal directories are excluded. Staging,
trash, archives, journals and protocol objects are not user memory. Verified
Mesh tombstones exclude consumed notes awaiting physical reap. Uncertain
size/listing/critical state never contributes a fabricated zero.

Earlier readers counted different sets: some included provenance/internal
objects; Analytics skipped sentinels/SHORT provenance but counted other
non-Markdown/internal MID objects. OP2 corrects current catalog gauges and the
shared Analytics sampling classifier. Live Analytics samples the catalog's
same verified Core observations, including tombstones. During cold/stale
coverage it may make its own bounded canonical observation, guarded by metadata,
active/epoch, lifecycle, staging, critical-state and tombstone checks. This
sampling never rebuilds or publishes the catalog. Standalone callers retain
bounded direct sampling with the common classifier. Public-reader replacement
remains OP6. Historical received-note
events stay cumulative history, never relabeled as current backlog or rewritten.

## Persistence and reconciliation

OP1 catalog records hold identity, metadata revision, name and owner.
Rebuildable `core.catalog.<space>` projections retain allowlisted Core metadata,
gauge replacements, canonical source revision and observation time, without
Graph credentials, note bodies or raw provider errors. Metadata and producer
revisions are separate: a SHORT change does not retire another source binding.
Core gauges have one source-bound surface: these persisted projections through
`query`/`core_gauges`. They are not also published as independently FRESH OP1
observations. Startup retires the former `core.short`/`core.mid` observation
namespaces in short per-space transactions, preserving foreign sources and
pending telemetry; remaining bindings provide resumable retirement progress. OP3's
observation API/bindings remain available for its own sources: its producers
([LONG and lane observations](OPERATIONAL_STORE.md#long-and-lane-observations-op3))
register `CoreCatalog.listeners`, called synchronously and without I/O after a record
is replaced, because OP1 retires that space's other-source rows with the revision. Partial projection
publication stays unverified; CAS and canonical replacement repair it.
`remove_catalog` CAS-removes verified absent
records/bindings/gauges and preserves pending telemetry/export receipts.

One task and one flight lock alternate coalesced FIFO dirty work with root work during repair,
avoiding notification starvation. Outside a repair, notifications reconcile
only dirty spaces; they do not restart a global inventory.
Busy or unstable scans retain a deferred notification, retried after one second
without holding business locks or spinning; new effects supersede the deferral.
Retries use the same worker/flight and never restart root inventory. Root pages contain
at most 100 objects and resume by
exact UTF-8 key position. After each bounded space unit, its prefix is skipped.
A retained-record phase detects missed deletions and revisits earlier-process
rows. `core.catalog.scan` checkpoint/row updates persist phase and position
atomically. Checkpoint position is a bounded phase/digest; its payload retains
the original key without JSON expansion beyond OP1's 1024-byte position limit.
A resumed tail cannot certify an earlier unvisited root range: a full current
process pass follows before coverage becomes complete. A semantically malformed
derived scan checkpoint is fenced/reset and rebuilt; OP1 schema/digest/database
corruption still fails closed and is never treated as disposable telemetry.

Each space pass has a 30-second budget and at most 1,000 pages of 1,000 objects,
with two matching exhaustive observations and unchanged exact metadata.
Interrupted units restart from their canonical beginning; partial sums are
never trusted across processes. Timeout/capacity/uncertainty stays explicitly
unverified and does not prevent visiting other spaces. Repair cadence is the
maximum of 300 seconds, four times the previous pass duration and 0.5 seconds
per verified space. The reconciler skips busy lifecycle/consolidation work and
never holds those authoritative locks over inventory. Active/epoch and final
canonical checks fence publication, including absence. Notifications arriving
in the last step are checked before sleeping. Corrupt critical Mesh records,
unfinished commits beyond the
pointer, UNSAFE/RESYNC, staging and interrupted deletion prevent freshness.

Retained rows start stale after restart. Opening OP1 never certifies business
contents. A coherent pass marks reconciliation using its generation-bound
token; resets fence old passes. A verified revision remains current until a
mutation or a repair contradicts it; wall-clock passage alone does not erase
metadata or gauges or relabel their observation time. `query(after, limit)`
returns at most 100 rows with freshness, observed time and coverage (`complete`).
Stale rows retain their earlier values and timestamp; unknown rows have no
usable observation. Coverage is false for unfinished passes, source gaps, reset
generations, degraded persistence or non-fresh returned rows.
`query` and `core_gauges` read only OP1: no canonical LIST/GET, lazy bootstrap or
worker launch. OP6 must separately check current IAM/local visibility and
incarnation for rows, totals and facets. Analytics history never supplies space
existence.

## Replay limits and proof

There is no universal ordered Core journal. Mesh records/pointers, tombstones,
native commit receipts, creation markers and lifecycle evidence establish only
their own outcomes. OP1 CAS/checkpoint and exact binding replay are idempotent.
Missed notifications for direct writes, retention, ordinary restore or partial
import require canonical rescan, never re-execution of business operations.
OP1 corruption still fails closed and preserves pending data. Instance recovery
is OP7; no deployment, live migration or operator recovery occurs here.

Proof: `tests/test_core_catalog.py` uses real SQLite object/operational stores
for canonical hand counts, interrupted transitions, restart/progress, epochs,
publication failure and warmed reads forbidding every inventory method.
Lifecycle, count classification and process ownership also extend the existing
Analytics, metadata and ASGI tests. Its worker cases run the production
`JobWorker` in a separate OS process (`tests/catalog_worker_process.py`), the only
fixture that can witness the process boundary.
