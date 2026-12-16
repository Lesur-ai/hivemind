# Hivemind Deployment Guide

Version: see the repository [`VERSION`](../VERSION) file.

This guide is the canonical operator-facing document for deploying Hivemind.
It documents the unified Docker Compose stack, the hardened defaults enforced
by the WAF route table, and the secure operator steps every production install
should apply. The relevant decision boundaries are summarized in the
[public architecture contracts](ARCHITECTURE_CONTRACTS.md).

## Prerequisites

- Docker Engine 24+ with Docker Compose 2.17.0 or newer (`up --wait` is used)
- An external S3-compatible object store (AWS S3, Dell ECS, a MinIO you
  operate, etc.) with a bucket dedicated to this instance. Hivemind bundles no
  S3 server, including for development. The service must apply Hivemind's
  writes exactly: atomic `PutObject` and `DeleteObject` accepting the
  `If-None-Match`/`If-Match` headers Hivemind sends (honored or ignored), exact
  reads, complete paginated LIST and ordinary multipart upload, see the
  [storage witness](S3_DESTINATION_ADMISSION.md#conditional-write-witness).
  Hivemind serializes its own memory effects (#1826); on a provider that ignores
  conditions the witness's accepted residual applies, so keep important data on a
  provider that honors them. Hivemind is the sole authoritative writer for live notes, banks,
  and Hivemind protocol state under the configured bucket
- TLS termination capability — either via Caddy's built-in Let's Encrypt
  or via an upstream reverse proxy
- No separate long backend to supply: the embedded Graph Memory runtime
  (plus Neo4j and Qdrant) ships in the default compose stack as a
  mandatory, derived-only, non-authoritative component (ADR-0019 / ADR-0010).


## Authority store upgrade to schema 7

Existing SQLite and PostgreSQL stores using an earlier schema require an offline
upgrade before starting a Core image that requires schema 7. Stop Core and its
workers, preserve a pre-upgrade backup and use the new image or checkout. Run one
command for any store at schema 1 through 6. From 1.7.2 (schema 5), it
applies steps 6 and 7 in order.

```bash
python -m live_mem.core.maintenance_cli migrate --to-version 7 \
  --confirm-core-stopped --output-directory /path/to/private-snapshots \
  --store-path /path/to/authority.sqlite
```

The command verifies the audit chain, writes and reads back one snapshot of
the starting store, then commits each step with its own `authority.migrate`
event. It verifies the full chain and checks integrity at the end.

Schema 5 adds the per-tenant Claude Auto-connect domains; every tenant starts
with an empty list, which admits no Claude assertion until an operator sets it
(see [Claude Auto-connect domains](AUTH17_OAUTH_MCP.md#claude-auto-connect-domains)).
Schema 6 adds the hosted Dynamic Client Registration profile that operators set
in the Portal. It starts empty: a `dcr` object in the OAuth policy file keeps
serving until an operator saves a profile (see
[Enable hosted Dynamic Client Registration](AUTH17_OAUTH_MCP.md#enable-hosted-dynamic-client-registration)).
Schema 7 (#3727, the step of #3721) makes automatic consolidation follow the
instance setting `AUTO_CONSOLIDATION_THRESHOLD`: the deployment runs it under
its own identity, with no user consent and no run quota. The step adds each
space's own setting (`space_auto_consolidation`), present or absent, and
converts the 1.7 consents with one rule: an active consent (`revoked_at` NULL)
with an explicit threshold (`0` or a number) for the space's active incarnation
becomes the space's setting; every other row (a `NULL` threshold, any revoked
row, including an operator stop and a removed member, a stale or retired
incarnation) leaves none. Every consent row is then deleted and
`consolidation_consents` is closed to writes. The step records the number of
settings it wrote as `count` in its `authority.migrate` event. A read-only
`migrate-preflight --to-version 7` (same store options) reports
`automatic_consolidation: {converted, dropped}` without changing anything.
**After the upgrade, every space without a setting starts consolidating
automatically** (see
[Automatic consolidation after 1.7.3](product/operate/upgrade.md#automatic-consolidation-after-173)).

For PostgreSQL, replace `--store-path` with `--postgres-dsn-file` and
`--postgres-schema`, and use a `pg_dump` compatible with the server.

If a multi-step upgrade fails, keep Core stopped. The error names the snapshot and reports
the current schema version if readable. If step 7 rolls back, the store stays
at schema 6. Correct the cause and repeat the same command to continue from
there. Each retry takes a new snapshot. To return to 1.7.2, restore the first
schema 5 snapshot with its manifest and matching binary into an empty store.
Going back discards subsequent changes.

Claude Auto-connect admits at most 16 unrevoked, unexpired Claude access tokens
per owned agent. Revoking a token frees a slot immediately. Qualify the real
connector's exchange cadence and the issuer's JWKS cache headers before enabling
trust in production.

## Consolidation-journal upgrade (unreleased, #1363)

1. Keep the normal pre-upgrade backup. No journal backfill, bank rewrite,
   mandatory space/rules migration or LONG format change is needed.
2. Verify the storage backend supports conditional `If-None-Match: *` creates
   and conditional pending-marker deletion (native deployments retain their
   existing qualified MID owner boundary). Pending-work capacity, unknown
   interrupted-state drift or write failures preserve notes and refuse further
   effects. Applied history is not scanned during new consolidation.
3. On a test space, consolidate a new note and open **Memory → MID → History**.
   An old space without new consolidations must show an explicit empty history.
4. Review/adopt updated templates explicitly if desired; existing rules are
   never replaced automatically. Include retained sources in storage/backup
   sizing. Purge needs a separately authorized qualified maintenance operation;
   backups and versions can retain/reintroduce history.

See [the reader, retry and purge contract](CONSOLIDATION_JOURNAL.md).

## Recoverable SHORT trash upgrade (unreleased, #1211)

1. No migration: notes consumed before the upgrade are not in the trash (for
   those, see the conditional S3-versioning workaround in
   [SHORT_TRASH.md](SHORT_TRASH.md)).
2. Set `SHORT_TRASH_RETENTION_DAYS` (whole days, 1–3650, default 30) once for
   the instance; it applies to every space and to existing entries at their
   next evaluation.
3. The same conditional `If-None-Match: *` create as the journal is required;
   without it, consolidation keeps every source and reports
   `trash_retention_failed`.
4. Size storage and backups for one extra copy of every consumed note during
   the retention window. Expiry is not secure erasure.

## Upgrade to 1.6.3

1.6.3 changes what LONG stores for new ingestions and what `long_query`
returns; it needs no migration, reindex or reingestion.

1. **Keep a pre-upgrade copy.** Before the first 1.6.3 start, keep a copy you
   can restore in isolation: Hivemind backups of each space (`backup_create`),
   the native LONG backups of each memory taken with 1.6.2, and, for a
   complete copy, the stopped `neo4j_data` and `qdrant_data` volumes together
   with the S3 state. A memory that receives any document ingested by 1.6.3
   (or any occurrence record) is backed up in format `1.1`, which 1.6.2
   refuses; there is no downgrade path for that data.
2. **Rebuild both images together** (Hivemind and the embedded Graph Memory)
   from the same 1.6.3 source, then recreate the stack. Do not mix a 1.6.3
   image with a 1.6.2 one.
3. **Keep the default** `TEMPORAL_OCCURRENCE_EXTRACTION=false`
   ([LONG temporal occurrences](#long-temporal-occurrences-experimental)).
   With it, the extraction request is the 1.6.2 one: no additional extraction
   output is requested and no temporal field can reject a document. Each new
   document additionally keeps its exact extracted text in the LONG storage
   (`<memory>/extracted_text/`). `true` is experimental: it can reject whole
   documents and costs more.
4. **Existing data stays readable as is.** Passages indexed before 1.6.3 keep
   their embeddings and receive bounded structural context from their retained
   originals at read time (`annotation_origin: legacy_unannotated`); see
   [reading existing LONG chunks](MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md#reading-existing-long-chunks-without-reingestion).
   Stored relations return their real endpoints without re-extraction.
   Reingesting a document is optional and is a normal, separately planned
   `long_ingest` operation.
5. **Check `long_query` consumers.** Each passage now carries its wording in
   several fields (`text`, `chunk_text`, `indexed_text`, `source_spans[].quote`)
   plus `source_context`. A client that forwards passages to a model should
   pass `rag_chunks[].text`, which already renders the source context;
   serializing the whole response repeats each passage and can roughly double
   the prompt size. Relations replace the `"?"` target with `source`, `target`
   (or `null`) and `direction`.
6. **Verify after rollout:** health, an authenticated `long_status`, one
   `long_query` returning `annotation_origin` on its passages, and, for spaces
   with custom rules, one MID consolidation.

**Rollback.** Stop 1.6.3, bring up 1.6.2 on a separate, empty stack (new
volumes, separate bucket or prefix) and restore the pre-upgrade copy there.
Never point 1.6.2 at the volumes or S3 state written by 1.6.3: 1.6.2 refuses
`1.1` backups, and its own export of upgraded LONG data silently omits the
1.6.3 records, so it is not a preservation copy. Changes made after the
upgrade are not carried back.

**Known limits.** As in 1.6.2, an extraction response that fails validation
still fails its whole document (`invalid_output`). An ordinary LONG ingestion
then rolls back its candidate, including the uploaded original, and the queue
keeps no copy: keep the original and submit it again. Only a retained MID
archive capture keeps its source for `mid_archive_retry`. MID consolidation now refuses a note-claiming `create`
or `rewrite` without text under its H1 (#124); notes already lost by a 1.6.2
consolidation of a custom-rules space cannot be restored, so check such spaces
for title-only bank files.

## MCP SDK 2 upgrade in 1.6.1

Rebuild and roll out the core and embedded Graph images from the same source:
both lock MCP Python SDK 2.3.0. An SDK major is not a date-based MCP protocol
version. Supported legacy MCP clients continue to use `/mcp` and the same tool
names/aliases; the server also supports the modern 2026-07-28 protocol. The
Python maintenance CLI must use this release's locked environment
(`uv sync --locked --dev`), because SDK 1 imports and transport APIs differ.

No bank, S3 object, graph schema or embedding migration is required for this
transport change. Retain the existing backup/rollback procedure and inference
configuration. Verify health, authenticated discovery, a read call from the
CLI, and a LONG read before admitting writes after rollout.

Both runtimes set the SDK request-body bound explicitly to 75 MiB; document
handlers retain the 50 MiB decoded-document limit. A batch's complete JSON
envelope (including base64) must fit the wire bound, even when each document
fits individually. A 413 is an admission refusal, not an inference failure.

The token-store migration and internal LONG credential preflight now run once
when the HTTP app starts, rather than when each MCP session opens. Failure
refuses process startup: a transient S3/token-store outage at boot can therefore
cause container restarts until storage recovers. Check startup logs and restore
storage/credential access before retrying. The embedded Graph still validates
the internal credential on every request; revocation or expiry remains denied.

The 75 MiB admission limit bounds requests, not backup/export replies. Owned
Python clients retain SDK 1's unbounded SSE event sizing with their existing
timeouts. HTTPX2 uses the OS certificate trust store by default instead of
certifi. Both clients honor `SSL_CERT_FILE`/`SSL_CERT_DIR` for a private CA;
the internal LONG bridge remains direct and ignores environment proxy routing.

## Quickstart (Dev)

Creating an ordinary space without `rules` uses the shipped standard rules even when
`DEFAULT_RULES_FILE` is absent or empty. In the Docker image they are available
at `/app/RULES/live-mem.standard.memory.bank.md`; a source clone uses the same
relative path from its repository root. A nonempty `DEFAULT_RULES_FILE` remains
an operator override: a missing, unreadable or empty file fails creation before
storage changes rather than silently selecting another ruleset.

With the shipped standard, space creation initializes the six standard MID
files as empty H1/H2 documents and verifies them before committing the space.
The shipped content fingerprint selects this seed, however the rules arrive:
selected by default, or passed explicitly as in the walkthrough below
(`--rules-file RULES/live-mem.standard.memory.bank.md`). The first
consolidation edits this bank instead of having to invent its structure.
Explicit custom rules or a custom default rules file, including custom content
at the shipped path, keep their dynamic bank structure. Existing spaces are
never reseeded or overwritten.

Personal initialization uses `PERSONAL_RULES_FILE` instead; absent/empty selects
`RULES/personal.memory.bank.md` (Docker: `/app/RULES/personal.memory.bank.md`).
The shipped personal template seeds seven empty documents: `activeContext.md`,
`profile.md`, `preferences.md`, `activities.md`, `environment.md`, `knowledge.md`
and `journal.md`. A custom file preserves its exact UTF-8 bytes and starts with
an empty bank unless its content matches the shipped template. A missing,
unreadable, empty or invalid UTF-8 file refuses before any storage write,
including the startup reconciler's preparation marker. `DEFAULT_RULES_FILE`
affects only ordinary space creation.

Upgrade compatibility: existing active personal spaces keep their rules and
files; no migration runs. A personal reservation still `preparing` with bytes
from the former project default is preserved and fails closed on mismatch with
the new default. With a valid configured source, the reconciler can retire that
reservation without deleting its prefix. Do not delete or overwrite it to force
activation. Resolve through
the existing operator recovery workflow; changing `PERSONAL_RULES_FILE` during
preparation has the same mismatch risk. See [personal spaces](AUTH17_PERSONAL_SPACES.md)
for owner-controlled replacement of existing rules.

Normal consolidation may update the direct body below an existing H1, including
a table or compacted summary. Its title and existing child sections remain
protected. Manual/automatic compaction retains its existing DirectLocal-only
route and verified preimage; a compacted bank can be edited by subsequent
consolidations even if its summary has no H2. Configure a working chat inference
role before either operation; the deterministic bank template does not replace
the model or relax response validation.

Local development uses the same stack as production, in front of an external
S3 bucket you provide: Hivemind ships no object-storage server. Create a
dedicated bucket in your S3 service, then put its access key pair in a private
file (`S3_ACCESS_KEY_ID=` and `S3_SECRET_ACCESS_KEY=` lines, mode `0600`).
Python 3.14 is needed once to generate local secrets; `uv` supplies the locked
CLI environment.

```bash
python scripts/configure_dev_env.py \
  --s3-endpoint-url https://s3.example.com --s3-bucket my-hivemind-dev \
  --s3-region eu-west-3 --s3-signature-mode sigv4 \
  --s3-credentials-file ~/.config/hivemind/s3-dev.credentials
uv sync --locked --dev
# Before mid/long, configure complete split INFERENCE_CHAT_* and
# INFERENCE_EMBEDDING_* role families. Existing 1.x LLMAAS_* deployments may
# remain legacy or migrate atomically; never mix the two families. See
# docs/INFERENCE_PROVIDER_PROFILES.md and .env.example.

docker compose build
# Fresh installation or first upgrade from pre-OP1 only; retain this volume.
docker compose run --rm --no-deps hivemind-operational-init
docker compose up -d --wait
curl -fsS http://localhost:8080/health
```

`configure_dev_env.py` creates `.env` with mode `0600`, your S3 endpoint,
bucket, region, signature mode and key pair, random bootstrap and Neo4j
credentials, and `HIVEMIND_MESH_ENABLED=false` for this deliberate single-node
evaluation. Every S3 input is required; there is no default endpoint. For an
authority-store installation, whose installer allocates the bucket,
`--s3-bucket-from-installer` replaces `--s3-bucket` and leaves
`S3_BUCKET_NAME` empty until it is set from the installer result. It
refuses a credentials file readable by others, refuses to overwrite an
existing file and never prints the secrets. With S3 unset, the stack refuses to
start: `docker compose up` reports the embedded Graph service as failed, and
`docker compose logs graph-memory` (or `hivemind`) shows
`S3 storage is not configured: set S3_ENDPOINT_URL, ...`.

### First space, note and connected knowledge

This walkthrough was the README quickstart until the README was rewritten
around the local profile (#2656). It runs on the stack started above and
exercises the three memory levels with the Python CLI. For interactive use with
your Portal account, see [CLI user sessions](CLI_USER_SESSIONS.md); scripts
continue to use MCP keys.

```bash
export MCP_URL=http://localhost:8080
export MCP_TOKEN="$(sed -n 's/^ADMIN_BOOTSTRAP_KEY=//p' .env)"

uv run python scripts/mcp_cli.py health --json
uv run python scripts/mcp_cli.py space create hivemind-demo \
  --description "Quickstart demo space" \
  --rules-file RULES/live-mem.standard.memory.bank.md

uv run python scripts/mcp_cli.py live note \
  hivemind-demo observation "hello short"
uv run python scripts/mcp_cli.py live read hivemind-demo

uv run python scripts/mcp_cli.py bank consolidate hivemind-demo --json
```

Consolidation runs asynchronously. Save the returned `job_id`, then make one
deliberate status check:

```bash
JOB_ID="paste-returned-job-id"
uv run python scripts/mcp_cli.py bank consolidation-status "$JOB_ID" --json
```

Continue only when the top-level response is `"status": "succeeded"`.
`running` or `queued` means wait and check later; `failed` or `not_found` means
stop and diagnose the job. Do not build an automatic polling loop.

```bash
uv run python scripts/mcp_cli.py bank read-all hivemind-demo --json
uv run python scripts/mcp_cli.py space status hivemind-demo
# Explicit bootstrap of eligible MID files; separate from automatic MID archives.
uv run python scripts/mcp_cli.py graph push hivemind-demo --json
uv run python scripts/mcp_cli.py graph status hivemind-demo --json
# Replace ing_EXAMPLE with a job ID returned by long_ingest_list(archive=True).
uv run python scripts/mcp_cli.py graph job hivemind-demo ing_EXAMPLE --archive --json
uv run python scripts/mcp_cli.py graph query hivemind-demo "hello" --json

unset MCP_TOKEN
```

That final query searches by meaning, not only by exact wording. For persistent
deployments, replace the bootstrap credential with one manager token and one
dedicated `read,write` token per agent, as the
[local install guide](product/install/local.md) shows.

### Moving off the retired bundled MinIO

Releases before #823 shipped a `dev` Compose profile with a local MinIO. It is
gone; nothing deletes its data. The `<project>_minio_data` volume is no longer
declared, so `docker compose down -v` leaves it alone. To keep that data, copy
the bucket out once with a MinIO you start by hand from the retained volume
(for example `mc mirror`), into the external bucket your new `.env` names,
then point `S3_*` at that bucket. Remove the old volume only when you no longer
need it (`docker volume rm <project>_minio_data`); that step is yours, never
automatic. The
application’s default-on Mesh behavior is unchanged; a deployment that does
not explicitly opt out requires the complete identity described in
[Project Mesh deployment](#project-mesh-deployment).

For the provider compatibility baseline, strict eight-variable legacy migration,
role blocks, evidence states, and bounded readiness test, use the
[inference provider operator guide](INFERENCE_PROVIDER_PROFILES.md).

On the legacy unified `LLMAAS_*` configuration, the single configured
provider must expose OpenAI-compatible `/chat/completions` and `/embeddings`
endpoints. That requirement is per ROLE, not per deployment: with the split
`INFERENCE_CHAT_*` / `INFERENCE_EMBEDDING_*` families each role may use a
different provider, and the native `anthropic` chat profile speaks the Messages
API instead of `/chat/completions` — it is chat-only and must be paired with a
separate embedding provider. Model ids are provider-specific. The active
`.env.example` selects `Qwen/Qwen3.8-27B-FP8` with effort `low`; its split chat
example uses `openai-compatible` to support that setting. The named
`cloud-temple-reference` compatibility profile remains distinct. The software
default without an explicit model setting is `qwen3.5:27b`, not an alias for
either named model. Upgrading does not replace an existing `.env`; review the
effective profile rather than copying the template over your configuration.
The embedding dimension must equal the
vector length returned by that model. Identity drift blocks long writes/search;
after ingestion it requires the explicit bounded Qdrant reindex below, never
an automatic rebuild.

After start-up (the WAF at `http://localhost:8080` is the only exposed
entrypoint to Hivemind — the Hivemind container publishes no host port):

1. Mint the first admin token. `ADMIN_BOOTSTRAP_KEY` is accepted as a
   Bearer credential with full admin rights; use it once to call
   `admin_create_token`, then switch to the minted token:

   ```
   # Via the bundled CLI (Streamable HTTP through the WAF /mcp route):
   export MCP_URL=http://localhost:8080
   export MCP_TOKEN="$(sed -n 's/^ADMIN_BOOTSTRAP_KEY=//p' .env)"
   uv run python scripts/mcp_cli.py whoami --json
   uv run python scripts/mcp_cli.py token create ops-admin \
     -p read,write,manage,admin --json

   # Or via the admin-console REST proxy (POST /api/tool):
   curl -sS http://localhost:8080/api/tool \
     -H "Authorization: Bearer $MCP_TOKEN" \
     -H "Content-Type: application/json" \
     -d '{"tool": "admin_create_token", "arguments": {"name": "ops-admin", "permissions": "read,write,manage,admin"}}'
   ```

   The response contains the clear-text token (`lm_...`) and its full canonical
   `token_hash` exactly once — only the SHA-256 hash is stored. Save both. Use
   the minted token as `MCP_TOKEN`
   for all subsequent work; the bootstrap key is a break-glass
   credential, not a day-to-day token.
2. Optional: open the Portal at `http://localhost:8080/` and sign in with a
   person's account, as described in
   [Portal identity and access](AUTH17_PORTAL_ACCESS.md). The minted token is
   for MCP clients and the CLI; it does not open the Portal. The Portal lands on
   the **Dashboard**, with **Spaces**, **Space Detail**, **Consolidation**,
   **Audit**, **Access**, and **Platform Ops** (Configuration, Maintenance) in the
   sidebar. Open a space and
   choose Supervisor or TV from its header to monitor live activity.
3. Create your first space with `space_create` using the admin token (or a
   dedicated `read,write,manage` token). `write` alone is deliberately denied.
4. For routine agent work, create an unscoped non-admin token, save its one-time
   secret and exact returned hash, then invite it to the space:

   ```
   uv run python scripts/mcp_cli.py token create agent-worker -p read,write --json
   uv run python scripts/mcp_cli.py space invite my-space \
     sha256:<64-lowercase-hex-from-token-create>
   ```

   `token_create` accepts only `read`, `read,write`, or
   `read,write,manage`; it never creates admin and always starts with
   `space_ids: []`. `space_invite_token` is add-only and requires the caller to
   manage/access the target space. Existing global `admin_*` lifecycle remains
   admin-only.
5. Switch to the invited writer and exercise canonical short/mid tools
   (`short_note`, `short_read`, own `mid_consolidate`, `mid_read`) to confirm
   round-trip persistence to the configured S3 bucket. Create a different
   token for every agent identity; never share one agent token across clients.
6. With a dedicated `read,write,manage` operator token, explicitly verify deep
   inference readiness once. This call may spend provider budget; it is
   single-flight per serving event loop and exact role-profile fingerprint,
   cached for five minutes, capped at one zero-retry request per role and eight
   chat output tokens. Neither `/health` nor `system_health` performs this work
   automatically:

   ```bash
   curl -sS http://localhost:8080/api/tool \
     -H "Authorization: Bearer $MCP_TOKEN" \
     -H "Content-Type: application/json" \
     -d '{"tool":"inference_self_test","arguments":{}}'
   ```

   Require both role readiness values to be `ready`. If embedding is ready but
   an existing space reports `reindex_required`, the provider is usable but
   that space's persisted vector identity still needs the bounded maintenance
   procedure below.

For MCP client configuration and reusable project instructions, follow
[Configure agents for unified Hivemind memory](AGENT_MEMORY_SETUP.md).

`manage` is a transitive, global space-provisioning role: a delegated manager
can create arbitrary new spaces and further managers. Its allowlist bounds
existing-space access and invitations, not `space_create`. Grant it only to
trusted provisioners.

The operational database requires one-time provisioning on a **fresh install or
first upgrade from a pre-OP1 release**, for both S3 and SQLite object backends.
Stop the old Core before that first upgrade, build the new image, then run
`docker compose run --rm --no-deps hivemind-operational-init` with the same
Compose files and environment as Core. Retain `hivemind_operational` thereafter.
Ordinary upgrades/restarts validate retained state; never initialize a replacement
volume to repair lost/corrupt state. Core binds the volume to its object store and
publishes operational snapshots daily; restore and rebind are explicit offline
commands. See [the operational-store contract](OPERATIONAL_STORE.md) and its
[backup and recovery section](OPERATIONAL_STORE.md#instance-backup-binding-and-recovery-op7).
This adds no canonical object conversion or IAM source. The secret initializer
described below is a separate component with different recovery rules.

## Production

A production deployment uses the default profile — WAF, Hivemind, and the
embedded long runtime (Graph Memory + Neo4j + Qdrant, internal Docker
network only, no host ports) — backed by a remote S3-compatible object
store. The WAF stays the only exposed entrypoint.

```
docker compose build
# Fresh installation or first upgrade from pre-OP1 only; retain this volume.
docker compose run --rm --no-deps hivemind-operational-init
docker compose up -d --wait
```

### Qdrant deployment boundary

The supported topology dedicates one complete Qdrant instance exclusively to
one Hivemind deployment. Sharing a Qdrant instance between Hivemind deployments
or with another workload is unsupported; a collection-name prefix is not a
tenant or deployment-isolation boundary.

Canonical collection names are fixed by Hivemind's vector-identity contract and
never use `QDRANT_COLLECTION_PREFIX`. That setting is retained only to probe
the lossy names written by legacy Graph Memory deployments. Keep its default
`memory_` value unless the deployment actually used a different legacy prefix.
A non-default value emits one fixed, redacted `FutureWarning` once per process;
the configured value is not disclosed. The exact diagnostic is:

```text
QDRANT_COLLECTION_PREFIX is legacy-probe-only; non-default values do not scope canonical collections; shared Qdrant deployments are unsupported
```

The value-free `embedding_collection` status distinguishes persisted-state
trouble from live availability. `embedding_profile_unavailable` requires
repairing the embedding configuration/runtime, not reindexing;
`shadow_validation_failed` means the active alias target's required payload
schema could not be read and requires backend repair, not a blind reindex;
`invalid_status` means the connected Graph Memory omitted or malformed this
contract and must be upgraded or repaired. `reindex_required` denotes persisted
identity, schema, legacy, or ownership evidence that the service never repairs
automatically. Non-empty legacy state also blocks memory deletion; migrate or
reindex it before use rather than treating deletion as a cleanup bypass.

#### Readable embedding provenance and retrieval (RC3)

Choose embeddings with `LLMAAS_EMBEDDING_MODEL` and its existing dimensions
setting, or the complete `INFERENCE_EMBEDDING_*` role profile. Never mix profile
families. The same frozen role serves ingestion and search; runtime identity
checks reject drift even when the replacement model has the same dimensions.

`long_status` / `graph_status` adds `embedding_identity`: `configured` holds
`provider`, `model`, `dimensions`; `persisted` holds the stored `provider`, `model`,
`resolved_model`, `model_evidence`, `dimensions`, `profile_fingerprint`, or is null
when no owned identity can be verified. These fields reuse collection metadata;
they do not create an index or change its identity. Endpoints and credentials are
excluded. `embedding_collection.state` retains the existing compatibility and
failure vocabulary. `ready` validates the stored profile; each actual embedding
call must still pass dynamic evidence checks. `reindex_required` blocks search.

`mid_archive_index` returns the same `embedding_collection` and `embedding_identity`
fields under `status="ok"` for the verified pinned archive. Otherwise it returns
the existing archive error envelope, including `archive_not_configured` before
the first capture. No archive is provisioned by a status read. A null identity
from an older or malformed backend is unknown, not a claim of compatibility.

`space status <space>` and `graph status <space>` show the stored model and a
changed configuration. `graph job <space> <job-id> --archive` inspects a capture
indexing job's real step and progress; omit `--archive` for document ingestion.
Append `--json` for the unchanged response fields. Job history remains volatile;
use the durable document catalog and source hashes to verify successful indexing.

Graph Memory no longer applies a default cosine cutoff to the eight ranked
active passages. Scores depend on the model and do not certify factual support.
When a question names explicit numeric references such as `#17`, passages
containing those references are prioritized before the remaining semantic
matches. Results are deduplicated within the same eight-passage limit, with
unchanged cosine scores and the same active-document, ownership and model guards.
This uses an additional bounded Qdrant read, no embedding call or reindex.
Archive passages and source documents also expose the existing `provenance`,
`preimage_id`, `bank_path` and `captured_at` metadata alongside source SHA and
`ingested_at`. Q&A receives document/capture identities and timestamps with
each retained excerpt. Capture and ingestion dates are distinct from dates
of events or validity stated in the source. Removal from MID alone does not
invalidate a historical fact. Legacy documents with no capture metadata keep
these optional fields empty; no metadata or embedding migration is required.
An existing explicit `RAG_SCORE_THRESHOLD` continues to filter both query and Q&A;
remove that environment assignment to use the new default (do not set it blank).
Use a cutoff only after corpus/model validation. Q&A requires source evidence;
absent-answer and historical/current-state behavior must be qualified separately.

#### Bounded embedding reindex

`long_reindex(space_id)` is a hidden, exact-name, `manage`-only maintenance
operation for an existing embedded binding whose `long_status` reports
`embedding_collection.state="reindex_required"`. It is synchronous and
non-idempotent. It never provisions a binding and refuses external
`graph_connect` targets. The internal Graph Memory call still uses the shipped
`read,write` embedded token; only the Hivemind facade carries the stronger
operator authorization.

Use it only in an explicit maintenance window:

1. Stop every writer, ingestion submitter/worker, restore, delete, cleanup, and
   other same-space mutation. Wait for accepted ingestion work to finish.
2. Confirm the persisted binding is embedded and the collection state is
   exactly `reindex_required` with `long_status`.
3. Make one `long_reindex(space_id="<space-id>")` call with a manager token and
   keep the request open. The internal bridge permits a finite seven-day
   maintenance request, but every operator-side client and proxy must also be
   configured for the expected duration. Never automatically retry an
   ambiguous timeout.
4. Accept completion only when the result is `status="ok"`,
   `phase="verified"`, `activated=true`, `active_state="ready"`, and
   `0 < source_documents <= source_chunks == vectors_written`. Re-read
   `long_status` and run a bounded
   representative `long_query` before reopening writers.

Admission is fail-fast, not a waiting queue. A process-local gate closes new
mutations for the exact internal memory, rejects an active/queued ingest lane or
another maintenance owner, and leaves unrelated memories independent. This is
not an online/live or zero-downtime operation and provides no cross-process or
HA fencing; deploy exactly one active Graph Memory runtime.

The rebuild derives vectors only from an exactly matched Neo4j document and S3
source-object inventory: every document resolves to one retained object, more
than one document may share the same verified object, and no unreferenced
ordinary object is accepted. It verifies succeeded status, ownership, metadata,
size, content hash and exact regenerated chunk accounting. The known validated
per-memory ontology object is configuration and is excluded from the document
inventory. Existing vectors are never source truth. A uniquely attributable
shadow receives normalized embeddings and is then exhaustively checked for
identity, cosine distance, dimensions, finite values, exact vector count,
payload ownership and per-document chunk indexes.

The service recaptures source/configuration/target evidence immediately before
one final atomic batch that points the stable active alias to the shadow, then
performs read-only post-verification. A pre-switch error leaves the old target
active when that result is received intact. Space, binding, storage, or client
failures proven to precede internal dispatch use `phase="admission"`, a null
operation id, and `activated=false`; an intact internal refusal may also carry
a non-activated phase while proving it never reached the alias batch. By
contrast, `phase="activated"` with `activated=true` is the conservative
retry-unsafe boundary: dispatch began, but a timeout, transport exception,
malformed result, or post-switch read failure may prevent Hivemind from knowing
whether the final alias batch committed. The operation id may therefore be
null. Do not retry, roll back, or delete anything automatically; inspect
`long_status` and retain the complete bounded result for diagnosis. Old targets
and failed shadows
remain attributable and intentionally retained. Crash resume, automatic
cleanup, retention, deletion, backup repair, and other general long-data
lifecycle work are outside this operation. The exact bounded result examples,
phases, states and reason codes are defined in
[`MCP_TOOLS_SPEC.md`](MCP_TOOLS_SPEC.md#long_reindex-maintenance).
After active-alias activation, `memory_delete` fails closed without cleanup
because whole-memory lifecycle recovery for that state is not yet implemented.

Do not change the setting to co-locate otherwise independent deployments.

Production checklist:

- TLS terminates AT the WAF. Either set `SITE_ADDRESS=my-service.example.com`
  to let Caddy obtain Let's Encrypt certificates automatically (uncomment
  the `80:80` and `443:443` port bindings in `docker-compose.yml`), or
  front the WAF with an upstream reverse proxy that handles TLS.
- Configure S3 endpoint, credentials, and bucket name via `.env`.
- Generate independent random values of at least 32 characters for
  `ADMIN_BOOTSTRAP_KEY` and `NEO4J_PASSWORD`; the Neo4j password must begin
  with an alphanumeric character because its bootstrap CLI treats a leading
  `-` as an option. The configuration helper enforces this, and the blank
  template values are intentionally refused or unusable.
- The shipped `.env.example` enables Project Mesh. Supply the public URL,
  private Ed25519 key, and display name documented below; otherwise startup
  fails closed. Set `HIVEMIND_MESH_ENABLED=false` only for a deliberate
  non-Mesh deployment.
- Run the Hivemind container as the non-root user the image ships with
  (UID 10001); do not override the `USER` directive.
- Keep the shipped `hivemind-secrets-init` dependency enabled. It is a
  networkless, one-shot ownership initializer with only `CAP_CHOWN`; the main
  Hivemind service remains non-root with every capability dropped. Hivemind
  independently validates and registers the durable embedded credential during
  ASGI startup and refuses readiness on any unsafe or non-durable state.
- Apply per-container outbound allowlists. Hivemind needs the configured S3
  and LLMaaS endpoints plus `graph-memory` on the internal network. The
  embedded Graph Memory container independently needs that S3 endpoint (source
  documents and shared token authority), that LLMaaS endpoint (extraction and
  embeddings), and its internal Neo4j/Qdrant services. An additional external
  graph destination exists only under the advanced `graph_connect` override.
  Deny every other destination, including cloud metadata endpoints.
- Separate credentials by role: `read,write` for routine agents,
  `read,write,manage` only for trusted transitive provisioners, and admin for
  global registry/recovery operations.
- Treat a token-store migration startup failure as auth-critical. Hivemind's
  ASGI lifespan must durably upgrade legacy v1 to v2 before serving; the
  embedded Graph Memory validator accepts only exact integer v2 and never
  performs an independent migration. Do not bypass or manually coerce a
  malformed/future registry. V2 also requires every admin entry to carry
  `space_ids: []`; the migration clears legacy admin scopes, and a violation
  fails closed in both Hivemind and Graph Memory.
- Alert on `space_create` partial/recovery-required results. Retry with exactly
  matching inputs only when `recovery.retry_safe` is true. A persisted manager
  grant first requires explicit admin cleanup of every persisted scope
  reference (including admin/revoked/expired entries); incompatible/corrupt
  prefixes require admin S3 inspection and possibly manual removal. Never
  automate rollback deletion or grant removal.
- Before `space_delete`, quiesce every same-space note, consolidation, graph,
  restore/GC, and Hivemind mutation/job until the result is fully handled.
  Deletion reprobes payload and removes `_meta.json` last, but its lifecycle
  lock does not fence every writer. Successful deletion also removes the ID
  from every token allowlist. Treat `status:"partial"` as recovery, render its
  exact counts/failed keys/action, and never auto-retry blindly. An absent
  prefix with scopes preserves possible intentional pre-grants by default;
  use `recover_access_grants=True` only to resume a known older or interrupted
  deletion, and expect grants-only `status:"grants_cleaned"`.
- Treat backup restoration after a successful deletion as data-only recovery:
  it never restores token allowlists. A global/bootstrap administrator must
  restore the space and verify its data. A persisted global admin then uses
  `space_invite_token`; bootstrap has no persisted actor hash and instead uses
  `admin_update_token` or `admin_bulk_update_tokens` with `space_ids_add` for
  each intended non-admin token. Never delete/recreate the restored space to
  repair access, because that destroys the restored data.

### ASGI process lifecycle

Both shipped services register process-owned shutdown hooks and therefore
require an ASGI server that dispatches lifespan. `uvicorn --lifespan off` is
unsupported: the guard refuses every route before application dispatch,
including MCP, health, and metrics endpoints.

During a server-requested shutdown, a failed Graph Memory close produces
`lifespan.shutdown.failed`; because the server had already started, the Uvicorn
command still exits with status zero.

If the inner lifespan application terminates unexpectedly after startup, the
guard closes owned resources and permanently refuses requests, but Uvicorn
0.44 may remain listening. Docker Compose's `restart: unless-stopped` policy
does not restart a merely unhealthy running container. Diagnose and
restart/recreate the affected service, or use a health-aware external
supervisor. The guard does not own a portable primitive for terminating the
server process.

If an inner lifespan task deliberately suppresses repeated Python task
cancellation, the guard records a terminal protocol failure, retains the task
in a process-terminal quarantine, runs cleanup once, and refuses every request.
Only recycling the process can guarantee that such a non-cooperative coroutine
has stopped; do not attempt to reopen the service in place.

## WAF route table

The route table below is enforced verbatim by `waf/Caddyfile`. Three legacy
handles cover every request, with a fourth default-on handle installed unless
`HIVEMIND_MESH_ENABLED=false`:

1. **`/mcp*` — Streamable HTTP bypass.** Routed straight through to
   `hivemind:8002` with `flush_interval -1` and 1800-second read / write
   / response-header timeouts. The Coraza WAF is intentionally bypassed
   on this prefix because (a) Coraza buffers responses, which is
   incompatible with SSE streaming, and (b) MCP request bodies legitimately
   carry base64 payloads that trip the OWASP CRS. MCP authentication is
   enforced by the server itself via bearer token.

2. **`/mesh/v1*` — Signed Project Mesh peer transport.** When Mesh is enabled
   (the default), Caddy applies a separate 120 requests/minute per-IP zone and rejects
   a raw request body above exactly 256 KiB **before** Coraza can buffer or
   inspect it. Coraza retains URI/header inspection but body inspection is off
   for this signed canonical payload; the application applies its own stricter
   canonical/header/body bounds and Ed25519 peer authentication. When disabled,
   the matcher is inactive and the historical fallback handles the path.

3. **`/api/*` — Authenticated admin console.** Routed through the Coraza
   WAF with the OWASP CRS active, with a generous 300-second timeout for
   long-running admin tools. The CRS body-inspection step is disabled
   specifically for `/api/tool` (rule id 900500) because legitimate
   markdown bodies trip XSS / SQLi heuristics; URI inspection, header
   inspection, rate limiting, and size limits remain active.

4. **Fallback `/` — Everything else.** Routed through the full Coraza
   WAF + OWASP CRS pipeline with the default 30-second proxy timeouts.

Rate-limit zones (`mesh` 120/min when enabled, `mcp` 600/min, `api` 120/min,
`global` 1500/min) apply ahead of their routes. They are defined in
`waf/Caddyfile` and loaded through `/etc/caddy/rate-limits.caddy`: the base
Compose file binds `waf/rate-limits.caddy` there and the WAF image bakes the
same file. Only the local no-authentication profile (`docker-compose.local.yml`)
mounts `waf/rate-limits.local.caddy` instead, which loads no zone (#2883). A WAF
without that file, or with a directory at that path, refuses to start; if you
bind `waf/Caddyfile` yourself, bind `waf/rate-limits.caddy` beside it. Security headers (CSP without
`'unsafe-inline'` on script-src, HSTS-ready, X-Frame-Options DENY, etc.) apply
to every response.

### Running behind your own OWASP CRS WAF

The [bundled Caddyfile](../waf/Caddyfile) already includes the exclusions below.
If an operator-managed WAF also inspects these requests, configure equivalent
exclusions there before serving 1.7 traffic. Install the controls before the
affected CRS rules evaluate the request. The IDs identify the bundled
controls. Match their method, path and target, and keep inspection enabled for
other fields and rules.

| Bundled ID | Request | CRS exclusion |
| --- | --- | --- |
| `900510` | `/oauth/authorize` and `/oauth/token` | Remove rules `931100` and `934110` for `ARGS:redirect_uri` only. Native OAuth clients use loopback redirect URIs. |
| `900520` | `POST /api/auth17/oidc/install` | Remove rule `930120` only for `ARGS_NAMES:/^json\.secrets(?:\.[0-9]+)?$/`. Keep inspecting the values. |
| `900530` | `GET /auth/oidc/google/callback` | Remove rule `930120` only for `ARGS:scope`. Google can return a scope ending in `.profile`. |
| `900541` | `POST /api/auth17/browser/access/actions` | Remove rule `930120` only for `ARGS:json.route`. Member credential issuance sends `self.credentials` in this field. |

Carry over the body-inspection exceptions for the routes your WAF serves:

- `900500` disables request-body inspection for the admin tool endpoint
  `/api/tool`, which accepts legitimate Markdown.
- `900490` disables request-body inspection for signed `/mesh/v1*` requests
  when Mesh is enabled. Preserve the raw request-size limit and URI and header
  inspection.
- `900540` disables request- and response-body inspection and removes CRS
  rule `920420` only on `/api/backups/archive`. The application validates
  archive format and contents before restoring.
- Preserve streaming on `/mcp*`. The bundled route bypasses Coraza to avoid
  buffering SSE responses and inspecting legitimate base64 payloads.

After applying the rules, verify credential issuance through the external WAF
in a test environment with a tenant member issuing a token for their own
agent. The operator action uses `credentials` and does not exercise
`900541`. If the Portal reports a possible proxy or firewall refusal, check
the edge logs for the request time and path. Rule `930120` can still block
matches in other fields, such as a value containing `.profile`.

## Long runtime (embedded, mandatory)

The long ontology/knowledge-graph runtime (ADR-0019) is a
**mandatory, repository-shipped, embedded product component** — not an
optional add-on, an operator-supplied image, or a separately provisioned
backend. The default `docker compose up --build -d --wait` brings up the **complete**
stack: WAF, Hivemind, the embedded Graph Memory runtime (built with
`services/graph-memory/Dockerfile` from the repository-root context), and its
datastores Neo4j and Qdrant. There is
no opt-in `long` profile and no disabled-state release path.

- **Internal-network only.** Graph Memory, Neo4j, and Qdrant expose no
  host ports and are not routed through the WAF. Hivemind reaches Graph
  Memory at `http://graph-memory:8002` on the internal Docker network;
  Hivemind remains the only public MCP entrypoint.
- **Auto-bind, no manual step.** A Hivemind space binds to the embedded
  long runtime automatically on its first long write (`long_push`): it
  derives a deterministic `memory_id` from the `space_id` and provisions
  the embedded memory. No manual bind is required for the default install;
  `long_status` then reports the embedded runtime and `long_query` /
  `graph_status` work. New spaces choose their immutable ontology at creation
  (Automatic by default); explicit `graph_connect` / disconnect are refused
  with `ontology_locked`. The advanced override remains available only for
  legacy spaces created without this setup.
- **Local-only secret, ready before traffic.** Set `LONG_EMBEDDED_TOKEN`, or
  leave it empty to let Hivemind create one scoped `read,write` (never admin)
  internal token. Before readiness, startup atomically persists the plaintext
  `0600` on the local `hivemind_secrets` volume, registers its hash, and verifies
  that the exact current credential is active. It never falls back to a
  process-local credential. The embedded runtime validates the same token store
  (one token system end-to-end), while plaintext is **never** written into
  shared metadata, commits, shared-state backups, or audit payloads. See the
  [security threat model](SECURITY.md).
- **Derived, never authoritative.** Long stays a downstream, derived
  projection: the commit / rollback / audit / recovery path has no call
  edge into it, and no long state is ever a source of truth (ADR-0010).
  A slow, stale, or restarting embedded runtime never affects bank
  correctness.

### LONG documentary observations

New documentary imports automatically use the existing extraction chat profile to
derive observations with literal supporting quotes. This adds inference work at
import time. The ordinary document remains searchable when a supplement fails.
Upgrading does not backfill old documents. Operators can disable the supplement
with `DOCUMENTARY_OBSERVATIONS=false`; the default requires no configuration.
Archive captures do not request this extraction.

### LONG temporal occurrences (experimental)

`TEMPORAL_OCCURRENCE_EXTRACTION` (default `false`) controls whether LONG
ingestion also asks the extraction model for source-anchored temporal
occurrences. When disabled, the extraction schema requests only ordinary facts. Temporal
fields a model returns unasked are discarded and counted
(`temporal_output_discarded` in the service log), never validated or stored.
Either way each new document keeps its exact extracted text, and every passage
keeps its source offsets, headings and introductions; off, passages report
`annotation_origin: context_only` and carry no temporal annotation. On is
experimental in 1.6.3: the additional output can reject a whole document and
costs more. The setting is read at ingestion only. Already ingested documents
keep their own origin through reindex, export and import; nothing is migrated
or re-extracted when it changes. Set it in the shared root `.env` and recreate
the embedded Graph Memory service.

### LONG extraction call sizing

`EXTRACTION_CHUNK_SIZE` is the existing target for the source text sent to each
frozen-ontology extraction call. Its default is 25,000 characters. It is separate
from embedding `CHUNK_SIZE` / `CHUNK_OVERLAP`, the model context window and the
output-token limit. The ontology and the accumulated entity/relation context
also occupy input space; generated JSON and any model reasoning occupy output
space. Fitting the context window alone does not prove the call will finish on
time.

`EXTRACTION_TIMEOUT_SECONDS` defaults to 1,800 seconds per provider call in
1.6.1 (previously 600), not per document or capture. Existing `.env` overrides
remain effective; an upgrade does not replace an explicitly configured 600.
On a slower local model, qualify a smaller source-text target, for example:

```dotenv
EXTRACTION_CHUNK_SIZE=8000
EXTRACTION_TIMEOUT_SECONDS=1800
```

The existing chat profile also owns the output ceiling:
`INFERENCE_CHAT_MAX_OUTPUT_TOKENS` for split profiles, or `LLMAAS_MAX_TOKENS`
for the legacy family. Do not mix the two families. A local Qwen qualification
can use 32,768 output tokens when the selected model and available context
support it. This is a ceiling, not a required response length or a capacity
certification. The root `.env.example` recipe already requests 200,000 output
tokens; 8,192 was a local test limit, not a product-wide ceiling. Frozen provider
certification profiles are unchanged.

Increasing the deadline leaves admitted construction calls reusable. Changing
the output ceiling changes the chat-profile identity: an unfinished automatic
ontology checkpoint rejects that change. Preserve the checkpoint; do not edit
its binding or discard admitted outputs to force resumption under another
profile. Use a separate isolated qualification for a changed output budget.

Set these existing variables in the shared root `.env`; Compose already passes
that file to the embedded Graph Memory service. Recreate that service to load
changed settings. Measure complete accepted responses, elapsed time and token
usage on representative chunks, including later chunks with accumulated
context. The splitter prefers section and line boundaries and may exceed its
target for long paragraphs or lines; inspect actual chunk sizes during the run.
An 8,000-character target is a starting point for qualification, not a universal
capacity or latency guarantee. Smaller targets increase the number of calls.
A retained MID capture pauses when its latest non-embedding failure is `inference_timeout`
after at least three unresolved failed cycles. Its source remains available;
correct the target/deadline, then schedule the existing `mid_archive_retry`
operator action (CLI: `bank archive-retry SPACE PREIMAGE_ID`). Other transport
failures retain capped backoff. Embedding timeouts also retain automatic capped
backoff, with their timeout cause and correlation shown in the safe diagnostic.

This setting applies to document extraction after the catalogue is frozen;
initial automatic-ontology construction has its own context-budgeted batches.
Changing the target neither recrafts the frozen catalogue nor changes the
embedding identity. Failed extraction still fails the whole document. An
ordinary LONG ingestion rolls back its candidate, including the uploaded
original, so a retry resubmits the caller's copy; a retained MID archive capture
keeps its source for `mid_archive_retry`. Successful chunks of a failed document
do not currently have a durable per-chunk resume checkpoint. Keep original sources
and native backups, qualify all documents through sourced LONG retrieval, and
check the persisted embedding model before declaring an archive complete.

### Embedded credential lifecycle and repair

The default Compose path is deliberately fixed at
`/data/secrets/long_embedded_token`. Changing
`LONG_EMBEDDED_TOKEN_FILE` in `.env` alone does not move it. The one-shot
`hivemind-secrets-init` service receives no environment or network access and
can inspect only the `hivemind_secrets` volume. It accepts the token file, its
lock, and exact crash-orphan temporary names; an unknown entry, symlink,
directory, cross-device inode, or unsupported metadata aborts initialization
without replacing the credential or deleting the rejected entry.

File-backed secret resolution is Linux-local only. The parent must be owned by
the runtime UID with mode `0700`, and the credential/lock files must be regular,
single-link files with mode `0600`. Supported backing filesystems are ext2,
ext3, ext4, XFS, Btrfs, tmpfs, and overlayfs. NFS, CIFS/SMB, FUSE, and unknown
filesystem types are rejected because their locking and atomic-publication
semantics are
outside this contract. A non-Compose deployment may use another path only when
it preserves the same constraints; an explicit non-empty
`LONG_EMBEDDED_TOKEN` remains the fileless alternative.

The initializer runs when its container is created or recreated, not on every
plain restart. Compose may reuse a previously successful one-shot container.
This is safe for an already-valid volume because every Hivemind process start
performs its own read-only metadata check plus durable credential registration
before readiness. `docker compose restart hivemind` therefore does not rerun
the initializer; `docker compose up --no-deps hivemind` must not be used for a
first install or repair and still cannot make an invalid secret pass startup.

For the **first upgrade from a deployment that used the former process-local
embedded credential**, stop the old WAF and Hivemind containers before applying
the current Compose topology. This prevents the old implementation from
accessing the volume while the new initializer repairs it. The named volume is
deliberately retained:

```
docker compose stop waf hivemind
docker compose build
docker compose run --rm --no-deps hivemind-operational-init
docker compose up -d --no-build --wait
```

Do not use a no-downtime `up`, `restart`, or `up --no-deps hivemind` shortcut for this one
upgrade. Confirm that `hivemind-secrets-init` exited successfully and that the
new Hivemind container is healthy before restoring traffic.

To force ownership/mode repair without deleting the named volume, stop the
public and application services, remove only their containers plus the exited
initializer, and recreate them:

```
docker compose stop waf hivemind
docker compose rm -f hivemind hivemind-secrets-init
docker compose up --build -d --wait
```

The initializer repairs recognized regular entries and removes only exact
crash-orphan temporary files. It fails closed on an unknown entry without
deleting it or replacing a credential. Inspect and correct such state offline
before retrying; never run volume maintenance while Hivemind is live.

Revoking or expiring the exact current `internal-long` hash is an explicit
operator stop: the next startup performs no registry write for that credential
and refuses readiness. Do not expect a restart to reactivate or silently replace
it. For an intentional rotation, stop WAF and Hivemind first, then either keep a
new non-empty `LONG_EMBEDDED_TOKEN` pinned in `.env`, or atomically replace the
local credential through audited offline volume maintenance before restarting.
Do not revoke first unless the replacement source and rollback procedure are
ready. The initializer normalizes safe metadata; it does not choose a new secret.

This startup gate is not continuous health monitoring. After readiness, normal
token validation still enforces revocation on requests, but an operator must
restart Hivemind to re-run the durable startup preflight itself.

Existing external Graph Memory deployments are legacy references: their
content is re-ingested / rebound into the embedded runtime, never imported
as commit or recovery truth — see
`docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md`.

## Backup / restore

Hivemind backups follow ADR-0014:

- `backup_create` snapshots the authoritative S3 state under a versioned
  key and emits an audit entry.
- Every `backup_restore` call requires `confirm=True`; a normal restore
  needs nothing more. It targets a fresh space: the tool refuses if the
  target marker already exists, then copies the backup back. Do not delete an
  existing or just-restored space merely to satisfy this precondition; choose
  and verify the intended recovery path first. No `unsafe_recovery` flag is
  involved on this path.
- Restoring over a space that carries shared Hivemind protocol state is
  refuse-by-default: the call fails with a blocking error unless the
  operator additionally passes `unsafe_recovery=True`. That explicit
  unsafe recovery triggers the ADR-0014 forward-forcing choreography
  (membership epoch, term, token, and bank version all advance strictly
  — the restored state is published as new history, never a silent
  rewrite of peer-visible state), emits `UNSAFE_RECOVERY_RESTORED` and
  `RESYNC_REQUIRED` audit events, and leaves the node in
  `RESYNC_REQUIRED` until the operator resyncs the peers. Reserve the
  flag for that recovery scenario — never pass it routinely.
- `unsafe_recovery=True` does not bypass corruption: if the target's
  coordination state (or the backup's) is corrupted or unclassifiable,
  the restore fails closed regardless of the flag.

S3 bucket versioning (operator-enabled — see `.env.example`) is the
recommended safety net for accidental deletes that pre-date a backup.

## Secure-by-default operator steps

Every production install SHOULD apply the following hardening steps.
Each step is independently valuable and none of them require a code
change.

1. **TLS at the WAF.** Either Let's Encrypt via Caddy or an upstream
   reverse proxy. No production deployment should expose port 8080 in
   plain HTTP.
2. **S3 Server-Side Encryption (recommended).** Uncomment `S3_SSE=AES256`
   in `.env` on AWS S3 and any provider that supports the standard
   header. Dell ECS Cloud Temple users keep the line commented — Hivemind
   detects unsupported SSE headers and refuses PUTs otherwise.
3. **S3 bucket versioning (recommended).** Apply at provisioning time,
   directly on the bucket — not via `.env`:
   ```
   aws s3api put-bucket-versioning \
     --bucket "$S3_BUCKET_NAME" \
     --versioning-configuration Status=Enabled
   ```
4. **Restrict egress per container.** Allow Hivemind to reach S3, LLMaaS and
   the internal `graph-memory` service. Allow Graph Memory to reach the same S3
   and LLMaaS endpoints plus internal Neo4j/Qdrant. An additional external long
   destination exists only under the advanced `graph_connect` override. Block
   everything else at the host or network firewall. When outbound traffic must
   go through a corporate proxy, set `PROXY_URL` in `.env`: both the Hivemind
   core and the embedded Graph Memory then send their Internet-bound S3 and
   LLM traffic through it and fail closed on proxy failure, while internal
   bridge/Neo4j/Qdrant/health traffic stays direct — the firewall then only
   needs to allow the proxy as the external destination.
5. **Rotate `ADMIN_BOOTSTRAP_KEY`** before the first production start,
   then rotate again after the first admin token is issued.
6. **Audit retention.** Persist Hivemind audit logs off-host. The
   [security threat model](SECURITY.md) calls for tamper-evident retention of
   protocol and authorization events. Credential lifecycle events and rights
   changes must be attributable, but plaintext long credentials never enter
   the protocol commit log, audit payloads, or the in-memory admin audit ring.

## Upgrading from live-memory

The Hivemind release rebrands the public artifact from "Live Memory" to
"Hivemind". Internal state, on-disk layouts, and the internal Python
module path (`live_mem`) are intentionally UNCHANGED — only the
operator-visible surface moves. Operators upgrading an existing
deployment should apply these one-time edits to their `.env` and host
configuration:

1. **Keep your existing bucket name.** The `.env.example` default flips
   from `live-mem` to `hivemind` for fresh installs. Existing operators
   must set `S3_BUCKET_NAME=live-mem` (or whatever bucket they were
   using before) explicitly in their `.env` to preserve all stored
   state. Hivemind has no migration path that renames live S3 objects.
2. **Service rename: `live-mem-service` -> `hivemind`.** Any operator
   scripts, host firewall rules, or external monitoring that referenced
   the old container name or compose service must be updated. The WAF
   upstream now resolves to `hivemind:8002` inside the compose network.
3. **Network rename: `live-mem-network` -> `hivemind-network`.** Custom
   sidecars that joined the previous bridge network must be updated.
4. **MinIO data volume (releases with the bundled dev MinIO only).** The Docker Compose project name prefixes the
   `minio_data` named volume. If the operator wants to preserve the dev
   MinIO data across the rename, set
   `COMPOSE_PROJECT_NAME=live-memory` in the environment (or in
   `.env`); otherwise Compose will create a fresh, empty `minio_data`
   under the new project name.
5. **MCP server identity.** The new default is
   `MCP_SERVER_NAME=Hivemind`. Clients that pin on the legacy
   `Live Memory` string will need to be updated.

Internal module path stays `live_mem` (ADR-0018). The Dockerfile `CMD`
intentionally continues to invoke `python -m live_mem` inside the image.

## Project Mesh deployment

When Mesh is enabled, the authenticated peer transport performs durable
pairing. Two administrators use `/#/mesh` for three
actions: create one opaque invitation, accept it on a blank target, then verify
and approve it. An invitation is one-time and expires after exactly **3,600
seconds**. The service, not the operator, completes full-mesh membership ACKs,
bounded signed bootstrap transfer, final ACK, and activation. A post-mutation
failure remains `blocked_recovery` and must follow its explicit recovery action;
it never rolls membership back silently. Mesh stays on the admin/peer HTTP
surface: regular MCP discovery exposes no `mesh_*` tool.

The V1 pairing workflow accepts only a source space with exactly one active
member and provisions exactly a **two-node mesh**. It fails closed if the
source already has more than one active member. Adding a third node, or using
this workflow to enroll into an existing two-node mesh, is not supported in V1.

### Prepare an existing local source

An existing committed space created through the normal local flow must be
prepared explicitly before it can create an invitation. In `/#/mesh`, a
source reported **Local only** exposes **Prepare for Project Mesh**; a source
reported `ready` exposes **Create invitation**. The two operations remain
distinct, and Create never initializes or repairs a source.

Preparation is a one-way, quiesced maintenance operation. Before confirming:

1. stop every agent and direct writer for that exact `space_id`;
2. let every consolidation queue/job finish, and stop repair, restore, GC, and
   other same-space maintenance;
3. type the exact space id and confirm that all same-space writers/jobs are
   quiesced.

The server binds the confirmation to the displayed readiness token and
re-inspects state under its locks before the first write. It persists a durable
preparation intent, writes local `UNSAFE` before the genesis objects, validates
their exact readback and bootstrap-source invariants, then writes `HEALTHY` as
the final protocol marker. Existing `_meta.json`, rules, SHORT, MID, and local
long-binding bytes are not rewritten, and no historical `BANK_COMMIT` is
fabricated.

This is not an online or cross-process atomic conversion. The durable intent
and typed mutation guards fence known work, but object storage does not provide
one transaction spanning the final route check and mutation; operator
quiescence remains mandatory. If an exact preparation prefix is interrupted,
use **Resume preparation** after restoring quiescence. If the console reports
recovery-required, identity mismatch, unsafe, or resync-required, do not edit or
delete `_hivemind/` objects manually and do not retry under a different key;
keep the space fail-closed for explicit recovery.

A successful preparation does not manufacture a HELD token and does not imply
that every shared mutation is immediately available. Shared writes still
require the existing durable queue, real local HELD lease, term/fencing,
staging, manifest, `BANK_COMMIT`, and full-mesh ACK path. Unsupported SHORT,
delete, or other shared mutation paths continue to refuse rather than falling
back to DirectLocal.

Generate one instance-wide Ed25519 identity on the deployment host:

```bash
uv run python -m live_mem mesh-keygen --output /secure/local/mesh-identity.key
```

The command refuses to replace a path, creates a regular single-link file mode
`0600`, fsyncs it, and prints only the public key, fingerprint, and output path.
The file contains one private-key value. Load that value through your deployment
secret facility (or a protected, uncommitted `.env`); never paste it into a
space, S3, logs, an issue, the console, or long memory. The bundled Compose
configuration explicitly replaces `HIVEMIND_MESH_PRIVATE_KEY` with an empty
value in the `graph-memory` and `hivemind-worker` services even though they consume the shared
environment file; preserve this isolation for every service other than
`hivemind`. Hivemind and Graph Memory now both build from the repository-root
context so they consume the exact same lifecycle guard. The root
`.dockerignore` uses explicit root and recursive rules for `.env`, `.env.*`,
`*.key`, and `*.pem`, and excludes local worktrees, virtualenvs, bytecode, and
tool caches before the context reaches the Docker daemon or BuildKit cache.
The Graph Memory Dockerfile then uses explicit `COPY` entries for its vendored
runtime plus `src/hivemind_inference`; these are the only inputs copied into
that image. Preserve both boundaries: never weaken the recursive ignore rules
and never replace the Dockerfile allowlist with a broad or wildcard repository
copy.

Configure the eight variables documented in `.env.example`. In particular:

- `HIVEMIND_MESH_PUBLIC_URL` is this instance's externally reachable HTTPS
  origin, with no credentials, path, query, or fragment;
- `HIVEMIND_MESH_DISPLAY_NAME` is required and bounded;
- `HIVEMIND_MESH_PRIVATE_KEY` is the exact `ed25519-private:v1:...` secret;
- Mesh is enabled by default. Set `HIVEMIND_MESH_ENABLED=false` only for a
  deliberately non-Mesh deployment; otherwise supply the three identity values
  before startup.

Startup fails closed on any missing/non-canonical value. The current replay
ledger intentionally supports one Hivemind process and one configured Mesh
identity per deployment; do not run multiple application workers behind the
same identity. Its retained OS lock lives in the exact sibling directory
`mesh-process-locks` under the parent of `LONG_EMBEDDED_TOKEN_FILE` (the
default is `/data/secrets/mesh-process-locks`). That parent and the lock
directory must be on the same supported Linux-local filesystem, owned by the
runtime UID, and mode `0700`; each identity lock is a regular, single-link,
same-device file owned by that UID with mode `0600`. Network/distributed
filesystems and shared multi-host volumes are unsupported and fail closed. The
Compose initializer recognizes only this exact directory and repairs its
validated entries on container recreation so a retained lock cannot make a
normal upgrade unsafe.

Peer HTTP never reuses MCP/admin bearer tokens. Production
destinations are HTTPS-only, redirects and environment proxies are disabled,
and every DNS answer must pass the checked-in special-purpose-address policy.
See [`PROJECT_MESH.md`](PROJECT_MESH.md) for the public wire, resource and
failure-order contract, and [`ARCHITECTURE_CONTRACTS.md`](ARCHITECTURE_CONTRACTS.md)
for the fail-closed invariants referenced by identifier in code comments.

## Local mode without authentication

Authentication is on by default. `HIVEMIND_AUTH` accepts exactly `on` or `off`;
any other value, including an empty one, refuses startup. `off` is the opt-in
local mode designed for one person's computer. The Portal enters without a
login form and permanently identifies the unauthenticated common scope. See
[Local mode](LOCAL_MODE.md) for onboarding, offline transitions and recovery.
Under `off`, every local program shares one fixed common profile:
spaces are created without invitation, notes, consolidation, LONG ingestion and
search, backups and the destructive tools keep their existing confirmations.
Credential, token, invitation, administrator, provider and publication tools
answer `not_applicable_in_local_mode`; routes outside the MCP endpoint, the
`/api/tool` proxy, the read-only `/api/spaces|space|live|bank` routes and static
assets answer `404`, and `/api/login`/`/api/logout` answer `403`.

A client may name itself with the optional header
`X-Hivemind-Agent: <name>` (1-64 ASCII letters, digits, `.`, `_` or `-`,
starting with a letter or digit; case-insensitive). Without it the caller is
`local`; an invalid value is refused with `400 invalid_local_agent_declaration`.
The name is an attribution label, not an identity: any local program can use
any name, two programs using the same name are the same actor, and it grants
nothing. Notes record it with a derived stable `local_actor_id`;
`mid_consolidate` without `agent` consolidates only that actor's notes, an
explicit `agent=""` consolidates every note of the space. Automatic
consolidation (`AUTO_CONSOLIDATION_THRESHOLD`) does not run under `off`: it has
no declared caller, so consolidate explicitly with `mid_consolidate`.

The first `off` start on fresh storage writes the durable mode record
`_system/auth-mode.json` (`off`, epoch 1) with an immutable intent and receipt
under `_system/auth-mode/`; later starts check it and never rewrite it. A start
under `on` probes that key and its retained journal and refuses when it says
`off`. A corrupt, unreceipted or configuration-mismatched record refuses serving.
If the first start is interrupted while writing the record, the process refuses
with `mode_transition_incomplete <operation_id>` until the offline mode command
(`--mode-resume <operation_id>`) can settle the same retained operation under
existing operator authority and qualified clean maintenance. An incomplete first
installation without that authority or clean receipts stays quarantined and
requires explicit operator reconciliation; no new bootstrap bypass is created.
Do not delete mode records or their journal to force a restart. Storage must offer the
same conditional exact I/O (`If-None-Match`/`If-Match`) as the AUTH17 registry.

`off` starts only when every condition holds; otherwise the process exits before
opening a listener:

- `HIVEMIND_LOCAL_INGRESS` is `loopback-bind` (native process) or
  `container-loopback-publish` (the Compose local profile only; it also refuses
  outside a Docker container);
- `HIVEMIND_LOCAL_PORT` is the client-facing port (not 80). For `loopback-bind`,
  `MCP_SERVER_HOST` is exactly `127.0.0.1` and the port equals
  `MCP_SERVER_PORT`;
- Project Mesh is disabled explicitly (`HIVEMIND_MESH_ENABLED=false`);
- either the durable mode record already says `off`, or storage is fresh: no
  space, backup or other data prefix, and no credential other than the
  product's internal one. Switching an existing deployment to `off` needs the
  explicit offline transition described in [Local mode](LOCAL_MODE.md#change-mode-offline).

With Docker Compose, use both files and never set `off` in `.env` with the base
file alone, which publishes the WAF on every host address. On a first
installation run the one-time store provisioning before `up`; without it Core
exits with `StoreError; operational_identity`:

```bash
docker compose -f docker-compose.yml -f docker-compose.local.yml build
docker compose -f docker-compose.yml -f docker-compose.local.yml \
  run --rm --no-deps hivemind-operational-init
docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --wait
```

These three commands are no longer the whole first installation. Core also
needs an installed authority store and `HIVEMIND_IMAGE_DIGEST`; without the
digest it exits with `auth_runtime_authority`. The complete sequence run for
the SQLite profile is in [Local mode](LOCAL_MODE.md#fresh-sqlite-profile).

The profile publishes only the WAF, on `127.0.0.1:${HIVEMIND_LOCAL_PORT:-8080}`.
Use Docker Engine 28 or later and Docker Compose 2.30.1 or later as described in
[Local mode](LOCAL_MODE.md#install-a-clean-local-deployment). The read-only
Graph binding subpath itself requires Engine 26 or later.
Check the resolved configuration:

```bash
docker compose -f docker-compose.yml -f docker-compose.local.yml config --format json | python3 scripts/check_local_compose.py -
```

Under `off`, every request must carry `Host: localhost:<port>` or
`127.0.0.1:<port>` (`/health` and `/metrics` excepted for container probes);
a present `Origin` must be the same local origin; cross-site or same-site
`Sec-Fetch-Site`, `Authorization`, `?token=`, non-JSON bodies and methods
other than GET/HEAD/POST/DELETE are refused. Forwarded headers
(`X-Forwarded-For`, `X-Real-IP`, `Forwarded`) are never trusted, and the native
entrypoint disables uvicorn proxy-header rewriting. A launcher that starts the
ASGI factory itself must keep the literal `127.0.0.1` bind; a request reaching
another local address is refused.

Qualified platforms (LOCAL-1, 2026-10-13), each with the shipped profile, a real
loopback client and a distinct network client
(`scripts/local_ingress_probe.py`):

| Platform | Tested versions | Result |
| --- | --- | --- |
| macOS Docker Desktop | Desktop 4.79.0, Engine 29.5.3, Compose 5.1.4, macOS 26.6.2 | Loopback matrix passed; LAN address and `[::1]` refused; container addresses not routable from the host. |
| Linux Docker Engine | Engine 29.9.0 (nf_tables), Compose 5.6.0, in a `docker:29-dind` host on the LinuxKit 6.12 kernel | Loopback matrix passed; a distinct host on the same L2 network is refused on the host address, cannot route to container addresses and gets no answer to frames sent to `127.0.0.1`. |

The installed-client qualification of the assembled 1.7.0 candidate (LOCAL-4,
2026-10-30) repeated the shipped profile on the same Docker Desktop and on a
real Linux host (Docker Engine 29.9.1, Compose 5.6.0, Ubuntu 24.04.5, kernel
6.8.0-147) with Claude Code 2.1.308 and Codex CLI 0.166.0. The exact matrix, its
client scope (the Linux leg reaches the engine through an SSH tunnel) and the
limits are in [Local mode](LOCAL_MODE.md#qualified-platforms-and-clients).

Limits that no configuration removes: every program
and OS user on the machine can use the port, including containers that reach
host loopback through Docker Desktop's `host.docker.internal` and containers
that can reach the WAF container address; a tunnel, port forwarder or reverse
proxy exports the access and is unsupported.

## What Hivemind does NOT claim

<!-- non-claims -->
Hivemind ships with **Project Mesh V1 / Mesh Sync V1**: full-mesh
all-ACK coordination (every active member in the authoritative membership view
acknowledges every mutation). Per ADR-0018, the product/service name "Hivemind" is kept
distinct from the protocol label; the bounds below attribute to the
V1 protocol, not to the product as a whole.

The V1 protocol does NOT claim:

- **No quorum.** Project Mesh V1 / Mesh Sync V1 is not a quorum system.
  Every acknowledged write is acknowledged by every active member. An
  unreachable member blocks or fails the write until recovery or an explicit
  membership change; there is no majority/minority or "reachable peers" logic.
- **No hub topology.** The protocol is full-mesh; there is no central
  relay or star-shaped fan-out.
- **No permanent master.** No peer holds a durable primary role.
- **No leader runtime.** There is no live leader-election loop; the
  protocol does not depend on a runtime-elected coordinator.
- **No CRDT reconciliation.** Project Mesh V1 / Mesh Sync V1 does not
  ship CRDT merge semantics or offline-first divergent-merge.
- **No multi-space merge.** Cross-space merge semantics are out of
  scope for V1.
- **No parallel consolidation.** V1 consolidates serially per space;
  parallel consolidation is not in the V1 contract.
- **No multi-tenant scope (ADR-0003).** A single Hivemind deployment
  serves a single logical operator; the V1 protocol does not provide
  multi-tenant isolation.

Adjacent bounds that frame the V1 surface:

- **Long backend is derived-only (ADR-0010).** Long state is a
  non-authoritative view derived from authoritative live + bank state.
  Hivemind never treats long-backend output as a write path.
- **Bound by the public threat model.** Hivemind defends against the
  documented threat surface in [`docs/SECURITY.md`](SECURITY.md); it is not a
  substitute for network-level or host-level hardening (operator
  egress, S3 IAM, host audit) which the operator owns.

See the [public architecture contracts](ARCHITECTURE_CONTRACTS.md) for the
canonical product, feature, protocol, and authority boundaries.
<!-- /non-claims -->

## References

- [`ARCHITECTURE_CONTRACTS.md`](ARCHITECTURE_CONTRACTS.md) — stable decision
  labels and public architecture boundaries
- [`SECURITY.md`](SECURITY.md) — public security and threat-model contract
- [`MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md`](MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md)
  — separate-services migration guide
