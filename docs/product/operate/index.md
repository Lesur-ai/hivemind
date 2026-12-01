# Operate

Maintain, upgrade, back up and diagnose an instance. This page routes to the
operator contracts in the repository rather than rewriting them; each link is
the authoritative procedure.

## Operator guides

- [Upgrade](upgrade.md): fresh installation versus upgrade, 1.6 to 1.7, rollback boundaries.
- [Back up and restore](backup-restore.md): what to back up together, how to verify it, how to restore.
- [Troubleshooting](troubleshooting.md): symptom, likely cause, check and next step.
- [Security and privacy](security-privacy.md): what is stored, who can read it, what you configure.

## Daily operation

| Task | Where |
| --- | --- |
| Watch consolidation jobs, retained captures and long indexing | Portal **Consolidation** and the space's **Activity** tab; `space status <id>` in the CLI. |
| Consolidation retries, automatic consolidation, compaction, archive projection and retry | [Memory operations](../administer/memory-operations.md), then the [memory operations contract](https://github.com/Lesur-ai/hivemind/blob/main/docs/MEMORY_OPERATIONS.md) |
| Manual maintenance with a signed-in session (consolidation, compaction, repair, archive retry, trash restore) | [Portal maintenance](https://github.com/Lesur-ai/hivemind/blob/main/docs/PORTAL_MAINTENANCE.md) |
| Long memory uploads, jobs and reindex from the Portal | [Portal LONG](https://github.com/Lesur-ai/hivemind/blob/main/docs/PORTAL_LONG.md) |
| Configuration preview and WAF/proxy observations | [Portal configuration](https://github.com/Lesur-ai/hivemind/blob/main/docs/PORTAL_CONFIGURATION.md) |
| Operator work from the terminal with Portal rights | [CLI user sessions](https://github.com/Lesur-ai/hivemind/blob/main/docs/CLI_USER_SESSIONS.md) |
| Portal screens, screen by screen | [Portal guide](https://github.com/Lesur-ai/hivemind/blob/main/docs/PORTAL_GUIDE.md) |

## Identity and access

| Task | Where |
| --- | --- |
| Users, agents, credentials, groups, projects and grants | [Identity and access](../administer/identity-access.md) and [Manage spaces](../administer/spaces.md), then the [Portal identity and access contract](https://github.com/Lesur-ai/hivemind/blob/main/docs/AUTH17_PORTAL_ACCESS.md) |
| Local accounts: create, bind, reset, disable, recovery codes | [Local accounts](https://github.com/Lesur-ai/hivemind/blob/main/docs/AUTH17_LOCAL_CREDENTIALS.md) |
| OIDC providers, strict and standard SSO, callback qualification | [Sign-in with OIDC](../install/oidc.md), then [OIDC installation](https://github.com/Lesur-ai/hivemind/blob/main/docs/AUTH17_OIDC_INSTALL.md) |
| OAuth for MCP clients, revocation, errors people see | [OAuth MCP connector](../install/oauth-connector.md), then [Native OAuth](https://github.com/Lesur-ai/hivemind/blob/main/docs/AUTH17_OAUTH_MCP.md) |
| Fresh identity confirmation for destructive and operator actions | [Step-up](https://github.com/Lesur-ai/hivemind/blob/main/docs/AUTH17_STEP_UP.md) |
| Persistent Portal sessions, inactivity window, absolute cap, revoke-all | [Portal sessions](https://github.com/Lesur-ai/hivemind/blob/main/docs/AUTH17_SESSIONS.md) |
| Personal spaces | [Native personal spaces](https://github.com/Lesur-ai/hivemind/blob/main/docs/AUTH17_PERSONAL_SPACES.md) |
| Identity and access in 1.7.0, operator and user overview | [Release guide](https://github.com/Lesur-ai/hivemind/blob/main/docs/AUTH17_RELEASE_GUIDE.md) |

## Upgrade

| Situation | Where |
| --- | --- |
| A running 1.6 deployment to 1.7 (offline import of the token registry with a reviewed dry run, then a one-way apply) | [Upgrade](upgrade.md), then the canonical [upgrade guide](https://github.com/Lesur-ai/hivemind/blob/main/docs/UPGRADE_1_6_TO_1_7.md) |
| An authority store from an earlier 1.7 candidate, or a deployment before the single Core volume | [Upgrade](upgrade.md#before-you-start) |
| Earlier version-specific steps (1.6.1 MCP SDK, 1.6.3 LONG format) | [Deployment guide](https://github.com/Lesur-ai/hivemind/blob/main/docs/DEPLOYMENT.md) |
| Separate Live Memory and Graph Memory services to one Hivemind | [Migration guide](https://github.com/Lesur-ai/hivemind/blob/main/docs/MIGRATION_LIVE_GRAPH_TO_HIVEMIND.md) |

Back up before every upgrade. The 1.6 import is one-way, and an older binary
refuses a newer authority schema: the way back is restoring a verified backup
taken before the upgrade, never editing storage. The
[rollback boundaries](upgrade.md#rollback-boundaries) say where each way back
closes.

## Back up and recover

| Task | Where |
| --- | --- |
| What a recovery point contains, instance backup and restore, older snapshots | [Back up and restore](backup-restore.md) |
| A SQLite-backed deployment | Backed up as a whole instance, as in [Back up and restore](backup-restore.md#back-up-the-instance); per-space archives need the S3 backend |
| Complete manual space backups and archive transfer | [Manual space backups](https://github.com/Lesur-ai/hivemind/blob/main/docs/MANUAL_SPACE_BACKUPS.md) |
| The restore contract of the legacy space tools (fresh target, explicit unsafe recovery) | [Deployment guide, backup and restore](https://github.com/Lesur-ai/hivemind/blob/main/docs/DEPLOYMENT.md#backup--restore) |
| Recoverable SHORT trash | [Restore notes from the trash](../administer/memory-operations.md#restore-notes-from-the-trash) and [SHORT trash](https://github.com/Lesur-ai/hivemind/blob/main/docs/SHORT_TRASH.md) |

Core schedules authority snapshots and audit exports itself, but it never
backs up the memory objects in the bucket, the Core volume, the operational
volume or `.env`: schedule those with your own tools. The private sign-in
stores and their keys live only on the Core volume, and notes and banks live
only in the object storage, so a recovery point is a matching set of the
memory objects, that volume and the snapshots taken with it.

## Diagnose

| Symptom area | Where |
| --- | --- |
| Symptom, likely cause, check and next step | [Troubleshooting](troubleshooting.md) |
| Health, degraded status, provider readiness | [Choose inference providers](../install/inference-providers.md) and [provider profiles, readiness without spending](https://github.com/Lesur-ai/hivemind/blob/main/docs/INFERENCE_PROVIDER_PROFILES.md#readiness-without-health-side-spending) |
| Common agent and token errors | [FAQ, troubleshooting](https://github.com/Lesur-ai/hivemind/blob/main/FAQ.md#troubleshooting--common-issues) |
| Local profile refusals and mode records | [Local mode, diagnose](https://github.com/Lesur-ai/hivemind/blob/main/docs/LOCAL_MODE.md#diagnose) |
| WAF route table, rate limits, request bounds | [Deployment guide, WAF route table](https://github.com/Lesur-ai/hivemind/blob/main/docs/DEPLOYMENT.md#waf-route-table) |
| Security model and threat boundaries | [Security and privacy](security-privacy.md) |

## Project Mesh

Agents sharing one instance do not need Mesh. To pair two deployments around
one project space, follow the
[Project Mesh guide](https://github.com/Lesur-ai/hivemind/blob/main/docs/PROJECT_MESH.md)
and the [deployment section](https://github.com/Lesur-ai/hivemind/blob/main/docs/DEPLOYMENT.md#project-mesh-deployment).
