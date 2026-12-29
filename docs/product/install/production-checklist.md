# Production checklist

Check every production prerequisite, and record each accepted limit, before an
instance is opened to its users.

## Before you start

- An instance installed with the [production guide](production.md), on the
  release image you intend to run.
- Access to the host, its root `.env` file, the object-storage console and
  the Portal as the first owner.
- A test environment for any WAF or proxy change you need to verify.
- A place to record evidence for each item: date, version and result.

Each item below says what must be true and links to the page that explains how
to make it true. An item you cannot satisfy is either fixed before opening or
written down as an accepted risk by the person who owns the deployment.

## Steps

Work through the areas in order. Do not open the instance while an item is
neither satisfied nor explicitly accepted.

### 1. Storage and persistence

| Check | How to satisfy it |
| --- | --- |
| The bucket is dedicated to this installation; no other application, manual writer or second Core writes to it | [S3 operator support: configure the bucket](https://github.com/Lesur-ai/hivemind/blob/main/docs/S3_SUPPORT.md#configure-the-bucket) |
| The object store is a production service that honors write conditions; a development NAS such as QNAP Qobjects is not used | [S3 operator support](https://github.com/Lesur-ai/hivemind/blob/main/docs/S3_SUPPORT.md#qnap-qobjects-local-and-development-only) |
| The storage witness passed before installation, and Core's startup witness reports no failure in `storage_qualification` | [Install in production](production.md#install-and-start) · [Conditional-write witness](https://github.com/Lesur-ai/hivemind/blob/main/docs/S3_DESTINATION_ADMISSION.md#conditional-write-witness) |
| No lifecycle expiry or transition on current objects, no active replication, no default object-lock retention | [S3 operator support: read-only checks](https://github.com/Lesur-ai/hivemind/blob/main/docs/S3_SUPPORT.md#read-only-checks-with-aws-cli-v2) |
| Server-side encryption and bucket versioning are enabled on the bucket | [Security model: accepted risks](https://github.com/Lesur-ai/hivemind/blob/main/docs/SECURITY.md#3-accepted-risks--deployer-responsibilities) (S3 encryption and versioning) · [Secure-by-default steps](https://github.com/Lesur-ai/hivemind/blob/main/docs/DEPLOYMENT.md#secure-by-default-operator-steps) |
| The S3 principal Hivemind uses is limited to its bucket and prefixes; read access to `_backups/` is limited to operators | [Security checklist](https://github.com/Lesur-ai/hivemind/blob/main/docs/SECURITY.md#5-secure-by-default-operator-checklist) |
| The authority store uses SQLite, the supported 1.7.0 operator workflow | [Install in production](production.md) |
| The Core private volume `hivemind_core_data` is persistent and kept across upgrades | [Install in production](production.md) |
| The embedded Qdrant serves this deployment only; it is not shared with another deployment or workload | [Qdrant deployment boundary](https://github.com/Lesur-ai/hivemind/blob/main/docs/DEPLOYMENT.md#qdrant-deployment-boundary) |

### 2. Inference

| Check | How to satisfy it |
| --- | --- |
| Complete chat and embedding roles are configured, from one family only | [Choose inference providers](inference-providers.md#steps) |
| `INFERENCE_EMBEDDING_MAX_INPUT_BYTES` is declared for any embedding profile without a built-in ceiling | [Choose inference providers](inference-providers.md#steps) |
| `inference_self_test` reports both roles ready, and a non-sensitive SHORT to LONG journey passed | [Choose inference providers: verify](inference-providers.md#verify) |
| The expected provider spending is known to the budget owner | [Cost drivers](inference-providers.md#cost-drivers) |

### 3. TLS and reverse proxy routes

| Check | How to satisfy it |
| --- | --- |
| Public traffic uses HTTPS only: `SITE_ADDRESS` names the public host, or a trusted upstream proxy terminates TLS | [Security model: accepted risks](https://github.com/Lesur-ai/hivemind/blob/main/docs/SECURITY.md#3-accepted-risks--deployer-responsibilities) (TLS at the WAF) |
| Behind an upstream proxy, the WAF's plain HTTP listener accepts only that proxy, and `AUTH_BROWSER_TRUSTED_PROXIES` lists only the immediate proxy: its fixed address, or the subnet of a network that holds only the proxy and Hivemind's own containers | [Install in production](production.md#prepare-the-host-and-configuration) |
| The WAF is the only entry point: no host port is published for Hivemind's internal port, Graph Memory, Neo4j or Qdrant | [Security checklist](https://github.com/Lesur-ai/hivemind/blob/main/docs/SECURITY.md#5-secure-by-default-operator-checklist) |
| The bundled WAF route table, rate limits, security headers and cookie attributes are unchanged | [WAF route table](https://github.com/Lesur-ai/hivemind/blob/main/docs/DEPLOYMENT.md#waf-route-table) |
| An operator-managed OWASP CRS WAF in front carries the equivalent exclusions, and member credential issuance was tested through it | [Running behind your own WAF](https://github.com/Lesur-ai/hivemind/blob/main/docs/DEPLOYMENT.md#running-behind-your-own-owasp-crs-waf) |
| Outbound traffic is limited per container, or sent through `PROXY_URL` | [Secure-by-default steps](https://github.com/Lesur-ai/hivemind/blob/main/docs/DEPLOYMENT.md#secure-by-default-operator-steps) |
| Project Mesh, on by default, is either needed or turned off with `HIVEMIND_MESH_ENABLED=false`, which removes the signed `/mesh/v1*` route | [WAF route table](https://github.com/Lesur-ai/hivemind/blob/main/docs/DEPLOYMENT.md#waf-route-table) |
| The Portal is reachable only from an operator network if your threat model includes targeted CSRF or phishing | [Security checklist](https://github.com/Lesur-ai/hivemind/blob/main/docs/SECURITY.md#5-secure-by-default-operator-checklist) |
| Browser sign-in through your identity provider works on the public origin | [Sign-in with OIDC](oidc.md) |
| If assistants connect through OAuth, the connector is configured and tested | [OAuth MCP connector](oauth-connector.md) |

### 4. Secrets handling

| Check | How to satisfy it |
| --- | --- |
| `.env` has mode `0600`, is outside source control, and its credentials come from a secret manager or protected file | [Install in production](production.md#prepare-the-host-and-configuration) |
| `ADMIN_BOOTSTRAP_KEY` is a strong, unique value of at least 32 characters, kept as break-glass only and rotated as the deployment guide describes | [Secure-by-default steps](https://github.com/Lesur-ai/hivemind/blob/main/docs/DEPLOYMENT.md#secure-by-default-operator-steps) · [Security checklist](https://github.com/Lesur-ai/hivemind/blob/main/docs/SECURITY.md#5-secure-by-default-operator-checklist) |
| `NEO4J_PASSWORD` is strong and starts with a letter or digit | [Security checklist](https://github.com/Lesur-ai/hivemind/blob/main/docs/SECURITY.md#5-secure-by-default-operator-checklist) |
| The Core private volume, which holds the private stores, their keys and the internal Graph credential, is protected like `.env` | [Security checklist](https://github.com/Lesur-ai/hivemind/blob/main/docs/SECURITY.md#5-secure-by-default-operator-checklist) |
| `LOCALHOST_AUTH_BYPASS` stays `false` on the embedded Graph Memory | [Security checklist](https://github.com/Lesur-ai/hivemind/blob/main/docs/SECURITY.md#5-secure-by-default-operator-checklist) |
| Provider keys are stored per role; no credential appears in commands, logs or support requests | [Choose inference providers](inference-providers.md) |
| The first owner's one-time setup code was delivered privately | [Install in production](production.md#install-and-start) |

### 5. Operator accounts

| Check | How to satisfy it |
| --- | --- |
| The first owner signed in and is verified | [Install in production](production.md#install-and-start) |
| Each agent has its own credential and only the space grants it needs; routine agents get **Read + write**, never **Manage** by default | [Identity and access](../administer/identity-access.md) · [Security checklist](https://github.com/Lesur-ai/hivemind/blob/main/docs/SECURITY.md#5-secure-by-default-operator-checklist) |
| `manage` is granted only to identities trusted to create spaces and delegate management | [Security checklist](https://github.com/Lesur-ai/hivemind/blob/main/docs/SECURITY.md#5-secure-by-default-operator-checklist) |
| Day-to-day administration uses named accounts, not the bootstrap key | [Security checklist](https://github.com/Lesur-ai/hivemind/blob/main/docs/SECURITY.md#5-secure-by-default-operator-checklist) |

### 6. Backups scheduled and restore tested

| Check | How to satisfy it |
| --- | --- |
| The memory objects in the bucket (SHORT notes, MID banks and retained memory content) have scheduled, tested, off-host backups that match the authority and private-store backups; bucket versioning and the derived LONG graph do not count as that backup | [S3 operator support: configure the bucket](https://github.com/Lesur-ai/hivemind/blob/main/docs/S3_SUPPORT.md#configure-the-bucket) (Recovery) · [Back up and restore](../operate/backup-restore.md) |
| The Core private volume is backed up as one unit, with Core stopped or from a consistent volume snapshot, encrypted and with restricted access | [Back up and restore](../operate/backup-restore.md) · [Snapshots, audit and restore](https://github.com/Lesur-ai/hivemind/blob/main/docs/AUTH17_FRESH_INSTALL.md#snapshots-audit-and-restore) |
| Daily authority snapshots and hourly audit exports succeed; exported audit history is kept off-host and outside destructive lifecycle rules | [Install in production](production.md#operate-and-recover) |
| The operational volume is backed up, and its restore order (after the authority store) is documented | [Operational-store recovery](https://github.com/Lesur-ai/hivemind/blob/main/docs/OPERATIONAL_STORE.md#instance-backup-binding-and-recovery-op7) |
| A retention policy keeps complete, verified snapshot sets with their matching volume backups; snapshots are never removed by age alone | [Snapshots, audit and restore](https://github.com/Lesur-ai/hivemind/blob/main/docs/AUTH17_FRESH_INSTALL.md#snapshots-audit-and-restore) |
| A restore was rehearsed outside production from one matching backup set: the memory objects together with the Core private volume and authority store, restored before any service starts, then the operational volume. The rehearsal proved that a test space's notes and bank read back as before, not only that the authority store came back, and its result is recorded | [Back up and restore](../operate/backup-restore.md) · [S3 operator support: configure the bucket](https://github.com/Lesur-ai/hivemind/blob/main/docs/S3_SUPPORT.md#configure-the-bucket) (Recovery) |

### 7. Monitoring

| Check | How to satisfy it |
| --- | --- |
| `/health` and S3 reachability are monitored and alert an operator; an S3 outage stops authentication too | [Security model: accepted risks](https://github.com/Lesur-ai/hivemind/blob/main/docs/SECURITY.md#3-accepted-risks--deployer-responsibilities) (auth coupled to S3 availability) |
| `RESYNC_REQUIRED` and `CorruptedStateError` events page an operator | [Security checklist](https://github.com/Lesur-ai/hivemind/blob/main/docs/SECURITY.md#5-secure-by-default-operator-checklist) |
| Core's storage witness result is checked after each start; `/health` does not report it | [Install in production](production.md#install-and-start) |
| Snapshot, audit-export and volume-backup jobs are monitored for errors | [Install in production](production.md#operate-and-recover) |
| A health-aware supervisor, or an operator procedure, recreates a container that stays unhealthy; the Compose restart policy does not | [ASGI process lifecycle](https://github.com/Lesur-ai/hivemind/blob/main/docs/DEPLOYMENT.md#asgi-process-lifecycle) |
| A `space_create` result marked partial or recovery-required raises an alert | [Security checklist](https://github.com/Lesur-ai/hivemind/blob/main/docs/SECURITY.md#5-secure-by-default-operator-checklist) |

### 8. Upgrade path

| Check | How to satisfy it |
| --- | --- |
| The running release is pinned to an immutable image digest | [Install in production](production.md#install-and-start) |
| The upgrade procedure, with its backup before upgrade and its rollback limits, is known to the operator | [Upgrade](../operate/upgrade.md) |
| An existing 1.6 deployment follows the dedicated upgrade guide, not the fresh install | [1.6 to 1.7 upgrade guide](https://github.com/Lesur-ai/hivemind/blob/main/docs/UPGRADE_1_6_TO_1_7.md) |
| Any later change of embedding provider is planned as a maintenance window with a bounded reindex | [Choose inference providers](inference-providers.md#steps) |

### 9. Known limits accepted

The deployment owner reads and accepts each limit, or does not open the
instance.

| Limit | Where it is described |
| --- | --- |
| One deployment serves one organization; it provides no multi-tenant isolation | [Deployment guide](https://github.com/Lesur-ai/hivemind/blob/main/docs/DEPLOYMENT.md#what-hivemind-does-not-claim) |
| The WAF does not inspect `/mcp` bodies; the application validates them | [Security model: accepted risks](https://github.com/Lesur-ai/hivemind/blob/main/docs/SECURITY.md#3-accepted-risks--deployer-responsibilities) |
| The hop from the WAF to Hivemind inside the Docker network is plain HTTP | [Security model: accepted risks](https://github.com/Lesur-ai/hivemind/blob/main/docs/SECURITY.md#3-accepted-risks--deployer-responsibilities) |
| The Compose stack applies no egress filter of its own | [Security model: accepted risks](https://github.com/Lesur-ai/hivemind/blob/main/docs/SECURITY.md#3-accepted-risks--deployer-responsibilities) |
| A process whose lifespan failed is not restarted automatically | [Security model: accepted risks](https://github.com/Lesur-ai/hivemind/blob/main/docs/SECURITY.md#3-accepted-risks--deployer-responsibilities) |
| A consistent Core volume backup and every restore stop Core and Graph: plan a maintenance window | [Back up and restore](../operate/backup-restore.md) |
| PostgreSQL is not supported for operator installation, import or recovery in 1.7.0 | [Install in production](production.md) |
| With Project Mesh, every write needs every active member: an unreachable member blocks writes | [Deployment guide](https://github.com/Lesur-ai/hivemind/blob/main/docs/DEPLOYMENT.md#what-hivemind-does-not-claim) |

## Verify

Before handing the instance to users, run the final checks of the
[production guide](production.md#install-and-start) on the public origin:

1. Service health answers on `https://hivemind.example.org/health`.
2. The first owner signs in.
3. An agent's scoped credential reads and writes only its granted spaces.
4. A request with an invalid bearer token is refused.

Then confirm that every item above is satisfied or recorded as accepted, with
its date, version and owner.

## Troubleshoot

| Symptom | Cause | Fix |
| --- | --- | --- |
| An item cannot be satisfied with the current provider or host | The infrastructure does not meet a prerequisite | Fix it before opening, or have the deployment owner record the accepted risk |
| Core serves requests but MID writes fail with `auth17_commit_unqualified` | The startup storage witness failed | Read `storage_qualification` as described in the [production guide](production.md#install-and-start), fix the backend and restart Core |
| `system_health` stays `degraded` | Storage or an inference role is not `ok` | See [Choose inference providers](inference-providers.md#troubleshoot) and [Troubleshooting](../operate/troubleshooting.md) |
| Credential issuance fails behind your own WAF | A CRS rule blocks the request | Apply the equivalent exclusions from [Running behind your own WAF](https://github.com/Lesur-ai/hivemind/blob/main/docs/DEPLOYMENT.md#running-behind-your-own-owasp-crs-waf) |

## Next

- [Sign-in with OIDC](oidc.md)
- [Security and privacy](../operate/security-privacy.md)
- [Operate an instance](../operate/index.md)
