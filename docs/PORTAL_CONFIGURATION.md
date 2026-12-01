# Portal Configuration

Open **Operator tools → Configuration**. Global values require the deployment's
existing admin authority. Space controls retain space access and manage checks;
the page does not qualify a new native operator path. Read-only Portal sessions
retain their existing navigation restrictions.

The catalogue reports the Settings consumed by Core and by the embedded LONG
process, their frozen resolved inference profiles, the consumed Mesh/OAuth
configuration where available, and explicitly classified operating constants.
Use Overview, Memory, AI, Network, Security and Advanced tabs. Search by name,
environment key or effect across sections, or select a family. Tab changes retain
the global draft. Details show the
unit, scope, source, declared default and meaning. A declared default is not
evidence that production uses it. The precise process-environment/.env origin
is not asserted. Upstream WAF/proxy deployment limits use the read-only observations below.
An unavailable LONG section contains no substituted defaults.

Secrets report configured presence only, when known. Endpoints show origins
without userinfo, path, query or fragment. Installation files show paths, never
their contents, except the authority store and PostgreSQL DSN file paths, which
show configured presence only. Compatibility LLMAAS Settings fields remain inactive when a
resolved profile is authoritative; active legacy profiles use their actual
LLMAAS environment keys. Read-only constants and installation policy values
are not invented environment settings.

When a running service reports a missing requirement, Configuration opens a
dialog with the exact environment key, service, impact and corrective action.
Dismiss it or reopen it from the page banner. For example, Core reports
`AUTH_OIDC_CONNECTIONS_FILE` when a persisted OIDC connection is active and no
connections file is configured. Settings that stop a service at startup are
reported in that service's startup logs.

## Prepare global changes

Expand a configurable entry and enter a new typed value. Booleans use
`true`/`false`, numbers use JSON number syntax, and lists use JSON arrays. An
endpoint edit requires a complete new URL. Active values remain distinct from
the draft. **Prepare removal from .env** requests removal of that assignment;
it does not write an empty string or copy the current default into the file.
Clearing an input or **Undo change** cancels only that entry's edit and keeps
the other draft values. An empty assignment is not implied by an empty input.

**Validate .env preview** reuses startup validation with the current objects
and inference families. LONG must be available to validate the shared
inventory; incompatible active inference families or service constraints are
refused. Validation constructs no inference client and makes no paid probe.
**Copy .env changes** copies changed assignments only, serialized and round-trip
checked with python-dotenv. Remove separately listed keys yourself; preserve
the rest of the deployment file and all existing secrets.

The shared deployment file is consumed by both Python and Docker Compose.
Backslash escapes have different semantics in those readers, so the shared
generator explicitly refuses such values instead of offering an ambiguous
snippet. It keeps the library serializer; quotes, literal dollars, Unicode
and multiline text are qualified separately. Prepare unsupported values
through the normal deployment procedure.

Launcher-owned LONG settings are read-only: CLI arguments override their
Settings defaults. The page reports the actual local HTTP address/port from
the ASGI connection and diagnostics from the middleware, with no default
substitution when those observations are absent. Canonical Compose pins
LONG's service name and Neo4j/Qdrant endpoints; this generator does not edit
those keys. Shared keys remain read-only when any consumer lacks a qualified
preview, and the page explains that restriction.

Nothing is installed, written to the deployment .env, reloaded or restarted.
Apply the snippet to the correct service environment through your normal
deployment procedure, then restart the indicated services. Process environment
variables take precedence over .env and may keep the old value active. Refresh
after deployment to observe the newly consumed values. Drafts are discarded on
refresh, scope change, navigation or session end and are never saved locally.

## Space overrides

Select a space to see the global default, optional override and effective
automatic-consolidation trigger supplied by #626. **Inherit global** removes
the optional override, so later global-default changes still apply. **Set
override** accepts a non-negative eligible-note count; explicit `0` disables
automatic admission. This trigger does not limit the size of a normal run.

Only **Save overrides** writes. It calls the existing `space_auto_consolidation`
writer with the displayed source, threshold, space incarnation and native
authorization generation. The writer
compares them under its existing admission lock, rechecks current permission
and preserves unrelated pending state. A stale value/incarnation is a conflict:
refresh before retrying. A lost or unverifiable result is unknown, never a
success or an automatic retry. The page verifies space info after a successful
write, including the incarnation and authorization generation. Native spaces
use the same current session and per-space manage/read/write rights; this
explicit save grants durable automatic maintenance after logout. Inheriting
a default never authorizes an unconfigured native space. Save `0` to disable
new work. The same panel is available in Space Settings, including for a space
manager without deployment-operator rights. DirectLocal support, inference
costs and [pending recovery/capacity limits](PORTAL_MAINTENANCE.md) still apply;
Mesh, auth-off local mode and legacy-v3 remain unsupported.

