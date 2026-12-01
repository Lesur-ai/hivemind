# Local mode and controlled mode changes

Authentication is on by default. `HIVEMIND_AUTH=off` is for a loopback-only
deployment on one person's computer. Every program and OS user able to connect
has the same common access. Agent labels provide attribution, never privacy,
identity verification or IAM rights. Personal and Mesh spaces remain sealed.

## What local mode is, and what it is not

| Guaranteed | Not guaranteed |
| --- | --- |
| Authentication stays **on by default**; `off` is opt-in and never an automatic fallback. | Authentication, per-agent or per-user confidentiality, individual revocation, non-repudiation. |
| No login, identity provider, bearer token, bootstrap key or invitation is needed by any client. | Protection against another program or OS user on the same machine: every one of them has the same access. |
| Requests with a foreign `Host` (except sanitized `/health` and `/metrics`), `Origin` or cross-site fetch, any credential, forwarded-header tricks, or a non-JSON body are refused before any content is read or written. | Protection when a tunnel, port forwarder, VPN, reverse proxy or `docker` port mapping exports the local port: it exports the trust. |
| Personal and Mesh spaces stay sealed; active common spaces of the default tenant are available to all local programs. | That an agent label is true: `X-Hivemind-Agent` is a name chosen by the caller, never an identity. |

An `off` deployment must be treated as a notebook shared by everything running
on that computer. Do not use it for confidential or regulated data, do not
expose it, and use authenticated mode (the default) for anything shared.

The online memory-maintenance route `/api/maintenance` is temporarily unavailable
with the authority store. Stop Core and Graph for offline maintenance;
store-backed online maintenance is tracked separately in #1764.

## Install a clean local deployment

