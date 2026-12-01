# Reference

One source per contract. These pages are maintained with the product; this
site links to them instead of copying tables that would drift.

Reference pages on this site: [MCP tools](tools.md) ·
[Configuration](configuration.md) · [Permissions](permissions.md) ·
[Glossary](glossary.md).

## Tools and permissions

| Contract | Source |
| --- | --- |
| Every MCP tool, its arguments, permission and return shape | [MCP tools specification](https://github.com/Lesur-ai/hivemind/blob/main/docs/MCP_TOOLS_SPEC.md) |
| What each permission level discovers (`read`, `write`, `manage`, `admin`) | [MCP exposure inventory](https://github.com/Lesur-ai/hivemind/blob/main/docs/TOOL_EXPOSURE.md) |
| Canonical names and their historical aliases | [Tool mapping](https://github.com/Lesur-ai/hivemind/blob/main/docs/TOOL_MAPPING.md) |

The tools a daily agent uses: `short_note`, `short_read`, `short_search`,
`mid_read_all`, `mid_consolidate`, `long_query`, `long_status`,
`system_whoami`. Space access levels are cumulative: **Manage** includes
**Read + write**, which includes **Read**; see [Permissions](permissions.md).

## Configuration

| Contract | Source |
| --- | --- |
| Every environment variable, with comments | [`.env.example`](https://github.com/Lesur-ai/hivemind/blob/main/.env.example) |
| Chat and embedding provider profiles, migration from the unified profile | [Provider profiles](https://github.com/Lesur-ai/hivemind/blob/main/docs/INFERENCE_PROVIDER_PROFILES.md) |
| Deployment topology, WAF, long runtime, backups | [Deployment guide](https://github.com/Lesur-ai/hivemind/blob/main/docs/DEPLOYMENT.md) |
| S3 destination requirements | [S3 destination admission](https://github.com/Lesur-ai/hivemind/blob/main/docs/S3_DESTINATION_ADMISSION.md) |
| Local SQLite object backends | [SQLite storage](https://github.com/Lesur-ai/hivemind/blob/main/docs/SQLITE_STORAGE.md) |
| Operational store and Core catalog | [Operational store](https://github.com/Lesur-ai/hivemind/blob/main/docs/OPERATIONAL_STORE.md) · [Core catalog](https://github.com/Lesur-ai/hivemind/blob/main/docs/CORE_CATALOG.md) |

## Clients and CLI

| Contract | Source |
| --- | --- |
| Claude Code connection, allow-list, troubleshooting | [Claude Code guide](https://github.com/Lesur-ai/hivemind/blob/main/CLAUDE_CODE_INTEGRATION.md) |
| Codex connection and troubleshooting | [Codex guide](https://github.com/Lesur-ai/hivemind/blob/main/CODEX_INTEGRATION.md) |
| Vendor-neutral instruction contract | [Agent memory setup](https://github.com/Lesur-ai/hivemind/blob/main/docs/AGENT_MEMORY_SETUP.md) |
| Python CLI with a user session | [CLI user sessions](https://github.com/Lesur-ai/hivemind/blob/main/docs/CLI_USER_SESSIONS.md) |
| Document ingestion client | [hivemind-ingest](https://github.com/Lesur-ai/hivemind/blob/main/tools/hivemind-ingest/README.md) |

## Architecture and boundaries

| Contract | Source |
| --- | --- |
| Public architecture summary | [Architecture contracts](https://github.com/Lesur-ai/hivemind/blob/main/docs/ARCHITECTURE_CONTRACTS.md) |
| What Hivemind is | [Positioning](https://github.com/Lesur-ai/hivemind/blob/main/docs/POSITIONING.md) |
| Decisions, with their status | [Architecture decision records](https://github.com/Lesur-ai/hivemind/blob/main/docs/adr/README.md) |
| Extension seams for downstream editions | [Extension points](https://github.com/Lesur-ai/hivemind/blob/main/docs/EXTENSION_POINTS.md) |
| Security model | [Security](https://github.com/Lesur-ai/hivemind/blob/main/docs/SECURITY.md) |
| Release history | [Changelog](https://github.com/Lesur-ai/hivemind/blob/main/CHANGELOG.md) |
