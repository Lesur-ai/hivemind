# Core SQLite object storage (LS1)

Core can persist its existing objects in a private local SQLite file instead of
S3. Select the backend explicitly at process startup; the default remains `s3`.
Changing authentication mode never changes storage. SQLite selection does not
import or migrate existing S3 objects.

This is the persistence component of #1430: Core (#1431, LS1), Graph LONG
documents (#1432, LS2, see [Graph documents](#graph-long-documents-ls2)) and the
Core–Graph authority check (#1433 and #1777, LS3, see
[authority check](#coregraph-authority-check-ls3)). The former LS4 local backup
bundle and LS5 import command were built on the retired JSON Root registry and
were removed with it (#1731); back up a SQLite deployment as described in
[Install in production](product/install/production.md#operate-and-recover). The
assembled zero-S3 installation qualification remains LS6. Do not describe these components alone as a supported
complete zero-S3 stack. The `live_mem` and vendored
Graph module names are transitional import boundaries, not new storage engines.

## Configuration

| Setting | Contract |
| --- | --- |
| `STORAGE_BACKEND` | Exactly `s3` (default) or `sqlite`; captured once by Core's factory |
| `SQLITE_PATH` | Absolute, resolved path to a regular file in an existing private directory on a supported local filesystem |
| `SQLITE_DEPLOYMENT_ID` | Canonical UUID identifying one installation, shared by its workers only |
| `SQLITE_CREATE` | `false` by default: missing storage refuses startup. Set `true` only for explicit first creation, then return to `false` |
| `SQLITE_BUSY_TIMEOUT_MS` | 1–10000; default 2000 ms, shared pre-transaction writer-admission and SQLite lock budget |

SQLite requires `HIVEMIND_MESH_ENABLED=false` and S3 endpoint, access key, secret
and SSE settings to be unset. Contradictory settings refuse startup. Keep the
existing authentication/ingress requirements, including loopback-only admission
under `HIVEMIND_AUTH=off`. Backend choice and auth mode are independent.

Create the directory privately (`0700`) before first initialization; database,
rollback journal and kernel writer-lock sibling must remain private (`0600`).
Keep the same deployment UUID across restarts and worker processes. A different
UUID refuses before object writes. Never copy that UUID/configuration into a
second independently operated writable installation. A missing, empty, unknown
schema or corrupt existing database is an error, never a fresh replacement.
Do not leave `SQLITE_CREATE=true` as an automatic recovery strategy.

Admitted filesystem families: Linux ext2/3/4, XFS, Btrfs, ZFS and local container
overlay for existing stores only; macOS APFS/HFS. Fresh creation on overlay
refuses so a missing persistent volume cannot create an empty replacement.
Unknown, network, FUSE and memory filesystems refuse.
Container data must use a persistent local volume; an image's writable layer is
not a production persistence strategy. Symlinks, hardlinked database files,
nonprivate files/directories and file replacement during use refuse. Filesystem
identity is checked at each connection. The owner of the private directory and
host kernel remain trusted; this does not fence a malicious operating-system
administrator. A separate Graph database must use its own path/access boundary.

The authority store's maintenance commands (snapshot, audit verification and
export, restore, auth mode) are described in the
[fresh-install guide](AUTH17_FRESH_INSTALL.md) and [Local mode](LOCAL_MODE.md).
When the snapshot restore library reads a published authority snapshot from Core
object storage, SQLite reads each artifact in one transaction, bounded by the
manifest size and the 64 MiB object limit. The manifest SHA-256 must match before
staged verification and empty-store adoption. The maintenance CLI still takes
a snapshot file.
Changing the auth mode never switches the storage backend. LS3 supplies Graph's
authority check (below), and the assembled fresh local profile and
qualification are LS6.

## Core–Graph authority check (LS3)

With `STORAGE_BACKEND=sqlite` Graph never reads Core's registry or auth-mode
record from a bucket, and never opens Core's database. Graph reads Core's
`STORAGE_BACKEND` (the shared `.env` provides it) only to locate that
authority; its documents follow `GRAPH_STORAGE_BACKEND` (LS2). For the local
profile set both to `sqlite`, and set:

| Setting | Service | Contract |
| --- | --- | --- |
| `HIVEMIND_INTERNAL_PORT` | Core | Machine-only listener port, default `8003`, distinct from `MCP_SERVER_PORT` |
| `HIVEMIND_CORE_INTERNAL_URL` | Graph | That listener's origin with an explicit port, for example `http://hivemind:8003` |

Core's supported entrypoint (`python -m live_mem`) serves both sockets from one
server, lifespan and maintenance window. Requests are routed by the socket that
accepted them, never by headers or peer address. The internal socket serves only
Graph's authority-store `check` (#1777) and, under `HIVEMIND_AUTH=off`, Graph's
two complete-backup proofs (`backup-authorize`, `backup-restore-authorize`,
#2914) under the same machine-credential admission; the published listener, the WAF and the
`HIVEMIND_AUTH=off` ingress never serve it, and that ingress still refuses every
credential. Do not publish or proxy the internal port. A `uvicorn --factory`
launch opens no internal socket, so Graph fails closed.

Core authenticates the presented machine credential against the authority store
and answers the admitted `auth_mode` and `auth_mode_epoch`. Core writes nothing
on this path. The former Root registry observation
(`POST /_internal/local/v1/observation`) was retired with the JSON Root registry
(#1731): it reads nothing and answers a fixed refusal.

The first answer pins Graph's serving window; a later different mode or epoch
refuses until Graph restarts. Request validation,
job start, construction effects and every final promotion (queued jobs, unmarked
work as its historical on/0 window, synchronous ingestion and reindex) check
again; nothing is cached as an allow. The configuration diagnostic also
authenticates through Core, and no bucket fallback remains. Native Graph presents its configured transport
credential. Non-native Graph presents the machine bearer it is validating;
ingestion jobs keep it in memory with the job (never in a payload, cleared when
the job finishes) and lose it with the in-memory queue on restart. In this
profile Graph admits only that header machine credential: no bootstrap key,
cookie, query token, login or loopback bypass.

Core unavailable, refused, corrupt or racing answers deny the request or
hold the job (`mode_unverifiable`, or `mode_changed` for another window), never
an S3 fallback. With `STORAGE_BACKEND=s3` and `GRAPH_STORAGE_BACKEND=sqlite`,
Graph has no Core check and its S3 authority readers refuse (LS2), so it
authenticates nothing. Change the auth mode with the offline store command in
[Local mode](LOCAL_MODE.md#change-mode-offline). Proofs and attack questions are
recorded in the private PLAN-1433 and PLAN-1777 design records.

## Object and durability contract

`hivemind_storage.sqlite.SQLiteObjectStore` is the shared primitive, independent
of Core and Graph. It stores opaque UTF-8 keys (up to 1024 bytes), BLOB content
(up to 64 MiB), content type, bounded string metadata, UTC modification time,
SHA-256 content integrity and a fresh opaque revision on every successful write.
Core's existing exact-I/O bound remains 32 MiB; the shared primitive accommodates
Graph's current 50-MiB document limit without routing Graph in LS1.

`get`, `put`, `delete`, `copy` and `list_page` preserve object boundaries.
Create-if-absent and revision-conditioned updates/deletes run in SQLite write
transactions. Identical bytes still receive a new revision. Delete/recreate
never makes a stale revision current again. Missing GET returns absence;
unconditional missing delete is a no-op; missing copy source is an error.
Copy preserves bytes/content type/metadata and creates a new destination revision.
Keys are SQL BLOB values, never interpreted as filesystem paths.

Listing uses an indexed byte-lexical prefix range, an exclusive `after` or opaque
prefix/delimiter-bound cursor and at most 1000 entries per page. Prefix grouping
seeks past entire groups. HEAD reads metadata and object length without loading or hashing the BLOB.
No live cursor/connection escapes a call. Pagination
has ordinary object-store consistency, not a snapshot spanning page requests.
Do not alter or reuse a cursor with different prefix/delimiter parameters.
The cursor binds those parameters by digest and stays below Core's 4096-character
limit even for maximum-length UTF-8 keys; it does not repeat escaped prefixes.
Core's existing bounded inventory, nested-key and missing-metadata rules apply.

Use rollback journal `DELETE`, `synchronous=EXTRA`, `fullfsync=ON`, no mmap and
bounded connections/transactions. `EXTRA` syncs the directory after the rollback
journal is unlinked at commit, as required by the
[SQLite synchronous contract](https://sqlite.org/pragma.html#pragma_synchronous).
The shipped pinned Python image was measured
as SQLite 3.46.1 (Debian trixie; 3.40.1 on bookworm until #2214). WAL is
deliberately not enabled: SQLite documents the
[WAL-reset corruption race](https://sqlite.org/wal.html#the_wal_reset_bug) on that
runtime too, since the fix is in 3.51.3 with backports to 3.44.6 and 3.50.7 only.
There are no WAL checkpoints; completed rollback journals are removed,
and free database pages are reused without vacuuming or per-mutation snapshots.
A future switch to WAL needs a verified fixed library and its own qualification.

The linked SQLite must be 3.41.0 or later and must pass an integrity-check
probe; otherwise the runtime check answers `store_runtime` and the image build
fails. SQLite 3.40 reports a valid row as `NULL value in <table>.<column>` from
`quick_check` and `integrity_check` when a `WITHOUT ROWID` table declares a
`NOT NULL` column outside the key before a key column. No LS1 table has that
shape, but the authority store's `group_members` does: on 3.40.1 an authority
store holding one group member refuses to open (#2214). Measured on that shape:
3.40.1 affected; 3.41.2, 3.44.2, 3.45.3, 3.46.1 and 3.53 unaffected; 3.40.0,
3.41.0 and 3.41.1 not measured, which is why the probe decides, not the version
number alone.

A private sibling `.writer-lock` provides bounded kernel admission before a
write transaction to avoid busy-handler starvation among concurrent workers.
It stores no index, history or protocol state and is released by the kernel on
process death. Waiting for admission is not a mutation retry. A successful
mutation returns only after durable SQLite commit; commit errors propagate and
are never blindly retried. Disk full, read-only, corruption, lock timeout and
unsupported runtime/schema produce fixed store errors. No in-memory fallback.

Core retains owned handles, cancellation shielding, root mutation guards,
physical generation routing/admission, commit receipts and ambiguous-outcome
reconciliation. Local completion is not an application authorization or remote
ACK. Database transactions do not replace queue, lease, term, fencing, staging,
manifest, `BANK_COMMIT`, retention, local-mode or journal contracts. Mesh stays
disabled with SQLite; existing direct-S3 Mesh behavior remains separate.

SQLite does not encrypt data. Existing protected payloads stay protected; use
an encrypted/protected local volume when encryption at rest is required. No
universal application encryption or key rotation is introduced. Never copy a
live database file as a complete application backup: stop Core and Graph and
follow [Install in production](product/install/production.md#operate-and-recover).

## Graph LONG documents (LS2)

The embedded Graph service can keep every LONG object input in its **own** SQLite
file instead of S3: original documents, retained extracted text, the per-memory
ontology configuration, Graph backup artifacts and the health probe. Selection is
explicit and captured once at startup; the default remains `s3`. Graph reuses the
shared `hivemind_storage` primitive (the image ships the same package as Core) and
the exact upload, download, listing, reindex-inventory, archive, retry and cleanup
code S3 deployments run; only the object client differs.

| Setting | Contract |
| --- | --- |
| `GRAPH_STORAGE_BACKEND` | Exactly `s3` (default) or `sqlite` |
| `GRAPH_SQLITE_PATH` | Absolute path of **Graph's own** file in a private (`0700`) directory on a supported local filesystem |
| `GRAPH_SQLITE_DEPLOYMENT_ID` | Canonical UUID of the Graph document database; never Core's |
| `GRAPH_SQLITE_CREATE` | `false` by default; `true` only for explicit first creation |
| `GRAPH_SQLITE_BUSY_TIMEOUT_MS` | 1–10000; default 2000 |
| `GRAPH_LEGACY_S3_BUCKETS` | Comma-separated bucket names a migrated store may still reference; empty (default) refuses every `s3://` reference |

Core and Graph read the same `.env`, so Graph deliberately does **not** read
`STORAGE_BACKEND` or `SQLITE_*`: reusing Core's names would point Graph at Core's
file. A Graph database must have its own path and UUID; Graph additionally refuses
to open a database that already holds Core's namespaces (`_system/` or a space
`_meta.json`), because it must never be able to write Core authority. With
`sqlite`, S3 endpoint and credentials must be unset, and no S3 client, setting or
network call exists on the document path. Graph's token/mode check follows
Core's `STORAGE_BACKEND`: with `sqlite` it uses Core's machine listener
([LS3](#coregraph-authority-check-ls3)); with `s3` the S3 authority readers
deny when Graph's documents are local, instead of dialing S3. The assembled
local operator profile remains LS6.

**References.** A document is referenced by an opaque, backend-neutral logical
reference under `hivemind-doc:<memory>/documents/`, which names no bucket,
endpoint, host path or deployment. New ingestions retain an original per
document generation. Previously stored references remain readable. The S3
backend keeps emitting `s3://bucket/key`. One resolver
(`DocumentReferenceResolver`) turns any stored reference into an authorized
key. It never URL-decodes, follows or fetches a
reference, refuses other memories, traversal and foreign schemes, and accepts a
legacy `s3://` reference under `sqlite` only when its bucket is named in
`GRAPH_LEGACY_S3_BUCKETS` (the mapping seam migration LS5 consumes; it moves no
data). Listing, orphan audit, backup validation and reindex all go through it;
reindex matches graph and inventory rows by resolved key.

**Behaviour.** Document IDs, content hashes, source provenance, object limits
(50 MiB per document, 64 MiB per stored object), metadata, deterministic
byte-lexical listing and the absence-versus-failure distinction are unchanged: a
missing key is `FileNotFoundError`/`missing`; busy, full, read-only, corrupt or
over-limit stores are distinct fixed-code errors that never carry a path, key or
payload, and an unconfirmed delete is reported, never acknowledged. There is no
presigned URL: `get_signed_url` is refused locally and downloads go through the
existing authorized `document_get` path. Original bytes are never reconstructed
from graph or vector projections. A Graph backup artifact above the 64-MiB object
limit is refused with `store_limit`.

SQLite is not encryption; existing protected payloads stay protected and no
universal application encryption is introduced. Graph and Core do not share a
transaction: Graph's document database commits independently of Core and of
Neo4j/Qdrant, and the existing ordered pipeline with compensating deletes remains
the only cross-store consistency mechanism.

## Focused evidence and limits

The LS1 PLAN freezes four independent processes writing 250 ×4-KiB objects each,
with bounded concurrent listing; separate create/update/delete races, crash
before/after commit, cancellation, stale revisions/ABA and failure admission.
The large-object witness uses a 50-MiB binary, a 32-MiB exact object and 100000
four-byte Unicode characters. The image build reports the actual SQLite
version/source, not a Python-version inference.

Post-review measurement with `EXTRA`, on the built rootless image (Python
3.14.8, SQLite 3.40.1, Linux 6.12.76/LinuxKit ARM64, private local Docker volume):
1000 concurrent small writes took 5.27 s; transaction p50/p95/max were
4.67/110.32/297.89 ms. Worker peak RSS was 29.3 MiB; the large-object process
peaked at 226.4 MiB. Database bytes small/delete/reuse were all 4,698,112;
after large objects the database was 91,148,288 bytes, with no retained journal.
All original frozen budgets pass (60s total, p95 <500ms, <512MiB/process).

The same built image, with networking disabled and S3 client construction
forbidden, passed actual Core space creation, SHORT write/read, standard MID
bootstrap, a 32-MiB exact object, journal and local-mode restart. A separate
image run without a persistent volume refused fresh creation on overlay before
creating a file. These are source-bound component proofs, not assembled
Graph/RC, multi-platform endurance or power-cut certification. Per-connection
`EXTRA` verification protects the rollback-journal commit point by construction;
the process-death witness alone cannot prove power-loss behavior.

Real external S3 parity requires operator-authorized test storage and its own
source-bound results. SQLite/fake evidence is never a substitute. Preserve
required CI and complete frozen-RC qualification independently of these focused
local witnesses.

## Separate operational persistence (OP1)

Core also owns the mandatory [operational store](OPERATIONAL_STORE.md), using a
separate private volume and relational schema on **both** S3 and SQLite object
installations. It reuses LS1's connection/filesystem/durability base, not its
opaque `objects` table. Backend selection, auth mode and optional Analytics
collection never disable the catalog component. Operational provisioning,
readiness and pending-export recovery are specified in that contract; do not
replace or rebuild its DB as though all its contents were disposable cache.
