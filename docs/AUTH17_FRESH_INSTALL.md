# Fresh authority-store installation

A fresh 1.7 installation creates a durable authority store, a default tenant,
a pending first owner and an internal Graph transport credential. It does not
create a native-v3 registry. The owner can enroll local authentication using
the one-time setup code returned by the installer, or sign in with the same
verified email after the operator configures and assigns an OIDC provider to the
owner. Keep the Core private volume across restarts even when memory objects
are stored in S3.

## The Core private volume

With the store overlay, one Docker volume, `hivemind_core_data` mounted at
`/data/core`, is the backup unit for everything Core cannot recreate:

| Path on the volume | Content |
| --- | --- |
| `authority.sqlite` | Authority store |
| `local/`, `oidc/` | Private authentication stores and their keys |
| `secrets/long_embedded_token` | Internal Graph transport credential |
| `graph/graph.env` | Graph's binding: Core URL, deployment ID, transport credential |

Keep `AUTHORITY_STORE_PATH` directly in `/data/core`: the installer writes
Graph's binding next to the store, while the overlay mounts only
`/data/core/graph` into Graph, so a nested store leaves Graph unable to start;
the adoption job refuses such a layout with `core_volume_layout`. Graph mounts only `graph/`, read-only. Nothing secret is kept on the host
besides the deployment's `.env`. The operational volume holds no credentials
and has its own snapshot and restore procedure (see below). The separate
`hivemind_secrets` volume of the base Compose file is not used by the store
overlay.

The supported 1.7.0 operator workflow uses SQLite. PostgreSQL is qualified as
a store backend, but its installer, import and recovery workflows are not
operator-supported in this release.

