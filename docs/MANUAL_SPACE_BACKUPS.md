# Manual complete space backups (1.7.0)

The Portal's **Space Settings → Backups** creates a single `hivemind-space/2`
`.tar.gz` for one space. There is no scheduler, automatic retention or purge.
The explicit legacy Portal rollback and old MCP calls retain their historical
backup behavior, except the missing-metadata refusal described below; those
points are labelled **legacy, coverage unverified**.
They are never upgraded to complete LONG recovery points by inference.

## Scope and prerequisites

Store-native capture requires a current operator browser session with write
access to the selected active, local common space. Listing and download require
current read access to that explicit common space. Personal spaces, active Mesh
bindings and explicit remote LONG bindings are not admitted by this profile.
The Core lease, store pause and Graph export proof replace the retired installed
maintenance profile; no installation journal is recreated (#1899).

Legacy complete operations retain their installed same-host Core/Graph
maintenance profile and legacy administrator authority. The current complete
archive consumer requires the S3 backend; a SQLite deployment is backed up as
a whole with its stopped Core and Graph volumes, as described in
[Install in production](product/install/production.md#operate-and-recover), not
by these per-space archives. Store-native restore uses the current operator session, the store common-space
lifecycle and the existing maintenance cut. Capture, listing and download are
separate from successful restoration qualification. Archive-supplied
native/private authority is never adopted. Managed personal, explicit remote
LONG and credential-reference bindings retain their separate qualified profiles
and fail closed when unsupported.
This is a transitional `live_mem` Core / `mcp_memory` LONG implementation.

The Core-derived documentary namespace and, when pinned, the Core-owned MID
archive namespace are included. Core metadata and the existing deterministic pin
identify these namespaces; Graph does not decide ownership or protocol truth.
The current embedded URL must match the saved binding, including on restore,
because that URL participates in the MID archive identity.

The archive preserves original object bytes, content type and metadata, SHORT
notes/state/receipts, MID rules/bank/synthesis/recovery data, original LONG files,
retained extracted text, exact applied ontology (including calculated automatic
state), graph, temporal records, vectors and embedding identity. Global token
registries, bearer credentials, deployment secrets and global authority are not
part of a space archive. An empty LONG memory is explicit, never inferred from an
unavailable service. An applied ontology is restored frozen, never recalculated.

## Native internal transport

Store-native archive transport uses the existing reserved Core credential as a
transport, then obtains a read-only Core proof for the exact paused operation,
source incarnation and Core-derived memory namespace. That proof authorizes
streamed export only. Graph holds its existing per-memory maintenance exclusion
while reading graph, vectors and retained text, and rechecks the proof before publishing
the records. Restore and preflight gain no authority from this export proof. A separate
Core restore proof binds the exact admitted archive digest, operation, tenant,
reserved destination and LONG namespace. Graph rechecks that proof and holds
its existing physical maintenance exclusion during preflight/restoration.

Core uses the existing store `all` pause for the source space, drains admitted
SHORT/MID work and requires no unresolved source effect. The store reports
`producer_coverage=declared`; this is not an independent certification of every
external producer. Reads and unrelated spaces remain available. No new account,
service, archive format or identity authority is introduced. The legacy installed
transport remains separate and retains its original qualification requirements.

Native capture waits up to 30 minutes for already admitted source writes to
settle, including worker and LONG work. A failed capture also retries ordinary
resume for up to 30 minutes while such writes settle. No timeout forces a
resume: a still unresolved effect retains the source pause and requires operator
recovery. A conflicting operation remains untouched and does not make the
refused backup itself recovery-required.
Transient audit-clock or store-version conflicts are retried only while this
backup still owns its pause. Polling backs off from 250 ms to at most 5 seconds
to limit work on large audit histories.

## Capture and failure

`backup_create(space_id=..., complete=True)` returns an accepted attempt. The
Portal follows actual durable attempt states: preparing, draining, capturing,
verifying, complete, failed, or recovery required. No simulated percentages.
New selected-space writes close atomically, accepted work drains, and reads and
other spaces continue. Only a verified settled cut can publish a downloadable
complete archive. The uploaded archive is read back before completion. Each
point has an ordinary `space/full-<32 lowercase hex>` identity, separate from
protected compaction preimages. No old point is automatically deleted.

Unknown effects retain the controller and block completion/resume. A restart
never automatically retries capture or reopens a held controller. Use the
operation UUID in Details with the stopped-operator inventory, independently
verified repair, restart and ordinary resume procedure in the maintenance guide.
Deleting a point cannot clear accounting or reopen writes. Incomplete or
recovery-required attempts are protected from deletion. No force/timeout reset.

## Restore

A current native operator can import a complete common-space archive into an
eligible empty destination. The destination is reserved before the API returns
`accepted`; its creator/operator can follow the real `restore_preparing`,
`restoring`, `restored`, `failed` or `recovery_required` attempt through the
existing backup list. The common space becomes active only after the objects
and LONG restoration have been verified. Old native capture points whose only
restore refusal was the previously missing profile use the current capability;
genuine archive constraints remain refused. Installed non-browser recovery
keeps its historical compatibility path.

Download the archive and import it running the **same product version**,
confirming the original space ID. The logical Core/Graph space identity remains;
each restore mints a fresh local catalog incarnation. The source creation
time is retained because it identifies the existing MID archive namespace.
Native complete archives carry explicit MID compaction and ingestion
overrides into the destination's prepared space. Older archives without
overrides inherit the destination settings. An archive with overrides
requires the native restore path so an explicit Off survives recovery.
Source-local preparation markers and bindings never grant destination rights;
the current store creates its own creator grant and preparation marker. Existing source or target
spaces and nonempty namespaces are never overwritten.

Destination eligibility depends on who owns the destination identity (#1532):

- **Native (signed-in Portal) import.** The relational common-space lifecycle reserves a
  never-used identifier for the initiator: an existing, pending-foreign,
  deleted or prefix-occupied ID is refused. Only this destination must then be
  virgin: no object under the space prefix or its LONG namespaces, no Graph node
  carrying its memory ID and no stored vector for it. Other spaces and memories
  may exist on the deployment.
- **Legacy (non-browser) import.** Its v2 registry cannot prove that no stale
  grant names a recreated ID, so it keeps the empty, isolated recovery instance:
  a bucket with other space data, a populated Graph service or any Qdrant
  collection is refused.

A settled failure before any archive data was copied can be retried on the same
native reservation by its creator, with current operator authority and the exact
same archive bytes. The existing store preparation binds its SHA-256. Only its
own verified preparation marker may remain; a different archive, another user,
foreign maintenance, unresolved effects or any restored data refuses the retry.
The ordinary reconciler retains this explicit reservation for its owner.

Both checks run before the restore cut and again under it, so an environment is
not frozen for an ineligible import. **A native import pauses every space's
writes in its tenant for its duration** (drain of accepted writes, then restoration).
The legacy recovery cut covers the whole deployment. Reads continue. Schedule
the operation accordingly. The embedded service URL must remain
compatible with the source binding; validated document URIs may change only to
the target's own S3 bucket. No archive-directed remote source is fetched.

Before target effects: validate the closed archive, bounds, version, all hashes,
namespace ownership, originals/text linkage, graph/ontology/temporal state and
embedding identity, then prove target absence again under the target write cut.
Target writes remain closed while accepted work settles. Retained objects are
restored and read back, then LONG projections, then Core `_meta.json` activation
last, with a local backup-origin record naming the exact uploaded archive hash,
its declared capture time, authorization time and the locally captured authorizer.
The backup source/ref/times are visible in restore attempts and space/catalog
metadata; authorizer details are private to current manage/admin callers in
space-info and backup-list. The catalog and generic metadata exports omit them.
Complete archive download requires manage/admin before read and at publication
when it carries private authorizer attribution; other verified archives remain
reader-downloadable. Verified bytes are never rewritten. Archived attribution is replaced.
Legacy credentials resolve their registered owner email and a stable nonsecret
credential reference from the real registry; bootstrap is typed separately.
Local declarations remain
unauthenticated, and unavailable human attribution is never invented. The old
local deletion receipt is skipped. Analytics uses a fresh generation. Any uncertain or partially completed
activation remains operator-recovery required; there is no automatic cleanup or
rollback which could lose recovery evidence.

Existing recovery refusals remain binding: SHORT event receipts needing the
separate qualified recovery path and Project Mesh state are retained in capture,
but cannot be imported through this local path. Details expose this reason;
records are never omitted to make import pass. Native/private authority is not
adopted from an archive. Graph remains derived, never protocol recovery truth.

## Transfer and bounds

The Portal uses the authenticated binary `/api/backups/archive` transfer and the
existing backup tool authorization funnel. It does not enlarge ordinary JSON API
limits. Imports require a custom same-origin header and fresh authority before
and after reading the bounded body. Interrupted requests are not proof that a
restore did not start; refresh attempts before retrying.

The complete binary path has no 64 MiB whole-archive ceiling. Originals and
archive bytes are staged in private temporary files and transferred in 1 MiB
blocks; S3 upload uses SDK multipart when needed. Verification reads every
member and hash without keeping another decompressed copy. Browser downloads
use the browser attachment manager, including Firefox, rather than a full Blob.
The initial availability check is not proof that the file was saved: inspect
the browser's download result. The final GET authenticates again, checks current
space access and any private restore attribution, and honours the same
deployment-mode/epoch precondition in its URL. That precondition contains no
credential and grants no access.

A complete archive has no member-count and no total-size limit (#3762): capture
pages the source listing and stages each object in a private file, the archive
is written and verified member by member, and restore writes and reads back one
object at a time. The limits that remain protect individual processing units,
format grammar and archives supplied by a user: a 64 MiB manifest (the manifest
lists every object, about 200 bytes each, and states how many members follow, so
an uploaded archive cannot carry more members than it declares however well it
compresses), a 64 MiB JSON record, USTAR's 8 GiB-minus-one-byte member size, the
closed member-name grammar, every digest, and the free disk space of the
transfer's temporary directory (`backup_temporary_capacity`), which also bounds
what a compressed archive may expand to. Memory holds the object listing (key,
content type, metadata, path), never object content. A restore is not
resumable: it needs an empty target, writes every object, reads it back, and
activates the space only with its final `_meta.json`; a failure after the first
write leaves the space inactive and the attempt in `recovery_required`, as before.
The manifest names every member and is validated, once, before any other member
is read: a member it does not declare is refused at its first header. On the
SQLite profile Graph's own LONG object transport keeps 10,000 objects per
namespace: an archive above it is refused at admission, before any target write.
The in-memory compatibility codec keeps its 10,000 members, 512 MiB and 8 MiB
manifest. LONG v2 is NDJSON, validated using a disposable private SQLite index for
cross-record references. Graph records stream through the driver's pages;
Qdrant exports and restores bounded batches, with no 100,000-point collection
ceiling or complete JSON snapshot in RAM. Original text, ontology, provenance,
temporal records and embedding identity still validate before target effects.
The index is neither protocol truth nor a resumable job or new storage backend.
Neo4j restore writes each validated record through the existing import queries.
The internal LONG request has a 1,800s timeout: the physical proof exercises large
vector payloads, not a 100,000-node Neo4j graph. A slow or much larger graph can
exceed that duration and retain recovery-required protections; no unmeasured
graph-throughput guarantee is claimed.

Actual temporary filesystem capacity governs large archives. Keep room for
staged data plus the compressed archive during capture, or the uploaded archive
plus staged data during import, and for LONG's temporary validation index. Each
active download also stages its own archive copy. Size the shared temporary
filesystem for concurrent operations: downloads and imports can coexist, each
with up to `BACKUP_TRANSFER_CONCURRENCY` active transfers per Core process. A
minimum free-space floor of max(1 GiB, 5% of filesystem capacity) is kept,
including checks while copying/compressing, so staging refuses before using the
stores' remaining headroom. `BACKUP_TRANSFER_CONCURRENCY=1` admits one staged
HTTP download and one administrator import simultaneously per Core process, in
independent pools. A saturated direction receives 429 `backup_transfer_busy`
before body/tool work, with no automatic retry. Set a positive integer in `.env`
and restart Core to change both capacities; Configuration reports the consumed
value and can prepare an inert `.env` preview. This limit covers HTTP transfers,
not backup creation or the detached restore worker, which retain their existing
maintenance and empty-target guards. Filesystem I/O can still refuse
if other processes consume capacity. `TMPDIR` can point each service to an adequately sized
private mounted filesystem. No quota manager or new scheduling service is added.
Failed or interrupted work never publishes a complete point or clears unknown
effects. Temporary files are removed only after their actual local workers stop.

Existing `hivemind-space/1` archives remain importable with their original LONG
snapshot representation. New v2 archives are explicitly refused by older
readers that only know v1. Product-version checks still apply to both formats.
MCP's small base64 compatibility calls retain their bounded JSON transport;
large complete points use `/api/backups/archive` (`backup_binary_transfer_required`
from `backup_download`), not unbounded base64 JSON.

A legacy (timestamp-form) snapshot is still archived in memory, under bounds
checked on its listing before any content is read: at most 20,000 objects and
64 MiB of stored bytes, otherwise `backup_archive_capacity`. Each object is then
read with a bound equal to what is left of that budget, so an object larger than
listed is refused before its bytes are kept. Building one is admitted per Core process with the
same `BACKUP_TRANSFER_CONCURRENCY` capacity, from any route (`/api/tool`, MCP or
the archive route), and a saturated process answers `backup_transfer_busy` with
no queue. Compression runs off Core's event loop and keeps its slot until it has really
finished, even if the request is cancelled. An archive-route check
(`X-Hivemind-Archive: check`) authorizes and lists the snapshot but never reads,
compresses or encodes it; a personal space's check uses its reader's inventory.

Only the exact archive route has the 30-minute transfer timeout, binary-body
CRS exception and streaming-response exemption. Imports accept
`application/gzip` or `application/octet-stream`. URI/header inspection, rate
limiting, same-origin import protection and ordinary API/MCP bounds remain.
Capacity refusal publishes no complete point. Tar members use fixed opaque
regular USTAR names, never original object keys as extraction paths. Links,
extensions, traversal, duplicate/unlisted members and mismatched bytes are
refused; no tar filesystem extraction is performed.

Legacy ordinary backups without `_meta.json` now refuse before all effects
(`backup_metadata_invalid`). The old payload-only restore could record its
authorizer only in the response; every completed restore must instead persist
that attribution. No metadata marker is fabricated to bypass this requirement.
Missing, malformed and null markers refuse in ordinary and unsafe paths before
any copy, generation or forward effect. This is an intentional correction of
legacy admission; valid metadata without `created_at` remains supported.

## Space page (Space V2 Settings, #1519)

The Space V2 Settings tab shows the same backups for its own space, read only
when the tab is opened. It consumes the services above without changing them.
Since #2118 the deployment-wide Backups page is retired: Settings › Backups is
the only list, summarized on the card and opened in a drawer by **View
backups**.

- **Create backup** (administrator token, or a deployment operator holding
  write on the space, the server's own rule) requests a complete archive;
  progress states appear in the list and follow the page refresh.
- **Download** uses the authenticated archive transfer for verified and
  legacy points. A failure is reported on the page and nothing is saved.
- On an authority-store deployment, a retired space's ID stays reserved.
  Historical copies are retained and require a match to the active
  incarnation for ordinary backup access. The old Portal or MCP legacy
  recovery procedure applies only to its separately supported legacy profile.
- Import a **complete archive** from **Create space → Start from → A complete
  archive** on a destination where its original ID has never been used.
  The wizard follows the import status (state, operation ID, write pause),
  refreshed every 5 seconds until it ends. After closing the dialog, use
  **Archive import status → Find import** on the same ID to follow it.
- **Delete** a backup (manage) and **Delete this space** (manage) both require
  typing the space ID. A partial space deletion shows its recovery details and
  stays on the page; only a confirmed deletion returns to Spaces.

Every answer is shown as confirmed, refused, partial or unknown. An unknown
outcome (lost response) is never retried automatically: refresh and inspect
before acting again. Listing and actions remain subject to the caller's current rights; the native
shared-session rules are described below.

## Shared Portal session (native integration, #1616)

The backup handlers and binary transfer accept the same native browser session
as the Portal. Source listing and download use current read rights, ordinary
snapshot creation uses current write rights, and deletion uses current manage
rights. Complete capture additionally requires the session's current deployment
operator capability. Rights are re-evaluated against the current registry and
session ceiling, including after asynchronous reads; login grants no blanket
legacy administrator permission. A lost grant blocks later effects, without
undoing already issued calls or erasing recovery evidence.

The existing native personal-agent snapshot path and its limits remain; the
same human session can list/download its complete personal snapshots, including
opaque bytes. Partial personal copies stay hidden. Complete space archives keep
their current qualified common-space profile.

Human restore attribution uses the existing credential actor shape, with the
nonsecret session reference and user identifier. It contains neither cookie nor
CSRF value. No archive format or attribution schema change is introduced.
The current archive formats, compatibility bounds, streaming slots and held
recovery controllers remain unchanged. Rolling back the backup adapter removes
its browser capability; it does not remove or rewrite existing archive records.

Native import uses the authority store described in Restore. It validates the
archive, reserves a never-used common-space ID and creates its explicit local
creator grant before returning `accepted`. That reservation is inert until all
physical data is verified and activation commits. Archive grants, source-local
bindings and source preparation markers supply no destination authority.
Original note bytes and authorship remain intact; this is not a human SHORT
authoring API.

The attempt retains its operation, tenant, source creation time and archive
digest. Its current operator/creator can follow preparation and held recovery
through the space-filtered backup list of the space's Settings. This view grants no
read access to the inactive space's contents or archives. Ordinary resource
rights apply after activation. Failure Details retain a closed error code;
exception text and secrets are never copied there.

Before archive effects, a failed attempt settles and resumes its owned pause.
The same creator can retry identical archive bytes on that inert reservation;
its retained store preparation and exact marker are checked again. Known
conflicting maintenance and unresolved tenant effects are refused before a new
reservation. Different or already restored content is never overwritten.

After possible data effects, retain the original attempt, partial S3/Graph
namespaces and held controller. Use the existing maintenance workflow:

1. Stop Core, Graph and the worker so the old producer cannot continue. Preserve
   its original archive and recovery data; independently inspect the affected
   namespaces. Do not edit the authority database or delete a marker.
2. Restart Core with its retained authority/private volumes. Its later serving
   incarnation must pass the existing lease quarantine. Leave Graph/worker
   stopped during the operator decision.
3. Run `python -m live_mem.core.maintenance_cli status --operation-id OPERATION_UUID`
   with the existing protected internal credential configuration. The
   `pending_restore` list supplies the exact `event_id` and target space.
4. After inspection, run `python -m live_mem.core.maintenance_cli settle --event EVENT_UUID --outcome refused --reason "Inspected incomplete restore; old producers stopped"`.
   This is a refused-only decision: it abandons that producer's commit and leaves
   the target inactive with its data intact. A live/old Core or a forged
   committed outcome is refused. It does not certify that no bytes were copied.
5. Run `python -m live_mem.core.maintenance_cli resume --operation-id OPERATION_UUID`,
   then restart Graph/worker. Ordinary writes to other spaces resume. An
   incomplete target remains inactive; its nonempty namespaces cannot be replayed
   or adopted. Restore that archive on a separate virgin target when required.

Activation and `backup.restore committed` share one store transaction. If that
commit is already present and only resume/status publication was interrupted,
use ordinary `resume`, without fabricating a settlement. Status derives the
successful restore from that commit and distinguishes a remaining pause.
Ordinary reconciliation never activates or retires these explicit restore
reservations. Deleting an attempt or marker never clears unresolved accounting.

The backup adapter adds no authority schema or parallel recovery authority.
Keep the matching authority/private volumes and supported product version when
performing a binary rollback; see [Native lifecycle](NATIVE_SPACE_LIFECYCLE.md).
