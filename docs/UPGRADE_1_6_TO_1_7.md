# Upgrade from 1.6 to 1.7

The authority database replaces the 1.6 token registry. The import is offline:
stop every 1.6 Core and Graph process and every other importer before the dry
run, and keep them stopped through activation. This is an operator
precondition; the command cannot discover an uninstrumented writer. Back up the
1.6 deployment and retain its recovery material before beginning. Native v3
registries are not migrated: reinstall those development instances.

The 1.7.0 operator upgrade and recovery commands support SQLite. PostgreSQL is
qualified as a store backend, but its operator install, import and recovery
workflows are not supported in this release.

The sections below follow the order of the upgrade: stop and back up 1.6,
prepare the 1.7 release and configuration, copy the Graph credential, provision
the operational volume, import, start 1.7 over HTTPS, then verify.

## Preflight checklist

- [ ] If an external OWASP CRS WAF inspects Hivemind traffic, apply the
  [scoped WAF exclusions](DEPLOYMENT.md#running-behind-your-own-owasp-crs-waf)
  before routing 1.7 traffic. In the upgraded test environment, verify
  credential issuance through the WAF as a tenant member using their own
  agent.

## Stop 1.6 and back up

Before stopping, for each space that has long memory documents, record the
result of `long_status` (alias `graph_status`): its document counts, embedding
identity and collection state are what
[Verify the upgrade](#verify-the-upgrade) compares against.

Run these commands in the 1.6 deployment directory, before changing any of its
files. Docker gives each container 10 seconds to stop before killing it, which
can be too short for Neo4j to shut down cleanly; stop with a longer timeout:

```sh
docker compose stop --timeout 120
```

Disable anything that could start a 1.6 service again, such as a host unit or a
scheduled job, until the upgraded deployment is verified.

Then back up the stopped deployment, off-host:

- every object of the bucket, with a copy that keeps each object's key, bytes,
  content type and user metadata. A copy that passes through a local
  filesystem keeps only keys and bytes, and no copy carries the bucket's
  version history;
- the `.env` file and every file it refers to;
- the `hivemind_secrets`, `neo4j_data` and `qdrant_data` volumes, copied with
  your volume backup tool while the services are stopped, each to its own
  archive named after the volume, such as `hivemind_secrets.tar` (the
  [backup guide](product/operate/backup-restore.md#back-up-the-instance)
  shows one command per Docker volume).

Once the import is applied, this backup is the only way back to 1.6: restore
every part of it, the objects into an emptied bucket, and everything written by
1.7 is lost.

## Prepare the 1.7 release

Check out the 1.7.0 release in the same deployment directory. Compose prefixes
volume names with the project name, which defaults to the directory name: the
steps below read the 1.6 `hivemind_secrets` volume and keep using `neo4j_data`
and `qdrant_data`, so a different directory needs `COMPOSE_PROJECT_NAME` set to
the 1.6 project name. The checkout replaces `docker-compose.yml`: carry over the
edits the 1.6 file had, such as the WAF's `80:80` and `443:443` port lines and
its `caddy_data` and `caddy_config` volumes.

Pull the 1.7.0 Core image. For the whole shell session, select both Compose
files (Docker Compose 2.30 or later) and the image every job below runs:

```sh
export COMPOSE_FILE=docker-compose.yml:docker-compose.auth17.yml
docker pull registry.example/hivemind:<release-tag>
export HIVEMIND_IMAGE=registry.example/hivemind@sha256:<digest>
export HIVEMIND_PULL_POLICY=never
```

Without `HIVEMIND_IMAGE`, the jobs run `hivemind:latest`, which on a 1.6 host is
the 1.6 image or does not exist (`No such image`). Build the WAF and Graph images
from the 1.7 checkout and pull the Neo4j and Qdrant images now: the start script
never builds or pulls, so a Graph image left from 1.6 would start unchanged.

```sh
docker compose build waf graph-memory
docker compose pull neo4j qdrant
```

## Migrate the configuration

Keep the 1.6 `.env`: every variable of the 1.6 template still exists in 1.7.
Compare it with the 1.7 `.env.example`, which adds settings, and check these
points:

- The Core data volume must be durable even when memory objects use S3.
  Configure the same S3 endpoint, bucket and credentials as the 1.6
  deployment, with `S3_ENDPOINT_URL`, `S3_BUCKET_NAME` and `S3_REGION_NAME` set
  explicitly in the environment shared by Core and Graph: Graph refuses to
  start without the first two. Never place credentials in the report or on a
  command line. The importer verifies the storage provider's conditional
  object operations before the source is reserved or archived.
- Preserve the existing embedded Graph transport secret: keep
  `LONG_EMBEDDED_TOKEN` if the 1.6 `.env` sets it.
- Keep the 1.6 inference settings (`LLMAAS_*`, or the `INFERENCE_CHAT_*` and
  `INFERENCE_EMBEDDING_*` families). Do not copy the template's example values
  over them: the embedding model and dimensions must stay the ones the
  existing long memory was built with. A mismatch fails long memory writes and
  searches, and changing them requires a reindex.
- `SITE_ADDRESS` names the host the WAF serves over HTTPS. The Portal sign-in
  needs it; see [Start 1.7 over HTTPS](#start-17-over-https).
- `MID_AUTO_ARCHIVE` and `MID_AUTO_ARCHIVE_SPACES` decide which spaces transfer
  their MID archive captures to long memory. With `MID_AUTO_ARCHIVE=true` and
  no list, every eligible space does. See
  [Memory operations](MEMORY_OPERATIONS.md#restricting-mid-archive-transfer-to-listed-spaces).

## Run offline commands in a one-off Core container

Every offline `python -m live_mem...` command in this guide runs in a one-off
Core container, started from the deployment directory with both Compose files,
so that it uses Core's `.env` and Core volume. `--no-deps` keeps Compose from
starting any other service, Graph included. For example:

```sh
docker compose run --rm --no-deps hivemind \
  python -m live_mem.core.maintenance_cli verify-audit \
  --store-path /data/core/authority.sqlite
```

A command that reads or writes a host file also needs that host directory
mounted with `-v`, as the import below shows. The online maintenance commands
(`pause`, `status`, `resume` and `settle`) talk to the running Core on its
loopback address instead: run them inside it, with
`docker compose exec hivemind`.

## Move the Graph transport credential to the Core volume

In 1.7 the Core private volume (`hivemind_core_data`) is the single backup unit:
it also holds the internal Graph transport credential, which 1.6 kept in the
separate `hivemind_secrets` volume. With every 1.6 service stopped, copy it
once, before the dry run, with both Compose files and `HIVEMIND_IMAGE` set as
above:

```sh
docker compose run --rm hivemind-core-volume-adopt
```

The job is networkless, mounts the old volume read-only and copies the
credential to `/data/core/secrets/`; it never generates one. A rerun is
idempotent, and a different credential already on the Core volume is refused.
A skipped copy fails closed: the importer refuses without the local Graph
secret, and Core refuses to start. Keep the `hivemind_secrets` volume until the
upgraded deployment is verified.

## Provision the operational volume

1.7 keeps unexported Analytics events, its operational catalog and checkpoints
in a new operational volume (`hivemind_operational`). A 1.6 deployment has
none, and starting Core never creates it: without it, Core refuses to start
after the import (`operational_identity`), when the way back to 1.6 is already
closed. Provision it once, before the dry run:

```sh
docker compose run --rm --no-deps hivemind-operational-init
```

The job is networkless. Repeating it validates an existing healthy volume; a
partial, foreign or corrupt volume is refused and nothing is deleted. Never use
it to replace a lost or damaged volume: reprovisioning is a new installation,
not a recovery. Restore an operational snapshot instead, as in
[Back up and restore](product/operate/backup-restore.md#restore-the-instance).

## Review and import

Run the importer in a one-off Core container with the same environment and
Compose files (both, as above) that the new Core will use. Use new absolute
paths for the report and authority database. Mount a private host directory
owned by UID 10001 with mode 0700 at `/data/install` for the report. On a Linux
host, create it with:

```sh
sudo install -d -o 10001 -m 0700 /srv/hivemind/private/upgrade
```

This example uses SQLite as the authority backend:

```sh
docker compose run --rm --no-deps \
  -v /srv/hivemind/private/upgrade:/data/install hivemind \
  python -m live_mem.upgrade_cli import-v2 \
  --dry-run --confirm-stopped \
  --report /data/install/import-1.6-report.json \
  --store-path /data/core/authority.sqlite
```

The dry run creates a private, immutable report, but does not create a database
or archive the registry. The report file and the command's output both hold
the review content under `report`. Review every list in it before the apply:

| Field | What it holds | What to check |
| --- | --- | --- |
| `tokens`, `spaces` | The number of 1.6 tokens and spaces imported. | They match the 1.6 deployment. |
| `pending_users` | The addresses of the accounts the import creates, all **Pending** until their first sign-in. | Each person is expected. |
| `merged_email_variants` | Addresses that differ only by case, merged into one account, with every spelling. | Each group is one person; see below. |
| `imported_operators` | Agents created from `admin` tokens without an email. | See [Review imported system operators](#review-imported-system-operators). |
| `admin_grants` | For each `admin` token with an email: its agent, the number of Manage grants written for the agent (`agent_grants`) and the number newly written for its owner (`owner_grants`). | Each of these people should manage every existing common space; see below. |
| `dropped_space_references` | Token grants on spaces that no longer exist. | See below. |
| `mesh_spaces` | Spaces bound to Project Mesh in 1.6. They stay Mesh-bound. | They match the 1.6 Mesh setup. |
| `orphan_spaces` | Top-level prefixes holding objects but no space metadata. | See below. |
| `review_sha256` | The digest of everything above. | Note it with your review. |

Orphan prefixes contain objects but have no space metadata: the importer leaves
their objects untouched and does not create space rows for them. A deployment
that stored long memory documents in its bucket reports one prefix per such
space, named `hm-<space>-<hash>`: Graph keeps its documents there, keeps
using them after the import, and they need no action. Investigate any other
orphan prefix before proceeding.

The report is tied to the source bytes, space inventory, deployment, tenant,
import time, auth mode and local Graph secret; an inventory change refuses
initial apply.

Both the dry run and initial apply inspect live SHORT notes with 1.6 receipt
markers. A note whose receipt is not settled makes the command refuse, with no
report written: it prints `{"refused": "import_unresolved_receipts", "notes":
{...}}`, where `notes` lists the affected note keys by space, and exits
non-zero. Resolve their receipts using the 1.6 service, then stop all old
services again and rerun the dry run. Only a terminal committed receipt naming
the note and its body permits the cutover.

The dry run also fixes a new instance UUID. To retain a known private 1.6 instance UUID,
pass `--instance-id <uuid>` to the dry run; any value passed on apply must match
the report. The importer never reads a v3 installation file. Ledger-era receipt
and provenance bindings are not carried into the store; new bindings use this
instance UUID.

A 1.6 token can still list a `space_id` that no longer exists, because 1.6 space
deletion never cleaned token `space_ids`. The importer does not refuse for it: it
drops the reference and lists it under `dropped_space_references` (token name,
space, and the access level the grant would have had). The token itself is
imported without that grant, which grants nothing on a space that does not exist,
and the import audit row records the number of dropped references. Review this
list before `--apply`; `import_space` now only signals a malformed space
inventory.

After review, keep the same report, mount and target and run:

```sh
docker compose run --rm --no-deps \
  -v /srv/hivemind/private/upgrade:/data/install hivemind \
  python -m live_mem.upgrade_cli import-v2 \
  --apply --confirm-stopped \
  --report /data/install/import-1.6-report.json \
  --store-path /data/core/authority.sqlite
```

The importer checks the report and inventory again, reserves the source,
creates `_system/archive/tokens-1.6.json` without replacing an existing object,
checks the source revision and commits the store transaction. It records archive
completion and activation before Core can start. On success it writes mode-0600
`graph.env`, Graph's binding with the internal bearer, to `/data/core/graph/` on
the Core volume; the store overlay mounts that directory read-only into Graph.
Graph never reads a retained `_system/auth-mode.json`: it takes the auth mode
and epoch from Core's store answer, and managed LONG writes are admitted by Core commit tickets served from the authority store (#1777); Graph store reads use #1758.
Do not delete or rewrite the
reservation or archive. A completed rerun reports `already-imported` and does
not read `_system/tokens.json`. The import also creates deployment-bound private
OIDC and local-authentication stores on the Core data volume. Keep these with
the authority database; a missing or damaged private store is refused rather
than silently recreated.

The import writes nothing inside a space prefix. A 1.6 space has no creation
record, so 1.7 shows the free-form owner label of its `_meta.json` as its
**Created by**, exactly as written, marked **From legacy Owner field**
(#2810). Without creation evidence or a historical label, **Default attribution**
shows the identifiable active tenant operator or **System**. The label was free text and
editable in 1.6, so it can name a team, a later edit or an e-mail address. 1.7
does not match it to an account and grants nothing from it. Spaces created in
1.7 record their creator once, at creation, as a reference to the account or
agent. Accounts and agents created by the import are ordinary creators of
spaces they create afterwards.

If the command is interrupted, first ensure all old services and all other
importers are still stopped. Retain the original report and target; resume the
same run by adding `--resume` to the apply command. A matching archived copy is
used without reading the original registry. A foreign reservation or changed
report is refused; retain the evidence for investigation rather than replacing
it. The operator must not restart 1.6 producers after activation: the import
leaves `_system/tokens.json` in place and 1.6 does not know the import's
reservation, so a 1.6 Core started on the imported bucket serves the
pre-import token registry with no warning.
If initialization stopped before the reservation and the empty database was
created but neither private store exists, `--resume` verifies that the database
is empty and belongs to the same report, then creates both stores. A partial
private-store directory, existing reservation or populated store is not
adopted: preserve the data directory and report for investigation and do not
replace individual files as a retry.

Tokens with an email become pending users and owned agents; tokens without one
become system agents. Emails compare case-insensitively: tokens whose
addresses differ only by case become one pending user with every owned agent,
owner grant and operator grant (an active admin token on any spelling gives an
active operator grant). The user keeps the first token's spelling as display
address; the report lists each merged group in `merged_email_variants` so you
can check them before applying. A dry-run report made by an earlier importer
version does not match and is refused at apply: run the dry run again. The original secret hashes, expiry and revocation are
preserved on credentials. Per-space permissions become agent grants and matching owner grants;
those grants are independent records: later expiry or revocation of a
credential does not automatically revoke the owner's grants. Review and revoke
those grants separately if the human should no longer retain access.
Admin tokens become the corresponding operator grants, in one of two forms.

For an admin token with an email, the user receives the operator grant, and
the user and owned agent also receive manage grants on every existing common
space. The report lists agent and newly written owner grant counts per such
token under `admin_grants`; owner grants shared by tokens are counted only
once. Such an agent has no implicit access to spaces created later: grant
access to the agent explicitly, and to its owner once the owner's account is
Active (a grant to a Pending account is refused).

An admin token without an email becomes a system agent that holds the operator
grant itself: an imported system operator. It keeps the data access the token
had in 1.6: read, write and manage on every common space of its tenant,
including spaces created after the import, and no access to personal spaces.
The operator grant alone carries this access. The import writes no per-space
grant for it, so the access cannot be reduced space by space. It cannot
create, add, reset or disable anyone's local sign-in: that takes a signed-in
operator in the Portal, or the offline `local setup --user` command described
below. Through MCP it runs no deployment operator tool: like every agent
credential, it is refused `inference_self_test`, `admin_configuration`,
`admin_audit_recent`, `space_create`, `long_connect` and `long_disconnect` with
`auth17_operator_unqualified`. A signed-in operator's Portal session runs the
first three. The report lists these agents under `imported_operators`; see
[Review imported system operators](#review-imported-system-operators).

`last_used_at` is discarded. The embedded Graph
credential is identified by the local secret's hash, never by its name.

The import creates no local setup codes and does not migrate the old
`oidc-installation.json`. Re-declare each provider in the connections file and
run the offline provisioning command described in the
[OIDC configuration guide](AUTH17_OIDC_CONNECTIONS_FILE.md) before starting
Core. Assign each pending user who will use OIDC to their trusted connection
in the same file. The connection must allow the domain of the verified
address on the imported account. If you need to look up the user IDs,
[open the Portal inventory with an imported operator](#find-imported-user-ids-in-the-portal).
To assign every imported account of an email domain at once, without user IDs,
name one connection for the domain under
[`pending_domain_connections`](AUTH17_OIDC_CONNECTIONS_FILE.md#assign-a-whole-domain)
instead. A user's own entry takes precedence over the rule. The rule also
covers imported deployment operators: enable it only if the provider's
organization controls who receives the domain's addresses. For other pending users, a
deployment operator opens **Users & Groups → Users** in the Portal, chooses
**Add local sign-in** on that user's row, confirms their identity when asked
and hands over the one-time setup access privately (#1939, see
[local credentials](AUTH17_LOCAL_CREDENTIALS.md)). If it is lost or expires, the
same row issues a new one. The person's first completed sign-in makes the account
`active` with its imported grants unchanged. Without a Portal operator, stop
Core and run the offline `local setup --user` command documented in the
[fresh-install guide](AUTH17_FRESH_INSTALL.md); deliver its one-time result
privately, then restart Core. The report and import reruns contain no setup
secrets.

### Find imported user IDs in the Portal

1. If a deployment operator already has local sign-in, use that account. To
   bootstrap access after an import, keep Core stopped and issue a one-time
   setup code for an imported deployment operator using
   [offline local setup](AUTH17_FRESH_INSTALL.md#create-the-store-and-select-the-destination),
   in a one-off Core container:

    ```sh
    docker compose run --rm --no-deps hivemind \
      python -m live_mem.auth_install_cli local setup \
      --store-path /data/core/authority.sqlite --user <operator-email>
    ```

   [Start 1.7 over HTTPS](#start-17-over-https), complete local enrollment and
   sign in. This activates that operator's account with local credentials.
2. Open **Users & Groups → Users**. Open each pending user's details and
   copy the **User ID**. Treat the user inventory as private.
3. Stop Core, add the assignments to `pending_user_connections` in the
   connections file and restart Core. The users can now use their assigned
   providers when those connections allow their verified email domains.

A rule under `pending_domain_connections` needs none of these steps: it assigns
every pending account of its domain to one connection and takes effect at the
next start.

The accounts pending right after the import are the report's `pending_users`.
Later, **Users & Groups → Users** in the Portal shows each account's status.
The offline `pending-users` command lists only accounts that have stayed
**Pending** for at least 90 days, and deletes none, so it prints nothing in the
first 90 days after the import:

```sh
docker compose run --rm --no-deps hivemind \
  python -m live_mem.core.maintenance_cli pending-users --store-path /data/core/authority.sqlite
```

A store imported by an earlier version may hold two accounts whose addresses
differ only by case. Until an operator keeps one, each account is reachable
only with its exact stored spelling and any other spelling is refused. Sign in
with an exact spelling, then change the address of, or delete, the others.
List them read-only with:

```sh
docker compose run --rm --no-deps hivemind \
  python -m live_mem.core.maintenance_cli email-collisions --store-path /data/core/authority.sqlite
```

### Review imported system operators

`imported_operators` in the report has one entry per admin token imported
without an email: the agent ID and the agent name, taken from the 1.6 token
name. It carries no credential material. A token that was already revoked or
expired in 1.6 is listed too; its operator grant is imported revoked and its
credential keeps its revocation or expiry.

Each of the others authenticates with its 1.6 bearer, which never expires
unless the 1.6 token had an expiry, and holds the access described under
[Review and import](#review-and-import). After the import, a deployment
operator decides for each one under
**Users & Groups → Agents and credentials** in the Portal:

- No client needs it: suspend the agent. Suspension also stops work the agent
  queued before, such as a consolidation it requested; revoking its
  credential only refuses new requests made with that credential, and work
  already queued still runs. Suspending the last active operator of the
  deployment is refused, so a person who holds the operator grant must have
  signed in first.
- A client needs it as it is: issue a new credential for the agent, move the
  client to it, then revoke the imported credential. Operator issuance sets
  an expiry of at most seven days. The agent keeps the same rights.
- A client needs less: create a standalone agent that holds only the grants
  the client needs, move the client to it, then suspend the imported agent.

## Start 1.7 over HTTPS

Core accepts a browser sign-in, the Portal's included, only over HTTPS attested
by an explicitly trusted immediate proxy. Here that proxy is the WAF, which
terminates TLS.

1. In `.env`, set `SITE_ADDRESS` to the deployment's public host name, for
   example `SITE_ADDRESS=hivemind.example.org`. In `docker-compose.yml`, the
   WAF's `80:80` and `443:443` port lines and its `caddy_data` and
   `caddy_config` volume lines are uncommented, with the matching entries
   under the top-level `volumes:`. If HTTPS terminates in your own upstream
   proxy instead, configure it as in the
   [production installation](product/install/production.md#prepare-the-host-and-configuration).
2. Start the stack with the store overlay and the image selected above:

    ```sh
    scripts/authority-compose.sh
    ```

    The script requires `HIVEMIND_IMAGE` to name a pulled image with exactly
    one immutable digest, and passes that digest to Core for the startup
    audit.

3. Find the stack's network, read its subnet and add it to `.env` as a JSON
   list, for example `AUTH_BROWSER_TRUSTED_PROXIES=["<subnet>"]`. Use the
   actual subnet, never all private address ranges. Without it, every browser
   sign-in is refused.

    ```sh
    docker network ls --filter name=hivemind-network
    docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}}{{end}}' <network-name>
    ```

4. Apply it by running `scripts/authority-compose.sh` again, then open
   `https://hivemind.example.org/` and sign in.

## Verify the upgrade

- The MCP `system_about` result reports `authority_source: store`.
- An operator signs in to the Portal, and **Users & Groups → Users** shows
  the imported users and agents the report listed.
- An imported 1.6 bearer still works for MCP.
- Audit verification succeeds on the new store:

    ```sh
    docker compose run --rm --no-deps hivemind \
      python -m live_mem.core.maintenance_cli verify-audit \
      --store-path /data/core/authority.sqlite
    ```

- Long memory, its embedding profile and the MID archive settings carried
  over. For each space that has long memory documents, call `long_status`
  (alias `graph_status`) with an agent credential that can read the space,
  and compare with the same call made on 1.6 before the stop:
    - `graph_stats` holds the same `document_count`, `entity_count` and
      `relation_count`;
    - `embedding_identity.configured` and `embedding_identity.persisted` name
      the same provider, model and dimensions as on 1.6, and
      `embedding_collection.state` is `ready`;
    - `mid_automation.archive_eligibility` is `eligible` for each space that
      should transfer its MID archive captures to long memory, and
      `global_pause`, `not_allowlisted` or `space_disabled` for the others.

    Then `long_query` on one of these spaces answers from documents ingested
    on 1.6, without re-ingesting them.

## Personal-space consolidation

Core enables automatic consolidation during personal-space activation. Its
lifecycle reconciler also applies the inherited threshold to existing active
personal spaces with a verified owner, committed storage and no prior policy.
Explicit zero thresholds, revocations and ambiguous histories are preserved.
The worker continues to enforce current rights, pacing and maintenance guards.

## Snapshots and audit

Core schedules a daily authority snapshot, hourly audit export and a final
export on clean shutdown. Local audit retention defaults to 90 days; exported
audit history is retained and must not be removed by a bucket lifecycle rule.
The scheduler runs inside Core, not as a separate Compose service.
Receipts for notes still present, unresolved effects and other active proofs
remain in the local audit beyond 90 days. A consumed note's receipt becomes
eligible on a later successful retention pass; an unavailable object listing
leaves the audit unchanged for that pass.

For a manual snapshot or audit verification, with the deployment's storage
environment configured:

```sh
python -m live_mem.core.maintenance_cli snapshot --store-path /data/core/authority.sqlite --output-directory /data/core/snapshots
python -m live_mem.core.maintenance_cli verify-audit --store-path /data/core/authority.sqlite
python -m live_mem.core.maintenance_cli export-audit --store-path /data/core/authority.sqlite
```

See [fresh installation](AUTH17_FRESH_INSTALL.md) and
[production installation](product/install/production.md) for volume and
recovery procedures. Do not start an older binary against a newer schema; the
schema guard refuses it.

### Store-backed online memory pause

With authentication enabled, the local operator can pause selected spaces or
all spaces in the internal operator's tenant. Use one operation UUID throughout
the transition. The CLI reads the existing local internal credential and sends
it to Core; it does not print the credential.

```bash
python -m live_mem.core.maintenance_cli pause --operation-id OPERATION_UUID --scope SPACE_ID --mode all
python -m live_mem.core.maintenance_cli status --operation-id OPERATION_UUID
python -m live_mem.core.maintenance_cli resume --operation-id OPERATION_UUID
```

Repeat `--scope` for multiple spaces or use `--scope '*'` for the tenant.
`background` pauses deferred jobs; `all` pauses new memory writes as well;
`cutover` uses the same write barrier as `all`; reads remain available. A pause survives restart. Inspect
`pending` and `unknown` and keep the pause in place until in-flight writes are
settled. Resume refuses unresolved attempts and a different operation ID.
Resume reads the audit trail before it takes the store's write lock, then
checks only the records added meanwhile: a new write of a paused space refuses
with `maintenance_unsettled`, and a settlement or prune that arrived meanwhile
refuses with `maintenance_conflict`. Check `status` and run `resume` again.
When the command cannot read Core's answer to `pause`, `resume` or `settle`
(a timeout or a connection closed after sending), it prints
`maintenance_outcome_unknown`: the action may have been applied, so run
`status` before repeating it. `maintenance_unavailable` means the command could
not connect to Core or Core reported an internal failure; run `status` before
repeating a change in that case too.
Status reports declared producer coverage; it is not a live attestation of
other producers. The online endpoint is absent when `HIVEMIND_AUTH=off`.

Use `python -m live_mem.core.maintenance_cli settle --event EVENT_UUID
--outcome refused --reason REASON` only after inspecting the affected operation.
The service refuses this decision until it has an audited Core task drain or a
later Core lease has passed its quarantine. A committed decision requires the
stored object bytes to match the attempted content. Attempts without a Core
lease marker cannot be declared refused through this path. Core permits one
serving lease per deployment. A clean stop releases it; after a crash Core
serves again after at most the 15-second lease plus the effect quarantine (about
one minute). If Core is confirmed stopped, the operator can skip that wait:

```bash
python -m live_mem.core.maintenance_cli core-lease break --store-path /data/core/authority.sqlite --confirm-core-stopped
```

The command audits the assertion and skips quarantine; a suspended old process
could still submit a conditional write after its final check, a risk accepted by
the deployment owner.

For a lost LONG ticket, `settle --outcome refused` after its 30-second ticket
window records that Core could not confirm the result; Graph may still write,
and its derived content can be re-ingested.

## Existing 1.7 deployments before the single Core volume

A 1.7 deployment installed or imported before #1796 keeps its Graph
credential in `hivemind_secrets` and Graph's binding in
`AUTH17_INSTALL_DIRECTORY/graph.env` on the host. Stop Core, the worker and
Graph and update the Compose files. If an earlier 1.7 candidate already created
a schema 1, 2, 3, 4, 5 or 6 authority store, follow the [offline authority upgrade](DEPLOYMENT.md#authority-store-upgrade-to-schema-7)
before running adoption. The 1.6 importer creates a new authority at the
current schema, so this step applies only when reusing an existing authority.
Then run the same adoption job:

```sh
export COMPOSE_FILE=docker-compose.yml:docker-compose.auth17.yml
docker compose run --rm hivemind-core-volume-adopt
```

With an existing store it also republishes `graph/graph.env` on the Core volume
from the store's deployment and the adopted credential, after checking that the
store admits that credential as its internal Graph credential. A deployment that
supplies the credential through `LONG_EMBEDDED_TOKEN` in `.env` keeps it there:
Core prefers it over any file, and the job then only writes Graph's binding from
it. An interrupted job can be rerun. Start the stack and
verify it; then retire the host `graph.env` and the `hivemind_secrets` volume
under your backup policy.

## Existing 1.7 deployments with OIDC sign-in

Earlier 1.7 candidates accepted the first OIDC sign-in of a pending installed
or imported account through any active connection. 1.7.0 accepts it only
through the connection the account is assigned to under
`pending_user_connections` in the
[connections file](AUTH17_OIDC_CONNECTIONS_FILE.md#first-oidc-sign-in-for-pending-accounts),
or, from 1.7.3 and when it has no entry there, through the connection
`pending_domain_connections` names for its address's domain.
A link created before the upgrade stays active, and later sign-ins through it
are not checked against the assignment. A deployment that ran an earlier 1.7
candidate with at least one OIDC connection reviews those links once after
upgrading. A fresh 1.7.0 installation and a 1.6 import made with 1.7.0 have
none to review.

List them read-only, with the connections file the deployment uses (the
default is `AUTH_OIDC_CONNECTIONS_FILE`):

```sh
python -m live_mem.core.maintenance_cli oidc-bindings-review \
  --store-path /data/core/authority.sqlite --connections-file /data/core/connections.toml
```

`oidc_bindings_to_review` lists each active link of an installed or imported
account that is not on its assigned connection, oldest first: the user ID,
email, origin and status, the connection ID and status, the provider subject,
`linked_at` and the assigned connection, `null` when the file assigns none.
The assigned connection is resolved as at sign-in: the account's own entry,
otherwise the rule for the domain of its current address.
It prints no secret and changes nothing; `assignments_read` is `false` when no
connections file was read, and every link of such an account is then listed.
Links created after the upgrade only went through the connection assigned at
the time, so the ones to examine are those whose `linked_at` predates the
upgrade.

For each one, confirm with the person that they signed in through that
provider with that subject. If you cannot, suspend or delete the account under
**Users & Groups → Users**, which ends its sessions and refuses further
sign-in; see
[offboard a person](product/administer/identity-access.md#offboard-a-person).
Nothing is revoked automatically.

### Ask the provider for the person's name

At OIDC sign-in Hivemind fills an account's empty name from the claim that the
connection maps as `display_name`. A connection without that mapping supplies no
name, so its accounts, such as those imported from 1.6 with an email only, stay
unnamed.

**Hivemind 1.7.0 refuses every sign-in whose mapped name claim is missing or
unusable.** Add the two settings below only on a later release whose release
notes say that a mapped display-name claim is optional.

1. Allow the client registered at your provider to request the `profile` scope.
   For Google, first make sure the connection's redirect URI uses the
   `/auth/oidc/google/callback` path, in the connections file and at Google:
   Google echoes the granted scopes on the callback, and the bundled WAF accepts
   the echo of `profile` only on that path.
2. In the [connections file](AUTH17_OIDC_CONNECTIONS_FILE.md#file-format), add
   `profile` to the connection's existing `scopes` and add `display_name` to its
   existing `claims` table:

    ```toml
    # in [connections."<connection-id>".client]
    scopes = ["openid", "email", "profile"]

    # in [connections."<connection-id>".claims]
    display_name = { source = "id_token", pointer = "/name" }
    ```

3. Restart Core, which reads the file at startup. The connection needs no new
   provisioning.

After the restart:

- Each unnamed account is named at its next sign-in through that connection,
  when the provider sends a usable name. A session that is already open stays
  signed in and names nothing.
- A name already set, by an operator or by an earlier sign-in, is kept.
- A sign-in or identity confirmation started before the restart cannot finish:
  the person sees **This sign-in cannot be completed** and starts it again.