Use a private S3 bucket and the Core image selected for the deployment. Supply
S3 endpoint, region, credentials and signature settings through a protected
`.env` file or the platform's secret mechanism, never as command-line values.
The current Compose stack also requires a strong unique `ADMIN_BOOTSTRAP_KEY`;
it does not confer the first-owner grant in the authority store.
The S3 principal needs the permissions and provider semantics described in
[S3 destination admission](S3_DESTINATION_ADMISSION.md). Before any install
command, check with the AWS CLI commands of its [storage witness](S3_DESTINATION_ADMISSION.md#conditional-write-witness)
that the provider applies Hivemind's create, replace and delete requests exactly
and lists them completely; it may honor or ignore their conditions. Authority
snapshots also need ordinary multipart upload, without any condition. Do not reuse an existing
deployment's bucket for a fresh installation.

## Create the store and select the destination

Initialize the operational volume using its Compose init job. Run every
command, including the installer, with both Compose files so that the installer
uses the same Core volume and environment that Core will use; the overlay
places the internal credential on the Core volume. Docker Compose 2.30 or later
is required. Pull the intended Core image first, export
its immutable `HIVEMIND_IMAGE` reference and set `HIVEMIND_PULL_POLICY=never`
so Compose uses that local image for all initialization jobs and the installer.
For the S3 admission record, prepare a private host parent directory owned by
the serving container user (UID 10001) with mode 0700 and choose a new absolute
child path in it. For example, after the image is available:

```sh
export COMPOSE_FILE=docker-compose.yml:docker-compose.auth17.yml
INSTALL_RECORD=/srv/hivemind/private/fresh-install
docker compose run --rm --no-deps hivemind-operational-init
docker compose run --rm --no-deps \
  -v "$(dirname "$INSTALL_RECORD"):/data/install" hivemind \
  python -m live_mem.auth_install_cli \
  --store-path /data/core/authority.sqlite \
  --owner-email owner@example.org \
  --output-directory "/data/install/$(basename "$INSTALL_RECORD")"
```

The installer creates the internal credential in `/data/core/secrets/` and
writes `/data/core/graph/graph.env` (mode 0600) on the Core volume; Graph reads
it through a read-only mount. The admission record directory receives only the
non-secret `intent.json` and `complete.json`; retain it as installation
evidence. If the Core service is not named `hivemind`, set
`HIVEMIND_AUTH_CORE_URL` in Graph's Compose environment; it overrides the URL
written by the installer. Graph takes the auth mode and epoch from Core's store answer;
managed LONG writes are admitted by Core commit tickets served from the
authority store (#1777); Graph store reads use
#1758. Do not expose Graph's internal network to clients.

The default strict profile allocates a new bucket with an unpredictable suffix;
`--bucket-prefix` selects its allocation prefix. To adopt an explicitly supplied,
empty, verified destination, add `--storage-profile portable
--destination-bucket BUCKET`. The portable profile can instead allocate a new
bucket when no destination is supplied. The installer refuses incompatible
options, nonempty or ambiguous targets, and does not reset an existing bucket.
It writes a private intent before S3 changes and creates `complete.json` only
after the authority store is published. A failed or interrupted attempt may
leave the intent and owned S3 objects; retain them for investigation. Do not
remove the intent or retry against that destination as though it were empty.
The CLI reports `install_refused_before_submission` before S3 submission and
`install_retained_intent` once the intent is durable and an S3 effect may have
occurred. `install_output_exists` refuses an existing output path without
inspecting it. Retain the directory and bucket as the recovery record and do
not replay; a new installation requires a fresh output directory and target.
An interrupted process may not print a diagnostic; inspect and retain any
private intent and destination before deciding on recovery.

The JSON result contains the selected bucket, deployment, tenant, instance and
owner IDs, `storage_conditions_honored` and a `local_setup` secret, valid for 24
hours and usable once. When the service applied a stale `If-Match` write on the
installer's own witness key, `storage_conditions_honored` is `false` and the
installer prints a non-blocking warning: a late write can overwrite a newer
object on that service. QNAP Qobjects is for local use and development only,
not production; see the [S3 support risks and operator checks](S3_SUPPORT.md).
Deliver that code privately to the owner; do not put it in logs or shared
files. It is not stored in `complete.json` or the bucket. If it is lost or
expires, stop Core and issue a replacement as the serving user:

```sh
python -m live_mem.auth_install_cli local setup \
  --store-path /data/core/authority.sqlite --user owner@example.org
```

This revokes earlier unused setup codes and refuses a user who already has
local credentials. Restart Core after the command. Configure `S3_BUCKET_NAME` to the selected
bucket in the deployment's protected settings. If the installer was interrupted
after publishing the store but before writing Graph's binding, republish it
from the store without generating any credential:

```sh
docker compose run --rm --no-deps hivemind \
  python -m live_mem.auth_install_cli core-volume adopt --store-path /data/core/authority.sqlite
```
For the owner's first OIDC sign-in, provision the connection and its secret
and assign the installer's owner ID to that connection in the
[OIDC configuration file](AUTH17_OIDC_CONNECTIONS_FILE.md) before starting Core.

To start the production stack with the store overlay and an immutable image,
set `HIVEMIND_IMAGE` to a previously pulled Core image and run:

```sh
scripts/authority-compose.sh
```

The script requires exactly one locally inspected immutable image digest and
passes that digest to Core for the startup audit. It does not mount the Docker
socket in Core. Verify the resulting services and first owner login before
issuing agent credentials. In store mode `ADMIN_BOOTSTRAP_KEY` admits nothing
on Core, and the Compose files never pass it to Graph. Graph authenticates
callers through Core only: started without the store overlay it has no
binding and refuses to start (see [Security](SECURITY.md)). No offline command
creates an agent credential: the first agent credential
is issued from the Portal after the first owner signs in. After a crash, the Core serving lease and effect
quarantine delay restart by at most about one minute. The MCP `system_about` result reports
`authority_source: store` when the authority store is in use. For an existing 1.6 deployment use the separate
[upgrade guide](UPGRADE_1_6_TO_1_7.md); it is not a fresh installation.

## Snapshots, audit and restore

Core runs snapshot and audit-export jobs internally: snapshots default to daily,
audit exports to hourly, with a final export on clean shutdown. Local audit
retention defaults to 90 days; receipts for live notes and unresolved effects
remain until their evidence is no longer needed. Keep exported audit history in the bucket without
a lifecycle rule that removes it. The scheduled authority snapshot covers the
database only: it does not contain the private stores, their keys or the
internal credential. Back up the complete Core private volume as one unit,
with Core and the worker stopped or from a filesystem-consistent volume
snapshot, using encrypted backups and restricted access. A database snapshot
without its matching private volume cannot recover local credentials, sealed
OIDC secrets or the Core-Graph binding.
Snapshots are not automatically removed: Core publishes one at startup and
daily thereafter. Monitor storage growth and use an operator retention policy
that preserves complete, verified snapshot sets and their matching private
volume backups for the required recovery period. SQLite object storage limits
each snapshot object to 64 MiB; monitor failed jobs if the store approaches it.
The space reconciler also runs at startup and daily. A space still preparing or
retiring and less than 15 minutes old at startup may wait until the next daily
run. Snapshot publication needs only ordinary multipart upload, not a
conditional `CompleteMultipartUpload`. Each attempt writes under its own key,
`_system/authority/snapshots/<UTC timestamp>-<UUID4>`: Core refuses an object
already present at that key, never submits a key twice, completes the upload
without a condition, and reads every object back in full against its size and
SHA-256 before it writes the attempt's `.manifest.json` last. A retry is a new
attempt with a new UUID. A failed attempt aborts its own upload where it can
and never deletes an object: objects without a manifest are incomplete sets,
are never restored, and may remain after a crash or a late completion; remove
them only under the recovery policy, never by age alone. Only a manifest and
all of its verified objects form a snapshot. Earlier releases qualified the
backend first and left probe objects under `_system/authority/snapshot-probes/`
(with noncurrent versions on versioned buckets); this release creates none
there, and an operator may expire that prefix. Retain snapshots and audit data
according to the recovery policy.
For an operator-created local snapshot and
audit verification, using the same storage configuration as Core:

```sh
python -m live_mem.core.maintenance_cli snapshot \
  --store-path /data/core/authority.sqlite --output-directory /data/core/snapshots
python -m live_mem.core.maintenance_cli verify-audit \
  --store-path /data/core/authority.sqlite
python -m live_mem.core.maintenance_cli export-audit \
  --store-path /data/core/authority.sqlite
```

Online memory pause and resume are temporarily unavailable in the store-backed
release. Stop Core and Graph for offline maintenance; store-backed online
maintenance is tracked separately in #1764.

For recovery, stop Core, the worker and Graph, and preserve the existing data
and audit exports. Restore in this order, before starting any service:

1. the Core private volume from its backup, as one unit (authority store,
   `local/` and `oidc/` stores with their keys and manifests, `secrets/` and
   `graph/`);
2. only when the authority store must come from an S3 snapshot instead of the
   volume backup: that snapshot, with the command below, onto the restored
   volume; choose a snapshot that matches the volume's private stores, as
   explained above;
3. the operational volume, with its own command ([operational-store contract](OPERATIONAL_STORE.md#instance-backup-binding-and-recovery-op7)).

Never create replacements for
missing or damaged stores as part of an ordinary restore: startup fails closed
when they are missing or belong to another deployment. Copy
the chosen snapshot and its adjacent `.manifest.json` together to a trusted
location. Restore to a **new, empty** absolute path on the durable Core volume:

```sh
python -m live_mem.core.maintenance_cli restore \
  --store-path /data/core/recovered.sqlite --snapshot /data/core/snapshots/SNAPSHOT.sqlite
python -m live_mem.core.maintenance_cli verify-audit \
  --store-path /data/core/recovered.sqlite
```

The command validates the snapshot and export history, creates a private empty
SQLite target when absent, and refuses a populated target. If the external
audit tip is newer than the snapshot, ordinary restore refuses with both
sequence numbers. Recovering from that older snapshot requires an operator
choice of a new empty audit namespace and a private settings output:

```sh
python -m live_mem.core.maintenance_cli restore \
  --store-path /data/core/recovered.sqlite --snapshot /data/core/snapshots/SNAPSHOT.sqlite \
  --audit-namespace _system/audit-namespaces/RECOVERY-ID/ \
  --settings-output /data/core/recovery.env
```

Preserve the original exports. The command binds the restored store to the new
namespace and writes the required `AUTHORITY_AUDIT_PREFIX` in the private output.
After verification, configure Core with that prefix and the recovered store
path before starting it. An interrupted or refused restore can leave an empty
target or a bound recovery state; inspect the retained evidence instead of
overwriting it.

If both private stores and their backups are lost, stop Core and all other
writers. On the private Core volume, after confirming that both `local/` and
`oidc/` are absent, explicitly acknowledge that their secrets are lost:

```sh
python -m live_mem.auth_install_cli private-stores reinit \
  --store-path /data/core/authority.sqlite --acknowledge-loss
```

This audits the loss, removes local factors, revokes open browser sessions and
outstanding authentication challenges, and disables OIDC connections whose
client secrets were sealed in the lost store. Users remain in the authority
store. Environment-backed and public OIDC connections are retained. Issue a
new `local setup --user` for each user who needs local sign-in and rerun the
offline `oidc provision` command with the same connection identity and new
sealed secret before enabling that provider. Core omits disabled providers and
logs `oidc_row_disabled` without resolving their missing secrets.

The audited database change precedes creation of the new private stores. After
both stores are created, a separate audit-only completion record closes the
reinitialization. A retry before that record does not repeat the database
retirement, even if another audit event was recorded. If creation fails before
either directory exists, rerun the command. If either
directory exists after an interruption, the command refuses. Stop all writers,
move any partial `local/` and `oidc/` directories aside for inspection, and
rerun the command. It never deletes or adopts the partial keys.
