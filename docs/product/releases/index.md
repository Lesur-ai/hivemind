# Releases

## Documented product version

This documentation describes **Hivemind 1.7.4**.

| Item | Value |
| --- | --- |
| Documented version | 1.7.4 |
| Previous release | [v1.7.3](https://github.com/Lesur-ai/hivemind/releases/tag/v1.7.3), published 16 December 2026 |
| Source revision of this documentation | the 1.7 release line; the exact revision is recorded in the pull request that publishes this site |

What 1.7 delivers, what changes on upgrade and its known limits:
[Hivemind 1.7](1.7.md).

1.7.1, 1.7.2, 1.7.3 and 1.7.4 are maintenance releases of the 1.7 line. Their changes are listed in the
[changelog](https://github.com/Lesur-ai/hivemind/blob/main/CHANGELOG.md).

The public 1.6.6 release notes and the guides shipped in that tag remain the
contract for a 1.6 instance.

## Upgrade implications

Read [Upgrade](../operate/upgrade.md) before changing a running instance. In
short:

- A 1.6 deployment moves to 1.7 with an offline, one-way import of its token
  registry into the authority store: a dry run whose report you review, then
  an apply that is the point of no return. Every 1.6 service stays stopped in
  between; it is not a zero-downtime upgrade. The 1.6.6 release notes ask you
  to upgrade to 1.6.6 first.
- A fresh installation creates the authority store and its first owner; see
  [Choose a path](../start/index.md).
- An older binary refuses a newer authority schema: back up before upgrading
  and never downgrade by editing storage.

## Known limitations

- The authenticated local installation and the local mode without
  authentication are distinct; see
  [Quickstart on one machine](../start/quickstart-local.md).
- Core runs its storage write witness at every startup. A failed witness
  leaves Core serving but refuses memory bank (MID) writes with
  `auth17_commit_unqualified`; the code of the failing S3 feature appears in
  the MCP error, the Core log and `maintenance_cli status`. See
  [Install in production](../install/production.md#install-and-start).

## Release notices carried over from earlier versions

These notices used to open the README. They remain relevant to operators who
upgrade through several versions.

- **1.6.3 — LONG source context and MID note safety.** Each passage that
  `long_query` returns carries the headings and introductions of its source
  section; graph relations report their real `source`, `target` and
  `direction`. MID consolidation no longer deletes notes into files that hold
  only their title. LONG backups of 1.6.3 data use format `1.1`, which 1.6.2
  cannot restore: back up before upgrading. See the
  [upgrade checklist](https://github.com/Lesur-ai/hivemind/blob/main/docs/DEPLOYMENT.md#upgrade-to-163)
  and the [release notes](https://github.com/Lesur-ai/hivemind/blob/main/CHANGELOG.md).
- **1.6.2 — MID bootstrap.** A standard space can be created without supplying
  rules; the shipped standard rules are used and six empty MID documents are
  prepared before the space is committed. Native Anthropic consolidation
  requires a model supporting structured output.
- **1.6.1 — MCP transport.** Core and the embedded LONG runtime use the same
  pinned MCP Python SDK 2.3.0. Existing clients keep their tool names and
  aliases; the Python maintenance CLI and LONG bridge use Streamable HTTP. MCP
  requests are bounded to 75 MiB on the wire, with a 50 MiB decoded-document
  limit. Rebuild both images together.
- **1.5.3 — Security fixes.** All seven application findings from the
  16 September 2026 source security review were addressed; see the
  [security report](https://github.com/Lesur-ai/hivemind/blob/main/docs/SECURITY_AUDIT_1.5.3.md).
- **1.7.0 development — local SQLite components.** Core and Graph LONG
  documents have explicit local SQLite object backends. Authority transport
  and backup/import remain separate work;
  these components alone are not a complete zero-S3 installation. See
  [SQLite storage](https://github.com/Lesur-ai/hivemind/blob/main/docs/SQLITE_STORAGE.md).

## Roadmap

Planned features are available only once their release ships; the 1.7.0
development line does not add them to the 1.6.x releases.

| Target | Planned scope |
| --- | --- |
| **1.7.0** | Native identity (one Portal sign-in, local and OIDC accounts, OAuth for MCP clients), Portal operations through the signed-in session, supported automatic ontology for document ingestion, optional agent onboarding and integrations. |
| **1.8.0** | SCIM provisioning; standalone uninterrupted-upgrade work; external Plakar backup integration with Hivemind-owned coherent capture and guarded restore; MCP Enterprise-Managed Authorization with assertions issued by the organisation's identity provider. |
| **V2** | Upstream Office/PDF preparation; Pocket AI connector; graph, ontology and fact evolution; Mesh support for MID, LONG and ontologies. No committed date. |

Hivemind will not add a scheduler for complete backups: Core schedules its
authority snapshots and audit exports, and deployments back up the memory
objects in the bucket, the Core volume, the operational volume and `.env`
with their own scheduler (see
[Back up and restore](../operate/backup-restore.md)).
