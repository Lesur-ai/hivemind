# Instance operational store (OP1 / 1.7.0)

`hivemind_storage.operational.OperationalStore` owns a separate SQLite database
for operational read models and telemetry awaiting export. Core always opens it,
on S3 and SQLite object backends, with authentication on or off, and with optional
Analytics collection disabled. It is not canonical Core/Graph object storage,
a policy cache, a generic event bus or a new daemon. The same internal API and
volume derivation apply to every installation.

OP1 delivers the consumable persistence component and its real process owner.
OP2 owns catalog producers/lifecycle; OP3 LONG/jobs observations; OP4 durable
Analytics intake/export; OP5 analytical indexes; OP6 authorized queries; OP7
(#1493) instance capture, binding and recovery (see
[Instance backup and recovery](#instance-backup-binding-and-recovery-op7)). OP4 (#1490) has adopted the `pending` spool for the
Analytics writer (see [Analytics intake](#analytics-intake-op4)); OP5 (#1491)
serves Analytics reads from the `analytics.index` projection (see
[Analytics read model](#analytics-read-model-op5)). Until the
other integrations land, their existing producer and query paths remain in
place: OP2 owns canonical catalog population through its background worker;
public query adoption remains OP6. `live_mem` and the vendored
Graph tree remain transitional import boundaries.

OP2's Core producer, lifecycle evidence, reconciliation and internal query
contract are documented in [Core catalog](CORE_CATALOG.md). Public consumer
migration remains OP6; opening persistence alone never certifies business rows.

## Installation and ownership

`OPERATIONAL_DIRECTORY` defaults to `/data/operational`; it is a storage path,
not an optional product mode. Compose pins the same dedicated named local volume
for the Core service and its networkless, rootless one-shot initializer.
On a fresh install or the first upgrade from a pre-OP1 release, provision the
new operational volume explicitly with `docker compose run --rm --no-deps
hivemind-operational-init` after building the image. Stop the old Core before
that first upgrade and retain the volume thereafter. The initializer has an
opt-in profile and is never a dependency of ordinary startup; a lost empty
volume therefore refuses normal startup instead of being silently recreated. Graph
never mounts it. It contains `instance.json`, `operational.db` and LS1 SQLite
journal/kernel-lock siblings. Do not place credentials or other files here.

For a non-Compose installation, create a private local persistent directory
owned by the serving UID, set `OPERATIONAL_DIRECTORY`, then explicitly run:

```sh
python -m live_mem.core.operational --initialize
```

Provisioning an empty volume writes and syncs a private instance marker before
creating its DB. Repeating provisioning validates the existing DB. A retained
marker with a missing DB, an unmarked nonempty directory, a partial/empty DB,
wrong identity, unknown schema or corrupt DB refuses; nothing is deleted,
replaced or recovered automatically. An interrupted first creation may require
explicit operator recovery. Never use initialization to recover lost data.
An empty volume alone cannot reveal a lost one; OP7's canonical binding does:
Core refuses a re-initialized volume once its object store is bound to another
instance. Reprovisioning a lost entire volume is a new installation, never a
recovery: restore an instance snapshot, or explicitly acknowledge the loss
(OP7 `rebind`).

The Core ASGI process window creates exactly one `OperationalRuntime` owner.
Startup opens and verifies persistence before accepting traffic; no lazy request
opens a second owner. Shutdown seals admission, drains accepted workers and
closes the database. Startup rollback also drains an already submitted open.
`get_operational_runtime()` returns only the started owner, never creates one.
The existing lifespan guard refuses serving with lifespan disabled.

Use `runtime.begin('append_pending', event)` (and other documented store method
names) to obtain an owned `Operation`; `await operation.wait()` shields its
actual future from caller cancellation. One worker admits at most 16 in-flight
calls; overflow refuses before submission with `operational_busy`. Keep the
handle when the caller disconnects or times out. Cancellation is not evidence
of rollback. `await runtime.close()` retains its closer through cancellation.
Synchronous typed APIs are for internal workers/tests, never blocking HTTP I/O.

## Schema and compatibility

SQLite application ID is `0x484d5031`; current schema version is **2**.
Schema 1 contains `identity`, `catalog`, `pending` and `pending_export`; schema 2
adds `source_bindings`, `observations`, `checkpoints` and `projections`.
The exact versioned DDL in `operational.py` is canonical and validated before
use. Only the known v1-to-v2 migration is accepted: verify the preimage, take
an immediate transaction, create the derived tables, advance the version and
commit together. Pending events and their export receipts remain untouched.
Future/unknown versions and unexpected schema objects refuse. There is no
in-place downgrade. An older binary must refuse a newer DB; rollback requires
an explicitly authorized compatible instance restore, preserving pending data.

| Table | Key / ownership | Durability role |
| --- | --- | --- |
| `identity` | singleton / instance UUID | binds DB to private external instance marker |
| `catalog` | space ID / Core catalog owner | rebuildable metadata, canonical incarnation/revision references |
| `source_bindings` | space ID + source / Core-accepted source binding | rebuildable current producer epoch, invalidated with catalog revision |
| `observations` | space ID + source + metric / bound source owner | rebuildable numbers, source revision/sequence/time/freshness, process epoch |
| `pending` | immutable event ID / telemetry intake | **not rebuildable** accepted payload and durable export receipt |
| `checkpoints` | projection name / projection owner | rebuildable generation, source revision, position and batch digest |
| `projections` | projection name + row key / projection owner | rebuildable bounded payload with source revision and integrity digest |

No table stores allow decisions, tokens or Graph credentials. Source names are
internal owner namespaces (for example `graph.long`,
`core.jobs`), not caller-provided authorization. Core's OP3 worker reads Graph
through the existing authenticated client and publishes here; Graph never opens
Core's DB and never publishes into it (see [LONG and lane observations](#long-and-lane-observations-op3)).
`core.short` and `core.mid` are retired Core-owned names, purged at catalog
startup; producers must not reuse them. Core gauges use the catalog projection.

## Frozen internal interface for OP2–OP7

All values are frozen dataclasses. IDs/revisions are nonempty UTF-8 strings
bounded to 1024 bytes; names/owners may be empty. UUID validation applies to the
instance identity; source revisions and incarnations are opaque source evidence.
UTC-aware timestamps are required. Payloads are bytes up to 64 KiB. Pages and
transaction batches contain at most 100 records; no SQLite cursor escapes a call.
Inputs, source time and payload privacy are the owning producer's responsibility.
The API does not infer canonical commits from raw storage events.

- `CatalogRecord(space_id, incarnation, revision, name, owner)`:
  `catalog`, `catalog_page(after='', limit=100)` and
  `put_catalog(record, expected=previous_record_or_None)`. Full-record CAS
  rejects conflicts; exact replay is harmless. A different record requires a new
  revision. Any metadata/incarnation revision change invalidates observations
  and source bindings in the same transaction. This is projection publication,
  not creation/deletion of canonical spaces. OP2 reconciles before publishing.
- `remove_catalog(space_id, expected=exact_record)` CAS-removes only the
  verified absent catalog incarnation, bindings and observations. Absence
  replay is harmless; a replacement conflicts. Pending events/export receipts
  are preserved.
- `retire_source_observations(tuple_of_source_names)` removes only those
  obsolete source observations/bindings for at most one space per transaction
  (at most 100 observations), returning false once none remain. It
  never removes catalog, projections, pending events or export receipts. Core
  uses it at startup to retire its former duplicate SHORT/MID publication;
  Core gauges are read through the incarnation-bound catalog service.
- `SourceBinding(space_id, incarnation, catalog_revision, source, epoch)`:
  `bind_source(binding, expected_epoch=old_or_None)` explicitly replaces a source
  epoch under the current catalog binding and invalidates that source's rows.
  Retired sources cannot publish against a replacement binding.
- `Observation(binding, metric, source_revision, sequence, observed_at, value,
  freshness, volatile=False)`: `put_observation` accepts exact replay or a
  strictly greater sequence from the current bound source epoch. Equal sequence
  with different content and regressions refuse. A sequence is the producer's
  monotone order, never an ordering inferred from opaque revisions or clocks.
  `observations(space_id, now=utc, max_age_seconds=60)` returns bounded rows.
  `value=None` means unknown, never zero; zero is a known observed value.
  `Freshness` is `fresh`, `stale`, `unknown` or `unavailable`. Fresh rows become
  stale when too old, future-dated, or volatile rows belong to a prior process.
  Running/job observations must be volatile. Replaying an old volatile source
  observation does not refresh its process epoch; obtain a new source revision.
- `PendingEvent(event_id, space_id, incarnation, source, source_revision,
  occurred_at, payload)`: `append_pending` returns true only for a new durable
  admission and false for exact replay, including after export acknowledgment.
  Reusing an ID with any different immutable value refuses. `pending(after='',
  limit=100)` returns only unexported rows in stable event-ID order.
  `acknowledge_export(tuple_of_exact_events, export_revision=verified_revision)`
  atomically marks that batch exported. The exporter must first verify its
  immutable history receipt; a string here is a source-owner assertion, not a
  remote verification by SQLite. Same-receipt replay is harmless; a different
  receipt conflicts. Exported rows retain replay identity until pruned.
- Additive OP4 methods (schema unchanged): `append_pending_batch(tuple)` admits
  1–100 rows in one transaction and returns per row new (`True`) or exact
  replay (`False`); any conflict or duplicate ID refuses the whole batch.
  `prune_exported(tuple, export_revision=receipt)` deletes only rows already
  acknowledged under exactly that receipt; an unexported row or another
  receipt refuses, and an already absent row is a no-op (lost reply).
  `exported(after='', limit=100)` pages acknowledged rows not yet pruned, and
  `pending_stats()` returns unexported rows/bytes/oldest plus that count.
- Additive OP3 method (schema unchanged): `source_epoch(space_id, source)` returns
  the current producer epoch of one source or `None`. A producer replacing its
  epoch needs the exact old value for `bind_source`'s CAS; rows alone cannot
  supply it when a binding exists without observations.
- `ProjectionCheckpoint(name, generation, revision, position, reset=False)` and
  `ProjectionRow(key, source_revision, payload)`: `apply_projection(checkpoint,
  tuple_of_rows, expected=previous_or_None)` commits rows/checkpoint atomically.
  Every row binds the checkpoint's source revision. Exact checkpoint replay
  verifies the batch digest. Generation changes require explicit reset;
  positions are opaque and advanced by CAS, not guessed numeric comparisons.
  `checkpoint(name)` and `projection_rows(name, after='', limit=100)` read back.
- Additive OP5 parameters (schema unchanged): `apply_projection(...,
  removed=tuple_of_keys)` deletes those keys of the named projection in the
  same transaction; rows plus removals are at most 100 and disjoint, and an
  absent key is a no-op. The batch digest covers removals only when present,
  so existing exact-replay digests are unchanged. `projection_rows(...,
  before=key)` adds an exclusive upper key bound (`''` = none).
- Additive OP7 methods (schema unchanged): `capture(target)` writes a
  validated `VACUUM INTO` image to a new private path and returns its identity,
  schema, size, SHA-256 and spool counts; `reset_derived(keep=tuple_of_names)`
  removes catalog, bindings, observations and every projection not kept in one
  transaction, turning their checkpoints into reset anchors. Neither reads nor
  writes `pending`. The runtime treats `reset_derived` as a reset.
- `reset_projection(name, expected=exact_checkpoint)` removes only that named
  projection and returns a durable reset checkpoint (`reset=True`) with a new
  generation. Retaining this anchor fences stale initial batches and old reset
  attempts. Rebuild uses the anchor generation and expected=anchor; only a
  non-reset source checkpoint can publish rows. `reset_catalog()` removes only rebuildable catalog,
  bindings and observations. Neither touches pending rows or export receipts.
  These explicit internal invalidations never delete canonical business state;
  the runtime immediately returns to reconciling when it admits either reset.

An event's incarnation remains attached to history even after its catalog row
is invalidated. No catalog foreign-key cascade can orphan/drop pending events.
Checkpoint replay supports source-bound projection work; it is not a receipt
for replaying a business operation.

## Analytics intake (OP4)

The Analytics writer is the only `pending` producer today. A row is one part
(≤64 KiB) of one writer *chunk*: `space_id` `_instance`, `incarnation` the
writer ID, `source` `analytics.intake`, `source_revision` its segment group
`seq-<n>`, `occurred_at` the chunk end, and a payload holding finalized
schema-v1 records (each with its stable record ID, generation and actor),
drops and HTTP deltas. One take is one `append_pending_batch`; durable
acceptance is reported only after it returns. Rows are never re-bound or
re-finalized. A group is exported as deterministic S3 segment parts, read back
byte for byte, acknowledged with a SHA-256 receipt over its parts and then
pruned; an exception, mismatch or uncertain acknowledgement leaves rows
pending and only reloads the backlog. Rows of another writer ID belong to a
previous process and are exported unchanged. The unexported spool is bounded
at 200,000 rows / 256 MiB; beyond that takes wait and the writer's bounded
buffer turns new observations into counted drops. Maintenance, retention and
projection resets never read or delete these rows. Analytics disabled leaves
the spool untouched (its generations are superseded by the disabled marker).

## Analytics read model (OP5)

The persistent Analytics index is one rebuildable projection,
`analytics.index`, checkpoint position `analytics-index/1`. Logical values are
zlib-compressed canonical JSON split into ≤60,000-byte parts
`<key>#<count>.<index>`; all parts of a value commit in one transaction.

| Key | Content |
| --- | --- |
| `i:d:<day>` | replay checkpoint of a history day: absorbed sealed version, segment headers, outstanding replay obligations, unreadable codes, partitions seen, service-row part count |
| `i:s:<day>` | instance service, health and destination samples of that day (admin reads) |
| `i:w` | writer collection domains and start times |
| `i:p:<space>:<gen>` | partition directory: part counts of its rows, last admission, latest LONG-archive availability samples |
| `p:<space>:<gen>:0o:<xx>` | 16 hashed operation shards: winner and retained revisions |
| `p:<space>:<gen>:0a:<day>` | admission folds per UTC hour (the only aggregate) |
| `p:<space>:<gen>:0n:<day>` | snapshot and LONG-archive source samples |
| `p:<space>:<gen>:1e:<day>` | per-admission entries and their record ids (dedup, window edges) |

A partition's rows and its directory commit together; deletions are batched
by whole logical values (never splitting a multipart value); a purge first
marks the directory `purging` (never served), deletes every row it lists and
removes the directory last, resuming at open after a crash; a day's
checkpoint and service row expire in one transaction and an unreferenced
service row found at open is reclaimed; a day's replay
checkpoint commits after every effect of the batch it describes. Merges reuse
the RAM index rules and are idempotent (operation revision key, admission
record id, snapshot recorded time, service id), so a batch interrupted between
effects and checkpoint is replayed before readiness without double counting.
One persister task serializes writes and reads from the store only the rows it
rewrites. Reads use a resident `AnalyticsIndex` as a bounded cache of whole
partitions (decoded on first use, packed with that index's own compact chunks,
evicted least-recently-used beyond 48 MiB estimated); commits are applied to
resident partitions with the same rules. A view combines resident committed
state and the ingested-but-uncommitted delta synchronously; records that may
already be committed (another process's exported group, history reloads) are
excluded until their deduplicating commit. Resident estimates follow every
committed change. An unknown commit outcome is read back from the checkpoint;
if that read-back fails, the attempted checkpoint is kept and settled before
any new revision (adopted when committed, otherwise discarded). Index I/O uses at most four
of the runtime's sixteen in-flight operations.

Restart opens the instance rows only, then per retained day lists sealed
versions and residual segments once: new segments are fetched, a changed newest
version reloads that day and purges partitions whose generation the registry
conclusively reports closed, and a day without a checkpoint is imported
read-only from existing v1/v2 history in bounded batches (an interrupted import
resumes at its first incomplete day). Age eviction removes expired rows and
reads apply the same limit meanwhile; pending spool rows are never read or
deleted. An unknown format or a semantically malformed derived row triggers an
explicit `reset_projection` and reimport (this re-enters `reconciling`).
The running index coalesces corruption reports for the same projection, fences
in-flight reads, and resumes serving reads only after catch-up succeeds.
Segments absorbed before the reset become obligations again: they are first
written to a separate, never-reset `analytics.obligations` projection (`o:<day>`
rows), then kept in the day's replay checkpoint, so their days stay marked
`index_backlog` across restarts until history lists them and the obligation
row is retired; an adopted unknown commit reloads resident partitions and
fences partition loads already in flight;
digest or database corruption keeps OP1's fail-closed behavior and reads
report `index_unavailable`. More than 20,000 uncommitted records stop indexing
new batches and mark their days `index_backlog` (a visible gap, reloaded once
persistence recovers). The projection never authorizes: generations and scope
are verified per request.

## LONG and lane observations (OP3)

`OperationalObservers` (`live_mem.core.operational_observers`) is started and
stopped with the catalog (same lifecycle hook, started after it so it can register
a publication callback, stopped before it so queue-drain notices still land). It
runs on S3 and SQLite object backends alike, with authentication on or off and
with Analytics disabled, because it only uses the Core->Graph client and the live
queue. Nothing here resumes, replays or authorizes anything.

| Source / metric | Value (one atomic row per space) | Epoch | Both rows are |
| --- | --- | --- | --- |
| `graph.long` / `long` | `documents << 4 \| state` | sha256 of Graph binding kind, canonical URL and memory id (never a token or secret reference) | `volatile` |
| `core.jobs` / `lane` | `queued << 1 \| running` | constant `lane.v1` | `volatile` |

`state` is 1 known, 2 not connected, 3 invalid response, 4 timeout, 5 error (Graph
refusal, including a revoked machine credential), 6 unreachable, 7 memory
unconfirmed, 8 unobservable. `documents` only means something for state 1. One row
per space avoids a torn state/count pair. `observed(space_id)` decodes both rows
from a single OP1 read (no Graph, queue or LIST I/O); the caller still checks
current rights and local visibility. A row whose confirmed outcome this process
has noticed but not yet republished reads `stale`, never `fresh` (a routine age
refresh does not).

**Direction.** Core pulls. The existing machine listener is SQLite-only, read-only
and closed to `mode`/`authority`; on S3 there is no Graph->Core path, and a
non-native Graph holds no credential of its own, so a Graph-initiated exchange
would add new authority. A confirmed source-owner update is a Graph outcome Core
itself observed (connect, disconnect, replace, auto-bind, push, a settled job
returned by `ingest_status`/`ingest_list`, or an accepted async submission, nudged
once after 30 s). It marks the space dirty; a catalog sweep also finds missing or
aged rows, which repairs Graph-direct mutations Core cannot see. The MID archive is
a separate Graph memory and never moves this count.

**Zero is never inferred.** Graph answers `memory_stats` with `ok` and zeros for a
memory that does not exist. A zero is therefore known only when the same session's
`memory_list` shows the memory; otherwise the state is 7 and no count is shown.
A failure never presents the previous count as current: it publishes its own state.

**Unobservable.** A managed personal space (`owner_user_id`) needs a per-principal
Graph identity that a background worker must not mint, and a sealed local-mode
space is absent from every count: both publish state 8 without any Graph call.
Personal-space LONG counts therefore stay request-scoped (a named gap for OP6).

The Portal can enrich a catalogue page with an authorized personal document
count and a separate count of indexed archive captures. This optional work
runs after releasing the catalogue reader slot, with independent admission
and deadlines. Saturation leaves a count unavailable and does not queue more
Graph work. The response still rechecks the catalogue incarnation and caller
authority. The shared Documents observation and its cadence are unchanged.

**Lane privacy.** Only `running` and `queued` are stored: no outcome, result,
partial/failure detail, requester or agent, so the row is safe for every reader.
Terminal history stays in the process and Analytics, and callers who need it keep
the per-caller redacted queue read (`_own_lane`). A manual compaction counts as
running. A notice from the queue is synchronous, I/O-free and swallowed: it can
never change a job or a Graph outcome. The durable queue sends no notice, because
its jobs run in the worker process: the sweep finds lane changes, and its read also
gives the catalog its [signal for those jobs](CORE_CATALOG.md#durable-worker-jobs).

**Keys and rejection.** Rows are keyed by the OP2 incarnation and metadata
revision, the Graph binding epoch and a per-source monotone sequence that resumes
from the retained row after a restart. A binding replacement rekeys the epoch
(`bind_source` with the exact old epoch) and retires the old rows. An in-process
generation per space supersedes any read or publication that started before a
newer notice: it is checked immediately before each store submission (no await in
between), so a superseded reading is never written, nor does it retire the current
epoch. A changed incarnation (delete/recreate/restore/import) discards the reading. OP1
refuses a regressed or conflicting sequence, replays an exact duplicate harmlessly
and refuses a wrong epoch; the publisher reloads the sequence once after a
conflict. An OP2 metadata revision change retires a space's rows (consolidation
counters are part of it): the catalog calls its publication listeners and both
producers republish from a fresh read.

**Restart.** Rows are volatile, so a retained `running` or a retained count reads
`stale` (with its source time) until this process republishes: the live queue's
truth (idle is a confirmed fact of a process that has no queue) or a new Graph
read. No job is resumed or replayed from OP1 or Analytics.

**Cadence (measured, not a service level).** LONG refresh 1800 s (failures retried
after 300 s), reader horizon 7200 s, 25 spaces per Graph session (each call is
bounded at 10 s and each reply is kept as it arrives, even when the reader's own
deadline cancels the session, so one stalled memory cannot discard the counts of
the others; the default budgets follow those bounds), one catalog page per 2 s that is
served first when due, so sustained notices cannot starve reconciliation. Lane heartbeat 10800 s, reader horizon 86400 s (OP1's ceiling; lane
changes are event-driven). Work is proportional to spaces, never to viewers.
Measurement at 300 and 3,000 spaces: `tests/test_operational_observers.py::
test_volume_and_lag_do_not_depend_on_viewers` (nightly; see PLAN-1489).

Not delivered here: the Spaces list, tools and Portal still use their existing
paths until OP6. `memory_stats` aggregates in Graph (it is not O(1)); real Graph
latency and cost are not measured by the fake-transport test.

## Readiness, freshness and uncertainty

`OperationalStore.status` is typed `StoreStatus`: state `ready` means validated,
writable **persistence**, not a coherent/populated business projection.
`OperationalRuntime.status` starts `reconciling/not_validated`; after validated
open it remains `reconciling/sources_not_reconciled` until its consumer calls
`mark_reconciled(token=token)` after source reconciliation. Capture the typed
`ReconciliationToken` from `runtime.reconciliation_token` **before** starting the
pass. Every reset admission increments its generation; token acquisition and
marking refuse while any reset is pending. Old-generation or old-process tokens
refuse after completion/restart, including failed resets. Start a new source
reconciliation pass with a fresh token; never re-label an old pass.
No persisted ready bit survives restart. A fixed store/commit error latches
`degraded`. A producer transaction clears `store_full` after it increases the
number of used SQLite pages and commits successfully. Either new pages or
previously freed pages can supply the allocation. Reads, in-place writes,
export acknowledgements, pruning, no-op replays, and failed or uncertain
commits do not clear the capacity status. Capacity failures take precedence
over lock timeouts and preserve other latched store or commit failures.
Runtime readiness still requires source reconciliation. Validation failure
never reports ready. Closed owners refuse work.
Consumers must separately track projection checkpoint/generation/freshness;
marking one runtime reconciled does not create an atomic SHORT/MID/LONG snapshot.

Read models never authorize a response: OP6 checks current policy, local
visibility and incarnation before exposing rows, totals or facets. Source age,
unavailable/unknown values and coverage gaps remain visible. A transaction can
only atomically publish these local rows, not commit Core/Graph and Analytics
as one transaction. Missing producer evidence remains a coverage gap.

Every mutation uses a short immediate transaction and LS1's bounded kernel
writer admission plus SQLite lock timeout (default 2000 ms). There is no write
retry. A pre-COMMIT failure rolls back the transaction. Once COMMIT is entered,
a failure becomes `CommitUnknown('operational_commit_unknown')`, even when the
library might have rolled back: preserve uncertainty, retain the ID/handle and
read back/reopen before deciding whether a proven idempotent replay is safe.
This API never retries or rolls back canonical business writes.

## Filesystem, runtime and recovery boundary

Reuse LS1's private directory/file/inode/local-filesystem checks, supported
Linux/macOS families and overlay-creation refusal. Connections require
`journal_mode=DELETE`, `synchronous=EXTRA`, `fullfsync=ON`, mmap disabled and
bounded cache/lock waits. The actual linked runtime must pass LS1's minimum
qualification. The pinned Python 3.14.11 runtime image links SQLite **3.46.1**
(Debian trixie since #2214; 3.40.1 before); WAL is deliberately disabled because
that library is not WAL-race qualified either. The image build prints its
runtime version/source ID and fails on a SQLite older than 3.41.0 or whose
integrity check misreports valid rows (see `SQLITE_STORAGE.md`). Do not infer SQLite from
Python's version, enable WAL silently, or conflate these relational tables with
LS1's opaque-object schema/application ID.

Disk-full, corrupt, incompatible, read-only, path replacement and lock timeout
surface fixed errors; no paths, keys, payloads or credentials enter diagnostics.
A corrupt operational DB may contain irreplaceable unexported events: preserve
it, stop using it, diagnose and recover under OP7's explicit
[instance procedure](#instance-backup-binding-and-recovery-op7). Never
rename/delete it and silently create an empty replacement. Ordinary space
backups/restores/Mesh do not move or rewind this instance volume. No live
migration, public readiness endpoint, retention change or new IAM source is
introduced here.

## Instance backup, binding and recovery (OP7)

OP7 adds no backup engine or scheduler. The scheduled capture is one more job
of Core's authority housekeeping and uses the same verified publication
primitive as authority snapshots; the offline commands follow
`maintenance_cli`'s rules. Source: `live_mem.core.operational_backup`.

### Canonical binding and startup readiness

Core binds its operational instance to the canonical object store with
`_system/operational/instance.json` (`version`, `instance_id`, `generation`)
and records the generation it validated in its own checkpoint
`operational.binding` (position `op7-binding/1`; a restored image carries
`op7-restored/1` with the generation its source had validated, or `unbound`).
Core compares them as soon as it holds the deployment-wide Core lease, before
any other startup write to the object store: before the Project Mesh
admission-anchor migration, authority recovery, space reconciliation,
scheduled snapshots and audit exports, and before catalog, Analytics and every
other consumer start.
The lease is validated again immediately before each mutation, so a competing
process can never rebind or rebuild state another one serves, and a refused
start leaves no job that could publish to or reconcile against the rejected
object store.

| Binding object | Operational record | Startup |
| --- | --- | --- |
| absent | none (fresh install, first OP7 start) | creates it (create-once); nothing rebuilt |
| absent | bound or restored | refuses `operational_binding_missing` (wiped, replaced or wrong object store) |
| another instance | any | refuses `operational_instance_mismatch` (re-initialized or foreign volume) |
| this instance | bound, same generation | serves unchanged (ordinary restart) |
| this instance | bound or restored, another generation | rebuilds every derived table, OP5 obligations included |
| this instance | restored, same generation or `unbound` | rebuilds derived tables through their owners (OP5 keeps its obligations) |
| unreadable or malformed | any | refuses (`operational_binding_unavailable` or `operational_binding`) |

A same-store rebuild first runs OP5's own index reset, which turns every
absorbed or pending segment of each day checkpoint into a durable obligation
(the day stays `index_backlog` until history lists it), then resets the other
derived tables in one transaction (`reset_derived`). Neither touches
`pending`, so unexported rows and acknowledged-but-unpruned receipts survive.
OP2 then reconciles the catalog from canonical metadata and OP5 reimports
Analytics history; old events keep their own space generation and incarnation
and are never attached to a recreated space. A volume that served the same
object store before OP7 is bound as is: its read models follow the owners'
ordinary restart reconciliation. A refusal changes nothing on the volume or in
the object store.

### What an instance backup covers and restore order

| State | Captured by | Notes |
| --- | --- | --- |
| Authority store (identity, grants, sessions, audit) | authority snapshot (`_system/authority/snapshots/`) | private `local`/`oidc` stores and keys need the Core volume backup |
| Operational DB: unexported and acknowledged Analytics rows, catalog, observations, checkpoints, projections | operational snapshot (`_system/operational/snapshots/`) | derived parts are rebuilt after restore |
| Spaces, Analytics history, binding object | the object store itself | per-space backups and Mesh exports exclude `_system/` |
| Graph LONG documents and indexes | Graph's own storage/backups | unchanged |

Restore with Core and Graph stopped: first the authority store and its private
stores ([fresh-install guide](AUTH17_FRESH_INSTALL.md#snapshots-audit-and-restore)),
then the operational volume, then start Core. A space restore never rewinds
instance history: it starts a new space incarnation and Analytics generation.

### Scheduled snapshots

Core captures through its operational runtime (one `VACUUM INTO` read
transaction on the single worker, then a read-only reopen with the full row
validator), stages the image in a private `.capture-*` directory on the
operational volume, publishes parts of at most 16 MiB as
`<UTC>-<UUID4>.part-NNNN` (each created once and read back completely) and
writes `<UTC>-<UUID4>.manifest.json` last (`version`, `kind`, `instance_id`,
`schema_version`, `size`, `sha256`, `pending_rows`, `exported_rows`,
`captured_at`, `objects`). Only a manifest with all of its parts is a
snapshot; a failed attempt leaves unmanifested parts and is retried after 60 s
with a new key. The job runs at Core startup and daily, independently of the
authority snapshot. Snapshots are not removed automatically: keep complete,
verified sets for the recovery period alongside the matching authority
snapshots. Each one costs about the operational DB size in the object store
(on the SQLite object backend, in Core's object database) and the same free
space on the operational volume while staging. The capture holds the
operational worker for a time proportional to the DB size; concurrent callers
beyond 16 in-flight operations receive `operational_busy`. Recovery point:
accepted rows not yet exported to S3 history after the last snapshot are lost
with the volume.

### Commands

All commands use Core's configuration (`OPERATIONAL_DIRECTORY`, storage
settings) and print one JSON line; refusals print one fixed code.

```sh
# Manual snapshot to an existing private (0700) directory; safe while Core runs.
python -m live_mem.core.operational_backup snapshot --output-directory /data/operational-backups
# Restore into an existing, empty, private directory, then point
# OPERATIONAL_DIRECTORY (or the volume) at it.
python -m live_mem.core.operational_backup restore --confirm-core-stopped \
  --target /data/operational-restored --manifest-key _system/operational/snapshots/<UTC>-<UUID4>.manifest.json
python -m live_mem.core.operational_backup restore --confirm-core-stopped \
  --target /data/operational-restored --snapshot /data/operational-backups/<file>.operational.sqlite
# Only after an explicit decision: see below.
python -m live_mem.core.operational_backup rebind --confirm-core-stopped --acknowledge instance-loss
```

`restore` checks the manifest, every part's size and SHA-256, the whole-image
digest, the schema (exactly this binary's), the full row validator and the
spool counts, and refuses a snapshot of another instance when the canonical
binding names a different one. It stages under `.restore-*` in the target,
marks the image restored while keeping the generation its source had
validated, moves the DB into place and writes
`instance.json` **last**. An interrupted restore leaves a directory that Core
(`operational_identity`) and a rerun (`operational_target`) both refuse; inspect
it, never adopt it. The live volume is never opened by `restore`.

`rebind` is the only way to replace the canonical binding:
`--acknowledge instance-loss` binds this (re-initialized) volume after the
bound one is lost for good, and its accepted unexported events with it;
`--acknowledge object-store-change` recreates a missing binding for a
deliberately replaced object store, after which every derived table is rebuilt.

### Failure, capacity and downgrade constraints

- Disk full, read-only media, lock timeout, corruption and schema errors keep
  OP1's fixed codes; a capture or restore failure never touches the live DB.
  A corrupt live DB is preserved; restore a snapshot into a new directory.
- Restore accepts only this binary's schema (`operational_snapshot_schema`
  otherwise). Older binaries refuse a newer DB. There is no in-place downgrade:
  roll back with a compatible snapshot and binary, never by deleting telemetry.
- The staging directories `.capture-*` and `.restore-*` may remain after a
  process crash; they are never adopted and may be removed by the operator.
- Evidence is process-level (crash, interruption, tampering) on both object
  backends; it is not power-loss or host-loss certification.