`BANK_FILE_MAX_SIZE` is an advisory per-file UTF-8 compaction threshold;
`CONSOLIDATION_BATCH_SIZE` sizes one model request; `CONSOLIDATION_MAX_NOTES`
retains its exact GC-selection scope and does not cap ordinary consolidation.
Native provenance limits are strict per-proof/source guards. Analytics retention
does not describe note or preimage retention.

The hidden read-only admin tool `admin_configuration(changes=None)` serves the
catalogue or an inert preview. Core reads LONG at the fixed internal diagnostic
path using the existing reserved transport, with a bounded direct request and
no redirects. Cookies, bootstrap keys, ordinary users and bridged callers cannot
use that route; no new admin permission is added to the internal credential.


## Observed WAF and HTTPS proxy limits

The Network tab separates MCP, Interface/API and Mesh routes, and shows each
hop's explicit request-body, read/write/header timeout, request budget and body
inspection settings. Details retain distinct transport semantics, rate windows
and keys, Coraza capacity/action and `/api/tool` exclusions. A Coraza
`ProcessPartial` boundary is inspection capacity, not a hard body rejection
ceiling. Omitted Caddy defaults are not guessed; no unlimited value or
end-to-end effective ceiling is inferred. Disabled Mesh is shown as inactive.
Coraza observations qualify only the bundled include targets, explicit engine
and body settings, and the complete approved action/rule blocks, including their
adjacent method/path chains. Unknown directives, modified actions, duplicate
settings or rules, and alternate syntax refuse the observation;
the CRS setup and rule includes must both be present. Physical comments are
skipped before joining continuations, as in the pinned Coraza parser;
physical lines of 65,535 bytes or more also refuse the observation, including
comments, before Coraza's scanner can silently truncate the policy;
the collector never treats an unrecognized policy as inspected. Custom Coraza
policies require explicit qualification before these diagnostics can describe
them. This read-only check does not apply or modify WAF policy.
The Interface/API sample excludes the exact `/api/backups/archive` binary route;
its 1,800s transfer timeout and body-inspection exception are described in
[manual space backups](MANUAL_SPACE_BACKUPS.md#transfer-and-bounds).

An operator-side collector reads Caddy's loaded local admin configuration, or
(with admin disabled) verifies its startup autosave against its adapted file
and environment. Public admin access remains disabled/unpublished. It selects
the public hostname/listener and rejects unsupported/ambiguous routes. Raw
configurations, environment, paths, addresses and credentials are not exported.
Core receives no Docker socket, SSH or proxy administration capability.

Compose mounts `./operator-reports` at `/data/operator` read-only. Create that
host directory writable by the deployment operator and readable by the Core
container; reports contain no secrets. Run from the deployed source:

```sh
python3 scripts/collect_upstream_configuration.py \
  --core-container hivemind-core \
  --waf-container hivemind-waf \
  --proxy-container https-proxy \
  --origin https://memory.example.com \
  --output /srv/hivemind/operator-reports
```

Those names are illustrative placeholders. Select the correct containers
and exact public origin on another installation; omit `--proxy-container` if
that hop cannot be observed. No arbitrary proxy adapters or network discovery
are attempted. A failed hop is unknown independently of the other hop.

Run after deployment/reload and every minute using the host's existing
scheduler, with a lock to prevent overlap. Reports are atomically replaced,
validated again by Core, limited to 64 KiB, and bound to the Core container
hostname and PID 1 generation. A restarted/replaced Core rejects its previous
report. Hop container identity/start timestamps must stay stable during the
read. The report fingerprints the loaded configuration and carries collection
time. After five minutes values are stale; the open Network view also expires
locally without polling. Missing, future, malformed, oversized, non-regular,
symlinked or wrong-consumer reports supply no substituted values. Unknown
fields/types are refused. Only the existing deployment operator can read this
projection; observation entries cannot enter the `.env` preview.

The collector never changes proxy policy or IP attribution. A `remote_host`
rate key is a peer/proxy budget and must not be labelled a per-user quota.