Use Docker Engine 28 or later and Docker Compose 2.30.1 or later. The Graph
volume subpath requires Engine 26 or later, and Engine 28 fixes the
[localhost publication issue](https://docs.docker.com/engine/network/port-publishing/#publishing-ports)
in earlier releases. The profile uses the supplied Neo4j and Qdrant services
and needs a configured authority store. Mid and long memory also need configured chat and
embedding providers ([provider guide](INFERENCE_PROVIDER_PROFILES.md)); without
them `/health` reports `degraded` and short memory still works. SQLite is not
encryption. Protect the local volumes and sensitive recovery bundles, and use
an encrypted volume wherever encryption at rest is required. Generalized
application-layer encryption and key rotation remain deferred.

<a id="fresh-sqlite-profile-qualification-in-progress"></a>

### Fresh SQLite profile

This profile uses separate Core and Graph SQLite databases. Initialize the
authority store and first owner using the [fresh-install procedure](AUTH17_FRESH_INSTALL.md),
including its persistent Core data volume, before starting Core. Follow the
SQLite-specific initialization for the memory and Graph stores in
[SQLite storage](SQLITE_STORAGE.md). Keep all volumes and credentials; do not
reinitialize a populated or damaged store. Use a single host and a supported
local filesystem, not a network filesystem.

For a new deployment, `configure_dev_env.py` writes a private `.env`. Add
`HIVEMIND_LOCAL_PORT` when the port is not 8080, and set the inference settings
before building. The generated file contains active `LLMAAS_*` assignments.
If you use the split `INFERENCE_CHAT_*` and `INFERENCE_EMBEDDING_*` settings,
remove or comment out **every** `LLMAAS_*` assignment, including empty ones,
and unset any exported `LLMAAS_*` variables. Mixing the legacy and split
families fails at startup. Use a complete provider example from
[Exact split configuration](INFERENCE_PROVIDER_PROFILES.md#exact-split-configuration).
Edit the private `.env` after the first command below, before running the build:

```bash
python scripts/configure_dev_env.py --backend sqlite --local
F="-f docker-compose.yml -f docker-compose.local.yml"
docker compose $F --profile sqlite-init --profile operational-init build
export HIVEMIND_PULL_POLICY=never
export HIVEMIND_IMAGE_DIGEST=$(docker image inspect hivemind:latest --format '{{.Id}}')
docker compose $F --profile operational-init run --rm --no-deps hivemind-operational-init
docker compose $F --profile sqlite-init run --rm --no-deps hivemind-sqlite-init
docker compose $F --profile sqlite-init run --rm --no-deps graph-sqlite-init
docker compose $F run --rm --no-deps hivemind \
  python -m live_mem.auth_install_cli --store-path /data/core/authority.sqlite
docker compose $F up -d --wait
```

Core refuses to start without `HIVEMIND_IMAGE_DIGEST` (`sha256:` followed by 64
hexadecimal characters). A locally built image has no registry digest; the run
supplied the local image ID. `HIVEMIND_PULL_POLICY=never` keeps Compose from
rebuilding, and so changing, that image between the commands. Under `off` the
installer needs no owner email and prints no secret. It puts Core's LONG
credential and Graph's binding on the Core volume. Graph mounts only the binding
directory, read-only. Keep the authority store directly in `/data/core` so the
binding and credential are at the paths the profile mounts. Run each initializer
once. If the store was created but the binding could not be published, use
[the binding recovery command](AUTH17_FRESH_INSTALL.md#create-the-store-and-select-the-destination)
with the two local Compose files.

`--local` sets `CONSOLIDATION_BATCH_SIZE=5` in the private `.env`: local mode
consolidates in batches of 5 notes. Without the flag the file keeps the
authenticated template value, 2. A value you set yourself is never replaced,
in either mode. An installation made before this flag keeps the 2 its `.env`
contains. To use the local default, set `CONSOLIDATION_BATCH_SIZE=5` in that
`.env`, then run the `up -d --wait` command of
[Stop, restart or remove the local stack](#stop-restart-or-remove-the-local-stack)
with its image settings exported: Compose recreates Core and the worker with
the new value and keeps the data.

For a disposable, isolated test stack with a synthetic inference provider,
the optional partial workload can be run from the repository:

```bash
python -m scripts.local_qualification.sqlite_journey --base http://localhost:8080 \
  --disposable-synthetic-provider
```

It creates a new space and retains it, checks small LONG documents, original
bytes and SHORT reads during ingestion, and records measured timings. Its output
explicitly lists what it does not verify. It does not establish the backend,
S3 or metadata isolation, provider quality, transition, backup, migration or
release readiness; those require their own evidence.

### Updating an existing local store

If Core still uses `hivemind_secrets`, stop the local stack and use the
[existing-store adoption procedure](UPGRADE_1_6_TO_1_7.md#existing-17-deployments-before-the-single-core-volume).
Run only the networkless adoption job with the authority overlay, using the
local stack's existing project name and the intended Core image. For a locally
built image, set `HIVEMIND_IMAGE` to its tag for that job. After it confirms
`graph_binding: true`, start with `docker-compose.yml` and
`docker-compose.local.yml` again. Retain the old volume until the new startup
and LONG access are verified.

The authority store retains retired space identifiers. After deletion, that
space's backups can no longer be listed or restored on the same deployment
(`space_unavailable`). Download its complete archive first: a deleted space is
recovered by importing that archive into a fresh deployment; see
[Back up and delete a space](#back-up-and-delete-a-space).

### External S3 profile

The S3 profile requires an external S3-compatible service with conditional
writes and deletes and a dedicated bucket. Initialize the authority store on
the persistent Core volume as described in the
[fresh-install procedure](AUTH17_FRESH_INSTALL.md). The local ingress must bind
the published port to loopback only. No client bearer is used in local mode.

## Connect a browser, CLI, Claude Code or Codex

Open `http://localhost:8080/` (the published local Portal URL). The
permanent “Local mode — no authentication” notice explains the shared scope;
no login is necessary. The **Connect Claude Code or Codex** dialog shows the
actual `/mcp` URL.

The URL host must be `localhost` or `127.0.0.1` and the port exactly the
published one; anything else (another name, another port, `[::1]`, a LAN address,
a tunnel on a different local port) is refused with `421 local_host_rejected`
before routing, including on `/`, `/mcp`, `/api/tool` and `/api/spaces`.
Only GET/HEAD on the sanitized public status
routes `/health` and `/metrics` are exempt from this `Host` check so container
health probes work; they expose no space data. In the 20 November run,
`/health` answered 200 even with a foreign `Host`.
Use plain HTTP; no client may send an `Authorization` header or `?token=`.

**Hivemind CLI**: explicitly pass an empty token. The CLI otherwise falls back
to `MCP_TOKEN`, `ADMIN_BOOTSTRAP_KEY` or the bootstrap key in its `.env`, and
local mode rejects that credential. With no declaration header, notes use the
shared local attribution described below.

```bash
uv run python scripts/mcp_cli.py --url http://localhost:8080 --token '' whoami
uv run python scripts/mcp_cli.py --url http://localhost:8080 --token '' space list
```

**Claude Code** (a clean user or local scope entry, no token variable):

```bash
claude mcp add --transport http hivemind http://localhost:8080/mcp \
  --header "X-Hivemind-Agent: claude-code"
claude mcp list   # hivemind: http://localhost:8080/mcp (HTTP) - ✔ Connected
```

**Codex** (`~/.codex/config.toml`; no `bearer_token_env_var`):

```toml
[mcp_servers.hivemind]
url = "http://localhost:8080/mcp"
http_headers = { "X-Hivemind-Agent" = "codex" }
```

Interactive Codex asks before each write tool as usual. A non-interactive
`codex exec` run refuses write tools unless you also set
`default_tools_approval_mode = "approve"` for that server, which is a client
decision outside Hivemind. Each client keeps its own header; a client with no
header is the shared actor `local`.

`system_whoami` reports `auth_mode`, `mode_epoch`, `declared_agent` and
`scope: local-common`, with `authenticated: false`. Health also reports mode and
epoch; service failures remain unhealthy. IAM, token, personal-space and personal
publication operations are not applicable and are refused by the server.

MCP discovery (`tools/list`) lists the 53 tools the local profile allows on a
common space, including space deletion, backups and restore, LONG ingestion and
LONG maintenance, which authenticated discovery keeps for operators. Refused
tools are never listed. A client that was connected before an upgrade sees the
new tools after it reconnects. Destructive tools keep their own safeguards:
`space_delete`, `backup_restore`, `backup_delete` and `mid_delete` refuse to run
without `confirm: true`; `long_reindex` and `long_archive_reindex` rebuild the
derived LONG indexes without a confirmation argument; `mid_write` replaces a
memory-bank file directly.

## Attribution, shared access and notes

The header is optional, 1–64 ASCII characters (`[A-Za-z0-9][A-Za-z0-9._-]*`),
case-insensitive, and may appear once. An invalid, empty or repeated value is
refused (`400 invalid_local_agent_declaration`), never replaced by `local`.

| You do | You get |
| --- | --- |
| Two clients, two different headers (`claude-code`, `codex`) | Two actors; each note carries its own `declared_agent` and `local_actor_id`. |
| Two clients, the **same** header | One shared actor and shared attribution. |
| A client without the header | The shared actor `local`. |
| Any program declares another's name, or `admin` | It is that actor. Nothing is verified and nothing extra is granted: credential, token, invitation and provider tools answer `not_applicable_in_local_mode`. |

`local_actor_id` is computed from the declaration, so it is stable across
restarts, and identical in two deployments that use the same declaration; it
means something only together with the deployment's `origin_instance_id`. Notes
record `authorship_kind: local_declared` and `auth_mode: off`; they never carry
an authenticated principal, and nothing ever turns them into one (not even after
a return to authenticated mode). `mid_consolidate` without `agent` consolidates
only the caller's own notes; `agent="<declaration>"` selects that declared actor's
notes; `agent=""` is the explicit common selection of every note, whatever its
provenance kind.
Create spaces with `space_create`, or with **Create space** on the Portal's
Spaces screen, without any invitation; they are common to all local programs.

On a common space the Portal offers the actions the local profile admits
(#2915): **Consolidate** from the space's SHORT view (your notes or every
agent's) and from the Spaces list, **Edit** the rules in Settings (a recovery
point is created first, as in authenticated mode), **Send MID files to LONG**,
**Upload document** and **Reindex** for LONG, and **Delete space** in Settings.
Settings › **Automatic consolidation** sets the space's threshold (see
[Automatic memory pipeline](#automatic-memory-pipeline)). The server still
decides each request. Two settings are not offered in the Portal yet: the
space's automatic archive and MID size target (use `space_update` as shown
below), and backups (the server takes complete backups, but the Backups card says the
Portal does not offer them yet; use the calls in [Back up and delete a space](#back-up-and-delete-a-space)).

## Automatic memory pipeline

On a common space the memory moves forward by itself, as in authenticated mode
(#2913):

1. When a space holds at least the threshold of pending local notes (instance
   default `AUTO_CONSOLIDATION_THRESHOLD`, 50), the server starts a consolidation
   on its own within about 30 seconds, after the usual cooldown.
2. The compaction that follows a consolidation runs when a MID file exceeds its
   size target (`MID_AUTO_COMPACT`, on by default).
3. Each compaction captures the previous version of the files it shortens; the
   archive worker projects that capture to LONG (`MID_AUTO_ARCHIVE`, on by
   default), so the Memory Vault fills without any manual call. `long_query`
   with the archive scope answers from it.

| Setting | Read | Set (any local program) |
| --- | --- | --- |
| Consolidation threshold of a space | `space_info` → `automatic_consolidation` | `space_auto_consolidation(space_id, threshold)`; `0` stops it, `"default"` restores the instance value. |
| MID size target of a space | `long_status` → `mid_automation.file_threshold_bytes` | `space_update(space_id, mid_file_threshold_bytes=<bytes>)` or at `space_create`; `"default"` restores. |
| Automatic archive of a space | `long_status` → `mid_automation.archive_enabled` | `space_update(space_id, mid_archive_enabled=false)`; `"default"` restores the instance policy. |

Attribution: an automatic run is submitted by the server itself under the
declaration `hivemind-automatic` (a label, like every declaration: it grants
nothing), with the deployment's `origin_instance_id` and current `mode_epoch`.
Its job shows `trigger.kind: note_threshold`, and the capture and LONG
documents it produces carry that provenance. An automatic run consolidates only
local notes written by this deployment; notes of another kind (kept from an
authenticated period, or imported) still need an explicit
`mid_consolidate(agent="")`. A manual consolidation is followed by the same
compaction, under its caller's provenance. MID policy changes are recorded in
the authority audit with the caller's `local_actor_id`.

If Core stops during an automatic run (crash, `SIGKILL`, power loss), no note is
lost: a note leaves SHORT only after its batch is written to MID. After the
restart the job answers `not_found`, and the space shows
`automatic_consolidation.state: blocked` with reason
`automatic_run_needs_attention`; automatic runs of that space wait for one
successful manual maintenance:

- notes still in SHORT (the stop came during the consolidation): run
  `mid_consolidate(space_id, agent="")`;
- no note left (the stop came during the compaction that follows): run
  `bank_compact(space_id, dry_run=false)`.

A capture written before the stop keeps its provenance and is projected after
the restart. The first projection of a space also creates its LONG binding.

## Back up and delete a space

Local MCP discovery advertises every tool of the local profile, including
`backup_create`, `backup_list`, `backup_restore`, `backup_delete`,
`space_delete` and `long_ingest_async`, so Claude Code and Codex can call them
directly. Builds before #2916, such as the 20 November build, listed only 23
tools and did not advertise these; on such a build, call them by exact name
through the Portal's `POST /api/tool` proxy below, with the same local ingress
checks and no credential. The Portal offers **Delete space** in local mode, but
no backup button yet, so back up with these calls. See [Registration versus discovery](MCP_TOOLS_SPEC.md#registration-versus-discovery).

Replace `example-space` with an existing common space. Create a **complete**
backup (short notes, memory bank and long-memory documents) **before** deleting
the space. Any local program may do it: under `off` a complete backup is an
ordinary common-space operation, not an administrator one.

```bash
curl --fail-with-body http://localhost:8080/api/tool \
  -H 'Content-Type: application/json' \
  -d '{"tool":"backup_create","arguments":{"space_id":"example-space","complete":true}}'
```

The answer is `status: accepted` with a `backup_id` such as
`example-space/full-<32 hex>` and `coverage: SHORT/MID/LONG`. The capture runs in
the background and briefly pauses writes to that space: until it finishes, a
write into the space (a note, a memory-bank write, a consolidation) answers
`maintenance_paused` and writes nothing, so retry it a moment later. List until
its `state` is `complete` (`failed` or `recovery_required` otherwise):

```bash
curl --fail-with-body http://localhost:8080/api/tool \
  -H 'Content-Type: application/json' \
  -d '{"tool":"backup_list","arguments":{"space_id":"example-space"}}'
```

Download the archive and keep it outside the deployment's volumes. Encode the
`/` of the identifier as `%2F`:

```bash
curl --fail-with-body -o example-space.tar.gz \
  'http://localhost:8080/api/backups/archive?backup_id=example-space%2Ffull-<32 hex>'
```

`backup_delete` with `confirm: true` deletes an archive you no longer need.
Without `complete: true`, `backup_create` still makes the older backup listed
with `coverage: legacy_unverified`: it is not a disaster-recovery procedure and
local mode cannot restore it.

Deletion is irreversible and retires the identifier. Only run the following
when you intend to delete that space and its memory:

```bash
curl --fail-with-body http://localhost:8080/api/tool \
  -H 'Content-Type: application/json' \
  -d '{"tool":"space_delete","arguments":{"space_id":"example-space","confirm":true}}'
```

Without `confirm: true` deletion is refused. On the tested build, successful
deletion returned `status: deleted` and the space disappeared from `space_list`.
Subsequent `space_info`, `short_read`, `backup_list` and `backup_restore` all
returned `space_unavailable`. Recreating the same identifier was also refused.

### Recover a deleted space

A deleted identifier stays retired on its deployment: importing its archive
there answers `backup_restore_target`. Recover it on a **fresh** local
deployment of the same product version (see [Fresh SQLite profile](#fresh-sqlite-profile)),
where that identifier was never used:

```bash
curl --fail-with-body \
  'http://localhost:8080/api/backups/archive?backup_id=example-space%2Ffull-<32 hex>' \
  -H 'Content-Type: application/gzip' -H 'X-Hivemind-Archive: 1' \
  --data-binary @example-space.tar.gz
```

The answer is HTTP `202` with `kind: restore`. List the space's backups until
that restore's `state` is `restored`; the space is then active with its notes,
memory bank and long-memory documents. While the import runs, the listing shows
the attempt even though the space is not active yet; a `failed` or
`recovery_required` state carries its `reason`. The import writes only into an identifier
that never existed on that deployment and refuses an archive of another product
version, an archive holding Mesh state, and `unsafe_recovery`. On the SQLite
profile one archive is limited to 64 MiB compressed, and each object inside it
to 64 MiB with at most 64 KiB of object metadata: an archive from an S3
deployment holding a larger object is refused before anything is written
(`backup_archive_capacity`).
If an import is refused before writing, the identifier stays reserved for that
same archive: fix the cause and send the same file again.

These are the lifecycle results of the source-bound 20 November run below.

## Stop, restart or remove the local stack

Run Compose from the same directory, with the same private `.env`, project
name (`-p` if used), profiles and ordered `-f` files as at installation. If you
added an isolation overlay, include it on every command below. Using another
project or omitting its overlay can select different resources.

For the two-file installation above, stop services while retaining their data,
then restart them. In a new terminal, first export the image settings again:
the installation commands set them only in that shell, not in `.env`.
Use the same locally built Core image as at installation (`hivemind:latest`
below; substitute your exact image tag if you used an isolation overlay).
Keep `HIVEMIND_PULL_POLICY=never` so Compose does not rebuild it between steps:

```bash
export HIVEMIND_PULL_POLICY=never
export HIVEMIND_IMAGE_DIGEST=$(docker image inspect hivemind:latest --format '{{.Id}}')
docker compose -f docker-compose.yml -f docker-compose.local.yml stop
docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --wait
```

Do not continue if `docker image inspect` fails or the digest is empty.
The 20 November run used the same commands with its third isolation file;
spaces, SHORT notes, MID files, LONG documents and mode/instance metadata
survived the stop and restart.

To remove a disposable local installation and permanently delete its
Compose-managed volumes, first make sure no data needs to be retained:

```bash
docker compose -f docker-compose.yml -f docker-compose.local.yml \
  --profile sqlite-init --profile operational-init down -v --remove-orphans
```

The run then used `docker image rm` with the three exact locally built image
names for that installation. If removing images, identify those exact names
first and remove only images no other stack needs. After removal, no container,
volume, network or image with the run's prefix remained, the local port refused
connections and the host's other containers were unchanged. `down -v` does not
remove the private `.env`, exported source tree or client registrations: the
run removed those separately, including `claude mcp remove hivemind` in the
same scope where it had registered the test server. Remove only the configuration
belonging to the installation you are discarding.

These are the stop/restart/removal results of the same 20 November run.

## Qualified platforms and clients

The dated runs below each bind to their own build only and carry over to no
later one. A documentation change alone never qualifies anything.

**Latest recorded run: SQLite profile, 20 November 2026**, `release/1.7` at
`79b3c3085844e9cc2b4403d920f2b1b36b5d60c0` (includes the local LONG and
space-deletion fixes).
An agent session using Claude Code drove real clients
non-interactively and a headless browser on the owner's Mac mini; no person
performed this run at a screen.

| Environment | Tested configuration |
| --- | --- |
| Platform | macOS 14.8.5 (23J423), arm64 |
| Docker | Desktop 4.100.0, Engine 29.9.3, Compose 5.7.1 |
| Provider | OpenAI via split `INFERENCE_*`: one chat profile (model identifier retained in the run evidence), embedding `text-embedding-3-small`, 1536 dimensions |
| Clients | Claude Code 2.1.309, Codex CLI 0.167.0, Hivemind CLI from the same source tree |
| Browser | Chromium 156.0.8078.4, Playwright 1.64.1, headless, 1440×900 |
| Data | Synthetic test sentences |

| Area | Result on that build |
| --- | --- |
| Fresh installation, health and loopback publication | Passed with an isolation overlay; `/health` healthy, `auth_mode: off`, epoch 1. |
| Both real MCP clients, SHORT, MID and cross-client bank read | Passed; consolidation in 13 s. |
| `long_push`, `long_ingest_async`, `long_query` from the other client | Passed; the 10 November long-write failure is absent. `long_ingest_async` used `/api/tool`. |
| Space backup and deletion | Passed through `/api/tool`; the 10 November deletion failure is absent. Deleted-space backups cannot be listed or restored on this deployment. |
| Attribution and refusals | 14/14 attribution checks and 19/19 ingress matrix cases passed. |
| Portal navigation, connection dialog and memory displays | Passed with observations recorded in the evidence; headless browser only. |
| Core killed during consolidation, then manually restarted | No note lost in two trials; new consolidation succeeded; immediate restart served after 56 s. Docker did not restart the manually killed container automatically. |
| Clean stop, restart and complete removal | Passed; data survived restart, then the disposable stack was removed without changing other containers. |

Limits: one platform, one provider configuration, no second machine, no human
browser acceptance. The host had exhausted Docker's default address pools, so
the run added `scripts/local_qualification/compose.isolation.sqlite.yml` as a
third file, with an explicit subnet, prefix and local image name. The clean-machine
sequence without that overlay was not verified. Linux, external S3, the
optional `sqlite_journey` workload and mode changes were not run. This is
neither release qualification nor general platform support or human acceptance.
Only recorded excerpts remain as evidence; raw session outputs are no longer
retained.

**Historical run: SQLite profile, 10 November 2026** (source commit `a6b06885`,
Hivemind 1.7.0 development line). One platform only: macOS 14.8.5 arm64, Docker
Desktop 4.73.0, Engine 29.4.3, Compose 5.1.3, with Claude Code 2.1.309 and
Codex CLI 0.167.0 on the same machine. Provider: OpenAI, chat model
`gpt-6-luna`, embedding model `text-embedding-3-small` (1536 dimensions),
through the split `INFERENCE_*` family.

| Area | Result on that build |
| --- | --- |
| Install with the sequence above, health, loopback publication | Passed. `/health` reports `off`, epoch 1. |
| Hostile Host, Origin, credential, proxy and method matrix | Passed (19 cases). |
| Attribution: separate, shared and absent header, invalid declarations, no authority from a name | Passed (14 checks), and with both real clients. |
| New space without invitation, short notes, `mid_consolidate`, bank read by the other client | Passed with both real clients (three notes in about 12 s). |
| `SIGKILL` of Core during a consolidation | Passed: no note or identity lost; Core serves again after about one minute; a new `mid_consolidate` consumes the notes. |
| LAN address, `[::1]`, Core and Graph ports from the host | Refused. A container reaches the port through `host.docker.internal` (see Known limits). |
| Wrong profile at startup (no or unknown ingress, Mesh on, `OFF`, empty value, port 80, `on` against an `off` store) | Every case exits before serving. |
| Space backup, authority-store snapshot and restore to a new path | Passed for `backup_create`, the snapshot and the restore. |
| Long memory: `long_push`, `long_ingest_async`, then `long_query` | Failed. Both writes answer `Internal server error`, so nothing can be searched. Long memory is not usable in local mode on that build. |
| `space_delete` | Failed with `Internal server error`; restoring a space backup needs the deletion first, so it could not be completed. |

**Historical run: external S3 profile, 30 and 31 October 2026** (source commit
`3b13ca82`), on a disposable external S3-compatible store, with the same
provider configuration. It predates the authority store and the SQLite profile
and qualifies neither. Its platforms:

| Platform | Tested | Clients | Result |
| --- | --- | --- | --- |
| macOS Docker Desktop | macOS 26.6.2 arm64, Docker Desktop 4.79.0, Engine 29.5.3, Compose 5.1.4 | Claude Code 2.1.308, Codex CLI 0.166.0, same machine | Install, both clients, separate and shared attribution, new space, restart after `SIGKILL`, hostile Host/Origin/credential/proxy matrix, wrong-profile refusals, LAN address refused. |
| Linux Docker Engine | Ubuntu 24.04.5 amd64 (kernel 6.8.0-147), Docker Engine 29.9.1, Compose 5.6.0 | The same two clients, **through an SSH tunnel** from another machine | Same matrix on the engine; another host cannot connect; own non-loopback IPv4/IPv6 addresses refused; clients reach it only through the tunnel, which exports the trust. |

In the historical October S3 run, on both platforms, the clients also ran the memory chain:
notes written by one client, `mid_consolidate` (about 10 s for three notes),
`long_push` (re-pushing unchanged bank files is skipped), and `long_query`
answering from the other client with the facts of those notes. A `SIGKILL` of Core
while a consolidation was waiting for the provider lost no note and no identity; a
new `mid_consolidate` then consumed the surviving notes. A `SIGKILL` of Core and
Graph together left the long-memory search answering as before.

Transport in the recorded runs: MCP streamable HTTP on `/mcp`. The `/api/tool` proxy of
the Portal shares the same gate. These tables say what was run; they do not
extend support to other versions.

The historical S3 transition proof used the previous journal-based contract and
is not evidence for the authority-store command described below. The 10 November
SQLite run exercised that command on the stopped deployment: `off` to `on` and back,
with the audit verified at each step. Under `on` every request without a
credential was refused, a declaration header granted nothing, and after the
return the spaces, notes and their declared provenance were unchanged at epoch
3. That round trip is an observation of the shipped command, not a supported
journey: by owner decision of 10 November 2026 there is no direct path from a
local installation to authenticated mode. Moving to authentication is a new
deployment; see [Change mode offline](#change-mode-offline).

## Known limits

- Everything that can open a TCP connection to the local port shares the same
  access: other programs, other OS users, containers (on Docker Desktop through
  `host.docker.internal`; on Linux through the bridge address of the WAF
  container, with a valid `Host`), browser extensions acting as you.
- A tunnel (`ssh -L`, a port forwarder, a VPN) that preserves the `localhost:<port>`
  Host header exports the access to its other end. A tunnel on a different local
  port is refused by design.
- `X-Forwarded-For`, `X-Real-IP` and `Forwarded` are ignored, never trusted.
- IPv6 is not served; `[::1]` is refused.
- After a crash of Core, the next start waits for the previous serving lease to
  expire: Core restarts a few times with `core_already_active`, then serves again
  after about one minute. Nothing needs to be deleted or repaired.
- A manual `mid_consolidate` without `agent` consolidates the caller's own
  notes, so a caller with no notes of its own gets "No new notes to consolidate"
  even when other actors have pending notes; name the author with
  `agent="<declaration>"`, or pass `agent=""` to consolidate every pending note
  (it also consumes notes of the other provenance kinds). Automatic runs need no
  call; see [Automatic memory pipeline](#automatic-memory-pipeline).
- Consolidation and ingestion job records live in the Core process (the queue
  is `in_memory_best_effort`). After a restart the job identifier answers
  `not_found`; the notes it was working on are still there, and an interrupted
  automatic run pauses its space until one successful manual maintenance (see
  [Automatic memory pipeline](#automatic-memory-pipeline)).
- The WAF applies no rate limit in the local profile (#2883). Every local
  program and the Portal reach it through the same bridge or VM gateway address,
  so a per-address limit only made them refuse one another. A runaway local
  script is therefore not slowed down by the WAF: stop it. Authenticated
  deployments keep their rate limits unchanged.
- Tools that need identity (tokens, invitations, groups, personal spaces,
  publication, provider configuration) are not available. In the Portal, neither
  Account (`#/account`) nor Identity and access (`#/identity`, including the former
  `#/access`) exists: opening either goes to Spaces with a notice that the screen is
  not applicable in local mode, and the navigation does not list them. A space has
  no Access section either; `#/spaces/<id>/access` answers with the same notice.
- Six tools registered after the original matrix are classified explicitly:
  - `journal_query`, `long_pending_list`, `space_activity_summary` and
    `space_activity_operations` read common spaces like the other reads. The
    Portal Dashboard, Analytics, Operations and journal views show their data. A
    sealed space has no history, no count and no row; naming it in `space_ids`
    answers like an unknown identifier, and a direct read of it answers
    `space_unavailable`. The service, LONG destination and health sections of the
    analytics are not part of local mode.
  - `admin_configuration` answers `not_applicable_in_local_mode`: deployment
    configuration (including the instance defaults of the automatic pipeline)
    is edited in `.env`, not through a tool. `space_auto_consolidation` sets the
    threshold of a common space (#2913).
- For the external-S3 profile, the backend must keep the S3 conditional-write
  semantics; a service that ignores them voids the mode-record guarantees.

## Diagnose

| Symptom | Cause | Action |
| --- | --- | --- |
| A note or memory-bank write answers `maintenance_paused` | A complete backup or an import of that space is running and holds its pause (#2962) | Nothing was written. Retry once `backup_list` shows the backup `complete`; a consolidation refused this way kept its notes, so run it again. |
| A complete backup ends `failed` right after `backup_create` | Long-memory ingestion of that space was still queued or running, or a write admitted just before the backup had not finished (#2962) | Wait until `long_ingest_list` shows no queued or running job, then create the backup again. |
| Core exits: `HIVEMIND_AUTH=off requires HIVEMIND_LOCAL_INGRESS …` | Only the base Compose file, or a hand-written environment | Use both Compose files; do not set `off` elsewhere. |
| Core exits: `… Project Mesh to be disabled explicitly` | Mesh not disabled | `HIVEMIND_MESH_ENABLED=false` (the local profile sets it). |
| Core exits: `StoreError; operational_identity` | First installation without store provisioning | Run `hivemind-operational-init` once. |
| Core exits: `auth_mode_mismatch … durable record says off` (or the reverse) | Configuration and the stored mode record disagree | Restore the original configuration or follow the offline transition below. Never delete the store mode record. |
| Core exits (code 3): `auth_runtime_authority` | `HIVEMIND_IMAGE_DIGEST` is unset or is not `sha256:` followed by 64 hexadecimal characters | Export it before `up`; for a locally built image use the image ID (see the installation sequence). |
| Core restarts with `core_already_active`, then logs `core_lease_wait … previous_lease_quarantine` | Core was killed or crashed; the previous serving lease has not expired | Wait about one minute. Do not delete the store or its lease. |
| Core exits: `Internal long-runtime token is unavailable` | The credential is missing from the Core volume | For an existing secret volume, follow [Updating an existing local store](#updating-an-existing-local-store). Keep the original credential. |
| Docker cannot mount Graph's `graph` subpath | The installer or the adoption job has yet to publish the binding | For a new store, follow the [binding recovery command](AUTH17_FRESH_INSTALL.md#create-the-store-and-select-the-destination). For an old secret volume, use the [adoption procedure](#updating-an-existing-local-store). |
| Graph exits: `Graph Memory has no Core authority binding` | Graph was started or recreated with the base Compose file alone | Use both Compose files for every command, including a single-service `up`. Graph does not fall back to 1.6 authentication. |
| Graph exits: `HIVEMIND_AUTH_ENV_FILE is not a private installer binding` | The mounted `graph.env` is missing, invalid or has incorrect ownership or permissions | Check the Compose project and mount. Recover a missing binding with the [binding recovery command](AUTH17_FRESH_INSTALL.md#create-the-store-and-select-the-destination). For an invalid file, retain the volume for inspection. |
| `maintenance_cli auth-mode --mode on` answers `maintenance_refused` on a store that never had a user | The first switch to `on` needs an owner (`--owner-email`) | Do not convert the installation: this direct path is not supported. Deploy a new authenticated installation, as described under Change mode offline. |
| `421 local_host_rejected` | URL host/port is not `localhost:<port>` / `127.0.0.1:<port>` | Use the published port; no tunnel on another port. |
| `403 local_origin_rejected` | Cross-site or foreign `Origin` | Use the Portal from the local origin only. |
| `400 local_mode_rejects_credentials` | A token header or `?token=` is still configured in a client | Remove it; local mode accepts no credential. For `mcp_cli.py`, pass `--token ''` to override its bootstrap-key fallback. |
| `400 invalid_local_agent_declaration` | Malformed or repeated header | Fix the value. |
| `not_applicable_in_local_mode` / `local_mode_unclassified` | An identity or deployment tool (including `admin_configuration`), or one not yet classified for local mode | Not available in `off`; use authenticated mode. |
| `space_unavailable` | Sealed, already-existing or retired space ID; also backup listing/restoration after deletion | Use a new ID for a new space. Sealed spaces are not exposed; a deleted space's backups cannot be listed or restored on this deployment: import its downloaded complete archive into a fresh deployment. |
| `backup_restore_target` | The import target identifier exists or existed on this deployment, or its Core or long-memory namespace is not empty | Import into a fresh deployment where the identifier was never used. |
| `backup_archive_capacity` on a complete backup or an import | The SQLite profile stores one archive, and each object inside it, as one object of at most 64 MiB with at most 64 KiB of metadata | Reduce the space's long-memory documents, or use the S3 profile. An import refused this way wrote nothing. |
| `/health` is `degraded`, LLMaaS not configured | No inference provider in `.env` | Configure chat and embeddings; short memory works without. |
| `mid_consolidate` job `failed`: `No chat inference provider is configured` | No chat provider, so consolidation cannot run (short memory is unaffected) | Configure the `INFERENCE_CHAT_*` family or the legacy `LLMAAS_*` pair, then rerun `mid_consolidate`. |
| `long_push` answers `Embedded long runtime is unavailable (health check)` | The embedded long runtime reports unhealthy (observed on a deployment with no inference provider configured) | Configure the chat and embedding providers, then check `docker compose logs graph-memory`. |
| `mid_consolidate` ends with "No new notes to consolidate" while notes are pending | `agent` was omitted, so only the caller's own notes were selected and the notes belong to another declared actor | Pass `agent="<author's declaration>"`, or `agent=""` to select every pending note, or call with the author's `X-Hivemind-Agent` value. |
| `429 Too Many Requests` from the WAF | The local profile loads no rate limit, so the WAF was started without `docker-compose.local.yml`, or from a configuration older than #2883 | Recreate the stack with both Compose files and validate it with `scripts/check_local_compose.py`. |

## Change mode offline

A local installation is not converted to authenticated mode in place (owner
decision of 10 November 2026, which confirms the decision of 2 November for the
SQLite profile). To move to authentication, deploy a new authenticated
installation with the [fresh-install guide](AUTH17_FRESH_INSTALL.md). Carrying
the data of the local installation over to the new one is not a supported
procedure. The `auth-mode --mode on` command is still shipped and still
performs the transition; the command and the design contract are not yet
aligned with this decision, so what this section says about `--mode on`
describes the command, not a supported procedure.

Stop and drain Core, Graph and all other writers before changing mode. Back up
the authority store and export its audit history according to the
[production restore procedure](product/install/production.md). Configure the
memory storage for the maintenance command so it can inventory the spaces.
For a SQLite authority store, run:

```bash
uv run python -m live_mem.core.maintenance_cli auth-mode \
  --store-path /data/core/authority.sqlite --mode off --confirm-core-stopped
```

For PostgreSQL, replace `--store-path` with `--postgres-dsn-file` pointing to a
private DSN file; select `--postgres-schema` if needed. The command inventories
Mesh prefixes while offline. It refuses with `auth_mode_off_unsafe` if there is
any personal or Mesh space or more than one tenant. It may record an audited
Mesh classification even when the transition is refused. Every active common
space in the default tenant becomes visible to every local program; there is no
per-space selection. Mode changes and Mesh classifications are audited.

After a successful command, set `HIVEMIND_AUTH` to the committed mode and restart
the services with loopback ingress for `off`. Changing the configuration alone
fails closed. The command also accepts `--mode on` with the same offline
procedure; that direct return is not a supported path (see the top of this
section). A fresh off-mode installation has no user: on its first switch
supply `--owner-email owner@example.org` as well. The command creates the pending
owner and prints a one-time local setup secret; retain it privately. If the
secret is lost, issue a replacement with the offline `local setup` command in
the fresh-install guide. A deployment that already has users keeps them and
does not accept a replacement owner email. The operator report lists common spaces without an active direct
space grant; the audit records their count and a digest of the sorted list.
Keep the report private. A space created in local mode has no user grant, so it
is invisible after returning to authenticated mode until an operator explicitly
grants access. The declared local label is not associated with a user.
If the command committed but its report was lost, while all writers remain
stopped rerun `auth-mode --mode on --confirm-core-stopped --resume-report`
with the same store arguments. Recovery refuses if the current list no longer
matches the recorded count and digest; an ordinary `--mode on` remains a no-op.
A restore requires an empty authority store and cannot undo effects
already observed elsewhere; see the production restore procedure.
