# MCP Tools Specification — Hivemind

> **Contract revision**: 2.10.0 (independent of the product release version in
> [`VERSION`](../VERSION)) | **Author**: Hivemind maintainers
>
> The live registered MCP tool surface is **97 tools = 84 direct registrations
> + 13 canonical tier aliases**, arranged in 11 categories. 13 canonical
> `short_*`/`mid_*`/`long_*` aliases are registered and callable as thin,
> behaviorally-identical re-registrations of their historical `live_*` /
> `bank_*` / `graph_*` implementations (see
> [Compatibility & deprecation expectations](#compatibility--deprecation-expectations)).
> `admin_audit_recent` is a deliberate cross-cutting, admin-gated registration;
> `token_create` and `space_invite_token` are direct registrations with no
> alias. Legacy `space_create` requires `manage` permission. The direct
> `long_ingest`, `long_ingest_async`, `long_ingest_status`, `long_ingest_list`, `long_ingest_cancel`, `long_document_list`, `long_document_get`, `ontology_list`, `ontology_get`, `ontology_validate`, `long_query`, and hidden operator-only `long_reindex`, `long_archive_reindex`, `long_ontology_set`, and `mid_archive_retry` tools
> have no `graph_*` twin.
>
> The legacy permission model is the real **4-level hierarchy
> `admin ⊃ manage ⊃ write ⊃ read`** enforced in `auth/context.py`
> (`check_write_permission` / `check_manage_permission` /
> `check_admin_permission`). The permission matrix below covers all 84 direct
> tools and flags every destructive / `confirm`-gated tool. See
> [Rules immutability](#rules-immutability-clarification) for the
> `space_update_rules` contract. Each tier-mapped tool is annotated with its
> canonical `short_*`/`mid_*`/`long_*` alias name; see
> [`TOOL_MAPPING.md`](TOOL_MAPPING.md) for the frozen tier-mapping table. ADR
> cross-references use the numbers indexed in `docs/adr/README.md` (ADR-0002
> tiers + grammar, ADR-0005 alias policy).

---

## Overview

Hivemind exposes **84 direct MCP tools** in 11 categories, plus **13 canonical
tier aliases**. Historical `live_*`, `bank_*`, and `graph_*` names remain
registered as compatibility surfaces; they are tool aliases, not the current
product identity.
The **live registered surface is 97 = 84 + 13**
(84 direct registrations + 13
`short_*`/`mid_*`/`long_*` aliases). The direct `long_ingest`, `long_ingest_async`,
`long_ingest_status`, `long_ingest_list`, `long_ingest_cancel`, `long_document_list`,
`long_document_get`, `ontology_list`, `ontology_get`, `ontology_validate`,
`long_query`, `long_reindex`, `long_archive_reindex`, `long_ontology_set`, and `mid_archive_retry` tools, `admin_audit_recent`, `inference_self_test`, and
`token_create` / `space_invite_token` are all registered directly with no
alias. Tool
names are derived 1:1 from the decorated
Python function name; there are **zero `@mcp.tool(name=...)` overrides** in
`src/live_mem/tools/*.py`.

| Category        | Tools | Description                                        |
| --------------- | ----- | -------------------------------------------------- |
| **System** (4)  | 4     | Service health, identity, and bounded inference readiness |
| **Space** (16)  | 16    | Memory space CRUD, automatic maintenance policy, invitation, analytics and hourly-summary reads |
| **Token** (1)   | 1     | Manager-safe non-admin token creation              |
| **Live** (3)    | 3     | Real-time notes (`short` tier)                     |
| **Journal** (1) | 1 | Local read-only consolidation history |
| **Trash** (3)   | 3     | Recoverable SHORT trash list, read and restore (#1211) |
| **Bank** (12)   | 12    | LLM-consolidated Memory Bank (`mid` tier)          |
| **Graph** (19)  | 19    | Bridge to Graph Memory / ontology engine (`long` tier) |
| **Backup** (5)  | 5     | Backup & restore                                   |
| **Admin** (10)  | 10    | Token management, maintenance (GC), recent console/auth audit |
| **Publication** (10) | 10 | Managed-only personal-to-target publication workflow (#714, #1531) |

Per-category counts match the code: system 4, space 16, token 1, live 3, bank
12, graph 19, backup 5, admin 10, publication 10, journal 1, trash 3 = **84 direct**. The 13 aliases bring the
registered total to **97**. Hivemind 1.7.0 removed `short_note_once` and
`short_note_receipt` from the live category (#2500).

### Registration versus discovery

Registration is the complete compatibility contract; discovery is the compact
agent-facing projection. The server keeps all **97** names registered and
callable by exact name, while authenticated `tools/list` responses advertise
only canonical `agent_core` names for the effective request permission:

| Permission | Discovered names |
|---|---:|
| `read` | 20 |
| `write` | 25 |
| `manage` | 28 |
| `admin` | 28 |

Historical aliases, operator/admin-console tools, and Mesh HTTP operations are
not discovered. In local mode (`HIVEMIND_AUTH=off`) discovery follows the local
capability profile instead of the audience: a local caller is advertised every
canonical tool the profile allows on a common space, **53** names including the
operator-audience lifecycle tools (`backup_*`, `space_delete`,
`long_ingest_async`, `long_reindex`, …), and never a refused tool or an alias
([Local mode](LOCAL_MODE.md)). Hiding a name is not authorization: every exact-name call still
uses the handler's fresh permission and space-scope checks. Token permission or
scope changes take effect on the next call and successful effective rescope
responses include `mcp_reconnect_required=true` so clients can refresh cached
discovery. The total registry, exact profile lists, and console rendering hints
are generated in [`TOOL_EXPOSURE.md`](TOOL_EXPOSURE.md); the independent
complete registration baseline remains `tests/fixtures/tool_surface.json`.

The two native SHORT receipt tools are conditional capabilities, independent
of legacy `live_note`; see [the receipt contract](AUTH17_SHORT_EVENT_RECEIPTS.md).
Their native policy is checked per call. **They are not part of Hivemind
1.7.0** (#2500): neither tool is registered, so no discovery profile lists
them and a call by exact name is an unknown tool; see
[their section](#short_note_once-and-short_note_receipt-native-managed-profile).

### Tier grammar (ADR-0002)

The `live_*` / `bank_*` / `graph_*` tools map to the public `short` / `mid` /
`long` grammar. The 13
canonical `short_*`/`mid_*`/`long_*` names are registered as additive aliases bound to the
identical implementation function (ADR-0005 "thin re-registration, never a copy").
Both names are callable today. The historical name always stays callable. 13 tools
earn a tiered alias; the other 49 direct tools — including `space_*`, `token_*`,
`system_*`, `backup_*`, `admin_*`, bank ops/supervision, and direct long tools —
keep their names only. `long_ingest`, `long_ingest_async`, `long_ingest_status`,
`long_ingest_list`, `long_ingest_cancel`, `long_document_list`, `long_document_get`,
`ontology_list`, `ontology_get`, `ontology_validate`, `long_query`, and
`long_reindex` are direct registrations with no `graph_*` twin. Each
affected section below is annotated **→ alias (live): `…`** or
**→ no tiered alias (keep historical)**.

---

## Conventions

### Standardized Return Format

Every tool returns a `dict` with a `status` field:

```python
{"status": "ok", "data": ...}           # Success
{"status": "error", "message": "..."}   # Error
{"status": "created", ...}              # Resource created
{"status": "deleted", ...}              # Resource deleted
{"status": "not_found", ...}            # Resource not found
{"status": "not_configured", "code": "long_not_bound", "space_id": "..."}
                                       # LONG catalogue has no active binding
{"status": "forbidden", ...}            # Access denied
{"status": "queued", ...}               # Accepted background consolidation job
{"status": "partial", ...}              # Durable progress exists; recovery required
```

`long_document_list` uses `not_configured` only for a valid unbound space
with the embedded runtime configured. It returns no `documents`, `count` or
`total_count`: the remote catalogue has not been inspected. The first ingestion
initializes LONG automatically. `long_query` and individual document/job reads
retain their `error` response, now carrying `code: long_not_bound`; their
message still says the space "is not connected to Graph Memory" and states that
the first `long_push` or ingestion creates the binding, without asking for
`graph_connect`. Without an embedded runtime the historical message is
unchanged. That code alone never proves an empty memory.

### Permissions

The real permission model is a **4-level hierarchy** enforced in
`src/live_mem/auth/context.py`:

> **`admin ⊃ manage ⊃ write ⊃ read`** — a higher level satisfies any check for a
> lower one. `check_write_permission()` accepts `write`/`manage`/`admin`;
> `check_manage_permission()` accepts `manage`/`admin`; `check_admin_permission()`
> accepts `admin` only.

Every request to the Streamable HTTP MCP transport (`/mcp`) first requires a
valid authentication token; agent clients send it as an `Authorization: Bearer`
header. There is **no anonymous MCP discovery or tool-call tier**. The separate
HTTP `GET /health` probe is public and intentionally returns a smaller response.
In the table below, 🔓 means that the tool handler adds no permission or
space-scope check beyond the already-authenticated MCP transport; it does not
mean that `/mcp` can be called without authentication.

A session (`Mcp-Session-Id`) belongs to the agent that opened it. It stays valid
when that agent's credential is rotated or its OAuth token refreshed. For any
other agent it answers `404`, like an unknown or expired session: send a new
`initialize` without `Mcp-Session-Id`.

| Symbol | Permission | Description                                                        |
| ------ | ---------- | ----------------------------------------------------------------- |
| 🔓     | MCP baseline | Valid token required by `/mcp`; no additional handler permission |
| 🔑     | Read       | Token with `read` permission + space access                       |
| ✏️     | Write      | Token with `write` permission; mutations stay inside its persisted space allowlist |
| 🛠️     | Manage     | Token with `manage` permission + space access; bounded provisioning and operator escape hatches |
| 👑     | Admin      | Token with `admin` permission (global / token management)         |

> The historical spec collapsed
> `manage` into the `write`/`admin` columns. This reconciliation surfaces `manage`
> explicitly. The original spec recorded the *minimum* token scope per tool in a
> read/write/admin vocabulary; where the code actually calls
> `check_manage_permission()` it is noted **(manage)** in the tool section and in
> the matrix footnotes below. `manage` is a strict superset of `write` and a
> strict subset of `admin`.

---

## 1. System — Health & Identity

### `system_health` 🔓

Reads the latest process-owned health sample (storage, Chat, Embedding and space count).
The shared Core heartbeat samples discovery every 30 seconds with the existing
five-second timeout. HTTP/MCP/analytics readers never trigger a probe.
Responses include `checked_at`, `expires_at` and `freshness` (`fresh`, `stale` or
`unavailable`); samples expire after 90 seconds. Stale/failed/pending samples
return empty `services` and never retain an old available result.
The call uses the authenticated `/mcp` transport but performs no additional
handler-level permission check. For an anonymous liveness probe, use
`GET /health` instead.

```python
@mcp.tool()
async def system_health() -> dict:
```

**Response**:
```json
{
  "status": "healthy",
  "service_name": "Hivemind",
  "version": "<contents of VERSION>",
  "uptime_seconds": 3600,
  "checked_at": "2026-11-09T15:00:00+00:00",
  "expires_at": "2026-11-09T15:01:30+00:00",
  "freshness": "fresh",
  "services": {
    "s3": {"status": "ok", "bucket": "hivemind", "latency_ms": 45},
    "llmaas": {
      "status": "ok",
      "model": "configured-model",
      "model_available": true,
      "latency_ms": 120
    }
  },
  "spaces_count": 3
}
```

The top-level `status` is `healthy` only when storage and both inference roles
report `ok` in a fresh sample; otherwise it is `degraded`. With an authority
store, `services.jobs` reports `{"status": "ok" | "warning" | "error",
"held_jobs": <count>}`: the number of running maintenance jobs whose lease
ended more than five minutes ago, which block their space's lane (a write the
worker cannot settle by itself, or a stopped worker). Any held job, or a failed
read (`held_jobs: -1`), makes the status `degraded`, never `unhealthy`; the
block names no space, job or tenant. From the start of a worker until it can
run jobs, while it waits for the quarantine and examines the writes its
predecessor left unconfirmed, the block also has `"recovering": true` and the status is `degraded`. Local mode has no `jobs` block. `service_name` follows
`MCP_SERVER_NAME` (default `Hivemind`) and `version` is read from `VERSION`.
Authenticated health remains discovery-only and never initiates paid inference.
When a fresh, exact-profile result from `inference_self_test` already exists,
the `chat` and `embedding` role blocks add its secret-free readiness evidence;
public `GET /health` ignores this cache. The private readiness overlay is read
at heartbeat sample time, not at every reader; it can lag its own expiry by
one sample interval (about 35 seconds including the probe budget). Its role
blocks retain their own `checked_at` and `expires_at`.

---

### `system_about` 🔓

Service information, version, and the permission-aware tool projection. Like
`system_health`, this handler adds no permission check, but the `/mcp` transport
still requires a valid authentication token.

```python
@mcp.tool()
async def system_about() -> dict:
```

**Response** (the `tools` array is shortened here; its real length equals
`tools_count`):

```json
{
  "status": "ok",
  "name": "Hivemind",
  "version": "<contents of VERSION>",
  "description": "Shared memory layer for collaborative AI agents",
  "author": "Lesur AI",
  "documentation": "https://github.com/Lesur-ai/hivemind",
  "tools_count": 17,
  "tools": [
    {"name": "system_health", "description": "..."}
  ]
}
```

`name` follows `MCP_SERVER_NAME`. `tools_count` and `tools` are computed from
the caller's current permission projection and therefore vary by token.

`capabilities.short_write_receipts` is the explicit version-1 receipt capability.
Unsupported identities/installations return `{ "version": 1, "available": false }`.
Hivemind 1.7.0 returns exactly that answer to every caller (#2500): the
receipted SHORT tools are not part of the 1.7 line, so a client following this
check selects `short_note`. The rest of this paragraph describes the capability
of a line that offers them.
Available native installations add the profile, immutable event grammar, server
time, admission/skew windows, minimum terminal retention, payload/count/byte
limits and stable error codes from `runtime.short_receipts.capabilities()`.
`available` describes the runtime; current space rights and the DirectLocal route
are checked on each call. An absent capability on an older server is unsupported.

---

### `inference_self_test` 🛠️ (manage, hidden)

Runs one bounded synthetic inference request per configured role (chat and
embedding) to collect deep readiness evidence. The tool accepts no arguments,
uses fixed source-controlled inputs, disables retries, and caps chat output at
8 tokens. It is hidden from all discovery profiles but remains callable by
exact name with `manage` or inherited `admin` permission.

Successful and failed results are cached per event loop and exact safe profile
fingerprint for five minutes. Concurrent callers join one in-flight check.
Responses contain only typed readiness metadata; generated text, vectors,
credentials, endpoints, and raw provider errors are never returned.

```python
@mcp.tool()
async def inference_self_test() -> dict:
```

> → No tiered alias (cross-cutting hidden operator tool).

---

### `system_whoami` 🔑

Identity of the current token used to reach the server. Returns `client_name`
(= agent identity, Token=Agent), `auth_type` (`bootstrap` or `token`),
`permissions`, `allowed_spaces`, and — for S3-stored tokens — token metadata
(email, created/expires dates). Requires a valid authentication (read minimum).

```python
@mcp.tool()
async def system_whoami() -> dict:
```

> Implemented in `system.py:222`.
> → No tiered alias (cross-cutting `system_*`, keep historical name).

---

## 2. Space — Memory Space Management

> → All `space_*` tools are **cross-cutting** and keep historical names only (no
> `short_*`/`mid_*`/`long_*` alias).

### `space_personal` — native personal first use (#712)

No arguments. A current AUTH17 user-linked managed credential obtains its
user's unique opaque personal space. The server reserves, initializes and
confirms that exact binding, without generic manage or caller-selected IDs.
Returns `{"status":"committed","space_id":"p_<opaque UUID>"}`. Existing agent
ceilings and explicit capability flags remain exact; obtaining the ID grants
no additional content access. Standalone/service-account agents and legacy
credentials cannot use this operation. The native discovery projection
advertises it only to a currently user-linked managed caller.

The matching browser endpoint is CSRF-protected
`POST /api/auth17/browser/personal-space` with `{}`. See
[the fixed P profile and recovery boundary](AUTH17_PERSONAL_SPACES.md).

### `space_create` 🛠️ (manage)

Creates a new memory space with its rules.

```python
@mcp.tool()
async def space_create(
    space_id: str,          # Stable slug (max 64)
    description: str,       # Short description
    rules: str = "",        # Optional rules; empty uses configured or shipped defaults
    ontology: str = "auto", # Automatic by default, or bundled model name
    ontology_yaml: str | None = None,  # Private definition; mutually exclusive with a model name
    mid_file_threshold_bytes: int | None = None,
    mid_archive_enabled: bool | None = None,
    display_name: str = "", # Optional name shown in the Portal
) -> dict:
```

**Behavior**:
- New spaces freeze one ontology setup at creation. Omission means automatic; a named or private definition is validated and snapshotted before mutation. Post-setup replacement/rebuild is outside 1.7.0. Initial serialized metadata must fit 48 KiB, leaving headroom below existing 64 KiB publication reads; oversized private definitions fail before any writes or grants.
- Initial MID overrides require a Portal browser session. The threshold is a
  positive UTF-8 byte count. Omitted values inherit the instance settings.
  Archive On is still subject to the deployment switch and allowlist.
- For new browser and local slugs on the authority-store lifecycle, use up to 64 lowercase ASCII
  letters, digits and single hyphens. Slugs remain reserved after retirement.
  Existing identifiers, links and integrations keep working.
- Which callers can create a space depends first on the kind of
  credential, then on grants. A signed-in Portal session creates a space
  when its user is a deployment operator or a manager of the session's
  tenant (the tenant `manager` role, #3814); the creator receives `manage`
  on the new space. A tenant member who is not a manager is refused with
  `access_denied`. An agent using a static agent credential
  (issued for the agent, not obtained through OAuth) can create a space
  only while it has
  current effective `manage` on at least one space or one project of its
  tenant. If the agent has an owner, that user must be active. The system
  agent imported from 1.6 is also admitted while its operator grant is not
  revoked. The agent receives `manage` on the new space, and so does its
  owner when it has one.
- In 1.7 this ability is derived, not granted. No separate right exists to
  give or withdraw it: a `manage` grant given for any other reason carries
  it, an agent holding only `read` or `write` grants is refused, and each
  space the agent creates adds a `manage` grant that keeps it eligible.
  Tool discovery lists `space_create` only for a credential that passes
  this check at that moment. Hivemind 1.8.0 is planned to replace this
  derived rule with an explicit right to create spaces.
- A connector that signs in through OAuth (authorization code, hosted
  Dynamic Client Registration included) cannot create a space in 1.7,
  whatever grants its agent holds: its credential is refused before any
  grant is read, and tool discovery never lists `space_create` for it.
  Granting `manage` to that agent does not change this. Create the space
  from the Portal or with a static agent credential, then grant the
  connector's agent access to it.
- Claude Auto-connect is the exception among OAuth credentials: with write
  scope it can create a space; the member receives read and write access
  to it.
- These callers pass a stable name using the existing letters, numbers,
  underscore and hyphen grammar.
  Use the returned `space_id` for later calls; the server derives that
  storage ID within the tenant so identical names in different tenants
  are independent.
- Default selection: empty loads DEFAULT_RULES_FILE when nonempty, otherwise
  the shipped `RULES/live-mem.standard.memory.bank.md` (repository-root CWD
  or Docker `/app`). An unreadable or empty rules file fails before mutation.
  The shipped standard prepares six empty H1/H2 MID files and verifies their
  bytes before committing creation. Custom rules/default files retain their
  dynamic structure; existing spaces are never reseeded.
- Requires `manage` (or inherited `admin`). A `write` token cannot allocate a
  new space or expand its own allowlist.
- For a persisted non-admin manager, revalidates the caller under the token
  lock and automatically grants the new space to that caller.
- Creates `{space_id}/_rules.md`, the two `.keep` preparation objects and any
  standard initial MID files first
  (immutable on the normal path — see
  [Rules immutability](#rules-immutability-clarification); the `manage`-only
  `space_update_rules` is the deliberate operator escape hatch)
- Writes `{space_id}/_meta.json` **last** as the committed-space marker.
- A matching retry resumes an incomplete preparation idempotently **only when**
  `recovery.retry_safe` is true. An incompatible preparation, stale historical
  grant, or failed token/final-marker write returns `status:"partial"` with an
  exact `recovery.action`; it is never reported as ordinary success and no
  destructive rollback is attempted. A successful `space_delete` removes every
  allowlist reference after deleting the marker. References left by an older or
  interrupted deletion keep reuse blocked until an explicit `space_delete`
  retry confirms their cleanup. A compatible partial creation still requires
  admin inspection and explicit cleanup.
- Persisted admins and the bootstrap identity have global access and skip the
  allowlist auto-grant. Bootstrap remains an explicit provisioning exception.
- Error if the space already exists (`status: "already_exists"`)
- There is no `owner` and no `created_by` argument (#2810). The server records
  the creator once, as a reference:
  - the primary key of the signed-in account;
  - for an API credential, the account the credential belonged to at creation
    (a Claude Auto-connect credential included), or the agent itself for a
    standalone agent. Reassigning the credential or the agent later changes
    nothing.

  The durable record is the creation grant in the authority store. A copy
  goes into a local `creator` key of the new space's `_meta.json`, so backups
  and archives carry it. The historical `owner` key is written empty.
  - In local mode, the record is the declared caller's name, or nothing when
    none was declared.
  - The stored-token and bootstrap paths name no person and record nothing.

  Access still comes from grants; only a personal space has an owner, held in
  the authority store.

---

### `space_update` ✏️

Updates a space's **metadata** (`description`, `display_name`).
Omit `display_name` to keep it or pass an empty string to display the space ID.
Renaming never changes the identifier. **Rules stay immutable through this tool** — use `space_update_rules`
(manage) to change rules.

```python
@mcp.tool()
async def space_update(
    space_id: str,
    description: str = "",   # New description (empty = no change)
    display_name: str | None = None,
) -> dict:
```

> Implemented in (`space.py:146`,
> `check_write_permission`). → No tiered alias (cross-cutting).

`space_update` has no `owner` or `created_by` argument (#2810). Nothing
changes a space's creator after creation, and a typed MID ticket refuses a
`_meta.json` write that alters the `creator` or `owner` key.

---

### `space_update_rules` 🛠️ (manage)

Updates a space's `_rules.md` **in place**, without delete/recreate. Reserved for
operators (`manage`+). This is the explicit, intentional exception to the
"rules immutable after creation" default — see
[Rules immutability](#rules-immutability-clarification).

```python
@mcp.tool()
async def space_update_rules(
    space_id: str,
    rules: str               # New Markdown rules content (full replacement)
) -> dict:
```

**Use cases**: correcting rules, migrating to a new template version, adding
consolidation rules.

> Implemented in (`space.py:202`,
> `check_manage_permission`). → No tiered alias (cross-cutting).

---

### `space_auto_consolidation` 🛠️ (manage, hidden operator)

```python
async def space_auto_consolidation(space_id: str, threshold: int | Literal["default"], expected: dict | None = None) -> dict:
```

Set the per-space automatic consolidation admission threshold. A non-negative
integer overrides the instance's `AUTO_CONSOLIDATION_THRESHOLD` (default `50`),
`0` disables automatic admission, and `"default"` restores inheritance. This is
one count threshold, not a processing ceiling. Call-time space access and
manage permission are required before any storage access. On native spaces,
configuration requires a current Google/OIDC or local user session with
manage/read/write rights; it writes or removes the space's own setting
(`space_auto_consolidation`, schema step 7), which names no user. Native agent credentials
cannot change it. The deployment runs automatic consolidation under the
instance policy's maintenance identity (#3721): every space without its own
setting, shared or personal, inherits the instance threshold, with no consent
and no user right; each effect re-checks the policy, the tenant and the space.
Legacy-v3, auth-off local mode and shared/Mesh remain unsupported.
Optional `expected` binds the displayed source, effective threshold and space
incarnation; a stale edit is refused. The optional versioned
`<space>/_auto_consolidation.json` is outside bank/prompt and retained by normal
space backup/export; its incarnation-bound pending marker only inhibits
automatic admission. It is not protocol, deletion, rollback or recovery truth.

One process-owned producer checks every 30 seconds and reuses the existing
per-space queue/lock. Only eligible notes count (publication and SHORT receipt
deferrals remain retained). Admission requires an idle lane and observes
`CONSOLIDATION_COOLDOWN_SECONDS` using current terminal jobs and the persisted
last consolidation as a fallback after restart/history eviction. Before any
note-body read, check cooldown and a key-only inventory. Below threshold that
inventory is an upper bound (`pending_notes`), not a verified eligible count.
Only threshold candidates incur authorship/receipt body checks. There is no
run quota and no automatic-only limit on bank effects per batch (#3721); each
effect is admitted, journaled and audited one by one.
The effect allocation is sized from the actual
selected packet (`2*N + 14*B + 4`), rather than the former fixed 64-unit
allowance; the shipped 50-note default is eligible. Compaction sizes its own
allocation from the complete MID inventory, with separate full-snapshot byte
and object bounds. `automation_capacity` reports a run that did not fit those
bounds, never a claim of execution. At most four
automatic jobs are queued at a time; ready spaces take turns in rotation and
report `ready`/`waiting_for_lane` meanwhile.
See [maintenance](PORTAL_MAINTENANCE.md)
for plan-size and concurrent-activity boundaries. The worker
revalidates policy, route, note count and space incarnation before a verified
pending marker and any inference. The configured provider can incur costs.
Consolidation, post-success compaction and LONG indexing keep separate outcomes.
Jobs carry `trigger={kind:"note_threshold",threshold,source,eligible_notes}`.
An automatic job refused by the final recheck is failed/not_run with an explicit
not-started message and does not restart cooldown. A failure that consumed no
note releases the marker and is retried after one hour (`waiting`/`retry_delay`).
A partial run, an interruption or an unknown completion leaves automatic
admission paused across restart. Successful manual global consolidation with maintenance or
manual compaction may clear a valid marker; an empty manual consolidation and
policy edits do not. Manual queue requests retain their existing authorization. A proven capacity
refusal before provider/journal effects records `not_run` and can clear only its
own begin marker; other failures/uncertainty retain explicit recovery.
An unverified setting write returns `status:"unknown"`; refresh space info
before retrying. No automatic operator recovery or repeated-until-small loop.

---

### `space_list` 🔑

Lists all spaces accessible by the current token.

```python
@mcp.tool()
async def space_list(include_counts: bool = True,
                     limit: int | None = None, cursor: str | None = None,
                     query: str | None = None,
                     sort: Literal["name", "created_at", "last_consolidation", "short", "mid", "long"] | None = None,
                     order: Literal["asc", "desc"] | None = None,
                     include_long: bool = False, statuses: list[str] | None = None,
                     match_none: bool = False) -> dict:
```

`include_counts` defaults to `True`, preserving SHORT/MID count fields;
`False` omits those fields. Omitting pagination options keeps the complete
`{status, spaces, total}` response. Compatibility calls, paginated tools, CLI,
Portal lists and selectors use the same authorized operational catalog query.
No request performs a canonical object inventory or Graph count call.

| Option | Contract |
| --- | --- |
| `limit` | Integer 1–100, default 50; supplying a pagination option enables paging. |
| `cursor` | Opaque string, at most 2048 characters; empty starts a traversal. |
| `query` | At most 256 characters; case-insensitive substring of name or description. |
| `sort` | `name` (default), `created_at`, `last_consolidation`, `short`, `mid`, `long`. |
| `order` | `asc` (default) or `desc`. |
| `statuses` | OR over `running`, `queued`, `failed`, `partial`, `completed`, `no_recent_history`, `unavailable`; omitted or `[]` means all. |
| `match_none` | Explicitly return no matches, including contradictory repeated `is` conditions. |
| `include_long` | Add display-only LONG counts; requires a pagination option. |

The owner filter, the `owner` sort and `owner_options` are removed in 1.7.0
(#2810); `sort: "owner"` is a validation error. A common space row carries
`created_by`, as in `space_info`, or `null` when the row's metadata is
unknown. It is output only: never searched, sorted or filtered. A personal space row seen by its owner's browser session keeps
`owner`, the owner's name read from the authority store.

Every ordering uses `ordering_version=2` and one non-sliding 60-second
snapshot (`snapshot_max_age_seconds=60`). Signed cursors bind caller, authority,
readable scope, search, statuses, match-none, sort and direction; page
size and optional display fields may change. Restart, expiry, eviction,
scoped lifecycle/metadata revision or authority change returns `cursor_invalid`; continuations
never rebuild silently or recheck the complete object inventory. Existing
version-1 live-keyset cursors are invalid after upgrading/restarting.

Current ingress authentication and AUTH17 root observation remain mandatory.
The query independently evaluates current policy and local sealed-space
visibility, and rechecks authority/lifecycle after awaits before publishing
rows, totals, facets or a cursor. Catalog presence never authorizes access.
Private native consolidation lanes retain their existing own-agent redaction;
hidden terminal outcomes classify as unavailable. Queue observations come
from the existing process-local summary, with no historical recovery.

Rows include `consolidation_status`, the permitted `consolidation` lane,
`catalog_freshness` and `observed_at`. Retained space metadata includes
`last_consolidation`, `consolidation_count`, and `total_notes_processed`;
unverifiable metadata may be null, rather than a fabricated zero. `total` counts all authorized matches
before slicing. `status_options` counts the query universe before statuses. These option counts are API data; the
Portal deliberately does not display per-option counters. Repeated `is`
conditions intersect; incomplete conditions do not filter. #1478's additional
operators remain undelivered and are not exposed.

Metadata sorts normalize dates to UTC (naive dates mean UTC). Missing/invalid
values sort last in both directions; ties use `space_id` in the requested
direction. Non-string legacy text is empty only for derived keys. Numeric
sorts distinguish known zero from unknown. LONG has `state`, `documents`,
`reason`, `freshness` and `observed_at` (`as_of` is retained as an alias).
Known fresh readings sort numerically; stale/unknown/unavailable/not-connected
readings sort last, never as zero. Stale retained values keep their source
time and are marked unknown for ordering. Graph/analytics/catalog remain
non-authoritative for protocol and authorization.

The background Core catalog and OP3 observers are shared across viewers and
work independently of Analytics. Missing initial inventory coverage or an
unhealthy/generation-invalid catalog returns `listing_unavailable`, never a
success-shaped empty rebuild. A known but unverifiable row remains discoverable
with `catalog_freshness: "unknown"`, retained safe metadata or null metadata,
and null SHORT/MID/LONG observations. Unknown rows keep
independently permitted process-local consolidation status. A validated
lifecycle notice without an inventory record is an ID-only provisional row
with `catalog_presence: "unverified"`; it does not affirm existence or protocol
state. Confirmed absence removes it and invalidates its snapshot.
Ordinary memory writes retain listing metadata
and current permitted queue status; stale SHORT/MID observations are unknown.
They neither block other viewers nor invalidate frozen cursors. Scoped metadata
or lifecycle changes still fence a snapshot. The browser keeps usable rows on
a failed refresh of the same criteria; changing criteria clears old results.
Session/scope changes invalidate client state.
No backend-specific UI or fast/full mode exists: S3 and SQLite share this path.

Bounds: a ten-second deadline includes collection-slot waiting; two collectors
per service; 10,000 matched rows; 16 MiB retained payload; at most 16 snapshots
and four per caller, oldest-first eviction. Apply authorization and predicates
before matched-row limits. Single-page results consume no snapshot slot.
Capacity returns `listing_capacity_exceeded`; timeout returns `listing_timeout`;
invalid options return `invalid_argument`. Failed/cancelled builds are not cached.
Detailed space/job/history/content tools retain their existing semantics.

---

### `space_info` 🔑

Detailed information about a space.

The response includes `created_by` with its provenance (#2810).

```json
{"source": "recorded" | "legacy_owner" | "restored" | "default",
 "kind": "user" | "agent" | "local" | "system" | null,
 "id": "<primary key>" | null,
 "name": "<current name>" | null}
```

| `source` | Meaning |
| --- | --- |
| `recorded` | The space's creation grant names an account (`user`) or a standalone agent (`agent`), with its current name. In local mode the kind is `local`, with the declared name and no ID. For an account without a display name, `name` is derived at read time from the part of its e-mail address before the `@`, which every reader of the space therefore sees; it is `null` when nothing usable remains, and it is never an e-mail address. |
| `legacy_owner` | No creation record. `name` is the free-form owner label of the space's `_meta.json`, as written, for example by 1.6. It is unattested and may be an e-mail address or a team name. |
| `restored` | The space was restored from a backup or imported from a complete archive. The importing operator is never the creator. `kind`, `id` and `name` are set only when the archive carries a creator reference to an account or agent of this deployment's tenant. |
| `default` | No creator evidence or historical label. In authenticated mode, display the sole active human operator in the same tenant if identifiable. Otherwise the kind is `system`, the name is `System`, and the ID is null. Default attribution does not attest creation or grant access. |

Hivemind provisions personal spaces for their users. A personal space returns
`source: recorded`, `kind: system`, `id: null` and `name: System`. Its owner's
browser session also gets `owner` from the authority store.

The successful response includes `total_notes_processed`, the cumulative
number of notes processed by consolidation. It defaults to zero for older
space metadata without this counter.

Includes `automatic_consolidation`: effective `threshold`, `source` (`instance`
or `space`), `state`, closed `reason`, optional `pending_job` and `last_check`
(`checked_at`, admission outcome, `pending_notes` for a cheap inventory, or an
exact eligible count when measured), and `override` (the space's own value, or
`null` when it inherits). `state` is `disabled` (`disabled_by_space` or
`disabled_by_instance`, with `threshold` 0), `waiting`, `ready` (`note_threshold`
when queued, `waiting_for_lane`), `running` or `blocked`. Native status also
exposes a bounded durable `last_result`
(job ID, status, note count, finish time, maintenance status, optional closed
`failure_reason`: `automation_capacity` or `retry_scheduled`) after an automatic
result can be committed. This display projection never replaces journal/ACK
recovery truth. Optional numeric `capacity` reports the planned effect units. A cached closed refusal stays visible. A status
read never submits work. Missing eligibility evidence is not a zero count.

```python
@mcp.tool()
async def space_info(space_id: str) -> dict:
```

The successful response additionally includes an additive `hive_status_label`
field: the unified-space product label from `HIVE_STATUS_LABELS`
(`not_a_space` / `local_only` / `hivemind_healthy` / `hivemind_blocked` /
`unsafe` / `resync_required`). This 6-value space is **distinct** from the
4-value `hive_status` key of `hive_status()`; see ADR-0008. Fail-closed:
on corrupted coordination state the field is `"unsafe"` (never `local_only` /
`not_a_space`) and the call does not raise.

The successful response also includes an additive `agents` block (#2159), the
agents that wrote in the space:

```text
agents: { status: ok|partial|unavailable, as_of, history_from, total, truncated, next_cursor,
          notes_pending, users_count,
          agents: [{ name, agent_id? | local_actor_id?, last_note_at, notes_total,
                     notes_pending, owned_by_viewer? | owner_display_name? }],
          queue: [{ job_id, notes_waiting }] }
```

- Sources: the flat SHORT notes (author and time read once per immutable note
  key and kept per space while the key is listed, at most 5,000 new notes per
  call, so a larger backlog completes over a few calls; concurrent calls for
  one space wait for its scan in progress; a space with more than 50,000 notes
  is not scanned), the agents the server has already written to or read in
  that SHORT (#2243: kept in process memory once their notes have left SHORT,
  for this incarnation of the space only, its `created_at` and catalog
  incarnation: an effective delete, restore or import forgets them, a read
  that spans one takes none, a no-op lifecycle attempt forgets nothing, and a
  note older than the space's `created_at` never counts for it; at most 10,000
  agents across spaces; lost on restart,
  nothing read or written for it), and the hourly analytics
  admissions of the space's verified generation since `history_from` (the
  start of the retention window, or the later start of SHORT collection;
  cached 15 s). The admissions are decoded in a worker thread, never on the
  event loop. An agent is therefore still listed after a consolidation took
  all its notes, even before any `space_info` read, with its exact newest
  `last_note_at` (an older note still waiting never hides a newer one) and
  only its waiting notes in `notes_pending`.
- `notes_total` counts the notes in that history and is never below
  `notes_pending`. It is `null` (`status: partial`) unless that history is
  complete: SHORT collected without gap, dropped record or unverified
  generation, and every hour's notes attributed. Buffered records are
  counted, as in the activity summary. `last_note_at` is exact to the
  millisecond for waiting notes and the last two hours, and to the hour for
  older history. `notes_pending` is `null` when the SHORT scan is incomplete.
  At most 100 agents are listed per page, most recent first; `total` gives the
  full count. When `truncated` is true, pass `next_cursor` as the `agents_cursor`
  argument of `space_info` to read the next page, until `truncated` is false
  (`next_cursor` is then empty). The first page fixes the order of the whole read
  for a few minutes: an agent that writes between two pages is neither skipped nor
  repeated, and one that appeared since waits for the next read. The cursor is
  opaque and short; one this server did not issue, issued for another space, or
  whose order has expired is refused with `status: "error"`,
  `code: "invalid_cursor"` (read the first page again). The order belongs to one
  space lifecycle and incarnation: after a delete, restore or import of the space
  the cursor is refused the same way, and a first page read across one answers
  `status: "partial"` with no `next_cursor` (read it again).
- `queue` gives, for each queued consolidation of the lane, the SHORT notes
  in its scope (agent id, local actor id, or label; every note for all
  agents), counted on the server whatever the caller loaded. `notes_waiting`
  is `null` when the exact count is not known: a running consolidation whose
  scope overlaps, or a running garbage collection, has captured notes the
  reader cannot see, and a publication or receipt note in the scope may be
  deferred by the consolidator.
- Person: a browser session gets `owned_by_viewer: true` on its own agents;
  a current browser operator also gets `owner_display_name` for other owned
  agents whose owner is a current member, the rule of `selected_agent` on the
  consolidation lanes. Credentials (MCP) and local mode never get a person.
  `users_count` (distinct people shown) is given only to a current browser
  operator; it is `null` otherwise.
- Any failure leaves the rest of the response intact with
  `agents.status: "unavailable"`.

---

### `space_rules` 🔑

Reads the space rules. Rules are immutable on the normal path; an operator can
rewrite them via `space_update_rules` (manage) — see
[Rules immutability](#rules-immutability-clarification).

```python
@mcp.tool()
async def space_rules(space_id: str) -> dict:
```

---

### `space_summary` 🔑

Complete space synthesis (rules + bank + live stats). Useful for an agent to load all context at once on startup.

```python
@mcp.tool()
async def space_summary(space_id: str, synthesis_only: bool = False) -> dict:
```

With `synthesis_only=True` (#1514), returns only
`{status:"ok", space_id, synthesis_only:true, synthesis:<text|null>}`. Reads
only `_synthesis.md` with an exact 64 KiB byte budget after space access and
existence checks. Missing synthesis is null; oversized, unreadable or invalid
UTF-8 content is `status:"unavailable"` without synthesis text. No rules,
bank enumeration or unbounded fallback is performed. This projection alone
is admitted for read-tier Portal sessions; the legacy default stays intact.

For the default full-bootstrap response:
A space with verified metadata also carries `created_by`, as in `space_info` (#2810).
The successful response additionally includes an additive `hive_status_label`
field: the unified-space product label from `HIVE_STATUS_LABELS`
(`not_a_space` / `local_only` / `hivemind_healthy` / `hivemind_blocked` /
`unsafe` / `resync_required`), a 6-value space **distinct** from the 4-value
`hive_status` key of `hive_status()`; see ADR-0008. Fail-closed: on
corrupted coordination state the field is `"unsafe"` and the call does not
raise. `graph_memory.token` is never emitted by this surface.

---

### `space_export` 🔑

Exports a complete space as a tar.gz archive (returns base64).

```python
@mcp.tool()
async def space_export(space_id: str) -> dict:
```

The successful response additionally includes an additive `hive_status_label`
field: the unified-space product label from `HIVE_STATUS_LABELS`
(`not_a_space` / `local_only` / `hivemind_healthy` / `hivemind_blocked` /
`unsafe` / `resync_required`), a 6-value space **distinct** from the 4-value
`hive_status` key of `hive_status()`; see ADR-0008. Fail-closed: on
corrupted coordination state the field is `"unsafe"` and the call does not
raise. The `_meta.json` inside the archive remains masked via
`mask_meta_secrets` (the raw `graph_memory.token` is never exposed).

---

### `space_delete` 🛠️ (manage) — destructive

Deletes a space and all its data (irreversible). `destructiveHint=True`. Requires
`confirm=True`; gated by `check_manage_permission()`.

For stored-token calls, deletion revalidates the exact persisted caller under
the token lock; bootstrap administration has no persisted caller. It removes
the space prefix, then removes the `space_id` from every token allowlist,
including revoked and expired entries. The same zero-reference rule still
applies to a compatible incomplete creation: the creating actor's own grant is
not a retry exception and creation never treats grant cleanup as rollback.

```python
@mcp.tool()
async def space_delete(
    space_id: str,
    confirm: bool = False,                 # Must be True to confirm
    unsafe_recovery: bool = False,         # Shared/unsafe Hivemind recovery; never bypasses corrupt-state refusal
    recover_access_grants: bool = False,   # Grants-only recovery for a known already-deleted space
) -> dict:
```

`unsafe_recovery` is an advanced MCP-only recovery path. The normal console
does not send it. Without it, shared/unsafe Hivemind spaces are refused; even
with it, unclassifiable/corrupt coordination state remains fail-closed.
`recover_access_grants` is independent and defaults false. It is consulted only
after the marker and complete prefix are confirmed absent; set it only when
resuming a known older or interrupted deletion, because it explicitly removes
otherwise valid future-space pre-grants.

The service holds the fixed lifecycle→token lock order, snapshots the prefix,
deletes and reprobes each payload key, re-lists, then deletes/reprobes
`_meta.json` **last**. It rewrites `tokens.json` only after the marker is
confirmed absent. Success is count-honest; any registry rewrite requires a
fresh validated token read proving zero references. If the validated store
already contains no matching scope, no registry write or redundant confirming
read is performed:

```json
{
  "status": "deleted",
  "space_id": "project-alpha",
  "files_total": 12,
  "files_deleted": 12,
  "access_grants_removed": 4
}
```

Any unconfirmed payload/marker delete or token cleanup is **not** success.
Payload/marker failure leaves `tokens.json` unchanged. A token cleanup failure
uses the same typed recovery shape; `failed_keys` contains
`_system/tokens.json`, `marker_preserved` is `false`, and
`access_grants_pending` is a count or `null` when confirmation is unreadable:

```json
{
  "status": "partial",
  "space_id": "project-alpha",
  "recovery_required": true,
  "message": "<server message>",
  "files_total": 12,
  "files_deleted": 12,
  "failed_keys": ["_system/tokens.json"],
  "marker_preserved": false,
  "access_grants_pending": null,
  "recovery": {
    "retry_safe": null,
    "action": "<exact operator action>"
  }
}
```

`marker_preserved` can be `true`, `false`, or `null` when its state cannot be
read. A marker-absent residual prefix is returned as `partial` and is never
cleaned automatically. An empty prefix with surviving grants is `not_found` and
leaves the registry byte-identical by default because the same state can be an
intentional future pre-grant. For a known older or interrupted deletion,
repeating the request with `recover_access_grants=True` completes only grant
cleanup and returns:

```json
{
  "status": "grants_cleaned",
  "space_id": "project-alpha",
  "files_total": 0,
  "files_deleted": 0,
  "access_grants_removed": 4,
  "recovered": true
}
```

Clients must render the counts, failed keys, marker state, optional grant count,
and recovery action; they must not toast/navigate as deletion success or blindly
retry. `recovery.retry_safe: true` means only that the exact server-provided
`recovery.action` is safe to follow manually. Grant-cleanup partials name
`recover_access_grants=True`; payload/marker partials name a plain retry.
Clients must never infer or add the flag automatically.
Cleanup converges to zero references but is not caller-idempotent: after its
own scope is removed, a manager retry is denied. A persisted global admin or
bootstrap identity can inspect the resulting `not_found` state. The same
caller-authority caveat applies to a successful ordinary deletion.

Successful deletion also removes the target scope required by non-admin
`backup_restore` callers. Backup restoration copies space objects only and
never restores token allowlists. A global/bootstrap administrator must perform
the restore. A persisted global admin then calls `space_invite_token` for each
intended non-admin token. Bootstrap has no persisted actor hash and instead
uses `admin_update_token` or `admin_bulk_update_tokens` with `space_ids_add`.
Never delete/recreate the restored space to repair access, because that
destroys the restored data.

**Operational precondition:** quiesce every same-space short, mid,
long/graph, backup/GC, and Hivemind mutation/background job before calling
`space_delete`, and keep it quiescent through recovery. The lifecycle lock
serializes create/delete/invite only. Without quiescence, a late writer can
leave orphan data or republish `_meta.json` after the final probe; marker-last
does not claim a universal or distributed deletion barrier.

> The historical matrix listed this as 👑 admin; the code
> actually calls `check_manage_permission()` (`manage` or `admin`). Documented as
> `manage` here; The original spec recorded `admin` as its conservative minimum.
> → No tiered alias (cross-cutting).

---

### `space_invite_token` 🛠️ (manage)

Adds exactly one authorized space to one active non-admin token. This is an MCP
allowlist grant, **not** Project Mesh peer enrollment or membership.

```python
@mcp.tool()
async def space_invite_token(
    space_id: str,
    token_hash: str          # Exact `sha256:` + 64 lowercase hex characters
) -> dict:
```

The caller must have `manage` (or inherited `admin`) and access to `space_id`.
The persisted caller is revalidated while `LockManager.tokens` is held. The
target hash must be the exact canonical `sha256:` form; bare/uppercase digests
and prefixes are forbidden. The target must be active,
unexpired, non-admin, and not the reserved `internal-long` token. Malformed,
missing, revoked, expired, admin, and internal targets all return the same
generic error and disclose no target metadata. The operation is add-only and
idempotent:

```json
{"status": "ok", "space_id": "project-alpha", "added": true}
```

`added` is `false` when the target already had access. The response never
includes the target name, permissions, email, or hash. → No tiered alias
(cross-cutting).

If a registry PUT fails and its durable outcome cannot be re-read, the tool
returns `status:"partial"`, `recovery_required:true`, and an operator message.
That is not success and must not be auto-retried: an admin first verifies the
known exact target hash. A failed save that can be confirmed absent returns an
error; neither path invalidates caches or emits a success audit prematurely.

---

### `space_activity_summary` 🔑 (read, hidden operator) — #697, ADR-0032

Permission-scoped summary of the derived analytics history (1.7.0 Portal
analytics contract §7.2). Read-only,
callable by exact name and through `/api/tool` (read-only Portal allowlist),
not advertised in agent-core discovery.

```python
@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def space_activity_summary(window: str = "7d", space_ids: str = "",
                                 families: str = "", outcomes: str = "",
                                 rank_by: str = "operations", compare: bool = True) -> dict:
```

- `window`: `1h` (one-minute UTC buckets, #2158; summary only), `24h` (hourly UTC
  buckets), `7d` or `30d` (daily UTC buckets);
  `space_ids`: at most 100 ids, empty = every accessible space; `families`
  and `outcomes`: comma-separated closed sets; unknown values return
  `{"status":"error","code":"invalid_argument"}`.
- Requires a token holding `read` (or higher); filtering by the caller's
  authorized spaces precedes every aggregation. Unauthorized, nonexistent or
  reserved requested ids are returned together in `scope.denied_spaces`.
- Returns `status` (`ok`, `partial`, `disabled`, `unavailable` + `reason`),
  `as_of`, `window`, `filters`, `scope`, `coverage` (ratio, gaps, per-family
  collection, `history_unverified`, drop and pending counts), `kpis`,
  `families`, `series`, `ranking`, `heatmap`, `distributions`, `compaction`,
  `long`, `backlog`, `home_activity`, `document_indexing`, `consolidation_activity`, `errors`, `truncated_sections` (and `agent_activity` for `window:"1h"`). Only callers with the
  global admin bypass also receive `service` and `long.destinations`; others,
  including fenced legacy AUTH17 v3 admins, receive
  `restricted_sections:["service","long.destinations"]` and gaps without cause.
- A family without collection in the window is `null` with
  `reason:"not_collected"`, never zero. Results are cached ≤ 15 s per
  audience, authorized generations and filters. The whole response stays
  ≤ 64 KiB: lists are bounded and trimmed (`truncated_sections`, omission
  counts) and, as a last resort, the largest section becomes `null` with
  `code:"response_too_large"` in `errors`. `coverage.history_unverified`
  lists at most 100 ids with `history_unverified_count`; should the bounded
  metadata still not fit, the tool returns
  `{"status":"error","code":"response_too_large"}`.
- `home_activity` (#1455) supplies three observed-admission totals, an hourly/daily
  histogram, top-five identified agents plus an exact remainder and explicit
  unknown authors, a top-25 note heatmap plus remainder series, and all seven
  canonical note categories. It shares the enclosing scope/window and reports
  SHORT-specific per-bucket coverage and limits. Any contributing space/hour
  agent overflow withholds the entire agent ranking/remainder; missing history
  is never rebuilt from labels or lifetime counts. An agent's `display_name`
  (`agents.rows` and `agent_activity.agents`) is its current name for a caller who
  may see it — a browser member of the agent's tenant, or the agent's own
  credential — and otherwise the label stored with its notes (#3382). See Portal
  analytics contract §7.2.1. No new read grant or local-mode capability is added.
- `document_indexing` (#1511) supplies successful indexing-event counts per
  enclosing UTC bucket, deduplicated by destination/job after current rights
  and generation filtering, with explicit partial/null source coverage. See
  Portal analytics contract §7.2.0 for units, provenance and MID archive limits.
- `consolidation_activity` (#1459) gives bounded per-bucket processed-note and
  measured-token sums with reporter counts, from the same scoped terminal
  operations as the family totals. Missing reports are null; coverage and
  response fitting remain explicit. See Portal analytics contract §7.2.0a.

- `window:"1h"` (#2158) gives the last hour in 60 one-minute buckets, the last being
  the current minute; the writer's unflushed buffer is overlaid and the result is
  cached 15 s. A minute during which a family was not collected is `null` in
  `series`, never zero. `agent_activity` adds the notes per minute of at most 32
  identified agents (busiest first), with `omitted_agents` and `unidentified_notes`.
  `work_usage` (#2170) adds, per minute, the model tokens of the spaces' own work
  (consolidation, compaction, hourly summaries, document answers) and the MID files
  written; `not_counted: ["document_indexing"]`. A minute that is not fully known is
  `null`, never zero, its tokens are `null` when one of its model calls reported
  no usage, and its files are `null` when a write in it may have persisted unseen. A server without it omits the section.
  `memory_reads` (#2171) adds, per minute, the successful agent reads of each tier:
  `short` (`short_read`, `short_search`), `mid` (`mid_read`, `mid_read_all`,
  `mid_list`, `space_summary`) and `long` (`long_query`), aliases included, with
  their sum in `reads`; `not_counted: ["portal"]`: calls through the Portal tool
  proxy and browser sessions are views, not reads. Refused or failed calls and every
  other tool (`space_rules` included) are not reads. A minute that is not fully known
  is `null`, never zero; a server without it omits the section or answers
  `collected: false`. `space_activity_operations` does
  not accept `1h`. See Portal analytics contract §7.2.2.

### `space_activity_operations` 🔑 (read, hidden operator) — #697, ADR-0032

Paginated operation detail (contract §7.3), newest first.

```python
@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def space_activity_operations(window: str = "", from_time: str = "", to_time: str = "",
                                    space_ids: str = "", families: str = "", outcomes: str = "",
                                    origin: str = "", min_duration_s: float | None = None,
                                    max_duration_s: float | None = None, limit: int = 50,
                                    cursor: str = "") -> dict:
```

- `window` or `from_time`/`to_time` (ISO 8601 UTC, at most 31 days); empty
  means `7d`. `limit` 1–100. Order: `sort_at` (finished time, or latest
  recorded time while active) descending, then space, family and operation id.
- `next_cursor` is opaque and HMAC-protected; it binds the first page's
  `as_of`, the filters (not the page size), the audience and the authorized
  spaces' generations. Reusing it otherwise returns `code:"cursor_invalid"`;
  cursors expire after one hour and do not survive a server restart.
- Rows: `family`, `op_id`, `parent_op_id`, `space_id`, `origin`, `channel`,
  `requested_by`, `state`, `error`, `reason`, `queued_at`, `started_at`,
  `finished_at`, `duration_s`, `wait_s`, `attempts`, `measures`. The response
  repeats `as_of`, `filters`, `scope` and `coverage`; the whole response
  stays ≤ 64 KiB (rows are dropped from the end and `next_cursor` resumes
  after the last row kept).

### `space_hourly_summaries` 🔑 (read, hidden operator) — #1457

Newest completed-hour summaries of the accessible spaces (HOUR #1456 derived
data). Contract: [`HOURLY_SUMMARIES.md`](HOURLY_SUMMARIES.md#public-read-feed-1457).

```python
@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def space_hourly_summaries(space_ids: str = "", limit: int = 10, days: int = 2) -> dict:
```

- `space_ids` ≤ 100 (empty: every readable space, first 100 by id, the rest
  counted in `coverage.spaces_omitted`); `limit` 1–10; `days` 1–7.
- An entry is selected only when the caller can read **every** source now;
  newest hour first, ties by space id. Title, sentences and contributors only
  for `status: "ok"`. No cursor, no cache, no inference, no write.

### `space_hourly_sources` 🔑 (read, hidden operator) — #1457

```python
@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def space_hourly_sources(space_id: str, hour: str, entry: str, sources: str) -> dict:
```

- `hour` is the listed `interval.from`, `entry` its `ref` (another served
  revision answers `unavailable/entry_changed`); `sources` ≤ 4 indexes. Same checks as
  the list, then per source its availability and, only for a live (digest
  equal) or still-retained consolidated note, its original text (≤ 16,384
  characters, `truncated`). Unknown, forbidden or inadmissible: `not_found`.

---

## 3. Token — Bounded Delegation

### `token_create` 🛠️ (manage)

Creates a new non-admin token with no initial space access.

```python
@mcp.tool()
async def token_create(
    name: str,
    permissions: str,        # read | read,write | read,write,manage
    expires_in_days: int = 0,
    email: str = ""
) -> dict:
```

The persisted caller is revalidated as active, unexpired `manage`+ while the
token-store lock is held. Bootstrap cannot call this tool; bootstrap creates
the first admin through `admin_create_token`. The tool rejects any admin
permission, the reserved name `internal-long`, and an `expires_in_days` that is
not a non-boolean integer `>= 0` or cannot be represented as a datetime, before
generating a secret. `0` alone means no expiration.
It has no `space_ids` or wildcard input: every token starts with
`space_ids: []` and must later be invited one space at a time.

Success returns the plaintext bearer token and full SHA-256 hash exactly once:

```json
{
  "status": "created",
  "name": "reviewer",
  "token": "lm_...",
  "token_hash": "sha256:...",
  "permissions": ["read", "write"],
  "space_ids": [],
  "expires_at": null,
  "warning": "Save this token now; it will not be shown again.",
  "warning_no_access": "This token has no space access until invited."
}
```

Manager delegation is intentionally transitive. A manager may create another
manager, which also receives the global ability to create new spaces. The
allowlist bounds invitation into existing spaces, not `space_create`: a manager
may create a new space, receive its auto-grant, and then invite others to it.
→ No tiered alias (cross-cutting).

If persistence becomes ambiguous after the secret is generated, the never-
orphan response is `status:"partial"`, `recovery_required:true`, plus that
plaintext `token`, its full `token_hash`, and a recovery `message`. Callers must
retain both values, must not assume the credential is active or absent, and
must have an admin inspect the exact hash before any retry. A confirmed absent
write returns an error and no credential is left active.

---

## 4. Live — Real-time Notes (`short` tier)

### `short_note_once` and `short_note_receipt` (native managed profile)

> **Not part of Hivemind 1.7.0** (#2500, decided 2026-11-14 and 2026-11-15).
> Neither tool is registered on the 1.7 line, and startup refuses to serve if
> either name is registered. No discovery profile (managed native, legacy,
> operator, local-declared) and no console capability data list them, a call
> by exact name over MCP is an unknown tool (`isError`, `Unknown tool: <name>`),
> the console proxy answers `Unknown tool: <name>`, and
> `system_about.capabilities.short_write_receipts` is
> `{"version": 1, "available": false}` for every caller. `short_note` is the
> SHORT write tool of this line. Notes written with a receipt by earlier
> builds stay ordinary SHORT notes and are still consolidated and collected.
> EPIC #2499 decides whether 1.8 offers them again. The contract below
> describes the tools on a line that offers them.

```python
async def short_note_once(space_id: str, event_id: str, category: str,
                          content: str, tags: str = "") -> dict: ...
async def short_note_receipt(space_id: str, event_id: str) -> dict: ...
```

These are independent canonical tools with no `live_*` alias. Admission/retry is
a mutation with `idempotentHint=True` for the same bound event and exact payload;
lookup is read-only and idempotent. Existing `short_note`/`live_note` remain
non-idempotent and retain their signatures and outcomes. New tools are advertised
only to currently valid native managed callers on the qualified runtime.

Every successful response has `version: 1`, `status: "ok"`, `outcome`, `event_id`,
`server_time`, `request_sha256` and `binding`:

| Binding field | Server-derived meaning |
| --- | --- |
| `deployment_id`, `instance_id` | Installation/deployment and serving instance |
| `space_id`, `incarnation_sha256` | Requested space and its current incarnation |
| `agent_id`, `association_revision` | Immutable originator and originating association |

`request_sha256` is the canonical semantic request digest; it is `null` when no
admission is known (or corrupt evidence prevents its use). `committed` additionally
requires `note_id`, `committed_at`, and `retention_until`. `rejected` additionally
requires `retention_until`. UTC timestamps have six fractional digits and end in
`Z`. No body, credential, auth proof, ETag or storage key is returned.

The digest is SHA-256 of UTF-8 JSON for the closed object
`{version:1, operation:"short_note_once/v1", space_id, event_id, category, content, tags}`,
with sorted keys, compact `,`/`:` separators and unescaped valid Unicode. `tags`
is an ordered array after splitting the input on commas, trimming each entry
and dropping empty entries. Content whitespace is preserved exactly. A caller
does not supply ownership or the digest to the server.

The outcomes are `committed`, `pending`, `not_admitted`, `rejected`, `expired`,
and `recovery_required`; their exact meanings, limits and safe client actions are
specified in [the receipt guide](AUTH17_SHORT_EVENT_RECEIPTS.md#mcp-current-rights-and-diagnostics).
Only `committed` proves a note commit. Read lookup performs no admission, effect,
repair, settlement, LLM invocation or polling. Unavailable storage never becomes
absence. Clients compare the binding and digest before accepting a response.

Errors are `version: 1`, `status: "error"`, with an allowlisted `code`, optional
fixed `reason` and optional `server_time`: `unsupported`, `unauthorized`,
`event_conflict`, `event_time_invalid`, `capacity_exceeded`, `receipt_unavailable`,
`scope_changed`, `invalid_request`. Malformed MCP arguments (including unknown
fields) are JSON-RPC `-32602` with fixed message `invalid_request`; the direct tool
proxy uses the same versioned `invalid_request` error envelope. No input is echoed.
An incomplete, mismatched or unserializable internal response becomes
`receipt_unavailable`, never proof of success or non-submission.

> → All three `live_*` tools have a `short_*` alias registered (live); the
> `short_note` category set and Token=Agent contract are preserved verbatim.

### `live_note` ✏️ — → alias (live): `short_note`

Writes a note to the space. This is the primary tool used by agents during their work.

```python
@mcp.tool()
async def live_note(
    space_id: str,
    category: str,          # observation | decision | todo | insight | question | progress | issue
    content: str,           # Note content (free text)
    tags: str = ""          # Comma-separated tags (optional)
) -> dict:
```

> **v0.8.1**: The `agent` parameter was removed. The agent identity is always
> the authentication token's `client_name` (Token = Agent).

**Behavior**:
- Generates a unique filename: `{timestamp}_{agent}_{category}_{uuid8}.md`
- Creates the file with YAML front-matter + content
- Trims comma-separated tags, skips empty entries, and preserves order.
- Accepts up to 64 non-empty tags of 256 characters each and an encoded note
  of at most 1 MiB including the front-matter. Invalid input is refused before
  the note is written.
  The number of notes waiting for consolidation never refuses a write
  (#3744); only a note above 1 MiB is refused with `short_capacity`.
- No conflict possible (append-only, unique name)
- No lock needed
- The agent is always the token's `client_name` (Token = Agent, v0.8.1)

**Standard categories**:

| Category      | Usage                            | Examples                                |
| ------------- | -------------------------------- | --------------------------------------- |
| `observation` | Factual finding                  | "The build passes", "API returns 200"   |
| `decision`    | Technical/organizational choice  | "Going with S3 instead of SQLite"       |
| `todo`        | Task to do                       | "Implement the backup module"           |
| `insight`     | Analysis, discovered pattern     | "Pattern X is relevant here"            |
| `question`    | Open question                    | "Should we support CSV format?"         |
| `progress`    | Advancement                      | "Auth module: 80% complete"             |
| `issue`       | Problem, bug                     | "LLM timeout exceeds 60s"              |

---

### `live_read` 🔑 — → alias (live): `short_read`

Reads recent live notes, newest first, one page at a time. A page holds at most
500 notes (`limit`, default 50). When more notes match, `has_more` is true and
`next_cursor` is an opaque token: pass it back as `cursor` to read the next older
page, until `has_more` is false (`next_cursor` is then empty). Every note is
reachable this way; only the notes of the page are read (a whole creation second is
read before a page is cut: the order is the creation second of the filename, then
the note's timestamp, then the key, newest first, which for every note the
product wrote is the order of a read of every note). A call without `cursor`
answers its first page as before. A cursor this server did not issue is refused
with `status: "error"`, `code: "invalid_cursor"`. New notes written between two
pages are newer than the cursor, so none is skipped or repeated.

```python
@mcp.tool()
async def live_read(
    space_id: str,
    limit: int = 50,         # Max notes per page (default 50, at most 500)
    category: str = "",      # Filter by category (optional)
    agent: str = "",         # Filter by agent (optional)
    since: str = "",         # ISO datetime: notes after this date (optional)
    cursor: str = ""         # next_cursor of the previous page (optional)
) -> dict:
```

---

### `live_search` 🔑 — → alias (live): `short_search`

Text search in live notes (case-insensitive), newest first, paged like
`live_read`: `has_more` and `next_cursor`, then `cursor` for the next older page
of matches (a positive `limit` is honored as requested, default 20; unlike
`live_read`, search does not cap a page at 500). A search reads notes from the newest down only
as far as the page needs.

```python
@mcp.tool()
async def live_search(
    space_id: str,
    query: str,              # Text to search for
    limit: int = 20,         # Max matches per page (positive, honored as given)
    cursor: str = ""         # next_cursor of the previous page (optional)
) -> dict:
```

---

## 5. Bank — Consolidated Memory Bank (`mid` tier)

> → `bank_*` splits into a **public CRUD/flow** surface with `mid_*` aliases now
> registered (live): `bank_read`→`mid_read`, `bank_read_all`→`mid_read_all`,
> `bank_list`→`mid_list`, `bank_write`→`mid_write`, `bank_consolidate`→
> `mid_consolidate`, `bank_delete`→`mid_delete`. The **internal supervision/ops**
> surface keeps historical names only: `bank_consolidation_status`,
> `bank_consolidation_queues`, `bank_stale_spaces`, `bank_repair`, `bank_compact`.
> 6 aliased, 5 historical-only. Aliases inherit permission + destructive gate verbatim.

### `bank_read` 🔑 — → alias (live): `mid_read`

Reads a specific bank file. A successful response includes `content`, `size`
and, when supplied by storage, ISO 8601 `last_modified` from the same object
read. Callers should treat an absent timestamp as unknown.

```python
@mcp.tool()
async def bank_read(
    space_id: str,
    filename: str            # Filename (e.g.: "activeContext.md")
) -> dict:
```

---

### `bank_read_all` 🔑 — → alias (live): `mid_read_all`

Reads the entire memory bank in a single request. This is the tool an agent calls at startup to load all its memory context.

```python
@mcp.tool()
async def bank_read_all(space_id: str) -> dict:
```

---

### `bank_list` 🔑 — → alias (live): `mid_list`

Lists bank files (without their content).

```python
@mcp.tool()
async def bank_list(space_id: str) -> dict:
```

---

### `bank_consolidate` ✏️/👑 — → alias (live): `mid_consolidate`

Enqueues LLM consolidation: returns immediately with a job acknowledgement. The background worker reads live notes, rules, and the current bank when the job actually runs, then uses the LLM to produce updated bank files.

Caller contract: call `bank_consolidate` once at session end, then return to the user. Do not wait for completion and do not watch/poll automatically unless the user explicitly asks for a status check.

```python
@mcp.tool()
async def bank_consolidate(
    space_id: str,
    agent: str | None = None  # Omitted/null = caller; explicit "" = all
) -> dict:
```

**`agent` parameter** (added in v0.2.0, corrected in v0.7.4 and 2026-07-18):
- parameter omitted or `agent=null`: auto-detects caller for **every role** → consolidates **own notes only**
- `agent=""` explicitly supplied: consolidates **all** notes → manage/admin required
- `agent="my-agent"` (= caller name): consolidates only this agent's notes → write permission sufficient
- `agent="other-agent"` (≠ caller): consolidates another agent's notes → manage permission required

**Restrictions**:
- Only one consolidation mutates a space's bank at a time (global per-space lock)
- Same-space requests are serialized FIFO instead of rejected with `conflict`
- The per-space queue is in-memory only (`guarantee="in_memory_best_effort"`)
- The response explicitly sets `next_action="return_to_user_without_polling"`
- `polling.recommended=false`; `bank_consolidation_status` is manual-only for explicit status checks
- If no live notes exist, the background job result is `{"status": "ok", "notes_processed": 0, "message": "No new notes to consolidate"}`, plus the optional `bank_size_advisory` list when a bank file exceeds `BANK_FILE_MAX_SIZE` (the advisory is computed before the zero-note return; zero-note jobs do not trigger automatic compaction)
- Configurable per-call timeout (`CONSOLIDATION_TIMEOUT`, default 1800s — a slow model is not a fault)

**Transient provider recovery (v1.5.0).**
`CONSOLIDATION_TRANSIENT_RETRIES` accepts 0..3 (default 3). Normalized chat
`timeout`, `rate_limited` and `unavailable` failures may retry the same prompt
before any batch write, after 60, 120, 300 seconds respectively. Logs show the
cause, retry counter, delay and resumption. During the wait the job remains
`running`; progress contains `phase="batch_retry_wait"`, `retry_reason`,
`retry_attempt`, `retry_limit` and `retry_delay_seconds`. Resumption returns to
`batch_running` with delay 0. The phase determines whether a displayed wait is
active; terminal phases remain `done`/`failed`. The wait is interruptible but
not persisted across process restart.

The transient counter is shared with the existing two generation/correction
operations: at most four requests for transient errors alone, five including a
model correction. This ceiling covers the main generation/correction calls;
auxiliary deduplication keeps its existing inference policy. Optional
post-consolidation validation is local and makes no inference request.
Adapter retries are disabled for these normal-generation requests. Refusal, auth/quota, unknown errors, cancellation, validation and
storage failures never qualify. Exhaustion stops cleanly with previous verified
batches preserved and remaining notes retained. Provider usage or server-side
termination after a client timeout may be unknown. This is separate from manual
compaction; it neither launches nor retries bank compaction.

The local retry counter resets per batch. With three retries, transient recovery alone can
consume up to `4 * CONSOLIDATION_TIMEOUT + 480` seconds of main-generation calls
and waits per batch (2 h 08 min at 1800 s), before auxiliary work; including a
model correction permits `5 * CONSOLIDATION_TIMEOUT + 480` seconds (2 h 38 min).
Intermittent faults can incur this additional time and up to three extra paid
main-generation calls in each batch. A persistent failure exhausts the current
batch's budget and stops the run. Identical-prompt retries may recover a transient
incident; they do not remedy a reproducible content-dependent generation failure.
The same-space consolidation lock remains held during these waits and calls:
manual compaction, GC old-note deletion, GC consolidation and Mesh source
preparation can refuse work while it is held. Other spaces keep their own lanes.

Retry progress fields describe the current batch, not a cumulative run counter.
Retain the full console log to count retries across a run and recover their
categories/correlations. Reported token usage covers only usage returned by the
provider; requests that time out may incur unreported usage.

In 1.7, these main-generation requests, corrections, isolated-note attempts and
retry waits additionally consume a common operation allowance. Let `U` be the
number of original batches plus the number of possible isolated notes in
multi-note batches, and `R` the configured transient retry count. The allowance
is `U * (2 + R)` possible calls and `U * sum([60, 120, 300][:R])` wait seconds.
It scales with admitted work, rather than capping a healthy run at five calls.
Adapter retries remain disabled for those requests; auxiliary deduplication
keeps its existing inference policy. Provider token usage remains separate
accounting; automatic consolidation has no run quota (#3721).

Durable consolidation jobs reserve before dispatch or sleep and retain the
versioned `inference_budget` in their existing job payload across queued
execution attempts. A retry cannot reset spent calls or waits. Newly arrived
SHORTs may enlarge the admitted work only while all earlier selected key/SHA
references remain unchanged; the existing retry profile is retained. The
source proof stays private in the job payload. Regrouping earlier notes cannot
enlarge the allowance: growth is bounded by the original-batch and possible
isolated-note contribution of newly admitted sources. A budget refusal is terminal for that job:
`batch_budget_exhausted` or `batch_budget_invalid`. No unintegrated note is
consumed because of this refusal. `bank_consolidation_status` exposes the
non-sensitive budget record; progress retry fields keep their current meaning.
An attempted historical row without a spending record cannot obtain a fresh
allowance. Previously queued unattempted rows can initialize it. This change
does not itself introduce automatic continuation after partial results or crash.

**Language and preservation limits.** Generated bank prose and the residual
synthesis are requested in English, regardless of the language of the rules,
notes or existing bank. The prompt preserves required headings, exact terms,
identifiers, URLs and quotations, and forbids translating untouched content
solely to change its language. An existing French bank may therefore become
bilingual as it is updated. `CONSOLIDATION_LEGACY_FRENCH_PROMPTS` was removed;
remaining values are ignored and do not restore French generation.

Every processed note has an explicit integrated or discarded disposition, but
this accounting and persisted-byte readback do not prove semantic completeness
or accuracy of the model's summary. Review important changes and retain
authoritative source records separately. Validation precedes batch writes;
normal consolidation is not a batch-wide storage transaction. If a later write
fails, earlier writes can remain applied with a `partial` result and the
failed batch's source notes retained. There is no batch-wide rollback or
automatic retry of those writes.

**Response**:

```json
{
  "status": "running",
  "job_id": "consol_...",
  "space_id": "my-project",
  "agent": "cline-dev",
  "requested_by": "cline-dev",
  "queue_position": 1,
  "guarantee": "in_memory_best_effort",
  "next_action": "return_to_user_without_polling",
  "polling": {
    "recommended": false,
    "mode": "manual_only",
    "status_tool": "bank_consolidation_status",
    "instruction": "Do not wait for completion or poll automatically. Store the job_id only if an explicit status check is needed."
  }
}
```

**Job result contract (P12-1 — honest structured outcomes).** When the job
finishes, its `result` carries a three-state status:

- `status="ok"` — every selected **note** operation completed successfully. This status
  describes consolidation only; subsequent automatic compaction has its own
  `auto_compaction` outcome;
- `status="error"` — a batch failed before any live bank, note, or metadata
  mutation; zero batches were applied;
- `status="partial"` — work was already applied, a durable write started or
  may have started, or durable state is ambiguous.

Additional result fields:

- `auto_compaction` (1.6.0, optional) — after a successful queued consolidation
  with `notes_processed > 0`, one call to the existing DirectLocal compactor
  runs under the consolidation lock. `status` is `ok`, `not_needed`, `disabled`,
  `not_applicable`, `error`, `partial`, or `cancelled`. An attempted pass carries
  UTC `started_at`/`finished_at` and the compactor's safe report (files,
  `preimage_id`, failure/recovery fields when applicable). Maintenance failure
  or cancellation does not relabel completed consolidation as failed.
  `MID_AUTO_COMPACT` defaults to true; false skips this stage.
  A write-level caller's successful queued consolidation can trigger this
  operator-enabled follow-up, including its inference costs; manual
  `bank_compact` still requires manage permission. Changing automatic policy
  also requires manage. No caller gains a manual-compaction permission.
  Under native authentication the follow-up runs for every caller (#2287).
  A Portal session compacts under its own maintenance identity; after any
  other job, an agent credential's or an automatic one (#3721), the instance
  policy compacts, audited as the deployment, and the caller lends no right. `native_maintenance_unqualified` is no longer returned here.
  The compaction follow-up itself has no automatic replay. In authority-store
  mode, a fenced native consolidation can continue its remaining admissible
  work under the same durable job, original selection and shared allowance;
  current identity/grants/consent/incarnation, journal and indexed effect
  receipts must qualify again. Historical jobs without that checkpoint keep
  their no-replay policy. An uncertain effect never qualifies by timeout alone.
  Shared/unsafe routes do not run compaction. Direct MID writes and GC consolidation bypass this
  queue follow-up. While it runs, job progress has phase `compacting`; if
  maintenance is interrupted after consolidation succeeded, the job remains
  `succeeded`, phase finishes as `done`, and terminal counters reflect the
  completed consolidation.
- `bank_size_advisory` (optional) — present when at least one bank file, as
  read at job start, exceeds `BANK_FILE_MAX_SIZE`: a list of
  `{filename, utf8_bytes, max_size}` items (persisted UTF-8 bytes). It is an
  **indicator only** — nothing was compacted, refused or changed because of it;
  the same fact is logged once as a WARNING. Consult `auto_compaction` for
  the subsequent maintenance outcome.
- `failed_batch` (optional, one-based) — present only for an identifiable
  batch failure, including a batch whose bank integration was rejected or
  incomplete (`batch_write_failed`). Exact-selection truncation,
  metadata-only failure, and note-deletion failure stay `partial`
  **without** a fabricated `failed_batch`; `note_delete_failed` is reserved
  for a **completed** bank integration whose source-note deletion alone was
  incomplete (the retained notes stay eligible for a controlled retry).
  `failed_batch` always indexes the original batches (`1..batches_total`).
- `isolated_batches` (1.6.6, 1.7.0, integer) — original batches split into single-note
  units during the run. A fresh batch qualifies when its original prompt
  exceeds the window, its prepared journal record exceeds capacity before
  any work marker, or its single corrective completion is refused solely for
  model form faults. Provider, malformed-completion and storage failures
  keep their existing retry and stop rules. Single-note units run in source order. An unfinished
  journal marker reserves its original batch identity for recovery.
  `batches_completed` counts an isolated batch when its last note completes.
- `isolation_llm_tokens_used` (1.6.6, 1.7.0, integer) — tokens of the
  single-note completions of isolated batches; already included in
  `llm_tokens_used`. At most two completions per note of an isolated batch.
- `failed_note` (1.6.6, 1.7.0, optional, one-based) — present with
  `failed_batch` only when the run stopped while that batch was replayed note
  by note: the selection index of the note being replayed (same index space
  as `notes_applied`). Later notes stay pending after an isolated note stops
  the run. The committed prefix bounds `notes_deleted`.
  The note indexes inside `operation_failures` of that stop are
  relative to the single-note sub-batch.
- `quarantined_notes` (1.7.0, optional object) — positive counts by closed source
  capacity reason, `journal_source_capacity` or `context_source_capacity`.
  These sources stay in SHORT with their original bytes and are outside the
  eligible selection and processing counters. A native retry retains the
  counts from its frozen selection.
- `failure_stage` (1.6.6, 1.7.0, optional) — closed token present only with
  `failure_reason="batch_write_failed"`: `plan_validation` when the batch plan
  was refused (or its preparation failed) before any storage call, so nothing
  of that batch was written; `persistence` when the failure happened in the
  write stage (bank, synthesis or metadata write or readback, or the journal
  outcome record). `status` still states whether anything durable may remain.
- `failure_reason` — stable structured token: `batch_prompt_failed`,
  `batch_llm_failed`, `batch_refresh_failed`, `batch_write_failed`,
  `consolidation_cancelled`, `note_delete_failed`, `exact_selection_truncated`,
  `metadata_update_failed`, or `metadata_invalid` (1.7.0: the space metadata
  counters were already invalid when the run read them; it stops before any
  model call or write, and the final metadata control still refuses a
  document that changes later). `consolidation_cancelled` is `partial`: the
  queue records a terminal failure rather than leaving the job running. A
  consolidation that crashes before producing any result is reported by the
  queue as `failure_reason="consolidation_crashed"`. The compaction tokens
  (`compaction_*`, `direct_local_route_required`, `bank_compact_failed`) belong
  to the manual `bank_compact` result only.
- `diagnostic` (1.7.0, optional) — closed description of why the run or job
  stopped. It is absent from a successful run. In a job status it sits beside
  `result`, in both queues; a direct run result carries it too. It contains
  only closed codes and bounded integers, never a message, provider text,
  prompt, note content, key or path:
  - `cause` — what was observed. Generation: `provider_timeout`,
    `provider_rate_limited`, `provider_unavailable`, `provider_auth`,
    `provider_quota_exhausted`, `provider_unsupported`,
    `provider_invalid_request`, `provider_content_rejected`,
    `provider_invalid_response`, `provider_unconfigured`,
    `context_window_exhausted` (the initial prompt of a batch or its
    capacity-isolated note exceeds the window), `correction_window_exhausted`
    (the prompt for a correction or a replay driven by a model form fault
    exceeds the window, so a later run may
    succeed), `model_invalid_json`, `model_empty_response`,
    `model_truncated`, `model_invalid_encoding`, `model_invalid_plan`,
    `batch_budget_exhausted`, `batch_budget_invalid` (terminal allowance
    refusals, always permanent). Space
    state: `metadata_invalid`, `capacity_exceeded` (a bound met while reading
    stored state), `write_capacity_exceeded` (a bound met while writing, which
    depends on the generated plan), `automation_capacity`,
    `journal_selection_required`, `journal_recovery_required`,
    `journal_refused`, `authority_refused`, `space_unavailable`,
    `maintenance_paused`. Worker configuration: `oauth_policy_missing` (a job
    requested with an OAuth credential reached a worker started without the
    OAuth server policy; permanent until the worker is recreated with it).
    Effects: `effect_unsettled`, `recovery_required`,
    `storage_conflict`, `storage_failed`, `metadata_update_failed`,
    `finalization_failed`, `provenance_refused`. Authorization (#2925, both
    permanent): `authorization_revoked` (the requesting OAuth or Claude
    token, its grant family, client, Claude trust or binding, or the agent was
    revoked or revised since the request; a static credential's revocation is
    not one) and `authorization_expired` (its OAuth grant
    family ended). A refusal met while writing
    the bank, the synthesis or the metadata, or while retaining or deleting a
    consumed note, keeps its own cause (for example `authority_refused`,
    `maintenance_paused` or `effect_unsettled`) instead of `storage_failed`.
    Others: `plan_refused`,
    `prompt_failed`, `cooldown_active`, and `unknown` when the stop was
    located but its cause was not observed. A stop that fits none of these
    has no `diagnostic`.
  - `category` — `transient` (a temporary condition), `permanent` (the same
    job stops the same way until its cause is fixed), `intervention` (an
    operator must act, for example on an unsettled effect) or `unknown` (not
    established). It is derived from `cause` by the server that answers and
    is never read from stored or submitted data.
  - `phase` — `admission`, `collection`, `journal`, `preflight`, `refresh`,
    `prompt`, `generation`, `plan_validation`, `provenance`, `persistence`,
    `finalization`, `settlement`, `batch` or `unknown`.
  - `attempts` (optional) — generation attempts of the stopped batch:
    `generation`, `correction`, `transient_retry`.
  - `acquired` / `remaining` (optional) — `notes` consumed or still waiting,
    and `batches` completed or not.

  A diagnostic describes the last observed stop. It never authorizes a retry
  or a resume: a later run is admitted from current authority, journal and
  effects only. In store mode a `permanent` cause ends the job after its
  first attempt; `transient` and `unknown` causes keep the three attempts.
- `operation_failures` — safe normal-consolidation validation diagnostics.
  Every item contains a stable server-owned `reason` and may contain the
  zero-based `bank_file_index`, zero-based `file_index`, zero-based
  `operation_index`, and a validated bank-relative `filename`, as applicable.
  For
  `reason="ambiguous_or_missing_normal_target"` or
  `reason="ambiguous_or_missing_normal_after"`, a complete additive tuple may
  also contain `target_resolution` (`missing` or `ambiguous`),
  `target_match_count` (zero for `missing`, at least two for `ambiguous`), and
  `target_heading_sha256` (lowercase SHA-256 of the requested UTF-8 heading).
  Normal edits resolve the raw heading first and, only after zero raw matches,
  may accept one source span matching the same level/case after NFC, the closed
  dash substitutions, and ASCII horizontal-whitespace normalization. After a
  second zero-match, a third and last tier folds case only, still requiring
  exactly one surviving span and still keeping the ATX level part of the key.
  A collision at any tier, a punctuation or invisible change, a different
  heading level, truncation, or a fuzzy match remains fail-closed. Compaction
  keeps only the first two tiers: it refuses a target instead of recreating
  one, so it carries no history-forking risk. The digest has residual dictionary-guessing
  risk; raw heading, source, prompt, completion, model reason, exception, and
  provider detail are never returned. Public relays drop every field outside
  this closed schema. `operations_failed` remains the semantic failure count
  before projection, so it may exceed the displayed list if an unknown internal
  diagnostic is safely omitted.
- `message` — safe generic client text; raw provider/exception detail stays
  server-side, including on the queue crash path.

The queue marks every non-`ok` result as a `failed` job. The terminal
progress `phase` is `failed` for `error` and `partial`, and `done` only for
`ok`.

### `bank_consolidation_status` 🔑 — → no tiered alias (internal/ops)

Returns the status for a durable or process-local consolidation job.

```python
@mcp.tool()
async def bank_consolidation_status(job_id: str) -> dict:
```

Returns `queued`, `running`, `succeeded`, `failed`, or `not_found`. The caller must have read access to the job's `space_id`. This tool is for explicit manual status checks only; clients must not call it automatically after every `bank_consolidate`. The embedded `result` follows the job result contract above (`ok`/`error`/`partial`, optional `failed_batch`, stable `failure_reason`, terminal progress phase `done` only for `ok`).

An authorized receipt, job status, or lane row (including the
`space_info.consolidation_queue` lane) may include `selected_agent` for a durable
single-agent consolidation. Its `kind` is `owned` or `system` and
`display_name` is the agent's current name. For an owned agent,
`owned_by_viewer: true` means the signed-in browser user currently owns the
agent. The `owner_display_name` of another user is optional and only
available to a current deployment operator with visibility of the space,
job and identity in the selected tenant. The receipt omits owner email and
account ID. Other browser sessions can see their own current agents, and a
native agent credential can see its own agent name. Missing or unauthorized
identity information is omitted.
These fields describe the current directory association and can change
after reassignment. The original `agent`,
`scope`, `scope_label`, and `requested_by` fields retain their meanings.

Once the worker has selected the notes, an authorized durable consolidation
status or lane row may also include `note_authors`. The list describes the
actual notes selected for that attempt. It uses `{kind: "agent", name}` for
agents visible as the caller's own, `{kind: "user", name}` for another
authorized user's contributions, `{kind: "system"}` for system authors and
`{kind: "unavailable"}` for attribution that cannot be established or shown.
For a browser caller, another user's active owned agent whose owner name the
caller may not see is `{kind: "other_agent", name}` with the agent's current
name, never `unavailable` (#2863). That agent already appears by name in the
space roster and SHORT for a reader of the space; its owner stays hidden. An
agent renamed since its last note in the space shows its current name here.
Native credentials keep `unavailable` for any agent other than their own.
Multiple notes from the same agent and multiple agents shown as the same
user are grouped. System and unavailable entries are also grouped. An empty
list means the worker selected no notes. An absent list means the worker has
not reported the selection or attribution is unavailable. No raw author
references, account emails or note contents are returned. The original note
association must match the active agent before a name can be resolved. A
new owner is never credited for notes from before reassignment.

A durable consolidation may report `last_activity_at` after its worker has
observed the job. It is the existing worker-side lifecycle observation,
which includes progress, lease heartbeat and completion. The Portal uses
the recorded completion time for a terminal receipt.

---

### `bank_consolidation_queues` 🔑 — → no tiered alias (internal/ops)

Read-only summary of the consolidation lanes (one per space). Use it to drive a multi-space dashboard without N+1 calls.

```python
@mcp.tool()
async def bank_consolidation_queues(space_ids: str = "") -> dict:
```

**Behavior**:

- If `space_ids` is empty → enumerates all spaces accessible to the caller (or all spaces if admin).
- Returns one lane per space with: `lane_state` (idle/queued/running/failed), `running_job`, `queued_count`, `latest_jobs`, `parallelism_model`, `service_config.batch_size`.
- Authority-store mode reports `parallelism_model: one_lane_per_space` and
  `worker_process_model: one_worker_per_deployment` both on the response and
  on each lane. Auth-off retains the in-process `one_worker_per_space` model.
- Adds aggregated counters: `total_spaces`, `active_spaces`, `running_spaces`, `queued_jobs`, `failed_recent`.
- Denied spaces are surfaced under `denied_spaces`.

---

### `bank_stale_spaces` 🔑 — → no tiered alias (internal/ops)

Read-only supervision tool that identifies memory banks whose consolidation has fallen behind. Useful to detect inactive agents that left notes queued or sessions that forgot to consolidate.

```python
@mcp.tool()
async def bank_stale_spaces(
    min_notes: int = 5,
    min_age_days: int = 5,
    space_ids: str = "",
) -> dict:
```

**Definition**: a space is `stale` iff `live_notes_count >= min_notes` **AND** `oldest_note_age_days >= min_age_days` (both inclusive).

**Behavior**:

- Lightweight S3 listing (`list_objects` on `{space}/live/`) — no content fetched.
- Oldest note age derived from the timestamp prefix of the filename (`YYYYMMDDTHHMMSS_…`), not from S3 `LastModified` (deterministic, clock-independent).
- Returns `spaces` (filtered + sorted by notes_count DESC, age DESC), `scanned` (every inspected space with its is_stale flag), and `denied_spaces`.
- Displayed `oldest_note_age_days` is truncated to 2 decimals (never rounded up) so the UI never shows an age exceeding the real value at the threshold boundary.

**Payload sketch**:

```json
{
    "status": "ok",
    "spaces": [
        {
            "space_id": "...",
            "live_notes_count": 12,
            "oldest_note_age_days": 8.5,
            "oldest_note_timestamp": "2026-05-13T18:00:00+00:00",
            "oldest_note_filename": "20260513T180000_agent_observation_<hash>.md",
            "is_stale": true
        }
    ],
    "scanned": [...],
    "total_spaces": 25,
    "total_stale": 3,
    "min_notes": 5,
    "min_age_days": 5,
    "denied_spaces": []
}
```

Clients can then iterate and call `bank_consolidate(space_id=…)` per stale space
for caller-only scope. The Portal UI offering per-row or bulk "Consolidate
all stale" must serialize that broader intent explicitly with `agent=""` after
confirmation.

---

### `bank_repair` 🛠️ (manage) — → no tiered alias (internal/ops)

Repairs bank files: strips invisible Unicode characters and parasitic prefixes
(`1.MEMORY_BANK/`, `MEMORY_BANK/`, `bank/`), and resolves multi-path duplicates
(same sanitized name at different S3 keys → keeps the most recent, deletes the
rest). Default `dry_run=True` scans and reports without modifying.

```python
@mcp.tool()
async def bank_repair(
    space_id: str,
    dry_run: bool = True     # True = scan/report only, False = apply fixes
) -> dict:
```

> Implemented in (`bank.py:744`,
> `check_manage_permission`). The original spec listed its minimum as `write`; the
> code requires `manage`. Internal/ops only — no `mid_*` alias (a `mid_repair` would
> imply routine CRUD it is not).

---

### `bank_write` 🛠️ (manage) — → alias (live): `mid_write`

Writes or replaces a single bank file directly, **bypassing LLM consolidation**.
For manual corrections when consolidation fails (duplicates, truncated content,
migration). Replaces an existing same-named file; auto-cleans Unicode duplicates.
Filenames are validated against dangerous characters (persistent-XSS guard)
in addition to Unicode sanitization.

```python
@mcp.tool()
async def bank_write(
    space_id: str,
    filename: str,           # e.g. "activeContext.md"
    content: str             # Full Markdown content
) -> dict:
```

> Implemented in (`bank.py:931`,
> `check_manage_permission`). The original spec listed its minimum as `write`; the
> code requires `manage`. Public CRUD write → earns `mid_write` alias (registered);
> the alias inherits the same `manage` gate (ADR-0002 / ADR-0005: no permission softening).

---

### `bank_delete` 🛠️ (manage) — destructive — → alias (live): `mid_delete`

Deletes a bank file (and all its multi-path duplicates). `destructiveHint=True`.
Requires `confirm=True` (consistent with `space_delete`,
`backup_restore`, `backup_delete`). Irreversible — read the file first if needed.

```python
@mcp.tool()
async def bank_delete(
    space_id: str,
    filename: str,
    confirm: bool = False    # Must be True to confirm
) -> dict:
```

> Implemented in (`bank.py:1038`,
> `check_manage_permission`). The original spec recorded `admin` as its
> conservative minimum; the code requires `manage`. Destructive CRUD → earns
> `mid_delete` alias (registered); the alias keeps the destructive contract +
> `manage` gate verbatim; it is **not** exposed under any softer name.

---

### `bank_compact` 🛠️ (manage) — → no tiered alias (internal/ops)

Refines oversized bank files into selective medium-term memory for a new chat.
This manual tool and the automatic post-consolidation stage reuse the same
compactor. `BANK_FILE_MAX_SIZE` (default
35 000 UTF-8 bytes) selects candidate files. `dry_run=True` scans and reports
without inference or writes. With `dry_run=False`, the per-space consolidation
lock covers preparation and apply; an active consolidation returns `conflict`.

Starting in v1.5.1, the program inventories physical Markdown headings and
unindented list entries, respecting fenced blocks. ISO dates in headings or
entry first lines are reading hints. For each source H1 body, roughly half the
configured byte threshold selects the newest dated passages. Units of a date
are considered in source order; the entire boundary date stays in recent input,
even if its passages exceed this marker. Context admission still applies and
can refuse before inference. Undated context is always retained as input.
Older dated passages first yield reusable historical lessons. Recent passages,
undated context and those lessons then yield one Markdown handoff. The prompt
warns against reviving obsolete tasks and treats rules/context as reference
data. Unchecked undated tasks do not establish current priorities. Dates do not
prove truth and omission does not prove task completion.

The program groups adjacent passages sharing their heading/date to reduce
prompt overhead. It owns reconstruction, exact source H1 headings and target
paths; the model returns Markdown, with no edit-address JSON. One final-summary
call per non-empty H1 body, plus one historical-lessons call when needed, runs
sequentially. There is no fixed aggregate deadline. The resulting file must be
non-empty and strictly smaller; no 5% retention floor, mandatory reduction ratio
or hard output-size target applies. Summary quality is lossy and requires
functional evaluation; byte/hash validation alone cannot establish it.

All historical size fields are persisted UTF-8 byte counts. The existing
threshold also guides input partition and visible-output reservation, while the
resolved profile retains its reasoning/generation budget subject to remaining
context. Every known stage input is preflighted; generated lessons and correction
feedback are checked again before the next request. Context-incompatible inputs
are refused without sending that request. No new configuration is introduced.
The existing whole-file transaction is unchanged: neither multipart
persistence nor crash-durable resume of the compaction job is provided.
Verified complete preimages are queued for historical LONG indexing before
MID replacement.
`MID_AUTO_ARCHIVE` defaults to true; false pauses that worker without removing
raw captures or pending work. It does not disable LONG search or documentary
ingestion. `MID_AUTO_ARCHIVE_SPACES` (JSON list, unset by default) further
limits the worker to exact space IDs; `[]` admits none, and the global switch
still wins. `long_status` exposes `mid_automation` (effective booleans, trigger,
byte threshold, DirectLocal scope) alongside `mid_archive_projection` (backlog,
oldest capture, safe error), including when LONG is unbound or unreachable.
`mid_automation.archive_enabled` is the space's effective value and
`archive_eligibility` names it: `eligible`, `global_pause`, `not_allowlisted`
or `space_disabled`. `archive_override` reports the creation-time Boolean
or null for inheritance.
Zero pending captures is not a claim that every current MID file is indexed.

```python
@mcp.tool()
async def bank_compact(
    space_id: str,
    dry_run: bool = True     # True = scan/report only, False = compact via LLM
) -> dict:
```

A file has **one corrective generation budget shared across all stages and H1
bodies**. Correctable faults are normalized chat `invalid_response`, terminal
`length`/`other`, blank text, invalid UTF-8, an invalid summary envelope or
Markdown rejected by the normal editor's body grammar (including unbalanced
fences, setext/indented headings and opaque regions). The body check follows
generated H1 demotion to support subsequent normal edits. It checks generated
bodies, not every composition with an arbitrary pre-H1 source preamble. Correction
repeats that stage's frozen inputs and
adds a safe reason code; rejected output and reasoning are never reused as
memory or applied. Generated H1 headings are demoted to H2 by code. Context fit
is recomputed and adapter retries stay disabled. A second model fault, an unknown
finish reason, non-string completion text, content rejection, timeout, other
inference error, invalid source, cancellation or persistence/recovery failure
remains terminal. A final non-reducing candidate is refused without another
correction. Logs identify stages and correction; rejected-response usage may be
unavailable. Intermediate summaries are never written to the bank.

The scan validates the coherent bank snapshot and every provider-free planner
precondition for each candidate above its individual byte limit too: a
normalized filename collision, invalid Markdown source structure, or
context-fit refusal returns `status="error"`,
`failure_reason="compaction_prepare_failed"`, safe `failures`, and
`remediation` without calling the provider or mutating storage. An apply first
prepares every candidate in memory, then rechecks the current DirectLocal route
and reservation at the prepared-apply boundary before it creates a preimage or
touches the bank. A changed shared-space route is staged/refused before this
local path has durable effects. A manual apply is therefore DirectLocal-only;
it never silently falls back from a shared Project Mesh route.

Before the first bank write, the apply rechecks every frozen target's
UTF-8/SHA-256 source condition; drift there returns a safe error without a
preimage or bank mutation. It then creates one complete-space snapshot through
the existing `BackupService` layout:
`_backups/{space_id}/{timestamp}-{operation-suffix}/`. The opaque suffix makes
same-second operations distinct. After that snapshot, the apply reads back the
corresponding raw `bank/` object and the live target for every prepared file,
again verifying the frozen source condition; it rechecks the live source once
more immediately before each bank write. It does not create a separate
compaction namespace or a new recovery API.

For each target, the apply re-reads the source immediately before writing and
reads back the resulting bytes against the frozen postcondition. On failure or
cancellation, recovery is bounded to attempted targets: it first verifies the
currently observed transaction result, reads the matching entry from the
complete-space preimage, restores it, and verifies the source readback.

Dell ECS does not provide a reliable conditional-PUT transaction primitive for
this path. The established per-space consolidation lock serializes Hivemind
work **within one process only**; source checks and readbacks do not claim a
cross-process object-store CAS guarantee or cross-process exclusion. An
unreadable, drifted, or otherwise unverified observed state is therefore
retained as an operator-visible partial result rather than treated as success.

A fully verified rollback returns `status="error"` with
`failure_reason="compaction_apply_reverted"`. It does not claim an aggregate
`total_size_after`, because another target may have drifted before the failed
apply; that field is `null`. An unresolved recovery returns `status="partial"`
with `files_applied_before_failure`, `apply_may_have_mutated=true`,
`recovery_required=true`, `preimage_id`, `failures`, and
`total_size_after: null`. `preimage_id` is the opaque full-space backup
identifier for manual operator inspection; clients must not automatically
restore or retry it. It can be supplied as `backup_id` to the existing
manage-and-confirm-gated whole-space `backup_restore` operation. `backup_delete`
refuses retained compaction preimages; no targeted or automatic recovery API is added. A
direct/manual verified apply may return the same additive field without
requiring recovery.

All compact diagnostics are safe server-owned categories, filenames, byte
counts, preimage identifiers, and remediation. They never include raw space
rules, source content, prompts, provider completions, or exception text — even
when server debug logging is enabled.

For the stable error token
`ambiguous_or_missing_compaction_target`, a safe `failures[]` item may also
carry the complete target-resolution tuple defined in the consolidation job
contract: zero-based `operation_index`, `target_resolution`,
`target_match_count`, and `target_heading_sha256`. The strict resolver tries a
raw exact heading first. Only after a zero-match exact lookup, it may accept
one source heading matching the same ATX level and case after NFC, a closed set
of dash substitutions, and ASCII horizontal-whitespace normalization. It never
case-folds, deletes punctuation/invisibles, truncates, or fuzzy-matches; a
normalized collision still fails closed. The source heading text and spans stay
raw. `target_heading_sha256` has the same residual dictionary-guessing risk as
above and is not a source-content disclosure exception.

The outer tool boundary has two additional stable refusal tokens. A
`hivemind_state_corrupt` error means critical Hivemind state must be repaired
or resynchronised before retrying; it is reported as
`failed_phase="prepare"`, `rollback_outcome="not_needed"`. A
`compaction_tool_failure` error uses the same values if the compactor was not
entered; if its mutating boundary was entered, it is terminal `partial` with
`failed_phase="unknown"`, `rollback_outcome="unknown"`, and
`total_size_after: null`. Clients must use the provided safe fields rather
than infer a more precise cause, retry, or restore automatically.

The additive integrity diagnostics are intentionally machine-readable:
`files[].source_sha256` is the SHA-256 of the frozen persisted UTF-8 source;
`files[].result_sha256` is present only on a fully successful readback-verified
result. `failed_phase` is one of `prepare`, `preimage`, `apply`, or `unknown`;
`unknown` means an unexpected boundary failure could not safely identify a
more precise phase. `rollback_outcome` is `not_needed`, `verified`,
`unverified`, or `unknown`. A verified rollback does not make a failed
compaction successful, and an unverified outcome remains terminal partial.

> Implemented in (`bank.py:1142`,
> `check_manage_permission`). The original spec listed its minimum as `write`; the
> code requires `manage`. Internal/ops only — no `mid_*` alias.

---

## 6. Graph — Bridge to Graph Memory / Ontology Engine (`long` tier)

> → All four `graph_*` tools have `long_*` aliases registered (live):
> `graph_connect`→`long_connect`, `graph_push`→`long_push`,
> `graph_status`→`long_status`, `graph_disconnect`→`long_disconnect`.
> **Authority boundary (ADR-0002):** no `long_*` alias — including `long_push` —
> is a source of commit validity, rollback, audit, tombstones, watermarks, or
> recovery; `long_push` is a derived projection write into the ontology engine,
> never an authoritative memory commit.
>
> **Direct long-tier tools:** `long_ingest` (canonical document
> ingestion keyed by a stable `source_path`, dry-run / check-remote / apply
> planning — distinct from the filename-keyed `graph_push` bank mirror) and
> `long_query` (read-only graph/ontology query) are ordinary agent-facing
> additions. `long_reindex` is instead a hidden, `manage`-only maintenance
> operation. All three have no `graph_*` twin and are registered directly by
> `tools/graph.py::register` (not via ALIAS_MAP). They stay strictly downstream
> and non-authoritative. See the documented subsections below.

### `graph_connect` ✏️ — → alias (live): `long_connect`

Legacy override that connects a previously existing Hivemind space to an external Graph Memory
instance or non-default ontology. New spaces with immutable ontology setup reject connect/disconnect with `ontology_locked`; configure the ontology at creation. The default embedded long runtime auto-binds
on the first `long_push`; routine setup does not call this tool.

```python
@mcp.tool()
async def graph_connect(
    space_id: str,
    url: str,                # Graph Memory URL (e.g.: "http://localhost:8080/mcp")
    token: str,              # Bearer token for Graph Memory
    memory_id: str,          # Target memory identifier
    ontology: str = "general"  # general | legal | cloud | managed-services | presales
) -> dict:
```

**Behavior**:
- Normalizes the URL (adds `/mcp` if missing)
- Tests the MCP Streamable HTTP connection
- Creates the memory in Graph Memory if it doesn't exist
- Saves config in `_meta.json` (`graph_memory` field)

---

### `graph_push` ✏️ — → alias (live): `long_push` (non-authoritative; never a commit path)

Projects the bank into Graph Memory. For new spaces with immutable setup, submits the complete captured corpus to the existing asynchronous queue using the frozen choice (or initial automatic construction), returns queued jobs, and does not claim completion, a watermark, orphan cleanup or push metrics. Historical mirror deletion/re-ingestion below applies only to legacy spaces without ontology setup.

```python
@mcp.tool()
async def graph_push(space_id: str, include_volatile: bool = False) -> dict:
```

**Behavior**:
- Auto-binds an unbound space to the embedded long runtime on its first push;
  no `graph_connect` call is required for the default deployment
- Skips `activeContext.md` and `progress.md` by default; forcing them requires
  `include_volatile=True`, `manage`, and an audit event, and is discouraged
- Intelligent delete + re-ingestion (graph recalculation)
- Orphan cleanup (files removed from the bank)
- ~10-30s per file (LLM entity/relation extraction + embeddings)
- Updates metrics in `_meta.json`

---

### `graph_status` 🔑 — → alias (live): `long_status`

Checks the Graph Memory connection status and retrieves graph stats. The
optional `include_graph` flag adds a display-only graph preview for the admin
console. That preview is server-whitelisted, uses synthetic node identifiers,
omits document URIs/hashes/source paths, and is capped at 160 nodes and 320
edges.

The optional `archive=True` flag selects the existing MID capture archive
(**Memory Vault**) for statistics and the graph preview. Its default `False`
keeps the main documentary memory. Archive reads reuse space access checks
and the pinned destination/incarnation guards; they never create a memory or
binding, ingest data, or fall back to the main memory. Archive status responses
carry `archive: true` and never include documentary `portal_actions`. An absent
archive returns `reason: archive_not_configured`; an inaccessible, mismatched
or unavailable archive returns `reason: archive_unavailable`, with a safe
message rather than upstream technical details. The outer space access gate
can refuse the call before reading either memory.

`mid_archive_projection` separately reports retained MID captures awaiting
LONG indexing: `pending`, `oldest_at`, `oldest_age_seconds`, and a safe `error`
code or null. Additive retry diagnostics are `blocked` (captures paused after
three invalid-output cycles, or at least three unresolved failed cycles whose
latest error is `inference_timeout`), `failures` (largest unresolved failure count),
`next_attempt_at` (earliest unpaused retry, Unix seconds, or null), and
`rejection_reason` (null or `malformed_json`, `schema_failure`,
`evidence_failure`, `catalogue_validation`, `unresolved_relation_endpoints`). The last reason is a confirmed missing relation endpoint after merged extraction and same-memory lookup; a later write no-match does not spend this budget. Queuing/polling alone never resets
failures; an exact persisted document acknowledgement does. These fields come from the local durable backlog even when LONG
is unavailable; they do not attest MID commit, rollback, or recovery state.

Captures made before any LONG connection remain unassigned. On the first
projection, the worker establishes the space's connection and durably records
that destination before submitting any document; enabling LONG later can
therefore resume these captures.

New MID captures use an internal archive namespace on that same guarded Graph
connection/runtime. The complete first capture is submitted as one automatic
ontology batch; its catalogue is frozen before archive documents are indexed.
An interrupted bootstrap resubmits the same complete capture to reuse admitted
construction calls. Later captures reuse the frozen catalogue without recrafting.
The exact derived form `mid_[0-9a-f]{40}` is reserved against Hivemind space
creation and space-scoped access, like documentary Graph identifiers. Before
provisioning or using an archive on the embedded endpoint, the bridge also
refuses prefixes containing Hivemind ownership markers. Historical collisions
require separately authorized operator recovery; IDs and retained data are not
migrated or deleted. Explicit connections to a different Graph endpoint do not
probe the unrelated local prefix.
The local archive binding is stored separately at
`<space_id>/_mid_archive_bindings/<derived_archive_memory_id>.json`, one object
per Graph destination, outside the `graph_memory` configuration replaced by
push or disconnect. Reconnecting to the same parent preserves the
initial capture and frozen catalogue; existing archives are immediately readable
after remote verification, without waiting for another capture or worker pass.
Document ingestion retains its independent name/YAML choice and its document
namespace; supported delivery of automatic documentary ontology is planned for
1.7.0. Both are read through the same public space; there is
no new service, setting or user-selected archive destination. Existing version-1 pending
records keep their original destination and projection behavior. They are not
redirected or reclassified by this change. Continuous ontology evolution, Mesh
projection and parsing improvements remain separate.

The backlog also includes safely refused captures. `identity_changed` means the
original space or LONG destination no longer matches; it never authorizes an
automatic redirect. `document_unverified` means a job result lacks persisted
document proof. These records remain visible and retry with capped backoff so
repairing the original destination/document can resume them. If the first
catalogue cannot finish, later captures also remain pending. Transport failures
retry with capped exponential backoff; the fixed `inference_timeout`,
`inference_rate_limited` and `inference_unavailable` categories remain visible
in backlog errors without counting as invalid-output cycles. After at least
three unresolved failed cycles, a latest non-embedding `inference_timeout` pauses the capture
so the operator can correct sizing/deadlines before resumption. Rate-limit and
availability failures keep their existing backoff. Embedding timeouts also keep automatic
backoff: the capture retains its historical `projection_unavailable` retry code,
while the safe diagnostic identifies `phase=embedding`, `category=timeout` and
the correlation ID for display and support. A failed construction or
frozen-ingestion cycle is retried by the system after a growing delay (no pause);
their raw sources are retained. Inspect `long_status.mid_archive_projection`, correct the
repairable source or route problem, then let the worker retry. To retry now, for a failed capture in backoff, use the hidden manage-only
operator tool `mid_archive_retry {space_id, preimage_id}` (CLI:
`bank archive-retry SPACE PREIMAGE_ID`). The exact preimage ID is listed by
`backup_list`. Resume checks the live space/destination, DirectLocal route and
all source hashes under the lifecycle lock; it resets retry counters only,
preserves admitted construction calls, and schedules the existing worker.
An admissible failed capture becomes due on the next normal worker pass. The
reply includes `outcome: accepted|pending|already_running|refused|unknown` and
the compatible `resumed` flag (true only for a confirmed scheduling write).
For a Portal retry, the signed-in manager must have read, write and manage
access. Core uses the session to check the pinned index and recorded jobs
on embedded Graph. The MID scheduling write still requires maintenance
authorization. Missing job history never proves successful indexing.
Recorded active jobs must match their ID, source and SHA. Fresh/already-due
captures are not scheduled twice; a fully acknowledged capture is refused.
No success is inferred from admission. An unconfirmed scheduling write returns
unknown; clients refresh status before another request. The Portal offers the
same control per capture in LONG / Pending files with a capture-wide confirmation.
It cannot retarget, recapture, purge or fix a mismatched profile/checkpoint.
Disabling `MID_AUTO_ARCHIVE` refuses the request (`archive_disabled`); a space
outside `MID_AUTO_ARCHIVE_SPACES` is refused with `archive_not_allowlisted`.
Both refusals happen before any read or LONG probe and change nothing. Actual loss or
external corruption of local state is different: an orphaned namespace whose
catalogue is not frozen requires restoration of the original binding/checkpoint
from a verified backup, or operator investigation. Backoff alone cannot repair
that state. Invalid captures are never skipped automatically to bootstrap from
a different capture. Deliberate target migration or abandonment requires
separate operator handling; this feature adds
no automatic purge or retarget operation. Cumulative LONG waits per capture are
limited to `MID_ARCHIVE_PROJECTION_TIMEOUT_SECONDS` in a projector pass (60
seconds unless the deployment sets it, at most 3600) and to a fixed 60 seconds
in a manual retry. Local writes already started finish before the
lifecycle lock is released and can extend that duration.

```python
@mcp.tool()
async def graph_status(space_id: str, include_graph: bool = False, archive: bool = False) -> dict:
```

---

### `graph_disconnect` ✏️ — → alias (live): `long_disconnect`

Disconnects a space from Graph Memory. Data already pushed remains in the graph.
The optional maintenance mode `use_embedded=True` requires `manage`: it first
validates/provisions the embedded runtime and only then replaces the legacy
override in the local-only `graph_memory` block. Failure preserves the previous
binding. It neither deletes remote graph data nor ingests documents.

```python
@mcp.tool()
async def graph_disconnect(
    space_id: str,
    use_embedded: bool = False,
) -> dict:
```

---

### `long_query` 🔑 — net-new long-tier tool (no `graph_*` twin)

Vector retrieval searches all active documents within each authorized memory,
including the separately bound MID archive memory. Graph matches add entities
and relations without restricting the candidate document set. Inactive ingestion
candidates remain excluded. Native `retrieval_mode` is `graph+rag` when graph
entities are present, otherwise `rag-only`; this describes context composition,
not a guarantee that relevant excerpts were found. The merged `long_query`
response retains the documentary memory's native mode; archive entities may be
present even when this field says `rag-only`. The universal embedding-score
cutoff is removed by default; an explicitly configured `RAG_SCORE_THRESHOLD`
still applies. Retrieval uses the configured `RAG_CHUNK_LIMIT` budget (eight
passages by default), separately from the graph-entity `limit`. When a MID archive
is bound, the bridge interleaves documentary and archive passages within the
larger of the two memories' budgets. Scores and
graph matches do not establish factual support; returned passages are candidates
for the caller to assess. Explicit numeric references such as `#17` prioritize
retrieved passages containing that reference within the configured budget, without
changing cosine scores or access/model guards. See the
[embedding and retrieval upgrade guidance](DEPLOYMENT.md#readable-embedding-provenance-and-retrieval-rc3).

Index status separates the stored embedding identity from current configuration,
for primary and archive memories. A mismatched profile requires explicit reindex;
queries cannot silently use a different embedding model. Archive passages retain
capture ID, source SHA and capture time where present; ingestion time is separate.
A later capture or removal from MID alone does not prove that an earlier fact
became invalid.


Read-only structured query over the long-tier knowledge graph. Retrieval performs no
generative/chat completion, but it does call the configured embedding endpoint
to vectorize the query, so provider availability, latency, and cost still
apply. Only the opt-in answer mode described below calls the chat provider.
`LongEngine.query` reads the documentary graph and, when present, the
archive graph, retaining source provenance in the common space's results.
If the archive is unavailable but the documentary query succeeds, its results
remain available with `status: ok`, `partial: true` and explicit `warnings` whose
`scope` is `mid_archive`, `reason` is `archive_unavailable`,
`archive_destination_changed` or `archive_not_configured`, and `message` is "Archive evidence is unavailable;
documentary results only." LONG search follows the same contract: these results
must not be presented as covering all archives.

Successful LONG query/search also observes the existing retained-capture queue
before and after reading the indexes, with at most one listed key each time.
Any observed pending intent adds `partial: true` and a `mid_archive` warning
with `reason: archive_projection_pending`; an unreadable inventory adds
`reason: archive_projection_unavailable`. Both point to `action: long_pending_list`
for the existing read-only metadata inspection. Results and previous warnings
remain available. A missing fact must not be treated as absent while this warning
is present, even when an older archive can be queried or transfer is paused.

Only the existing projector's exact stored-document proof clears an intent;
job success alone is insufficient. An ACK during the query does not erase a
pending observation already made by that query. No source bytes are read,
no ingestion is retried and no intent is changed by retrieval. An empty queue
does not prove that every current MID file is indexed, that ranking retrieved
every historical fact, or that the response's passage budget is exhaustive.

Each returned passage (`rag_chunks[]`) keeps its earlier keys and adds the
placement and temporal context stored with it: `indexed_text` (the embedded
string, unchanged), `chunk_text` (the exact source quote), `source_ref`
(`memory_id`, `doc_id`, original and retained-text hashes), `source_spans`
(zero-based code-point ranges of the retained text), `source_context` (quoted
headings, introductions and selected anchor proofs with their ranges),
`temporal_annotations` (the complete occurrence records whose fact evidence
overlaps the passage), `annotation_origin` (`extracted`, `context_only`,
`legacy_unannotated`, or `null` for an unsupported extension), `context_status` (`complete`,
`partial`, `unavailable`) and `occurrences_partial`. `text` renders these for
clients that only read that field: source identity, context status, quoted
context, the source passage, then each derived temporal annotation with its
source, event and validity expressions, the selected anchor and its quoted
proof; technical capture and ingestion times are labelled as not historical,
and a relative expression is never resolved to a date. Embedding input,
ranking, `RAG_CHUNK_LIMIT` and the score cutoff are unchanged. The response adds
`partial` and `warnings` (`{memory_id, reason}`; reasons `legacy_unannotated`,
`unsupported_temporal_schema`, `context_budget_exceeded`,
`occurrence_budget_exceeded`). A passage indexed before this extension keeps
the bounded legacy context reader's contract (`annotation_origin:
legacy_unannotated`, no temporal annotation); an annotated passage is never
reported as legacy. `context_only` marks a passage of a document ingested with
occurrence extraction off, the 1.6.3 default (`TEMPORAL_OCCURRENCE_EXTRACTION`):
placement and quoted context as above, never a temporal
annotation. It means occurrences were not requested, not that none exist; it
is kept through reindex, export and import whatever the current setting. A malformed or foreign stored extension is reported as an
unaligned passage with `annotation_origin: null`, `context_status:
unavailable` and the `unsupported_temporal_schema` warning, never as legacy or
as known time. Introductions share 8,192 additional context code points per
passage, without a per-introduction cut. Historical clipped annotations may
complete their context from hash-verified retained text, without reindexing or
changing stored proofs. These reads share the legacy reader's request byte,
codepoint and deadline allowances and are included in `legacy_context_cost`;
missing or over-budget sources keep the original partial context. Occurrences are
bounded to 32 per passage and 128 records / 65,536 bytes per response, whole
records only, and the response bounds apply again after document and archive
results are interleaved. Warnings and `partial` from both namespaces are
combined.

The passage wording is repeated by design across `text`, `chunk_text`,
`indexed_text` and `source_spans[].quote`, for verification. A client that
forwards passages to a model should pass `rag_chunks[].text`, which already
renders identity, context status and quoted context; serializing every field
repeats each passage several times.

Each relation listed under an entity (`entities[].relations[]`) carries
`type`, `description`, the stored ends of the edge as `source` and `target`
(entity names, `null` when absent; no `"?"` placeholder) and `direction`
relative to the entity read: `outgoing`, `incoming`, or `self` for an edge from
an entity to itself. Only neighbours of the same memory are returned. Stored
relations need no re-extraction to report their ends.
Reads do not create either destination. `readOnlyHint=True`, `check_access` only — no
`manage`, no audit, no write. Strictly downstream / non-authoritative
(ADR-0010).

`scope` selects the corpus. `all` (default) is the contract above. `document`
or `mid_archive` reads that memory alone and never falls back to the other:
the query is 1 to 4,000 characters, `limit` is 1 to 20, and the response adds
`space_id` and `scope`. A response or row attributed to another memory is
refused, and an upstream failure is reported without its text. A `mid_archive`
read keeps the retained-capture observation above (`partial` and the
`archive_projection_pending` or `archive_projection_unavailable` warning). A
`document` read covers no archive and carries no such warning.

New documentary imports may yield source-bound observations. Documentary search
can return them in `documentary_observations.observations`. Each has a document
ID and references its original and extracted-text hashes in the shared
`documentary_observations.sources[doc_id]` table. Each row has a verbatim quote, Unicode code-point
offsets and, when supported, the source's speaker and date. The date is neither
an inferred effective date nor an ingestion timestamp. An observation's note is
a search hint. The quote is the evidence. `index_partial` indicates incomplete
extraction, verification or delivery. Ordinary document passages remain usable.
The supplement is bounded to 96 rows and 64 KiB. No chat call is made at retrieval.

In answer mode, supplemental sources have `observation: true`, the literal quote
as `passage`, and the derivation and anchors in `observation_evidence`.
The documentary corpus reports `observations_index_partial` and the count that
actually fitted the reader's context in `observations_supplied`. Source passage
numbers stay resolvable and ordinary excerpts keep their budget.

`answer_scopes` opts into answer mode: a list of one or both of `document` and
`mid_archive`, with `scope` and `limit` left at their defaults. Each listed
corpus is searched under its own scope. `mid_archive` is first searched over the
latest succeeded capture of each bank file only. When that search returns no
archive passage or the answer is `insufficient`, one second search covers the
archive's full history and one more chat completion answers from it, reusing the
documents already read; it replaces the first answer unless the first was better
(`ok` over `insufficient`, any answer over `unavailable`). An `unavailable` first
answer, or an archive search that covered full history because Graph Memory ignored
or refused the selection, gets no second search. The number of retrieved passages follows
`RAG_CHUNK_LIMIT` (eight by default), independently of the graph-entity `limit`.
Document-only questions use one search. The reader cites each supported part,
identifies remaining gaps, and reports unresolved conflicting versions with
their dates when the source provides them. A failed document search produces
an unavailable answer. A failed vector search returns `rag_unavailable: true`
while leaving graph results available to retrieval clients. A successful search with incomplete annotations or
context can still yield insufficient evidence; its partial flag stays visible.
All valid passages
from `rag_chunks[].text` are fitted together to the provider's context budget,
without a separate four-source or per-passage character cut. Then one chat completion
synthesizes a single answer from those excerpts: 25-second timeout, at most
1,000 output tokens for archive-only or mixed questions, no retry, and at most four answers at a time
(`status: busy` beyond that). For document-only questions the same excerpt
reservation is used. After fitting the exact payload, generation may use up to
16,384 tokens, bounded by the profile and remaining context. The 25-second
deadline, citations and 4,000-character visible answer limit stay unchanged. The question and the excerpts are sent to the
configured chat provider; this is the only `long_query` path that calls it.
Read access is checked again after retrieval and after synthesis, including the
second search and its synthesis. A successful single-corpus
answer also returns `answer_graph`. A bounded graph read resolves indexed mentions and relations
from its cited document IDs. When this read is unavailable, only the cited document nodes are
returned. Access is rechecked before returning the graph.

Excerpts are fitted to the provider's context window. A shortened excerpt has
`complete: false` and makes its corpus `partial`; evidence that cannot fit is
not sent and the answer is `unavailable`. The response holds `corpora`
(`scope`, `status` `ok`, `empty` or `unavailable`, and `partial`; a read
`mid_archive` entry adds `captures`, `latest` or `history`, naming the search
whose passages are returned), `answer`
(`status` `ok`, `insufficient` or `unavailable`, `text`, and `citations` as
excerpt numbers) and `sources` (the numbered excerpts the model read, with
`scope`, `document_id`, `filename`, `path`, `passage`, `complete`, `capturedAt` and
`ingestedAt`). A citation outside the supplied excerpts makes the answer
`unavailable`. While a corpus is `partial`, including a `mid_archive` corpus
with retained captures still pending, an `insufficient` answer does not prove
that the fact is absent. Nothing is stored.

```python
@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
async def long_query(
    space_id: str, query: str, limit: int = 10,
    scope: str = "all", answer_scopes: list[str] | None = None,
) -> dict:
```

---

### `long_ingest` ✏️ — net-new long-tier tool (no `graph_*` twin)

Canonical document ingestion as a first-class long-tier capability, **distinct
from the filename-keyed `graph_push` bank mirror**: documents are keyed by a
stable `source_path` (not the mutable bank filename) and carry an optional
SHA-256. The **engine plans; the server is not a blind proxy**.
`readOnlyHint=False`, `idempotentHint=True`. Three modes:

- `dry-run` (default) — returns the planned `{source_path, sha256}` set with
  **zero transport** (no GM client built; sha256 computed server-side when
  omitted, echoed when supplied);
- `check-remote` — read-only `SKIP` / `UPDATE` / `INGEST` plan, comparing each
  doc's sha256 against the remote via a single `document_list` (keyed by
  `source_path`; absent → `INGEST`). **No write calls.**
- `apply` — **deferred in v1**: returns `status: ok`, `applied: false`, and a
  structured reason. No blind ingestion write from the tool.

```python
@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, idempotentHint=True))
async def long_ingest(
    space_id: str,
    documents: list[dict],   # each: {source_path, content|content_base64, sha256?}
    mode: str = "dry-run",   # dry-run | check-remote | apply
    include_volatile: bool = False,
) -> dict:
```

**Volatile guard (tool layer, ADR-0010):** a doc whose `source_path` basename is
a configured volatile file (`GRAPH_PUSH_VOLATILE_FILES`: `activeContext.md` /
`progress.md`) is **rejected by default on every mode** (including dry-run). The
`include_volatile=True` opt-in requires the `manage` permission and emits a
structured `long_ingest_volatile_optin` audit event **after** the gate (a refusal
never audits). The engine/bridge stay pure pass-through; the guard, the `manage`
gate, and the audit live only in the tool layer. Strictly downstream /
non-authoritative — never on the commit / rollback / audit / recovery path.

All modes require at least `write`; `include_volatile=True` requires `manage`
even when the request contains no volatile document.

---

### `long_ingest_async` 🛠️ — net-new async ingest tool

Submits a batch of canonical documents to be ingested asynchronously into long-term memory.
`readOnlyHint=False`, `idempotentHint=False`. Requires `manage` permission.
Rejects volatile documents by default (`activeContext.md`, `progress.md`), unless `include_volatile=True` is explicitly specified with `manage` permission (which records an audit event).

```python
@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, idempotentHint=False))
async def long_ingest_async(
    space_id: str,
    documents: list[dict],
    options: Optional[dict] = None,
    include_volatile: bool = False,
) -> dict:
```

Each document requires `filename`, a stable `source_path` business key,
`content_base64`, and a hexadecimal `sha256` of the decoded bytes. Optional
fields are `metadata` and `source_modified_at` (ISO 8601). Unlike the
`long_ingest` planning helper, this async path does **not** convert a plain
`content` field or compute a missing checksum for the caller. For example,
after preparing the bytes locally:

```python
import base64
import hashlib

source = b"# Project overview\nA small example for long-term discovery.\n"
arguments = {
    "space_id": "my-project",
    "documents": [{
        "filename": "overview.md",
        "source_path": "docs/overview.md",
        "content_base64": base64.b64encode(source).decode("ascii"),
        "sha256": hashlib.sha256(source).hexdigest(),
    }],
    "options": {"replace_existing": False},
}
# Submit `arguments` through your MCP client's long_ingest_async call.
```

`options.replace_existing` is a boolean (default `false`) shared by the batch.
`options.ontology` accepts a registered ontology name or valid YAML override;
`ontology_yaml` is a fallback alias when `ontology` is absent. Validate a
custom schema with `ontology_validate` before submitting.

**Delivery scope:** chosen-ontology document ingestion is supported in 1.6.0.
Supported delivery of automatic document ingestion is planned for **1.7.0**.
The contract below describes its existing path.
Automatic ontology for MID archives is part of 1.6.0 and remains independent.

This document-ingestion choice does not configure or replace the automatic
catalogue for MID archives. For an empty document memory,
`options={"ontology": "auto"}` constructs one catalogue
from the **complete initial batch**. Hivemind inventories all supported text,
selects up to eight diverse D1 passages and four complementary D2 passages,
extracts sourced assertions, constructs O1, and replaces it with a complete O2.
The validated catalogue is frozen before the first document enters the graph.
Small corpora use the available distinct passages; a missing D2 adds no artificial
call. Parsing and inference run in the existing background worker, not the
submission request. Invalid batches are rejected before any document is queued.

The frozen catalogue becomes the memory default. **Omit `ontology` on later
batches** to use it without recalibration. Automatic mode requires an idle,
empty memory, except for an identical resubmission of its initial batch. It
does not change an existing populated graph or merge ontologies. Names matching
`auto_[0-9a-f]{16}` identify persisted automatic defaults and are reserved.
At freeze, the superseded `ontology_uri` is cleared; the effective YAML is
retained on the Memory node and in its backup. The initial S3 ontology config
remains as provenance: reindex recognizes exactly one object matching the
original creation metadata and path, and still rejects other unreferenced
objects. Library lookups by name (`ontology_get(name=...)` and
`ontology_export`) do not resolve generated `auto_...` names; read the
applied catalogue with `ontology_get(scope="document")` instead.
Continuous graph/ontology/fact evolution is planned for V2; adding a batch
currently reuses the frozen catalogue, without implicit recrafting or
reclassification.
The existing exclusive maintenance boundary protects construction and each
automatic document against concurrent deletion/recreation. Admission is fail-fast
in both directions: another mutation can receive a busy refusal, or an automatic
job can fail if a mutation is already active. Resubmit failed documents after the
memory becomes idle.

After an interruption, resubmit the same initial sources, filenames and checksums:
successful construction calls are checkpointed in Graph storage and are reused;
document idempotence then skips completed documents. During unfinished construction,
checkpoints contain verbatim supporting passages and inherit the corpus's access
and retention requirements. They also retain the latest two validation-rejected
responses per logical call under private `construction.rejected_outputs`, with
their request and response fingerprints. Older refusal receipts keep their
fingerprints. This is diagnostic retention, not an admission or another retry;
the raw responses never enter usage, job status or logs. Their bytes and receipt
attribution are verified before resumption, and existing authorised checkpoint
backups support offline inspection. Freezing the catalogue removes the construction
ledger, its source quotations and its rejected responses. An abandoned, unfinished checkpoint remains
until a successful resumed freeze or explicit deletion of that memory; there is
no time-based expiry. The memory deletion path removes it with the Memory node.
The two-response bound is per logical call, not a total byte limit: unfinished
constructions with many refusals can retain up to two model-output bodies for
each call until freeze. The checkpoint is rewritten on each attempt and copied
into backups, so this increases storage/write cost and can reach the existing
snapshot capacity. No additional corpus-size cap or truncation is applied;
successful freeze or explicit memory deletion remains the cleanup boundary.
Cancelling the running construction job is cooperative: it stops before the next
provider attempt or freeze, after preserving any completed call. An in-flight
call may run until its configured extraction timeout (1,800 seconds by default in 1.6.1),
plus at most the next 8-second backoff. The cancelled job ends as `cancelled`;
remaining jobs needing its unfinished catalogue fail with a resubmission code. An incomplete construction
is tied to the resolved inference profile. Changing that profile or the initial
batch is refused rather than mixing results.

A failed preparation is one failure shared by the whole batch, not a separate
failure per document. Every job of the batch fails with the same `error` code
and carries the same `automatic_ontology.preparation` record:

- `status="failed"` and `scope="batch"`.
- `phase`, one of `admission`, `source_text`, `configuration`, `checkpoint`,
  `construction`, `extraction`, `catalogue` or `freeze`.
- The diagnosis: `code`, the normalized inference `category`,
  `rejection_reason`, the fixed `validation_reason` subcode, the provider `correlation_id`, `response_sha256` (a
  fingerprint, never the response), `logical_call_sha256`, and
  `logical_call_attempts`. That attempt count is cumulative across
  resubmissions.
- `admitted_calls`, the steps a resubmission reuses.
- `catalogue_frozen`: `false` once the state was read, `null` when admission
  failed before reading it.
- `resumable` and `resume_action`.

The resume actions form a closed list:

- `resubmit_same_batch` follows transient provider failures (`unavailable`,
  `timeout`, `rate_limited`, `invalid_response`, an exhausted per-run retry
  bound), a strictly rejected `invalid_output`, and a cancellation.
- `correct_cause_then_resubmit_same_batch` follows authentication, quota,
  incomplete or unexpected provider results, a missing chat profile, and
  storage failures. None of these changes the bound profile digest.
- `null` (with `resumable=false`) covers every other code. This includes
  identity, profile and checkpoint mismatches, a corrupt checkpoint, physical
  input or output limits, unusable sources and unknown codes.

`failure_reason` and `rejection_reason` remain at the top of
`automatic_ontology`. No source text, completion or provider message appears
in the record, the job or the logs. The shared failure is logged once, with no
traceback per document.

The four `rejection_reason` categories remain unchanged. `validation_reason`
distinguishes malformed JSON or extraction schema, unknown/duplicate/out-of-order
evidence references and mispaired quotations, catalogue schema/name/name-length,
empty/oversized description, duplicate/reserved name, type-count limit and
native ontology-size/validation refusals. These codes contain no source values.
The one corrective attempt receives the precise code, rather than the generic
instruction alone; transport retries and source integrity checks are unchanged.
Known duplicate or misordered references still refuse rather than being silently
sorted or deduplicated, and unknown references always refuse.

The wire catalogue schema and instructions announce the native limits and
entity-name grammar, including hyphens such as `Life-Event`. Auto policy keeps
nonblank descriptions, unique names ignoring case, uppercase relation names and
the runtime-reserved `Other`/`RELATED_TO` exclusions. New wire bindings preserve
the original source binding, canonical payloads and admitted-call keys of an
unfinished compatible checkpoint; a mismatch or corrupted evidence refuses
before inference. A completed frozen catalogue is not rewritten or migrated.
New constructions size catalogue batches against the actual wire request.
Existing unfinished checkpoints keep their historical canonical batching so
admitted catalogue calls retain their keys; an additive transport-bound marker
distinguishes the new sizing without re-keying historical work. An indivisible
fact with its complete evidence must still fit the physical input budget.

Resumption is always an explicit, separately billed operation: a writer
resubmits the identical initial batch. The server never resubmits, schedules a
retry or loops. Each resumed run keeps the per-call bounds:

- each provider attempt stays within the configured extraction timeout;
- adapter-flagged retryable `rate_limited`, `timeout` and `unavailable`
  outcomes get at most four attempts, with 2, 4 and 8 second backoff;
- a non-retryable outcome gets exactly one attempt; under ADR-0027 this covers
  every HTTP 5xx, including 529 overload;
- one correction answers a model form fault, and its receipt records
  `correction_of`.

Admitted calls are never requested again. Clients should bound their own
resubmissions with `logical_call_attempts`.

Each provider attempt is recorded as `interrupted` in Graph storage before the
request is sent. A save failure at that point stops before any paid call. A
process stop during the call leaves that receipt. The resubmission keeps it,
requests the unadmitted call again, and reports usage totals as unknown
(`null`) rather than understated. No document is written before the freeze, so
nothing else needs reconciliation. This does **not** turn the existing
`in_memory_best_effort` document queue into a durable queue: its job history is
lost on process restart. The existing document/queue capacity and supported
format limits still apply. Plan for peak RAM containing the decoded batch plus
its full parsed text and construction results: the 300 MB queued-byte default
is not a process-RAM limit, and parsed text can exceed source size. A document
with no extractable text fails automatic construction explicitly; there is no
silent fallback to `general`.
Admission refusals return `automatic_batch_not_admitted`; storage/coordinator
failures return `automatic_batch_infrastructure_failed`. If all jobs were admitted
before maintenance release failed, the response keeps their IDs and carries
`warning=automatic_batch_admitted_release_failed`; inspect those jobs and service
health rather than assuming the batch was rejected.

Both chosen and automatic catalogues restrict extraction labels to their effective
vocabulary, with explicit `Other`/`RELATED_TO` fallbacks. One correction is allowed
for a nonconforming output; another failure stops before a document graph write.
This also changes chosen-ontology ingestion: outputs previously degraded to generic
labels or skipped (including empty responses and invalid chunks) now fail the
document after one correction. The job reports `failed` with
`Invalid extraction for frozen ontology`; inspect the provider output contract
and resubmit after correcting the cause.
When a chunk's valid output uses relation endpoints it does not declare, up to two
targeted corrections of that chunk alone list those names; for each name the model
either declares it as an entity or explicitly withdraws the relations that use it.
The server never invents an entity, guesses an alias or drops a relation itself,
and a name neither declared nor withdrawn still makes the Graph refuse the whole
document (`unresolved_relation_endpoints`), as before. A chunk whose output needed
the format correction can still request one endpoint correction. A malformed
wire response to an endpoint request may be retried within the same two-correction
budget. A parsed complement with an invalid type or withdrawal is rejected.
For a frozen catalogue, the initial request and all corrections enumerate allowed
entity and relation types in the provider schema, including the built-in fallbacks.
Temporal facts use the same relation types. Graph still normalizes and validates
the response locally. At most three logical extraction calls are made per chunk,
including the first call. For a rejected chunk the diagnostic records its ordinal,
a bounded error category and the finish reason when available. It omits the
rejected response.
Job results include `ontology_diagnostics` counts, denominators and rates (0–1,
or null for an empty population), and `endpoint_correction` with the number of
targeted correction calls and of relations the model withdrew (counts only, also
reported when the Graph refuses unresolved endpoints). `Other` and `RELATED_TO`
measure residue, not semantic correctness. Construction metadata reports native token usage and elapsed
time; EUR cost is null when the provider supplies no price. Neither cost nor a
zero-residue objective gates ingestion.

Within one memory, duplicate handling uses the normalized `source_path` and
content checksum: unchanged, successfully ingested documents are `skipped`;
changed content is `changed_skipped` unless `replace_existing=true`. Matching
pending jobs are coalesced. **Changing only the ontology or metadata does not
force re-extraction**, even with `replace_existing=true`, because those fields
are not part of the duplicate key. This release does not provide an
ontology-change reindex through this tool; do not assume a resubmission
updated existing entities or relations.

The response includes `batch_id`, `counts`, `items` and `errors`.
`status="ok"` acknowledges submission, not successful ingestion of every
document: check per-item errors and follow the returned jobs with
`long_ingest_status` using each item's `job_id`, or filter `long_ingest_list`
with the returned `batch_id`. Do not resubmit
the batch merely to check its progress.

---

### `long_ingest_status` 🔑 — net-new async ingest tool

Retrieves the current execution status and progress of an asynchronous ingestion job.
`readOnlyHint=True`, `idempotentHint=True`. Requires `read` permission on `space_id`.

```python
@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True))
async def long_ingest_status(
    space_id: str,
    job_id: str,
    archive: bool = False,
) -> dict:
```

`archive=True` selects the already pinned MID archive, with the same access,
ownership and incarnation checks as `long_ingest_list(archive=True)`. It never
creates a destination or falls back to the primary memory. Missing bindings
return `archive_not_configured`; job IDs remain scoped to the selected memory.

---

### `long_ingest_list` 🔑 — net-new async ingest tool

Returns a paginated list of asynchronous ingestion jobs for the target space.
`readOnlyHint=True`, `idempotentHint=True`. Requires `read` permission on `space_id`.

`archive=True` lists jobs of the space's already pinned MID-capture archive
instead of the primary memory. It never provisions or rebinds an archive. A
space without one returns `status:"error"` with `reason:"archive_not_configured"`,
the normal first-use wait; `archive_unavailable` and
`archive_destination_changed` are real failures. Job history is best-effort and
never proves complete indexing.

```python
@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True))
async def long_ingest_list(
    space_id: str,
    batch_id: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    archive: bool = False,
) -> dict:
```

---

### `long_ingest_cancel` ✏️ — net-new async ingest tool

Requests cooperative cancellation of a queued or running asynchronous ingestion job.
`readOnlyHint=False`, `idempotentHint=True`. Requires `write` permission on `space_id`.

```python
@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, idempotentHint=True))
async def long_ingest_cancel(
    space_id: str,
    job_id: str,
) -> dict:
```

---

### long_reindex maintenance

**Hidden `manage` tool; no `graph_*` twin.**

Explicitly rebuilds one incompatible embedding projection from retained source
documents. The exact-name call is registered but intentionally absent from
normal `tools/list` discovery. It is synchronous, mutating and non-idempotent
(`readOnlyHint=False`, `idempotentHint=False`): keep the request open and never
automatically retry a timeout or ambiguous response. The internal bridge uses
a finite seven-day maintenance deadline instead of the ordinary 120-second
tool-call deadline; operator clients and proxies must still be configured for
the expected duration.

```python
@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, idempotentHint=False))
async def long_reindex(space_id: str) -> dict:
```

The tool checks current space access and `manage` before engine lookup. It then
accepts only an already-persisted embedded binding and maps `space_id` to the
deterministic internal `memory_id`; it never auto-binds, provisions, or follows
an external `graph_connect` override. The bridge makes exactly one internal
`memory_reindex` call. That internal-only Graph Memory tool retains its `write`
check and the embedded credential remains exactly `read,write`; the public
Hivemind boundary is what supplies the stronger operator-only `manage` gate.

Only an initial collection state of exactly `reindex_required` is accepted.
`missing`, `ready`, and `unavailable` are not maintenance inputs. Operators must
first quiesce writers and invoke the tool only in a deliberate maintenance
window. Admission fails fast if the per-memory ingest queue is not idle, an
ordinary mutation is active, or another maintenance request owns the memory;
once requested, new same-memory mutation admissions fail fast. The gate is
process-local and per exact `memory_id`, consistent with the one-active-Graph-
runtime scope.

This tool targets the documentary namespace. Use `long_archive_reindex` for
the separate MID archive namespace. An unavailable archive does not prevent
documentary query/search/list results, which are marked partial as described above.

The rebuild never uses existing vectors as source truth. It requires an exact
match between succeeded Neo4j `Document` rows and retained S3 source objects:
every document resolves to one object, multiple documents may share that same
verified object, and no unreferenced ordinary object is accepted. It verifies
namespace, metadata, size and SHA-256 over downloaded bytes, and validates then
excludes the known per-memory ontology artifact. Each source
is extracted and rechunked under a frozen chunker signature; regenerated chunk
count and contiguous indexes must exactly equal the stored per-document count.
All embedding batches must agree on normalized model evidence before they are
written to a uniquely attributable shadow collection.

The shadow is exhaustively read with vectors and payloads. Collection identity,
dimensions, cosine distance, finite vector components, exact point count,
scalar memory/document ownership, and complete per-document chunk indexes must
all match. Immediately before activation, the service recaptures the source
inventory, chunker signature, embedding profile, and active-target snapshot.
It then performs one final atomic Qdrant alias batch against the stable
per-memory active alias. The batch is the final mutation; only alias, identity,
and point-count reads follow it.

Within a valid internal response, failure before that batch leaves the previous
target active. The public bridge must be more conservative: once the
non-idempotent internal dispatch begins, a transport exception or malformed
response cannot prove whether the batch ran. It therefore reports
`phase="activated"`, `activated=true`, and `active_state="unavailable"` even
when the operation id and counts are unavailable. Treat that envelope as
possible activation and retry-unsafe; there is no rollback, cleanup, or
automatic retry. Old active collections and every created shadow remain
attributable and retained. This operation provides no online/live reindex,
zero-downtime guarantee, cross-process or HA fencing, crash resume, automatic
orphan cleanup, backup/restore repair, retention, deletion, or other general
long-data lifecycle behavior.
After active-alias activation, `memory_delete` fails closed without cleanup
because whole-memory lifecycle recovery for that state is not yet implemented.

After access and `manage` authorization succeed, every outcome uses exactly this
bounded, redacted nine-field shape; extra/malformed internal fields become
`reason="invalid_result"`:

```json
{
  "status": "ok | error",
  "phase": "admission | snapshot | rebuild | validate | pre_switch | activated | verified",
  "reason": null,
  "operation_id": "32 lowercase hex characters or null",
  "source_documents": 0,
  "source_chunks": 0,
  "vectors_written": 0,
  "activated": false,
  "active_state": "missing | ready | reindex_required | unavailable"
}
```

Success is only `status="ok"`, `phase="verified"`, `reason=null`, a non-null
operation id, `0 < source_documents <= source_chunks`, equal chunk/vector counts,
`activated=true`, and `active_state="ready"`. Maintenance error reasons are
restricted to:

```text
active_target_changed, activation_unverified, backend_unavailable,
binding_unavailable, chunking_config_changed, chunking_config_unavailable,
embedding_failed,
embedding_identity_changed, embedding_invalid, embedding_profile_changed,
initial_state_invalid, invalid_result, maintenance_unavailable, namespace_busy,
post_switch_unverified, shadow_collision, shadow_creation_failed,
shadow_invalid, shadow_write_failed, source_changed,
source_chunk_accounting_mismatch, source_chunking_failed, source_chunks_empty,
source_document_duplicate, source_extraction_failed, source_hash_mismatch,
source_inventory_empty, source_inventory_invalid, source_inventory_unavailable,
source_metadata_mismatch, source_object_duplicate, source_object_mismatch,
source_object_unavailable, source_ownership_invalid, source_size_limit_exceeded,
source_size_mismatch,
source_status_invalid, reindex_failed, runtime_unavailable, space_not_found,
unsupported_runtime
```

Authorization denials remain the standard auth envelope because they precede
the operation. Before internal dispatch, space/binding/storage/client failures
use `phase="admission"`, a null operation id, zero counts, `activated=false`,
and `active_state="unavailable"`; reasons include `space_not_found`,
`unsupported_runtime`, `binding_unavailable`, `runtime_unavailable`, and
`reindex_failed`:

```json
{
  "status": "error",
  "phase": "admission",
  "reason": "binding_unavailable",
  "operation_id": null,
  "source_documents": 0,
  "source_chunks": 0,
  "vectors_written": 0,
  "activated": false,
  "active_state": "unavailable"
}
```

After dispatch begins, transport/timeout failures use `runtime_unavailable`,
other dispatch exceptions use `reindex_failed`, and a malformed backend result
uses `invalid_result`. All three use this conservative retry-unsafe envelope:

```json
{
  "status": "error",
  "phase": "activated",
  "reason": "runtime_unavailable",
  "operation_id": null,
  "source_documents": 0,
  "source_chunks": 0,
  "vectors_written": 0,
  "activated": true,
  "active_state": "unavailable"
}
```

A valid internal post-switch error also uses `phase="activated"`,
`activated=true`, and `active_state="unavailable"`, but may preserve its
operation id and counts. No result includes backend, provider, source,
collection, endpoint, or vector values.

### `long_archive_reindex` 🛠️ — rebuild the pinned MID archive index

Hidden, manage-only, synchronous, and non-idempotent. It accepts only
`space_id`, resolves the already-pinned MID archive through the embedded
binding and incarnation guards, and calls the same bounded Graph maintenance
operation with the archive memory ID. It returns the same verified/refused/
uncertain maintenance envelope as `long_reindex`. An absent, changed, or
custom destination is refused. The documentary index is independent.

The worker and `mid_archive_retry` hold affected captures when their archive
index reports `reindex_required`. Status reports the live
`archive_reindex_required` hold with the safe reason and the
`long_archive_reindex` operator action separately from durable retry history.
For the Portal, CLI, and post-change procedure, see
[Memory operations](MEMORY_OPERATIONS.md#compaction-preimages-and-mid-archive-projection).

---

### `long_ontology_set` 🛠️ — choose the ontology for an empty corpus

Hidden and manage-only. Supply `space_id`, a `scope` of `document` or
`mid_archive`, `ontology` as `auto` or a library model name, and the opaque
`expected_selection` from the current scoped ontology response. Core
resolves the corpus and the service rechecks that the selection is current
and the corpus is unused before changing its definition.

---

Creation-time ontology contract (1.7.0): `ontology_list`, `ontology_get(name=...)`
and `ontology_validate` accept an explicit empty `space_id` for the shared model
library, requiring **manage** permission. A nonempty `space_id` keeps its existing
read/access check. Reading an applied ontology with `scope` always requires a
space; no namespace is provisioned by any of these reads. The permission fixture
records both exhaustive parameter branches; its `default: public` is the AST
walker's unconditional-floor notation, not an unauthenticated endpoint.

### `ontology_list` 🔑 — net-new ontology tool

Lists available domain ontologies registered in Graph Memory.
`readOnlyHint=True`, `idempotentHint=True`. Requires read permission on `space_id`.

```python
@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True))
async def ontology_list(space_id: str) -> dict:
```

---

### `ontology_get` 🔑 — net-new ontology tool

Retrieves the YAML schema and normalized metadata of a specific domain ontology by name,
or the default ontology a space actually applies.
`readOnlyHint=True`, `idempotentHint=True`. Requires read permission on `space_id`.

Parameters (exactly one of `name` or `scope`):
- `name` (`str`, optional): Library ontology name. Generated `auto_...` names are
  not library entries and are not resolved here.
- `scope` (`str`, optional): `document` reads the default catalogue of the space's
  documentary memory; `mid_archive` reads the catalogue of its pinned MID-archive
  memory. The server resolves the namespace from the space binding; no caller
  memory identifier is accepted or returned. Unbound spaces are not provisioned.

With `scope`, a success returns `status: ok`, `space_id`, `scope`, `kind`
(`named` for a library ontology, `automatic` for a generated catalogue),
`frozen` (`true` only for a frozen automatic catalogue), `name`, `version`,
`description`, `entity_types_count`, `relation_types_count`, the YAML `content`,
and the derived/non-authoritative LONG marker. An automatic catalogue is returned
only once frozen and only when its `auto_` label matches the content hash; its
construction checkpoint and source passages are never returned. A space without a
pinned archive returns `reason: archive_not_configured` for `mid_archive`; an
unbound space returns its binding error, and a changed or unverifiable archive or
an unreadable catalogue returns an error, never a substitute. This is the memory default: a batch submitted with its own ontology
override may have extracted some documents with another catalogue. The scoped
read requires the bundled Graph Memory backend; an older external backend that
lacks the memory-scoped read returns an error.

```python
@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True))
async def ontology_get(
    space_id: str,
    name: Optional[str] = None,
    scope: Optional[str] = None,
) -> dict:
```

---

### `ontology_validate` 🔑 — net-new ontology tool

Performs strict, fail-closed validation of an arbitrary ontology YAML payload against structural, typing, integrity, and size limits (`MAX_ONTOLOGY_BYTES = 512 KiB`).
Returns `status: ok`, `valid: true/false`, normalized `yaml_content`, computed `sha256`, entity/relation counts, and structured `errors` / `warnings`.
`readOnlyHint=True`, `idempotentHint=True`. Requires read permission on `space_id`. Backend validation is a pure function without I/O.

```python
@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True))
async def ontology_validate(space_id: str, content_yaml: str) -> dict:
```

---

### `long_document_list` 🔑 — net-new long memory document catalog tool

Lists indexed documents and MID archives in long memory for a space with
pagination and filters. Reading this catalog does not provision an archive namespace.
`readOnlyHint=True`, `idempotentHint=True`. Requires read permission on `space_id`.

Parameters:
- `space_id` (`str`, required): Target space identifier.
- `limit` (`int`, optional, default 50): Maximum items to return (1-100).
- `offset` (`int`, optional, default 0): Items offset.
- `status` (`str`, optional): Optional filter by ingestion status (e.g. `succeeded`, `failed`).
- `query` (`str`, optional): Optional text search on filename or `source_path`.
- `origin` (`str`, optional): `document` lists only the documentary memory;
  `mid_archive` lists only the pinned MID archive. Omitted, both are listed,
  documentary rows first.

Returns `status: ok`, `space_id`, `count`, `total_count`, `limit`, `offset`, and a list of `documents` with their `origin` (`document` or `mid_archive`), `document_id`, `filename`, `sha256`, `source_path`, `repo_path`, `source_modified_at`, `ingested_at`, `ingestion_status`, `chunk_count`, `size_bytes`, `text_length`, and `content_type`.
`origin` is set by the server from the namespace that returned the row; clients
do not need to infer it from identifiers or paths. Unfiltered listings of a
space with an archive also keep their existing per-row `memory_id`.

If the archive is unavailable, the documentary listing is returned with
`partial: true` and explicit `warnings` with `scope: mid_archive`. Its counts
describe the available documentary listing, not a complete archive inventory.
With `origin: document` the archive is not read and no archive warning is
added. With `origin: mid_archive`, a bound space without a pinned archive returns
an empty page; an unbound or disconnected space returns its binding error, and
an unavailable, changed or unverifiable archive returns an error, never an empty
page. When the binding metadata can no longer locate an existing archive pin,
including a missing space creation timestamp or one that is not exactly the
UTC value Hivemind writes (`YYYY-MM-DDTHH:MM:SS[.ffffff]+00:00`, valid and
round-tripping unchanged through ISO parsing), the
archive is reported unavailable (`archive_unavailable`), including as a
`partial` warning on merged listings and retrieval; such metadata never pins a
new archive either.

```python
@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True))
async def long_document_list(
    space_id: str,
    limit: int = 50,
    offset: int = 0,
    status: Optional[str] = None,
    query: Optional[str] = None,
    origin: Optional[str] = None,
) -> dict:
```

---

### `long_document_get` 🔑 — net-new long memory document lookup tool

Retrieves indexed document or MID archive metadata and optional content by
`document_id` or canonical `source_path`, within the same space.
`readOnlyHint=True`, `idempotentHint=True`. Requires read permission on `space_id`.
A documentary match remains readable when archives are unavailable. If the
lookup requires the archive and that namespace is unavailable, it returns an
error rather than claiming the document does not exist.

Parameters:
- `space_id` (`str`, required): Target space identifier.
- `document_id` (`str`, optional): Internal document UUID.
- `source_path` (`str`, optional): Stable canonical source path of the document.
- `include_content` (`bool`, optional, default False): Download and include content from storage.
- `content_format` (`str`, optional, default `text`): Choose `raw` to return the exact original bytes as base64.

On success, returns `status: ok`, `space_id`, and a `document` dictionary with
metadata, including its `origin` (`document` or `mid_archive`) from the namespace
that answered. With `include_content=True`, readable text is returned in `content`;
binary files use extracted text when available, or the original bytes in
`content_base64` with `content_format: raw` when extraction is unsupported or
cannot read the file (including malformed PDFs). Explicit `content_format: raw`
returns the original bytes in `content_base64` for text and binary documents.
Content fields are also
available at the top level. Metadata-only requests do not download the file.

If content is requested but the storage URI is absent, null or empty, or if the
download or extraction raises an exception, the tool returns
`{"status": "error", "message": "Document content could not be read."}`
without document metadata or content fields. Missing storage references cause no
storage access; metadata-only requests still succeed. The read does not delete,
change or reingest the indexed source. Document text is never interpreted as an error
message: literal text such as `[S3 read error: example]` is preserved.

This contract applies to the bundled Graph Memory backend shipped with this
release. Upgrade that backend together with Hivemind; an older backend selected
through the advanced external override may still return its legacy read-error
text as successful content, which the facade cannot reliably distinguish from
a real document containing the same text.

```python
@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True))
async def long_document_get(
    space_id: str,
    document_id: Optional[str] = None,
    source_path: Optional[str] = None,
    include_content: bool = False,
) -> dict:
```

---

## 7. Backup — Backup & Restore

> → All `backup_*` tools are **cross-cutting** and keep historical names only (no
> tiered alias). Shared-space restore is governed by accepted ADR-0014: normal
> restore refuses Hivemind-marked targets, while an explicit unsafe-recovery
> mode performs the forward-forcing choreography described below.

### `backup_create` ✏️

Creates a complete snapshot of the space on S3.

```python
@mcp.tool()
async def backup_create(
    space_id: str,
    description: str = ""
) -> dict:
```

---

### `backup_list` 🔑

Lists available backups. If `space_id` is empty → lists all accessible backups.

```python
@mcp.tool()
async def backup_list(space_id: str = "") -> dict:
```

---

### `backup_restore` 🛠️ (manage) — destructive — `confirm=True`

Restores a space from a backup. The caller must have access to the target space,
pass `check_manage_permission()`, and set `confirm=True`.

For a non-Hivemind/local target, the inherited path requires the space not to
exist (`_meta.json` absent). For a target classified `hivemind_healthy`,
`hivemind_blocked`, `unsafe`, or `resync_required`, restore is refused by
default. The only override is the advanced MCP-only disaster-recovery path
`unsafe_recovery=True`; the normal CLI and admin console deliberately do not
send this flag.

With analytics enabled, restoring an absent space first records a new analytics
generation for it and reads it back, so analytics collected before a deletion is
never shown again. If that write fails, the restore copies nothing and returns
`status: "error"` with `code: "analytics_generation_unavailable"`; retry once
storage is healthy. Analytics is never part of a backup or a restore.

Restore is data-only and never recreates token access. If the target was
successfully removed with `space_delete`, every prior allowlist scope is gone:
a global/bootstrap administrator must perform the restore, verify the restored
objects, and re-grant each intended non-admin token. A persisted global admin
uses `space_invite_token`; bootstrap has no persisted actor hash and uses
`admin_update_token` or `admin_bulk_update_tokens` with `space_ids_add`.
Do not delete and recreate a restored space as an access repair; that destroys
the restored data.

```python
@mcp.tool()
async def backup_restore(
    backup_id: str,          # Format: "space_id/timestamp"
    confirm: bool = False,   # Must be True to confirm
    unsafe_recovery: bool = False
) -> dict:
```

Before its first durable mutation, unsafe recovery refuses corrupt critical
live or backup state, a missing local node identity, a backup bank pointer ahead
of the live pointer, a non-leader Mesh worker, an active source pairing, or a
concurrent membership advance. Passing `unsafe_recovery=True` never bypasses
those fail-closed checks.

After preflight, the first durable state is a `RESYNC_REQUIRED` marker and
event. The choreography then:

1. replaces membership with the local node at
   `max(live_epoch, backup_epoch) + 1` so old peers must re-enrol;
2. advances the term to `max(live_term, backup_term) + 1` and fences the old
   token holder;
3. publishes the restored bank as `live_bank_version + 1` through
   `CommitRuntime.stage_commit()` and `apply_commit()`;
4. unions live and backup tombstones, drops the old queue, purges ACKs, and
   prunes watermarks to the replacement membership;
5. excludes the backup's historical `_hivemind/` state from the final copy and
   leaves the node `resync_required` for explicit operator recovery.

Success therefore means that the forward-forced snapshot was durably applied;
it does **not** mean that the shared space is healthy or converged.

> Historical matrix said 👑 admin; code calls
> `check_manage_permission()`. Documented as `manage`; the original spec recorded
> `admin` as its conservative minimum. `admin` still inherits `manage`; neither
> role bypasses the target-space allowlist, `confirm`, or recovery preflight.

---

### `backup_download` 🔑

Downloads a backup as a tar.gz archive (base64).

```python
@mcp.tool()
async def backup_download(backup_id: str) -> dict:
```

---

### `backup_delete` 🛠️ (manage) — destructive — `confirm=True`

Deletes a backup. `destructiveHint=True`; requires `confirm=True`; gated by
`check_manage_permission()`.

Compaction preimages (`timestamp-<32hex operation_id>`) are retained, including
existing 1.5.x preimages and incomplete attempts. Their deletion returns
`{"status":"error","error":"compaction_preimage_protected",...}` before any
storage operation. Ordinary timestamp-only snapshots remain deletable.

```python
@mcp.tool()
async def backup_delete(
    backup_id: str,
    confirm: bool = False    # Must be True to confirm
) -> dict:
```

> Historical matrix said 👑 admin; code calls
> `check_manage_permission()`. Documented as `manage`; the original spec recorded
> `admin` as its conservative minimum.

---

## 8. Admin — Token Management & Maintenance

> → All `admin_*` tools are **cross-cutting** and keep historical names only (no
> tiered alias). All require `admin` scope (`check_admin_permission()`).

### `admin_configuration` 👑

Hidden, read-only deployment-admin catalogue and inert `.env` preview. Omit
`changes` to observe, or supply changed environment keys with typed prospective
values (`null` requests removal). Secrets and fixed/inactive fields cannot be
exported. LONG reports its own consumed configuration; unavailable sections
never use substitute defaults. No deployment file, runtime setting or service
is changed. See [Portal Configuration](PORTAL_CONFIGURATION.md) for sources,
validation, precedence, restarts and space-override semantics.

### `admin_audit_recent` 👑

Returns the newest console/auth audit entries from a bounded, per-instance
in-memory ring. It is a best-effort operator view since the last process
restart, **not** a persistent or complete audit trail. Only four event types are
captured: `admin_tool_call`, `login_success`, `login_failed`, and
`auth_rejected`. MCP `/mcp` tool calls are not captured.

```python
@mcp.tool()
async def admin_audit_recent(
    limit: int = 50,  # Clamped to 1..500; one call can return the full ring
) -> dict:
```

The response contains `status`, `entries`, `total`, `capacity`, and
`scope_note`, with entries newest first. Each entry has
exactly `ts`, `event`, `tool`, `arguments_keys`, `client`, and `auth_type`.
Argument **values and space IDs are never stored**. Keys are syntax-filtered,
redacted when unknown/secret-like, and bounded; unknown tools and control
characters are redacted. JSON-content budgets are 32 bytes per argument key,
64 for `tool`, 64 for `client`, and 24 for `auth_type`; at most 16 keys plus
an overflow marker are retained, subject to the final 900-byte serialized-entry
budget. The buffer capacity is configured by `ADMIN_AUDIT_RING_SIZE` (default 500,
validated `1..500` at startup), and the complete configured ring fits a single
response under the default 512 KB response limit.

> → No tiered alias (cross-cutting). `readOnlyHint=True`, but
> access still requires the `admin` permission.

---

### `admin_create_token` 👑

Creates a new authentication token through the global admin/bootstrap path.
Its authorization and input role remain compatible; the response
adds the full canonical `token_hash`. Unlike
`token_create`, it can create an admin token and can assign an initial
`space_ids` snapshot/list to a non-admin target. An admin target is global by
permission: its input scope is ignored and persisted as `[]` so a later
downgrade cannot activate a dormant allowlist. Managers must use
`token_create` instead.

```python
@mcp.tool()
async def admin_create_token(
    name: str,               # Descriptive name
    permissions: str,        # Explicit subset of read/write/manage/admin
    space_ids: str = "",     # non-admin: empty=none, */all=snapshot; admin: ignored/stored []
    expires_in_days: int = 0, # 0 = no expiration
    email: str = ""          # Optional owner metadata
) -> dict:
```

The token is hashed with SHA-256 before storage in `_system/tokens.json`.
Success returns the plaintext `token` and its canonical full `token_hash`
additively in the same one-time response. The plaintext is never stored;
clients should save both because `space_invite_token` requires the exact hash.
`expires_in_days` follows the same strict contract as `token_create`: a
non-boolean integer `>= 0`, representable as a datetime, with `0` alone meaning
no expiration. Invalid or overflowing values are rejected before S3 access,
lock acquisition, or secret generation.

If the registry PUT fails, the service re-reads the store before classifying
the outcome. A matching exact record is normal success. A conclusive absence is
`status:"error"` and returns no credential. An unreadable post-state or a
conflicting record is `status:"partial"`, `recovery_required:true`, and still
returns the one-time plaintext plus `token_hash` so the credential can never be
orphaned. Partial is not success and must not be retried until an admin inspects
that exact hash.

Token-store v2 enforces `space_ids=[]` for every admin entry. The one-shot v1
migration clears legacy admin scopes (including revoked entries). Single and
bulk promotion to admin clear scopes; downgrade from admin starts from `[]` and
applies only an explicit replacement/delta supplied in the same operation.
If admin creation receives a non-empty `space_ids`, success returns
`scope_normalized:true` plus `info` and still persists/returns `space_ids:[]`.

---

### `admin_list_tokens` 👑

Lists metadata of all tokens (never the token itself in clear text).

```python
@mcp.tool()
async def admin_list_tokens() -> dict:
```

---

### `admin_revoke_token` 👑 — destructive

Revokes a token (permanently disables it). `destructiveHint=True`. Marks the token
inactive without removing it from `tokens.json`. Accepts the hash with or without a
`sha256:` prefix (min 16 hex chars). Gated by `admin` scope (no `confirm` param).

```python
@mcp.tool()
async def admin_revoke_token(token_hash: str) -> dict:
```

---

### `admin_delete_token` 👑 — destructive

Physically removes a token from the registry (`tokens.json`) — unlike
`admin_revoke_token`, which only marks it inactive. Irreversible.
`destructiveHint=True`. The bootstrap key (env var) is never in `tokens.json` and
cannot be deleted. Gated by `admin` scope (no `confirm` param).

```python
@mcp.tool()
async def admin_delete_token(token_hash: str) -> dict:
```

> Implemented in `admin.py:223`. → No
> tiered alias (cross-cutting).

---

### `admin_purge_tokens` 👑 — destructive — `confirm=True` for total purge

Bulk-purges tokens. By default (`revoked_only=True`) deletes only revoked tokens
(routine cleanup, allowed without `confirm`). With `revoked_only=False` it deletes
**all** tokens (full reset) and **requires `confirm=True`** (a guard against
leaving the server bootstrap-key-only). `destructiveHint=True`. The bootstrap key
is unaffected.

```python
@mcp.tool()
async def admin_purge_tokens(
    revoked_only: bool = True,   # True = revoked only, False = all tokens
    confirm: bool = False        # Required True when revoked_only=False
) -> dict:
```

> Implemented in `admin.py:265`. → No
> tiered alias (cross-cutting).

---

### `admin_update_token` 👑

Updates a single token's `permissions`, `email`, and/or authorized `space_ids`.
Three mutually-exclusive `space_ids` modes:
(1) no change; (2) full replacement via `space_ids` (CSV, or `*`/`all` snapshot —
risk of silent revocation); (3) idempotent delta via `space_ids_add` /
`space_ids_remove` (remove applied before add). Returns `warning_no_access` if the
update leaves the token with no readable space.

Under the v2 admin-empty-scope invariant, promotion to admin clears the
allowlist. Downgrade from admin starts from `[]`; absent an explicit scope
operation the resulting non-admin token is unscoped.

```python
@mcp.tool()
async def admin_update_token(
    token_hash: str,
    space_ids: str = "",         # REPLACE mode (CSV or "*"/"all"); empty = no change
    permissions: str = "",       # CSV subset; standard profiles through "read,write,manage,admin"; empty = no change
    email: str = "",             # New owner email; empty = no change
    space_ids_add: str = "",     # DELTA mode: spaces to add (CSV, idempotent)
    space_ids_remove: str = ""   # DELTA mode: spaces to remove (CSV, idempotent)
) -> dict:
```

> Implemented in `admin.py:332`. → No tiered alias (cross-cutting).

---

### `admin_bulk_update_tokens` 👑

Updates **many** tokens in one call. Selects tokens by an AND-combination of
filters (at least one required): `names` (exact CSV), `name_contains`
(case-insensitive substring), `has_space` (exact, case-sensitive `space_id`
membership). Applies `permissions`, `email`, and/or idempotent `space_ids_add` /
`space_ids_remove` (the `*`/`all` sugar is forbidden here). Revoked tokens are
excluded unless `include_revoked=True` (default `False`).

The same transition invariant applies in bulk: promotion clears scopes;
downgrade from admin applies any delta to `[]`, never to a dormant allowlist.

```python
@mcp.tool()
async def admin_bulk_update_tokens(
    names: str = "",             # Exact token names (CSV) — filter
    name_contains: str = "",     # Case-insensitive name substring — filter
    has_space: str = "",         # Tokens whose space_ids contain this space_id — filter
    permissions: str = "",       # New permissions to apply; empty = no change
    email: str = "",             # New email to apply; empty = no change
    space_ids_add: str = "",     # Spaces to add (CSV, idempotent)
    space_ids_remove: str = "",  # Spaces to remove (CSV, idempotent)
    include_revoked: bool = False # Include revoked tokens in the selection
) -> dict:
```

> Implemented in `admin.py:439`. Not
> destructive (mutation only; never deletes a token). → No tiered alias (cross-cutting).

---

### `admin_gc_notes` 👑 — destructive — `confirm=True` (else dry-run)

Garbage Collector: identifies and processes orphaned notes (older than `max_age_days`).
`destructiveHint=True`. `confirm=False` is a dry-run; `confirm=True` executes.
`max_age_days` is an integer greater than or equal to zero.

```python
@mcp.tool()
async def admin_gc_notes(
    space_id: str = "",                    # Target space (empty = all spaces)
    max_age_days: int = 7,                 # Threshold in days
    confirm: bool = False,                 # False = dry-run, True = execute
    delete_only: bool = False,             # If True + confirm: destructive delete
    expected_eligible_set_token: str = "", # Native: required for both modes
    note_keys: list[str] | None = None,    # Native explicit exact key selection
    resolve_partial: bool = False,        # Native explicit retain/close review
    expected_resolution_token: str = ""   # Retain review's exact confirmation
) -> dict:
```

Prepared AUTH17 uses a managed deployment operator with actual target
manage/read/write and current fences. Its dry-run returns `selected_sources`
(note IDs/validated attribution or typed unclaimed origin, plus content hashes)
and a `gc-set-v2:` token bound to the requester, deployment, purpose and mode.
Both confirmed modes require that token and reject changed content/attribution.
Default selection retains unclaimed legacy; explicit `note_keys` selects their
exact reviewed set. Bootstrap refuses until a managed operator is issued.

The server notice has version3 `operator-internal` attribution from retained
internal inventory; requester and subjects are separate. Owned conditional
PUT/DELETE and exact receipts govern creation/cleanup. Responses expose exact
`deleted_note_keys` and `effect_refs`; no count-to-prefix fallback applies.
Restart/retry never duplicates or removes a replaced notice. An unacknowledged
effect or partly applied provider run returns recovery-required; delete-only
can resume exact acknowledged deletions without widening the selected set.
After audited NoSubmit recovery, consolidation may resume already-admitted
source deletes using exact preimages/receipts without repeating inference.
A bank PUT alone never authorizes deleting sources without admitted delete intent.

For a changed source or incomplete delete intent, use `resolve_partial=True`
with the original `expected_eligible_set_token` and target `space_id` (empty
means all spaces in that job). The current managed operator needs manage/read/write
on every target; the original requester's identity remains historical.
The dry-run returns `mode="retain-dry-run"`, `observed_preimages`,
`retained_note_keys` and `resolution_confirmation_token`. Confirm with the same
arguments plus `confirm=True` and `expected_resolution_token`; any source/hash
or operator change invalidates the confirmation. `delete_only` and `note_keys`
cannot be combined with this operation. It retains bytes and existing bank
effects; it does not undo consolidation. Review the bank before a new
consolidation to avoid repeating already-applied content.

The terminal record is a version3 operator-internal notice written through the
ordinary owned conditional PUT/ticket/ACK path. Its closed context preserves
the original selection/token and current observed hashes/requester. Only the
exact settled physical audit PUT unlocks fresh GC scans, including after cold
restart; an audit's own NoSubmit resolution never unlocks them. No source or
old notice is deleted. Responses keep `retained_note_keys` separate from
receipt-proven `deleted_note_keys`; an exact retry has no new effect. The audit
notice and original proofs remain retained for #777's separate retention policy.
Live retirement and cold subset validation group the terminal audit with its
target token, so a later target ticket pins both. A local audit PUT refusal
returns structured `reason="control_recovery_required"` without effect claims.
This prepared native path does not claim full AUTH17 activation or release.

The following legacy response contract remains compatible:

**3 modes**:
1. `confirm=False` (default): **DRY-RUN** — scans and reports orphaned notes,
   strips their raw keys, and returns an opaque `eligible_set_token` for the
   exact eligible-key set.
2. `confirm=True`: **CONSOLIDATES** only the selected orphaned-note keys via
   LLM (with a "⚠️ GC forced consolidation" notice); fresh notes from the same
   agent are not widened into the run.
3. `confirm=True, delete_only=True`: **DELETES** without consolidation (data
   loss) only when `expected_eligible_set_token` exactly matches a fresh,
   lock-protected scan. Any added, removed, or equal-count substituted key
   returns `status:"conflict", reason:"eligible_set_changed", deleted:0`.

Mutating modes preflight every candidate space through the Hivemind route seam
before the first durable write. While holding the relevant consolidation
lock(s), they revalidate before each GC notice, before invoking the consolidator
with its exact selection, and before each per-space delete batch. These are
route-first checks, not an intra-call compare-and-swap guarantee. Only
`DIRECT_LOCAL` proceeds. Healthy shared routes fail as staged-not-implemented;
unsafe, resync-required, or corrupt state retains its typed fail-closed refusal.
A global request preflights all candidates before mutating any one of them.

Completion is explicit and count-honest:

- consolidation returns `status:"ok"` or `status:"partial"` plus
  `consolidated`, `consolidation_requested`, `consolidation_failed`, and
  per-agent `consolidation_details`. Agent details always expose requested and
  processed counts when that agent was selected; after a notice attempt they
  may also expose `notice_written`, `notice_processed`, `notice_cleaned`, and
  `notice_cleanup_reason`, plus bank-file counts and a server message. A
  GC consolidation does not invoke the queued automatic follow-up, so a per-agent detail
  carries no compaction envelope; a failed consolidation exposes its safe
  `failure_reason` only;
- delete returns `status:"deleted"` or `status:"partial"` plus
  `delete_requested`, `deleted`, `delete_failed`; partial delete uses
  `reason:"partial_delete"` and may add `failure_reason` when a later
  per-space route revalidation refuses the remaining work;
- stable public refusal reasons include `invalid_max_age_days`,
  `eligible_set_token_required`, `eligible_set_changed`,
  `consolidation_in_progress`, `route_staged_not_implemented`,
  `route_refused`, `state_corrupt`, `partial_consolidation`, and
  `partial_delete`. Per-agent consolidation details may additionally report
  `consolidation_busy`, `selected_note_set_changed`, `selected_note_quarantined`,
  `selected_note_recheck_failed`,
  `invalid_selected_note_key`, `gc_notice_failed`, or
  `consolidation_failed`; a post-start route read may report
  `route_recheck_failed`. Native GC reports `selected_note_quarantined` in
  the job result when an exact consolidation selection contains such a note.
  Partial delete `failure_reason` can use a route code
  or `route_recheck_failed`; notice cleanup may report
  `gc_notice_cleanup_failed` through `notice_cleanup_reason`;
- `message` is server-authored and must be rendered verbatim. Clients must run
  and re-review a fresh dry run before a new delete attempt after conflict or
  partial completion. The admin console enforces that workflow by invalidating
  its cached proof; the server token itself is a deterministic exact-set proof,
  not a consumed nonce.

---

## 9. Publication — Personal-to-Target Publication (#714, managed AUTH17 only)

Nine hidden operator tools implement the PUB-1 workflow of
[`AUTH17_PUBLICATION_WORKFLOW.md`](AUTH17_PUBLICATION_WORKFLOW.md). They serve **managed AUTH17
callers only** and prove the *current* registry authority on every call; legacy
bearers, standalone and service-account agents (for source steps) and
unauthenticated callers are refused with a fixed code and no detail. Source
content is returned as data (`content_is_data: true`), never as an instruction.
There is deliberately **no confirm tool** (only the human owner's browser
session confirms a snapshot). An approval (or a direct-policy submission) is
applied to the destination at once; `publication_apply` continues or recovers
it (#1531). The authority to write is the approval, re-derived at every commit,
never the caller's own rights.

Every response is `{"status":"ok", ...}` or
`{"status":"error","error":"<code>","message":"<fixed text>"}` with `<code>` in
`publication_input`, `publication_not_found`, `publication_authority`,
`publication_destination`, `publication_state`, `publication_stale`,
`publication_capacity`, `publication_withdrawal_pending`,
`publication_recovery_required`, `publication_unavailable`. `publication_review`
(approve), `publication_submit` (direct policy), `publication_apply` and
`publication_get` also return the publication's `application: {status, reason}`
as the applier durably reports it.

| Tool | Caller | Purpose |
| --- | --- | --- |
| `publication_draft(destination, selection)` | agent linked to the owner, **Write** on the personal space (credential scope and grants; #2782) | Private draft of 1–50 notes / MID passages / text documents; immutable snapshot, payload hash and revision |
| `publication_revise(publication_id, expected_revision, destination?, selection?)` | same | New revision; invalidates every confirmation, submission and approval |
| `publication_submit(publication_id, revision, payload_sha256, destination_space_id)` | same | Submit a **source-confirmed** snapshot to the destination's policy |
| `publication_cancel(publication_id)` | same | Withdraw before the destination commit point |
| `publication_get(publication_id, role)` | owner side / destination manager | Source view, or the redacted submitted snapshot (no source paths) |
| `publication_list(role, space_id?, cursor?)` | same | Own publications, or submitted snapshots of a managed space, 200 a page (pages by identifier, newest first for time-ordered identifiers; inside a page, last update, newest first): `has_more` and an opaque `next_cursor` reach every record |
| `publication_review(publication_id, decision, revision, payload_sha256, destination_space_id, reason?)` | manager of the destination (`manage` on it) | Approve or reject exactly the reviewed snapshot |
| `publication_apply(publication_id, revision, payload_sha256, destination_space_id, recover?)` | the owner's publishing agent, or a manager of the destination (`recover` needs `manage`) | Continue applying the approved snapshot (idempotent); `application: {status, reason}` reports completed, applying, retryable, refused, withdrawn or recovery-required |
| `publication_policy_get(space_id)` / `publication_policy_set(space_id, mode, proposers, expected_revision)` | manager of the destination | Approval vs direct publication and the admitted proposers (a distinct, bounded permission that grants no target read/write) |

---

## Rules immutability clarification

The v2.4.0 spec described `_rules.md` as "immutable after creation" while also
shipping `space_update_rules`, which rewrites it. **Resolution against actual code:**

- **Normal path:** rules are effectively immutable. `space_create` (manage) writes
  `_rules.md` once; `space_update` (write) explicitly *cannot* touch rules
  (`space.py:168` — "Les rules restent immuables"); `space_rules` is read-only.
  Ordinary legacy write-scope clients cannot alter rules.
- **Operator escape hatch:** `space_update_rules` (`space.py:202`) performs a full
  in-place rewrite of `_rules.md` *without* delete/recreate. It is deliberately
  gated to **`manage`** (`check_manage_permission()` → `manage` or `admin`), one
  at the same minimum level as space creation and one level above ordinary
  write-in-scope mutations. Its docstring labels this
  the explicit exception ("⚠️ Les rules sont normalement immuables après création.
  Cet outil permet de les mettre à jour … Réservé aux opérateurs (manage+)").

So "immutable" is the **default contract for write-scope callers**, not an absolute
storage invariant: a `manage`/`admin` operator can intentionally migrate rules. The
two statements are not contradictory once the permission tier is named. There is **no
`confirm` gate** on `space_update_rules`.

AUTH17's fixed personal profile has a separate narrow path: a currently linked
owner agent with explicit personal read/write can replace its own rules under
a personal MID ticket. This grants no generic manage. Cross-agent personal
consolidation also needs the explicit `personal-maintenance` scope. The legacy
matrix remains unchanged for ordinary spaces; see [native personal
spaces](AUTH17_PERSONAL_SPACES.md).

---

## Local consolidation history — `journal_query`

One read-only direct tool, with `space_id`, optional `text`, `file`, `section`,
`from`, `to`, `limit` (1–100) and `cursor`. A page is bounded by `limit`, the scan
limit and the response bytes; when `has_more` is true, `next_cursor` (opaque) is
passed back as `cursor` to read the next older page, until every record has been
reached (`next_cursor` is then empty); a cursor this server did not issue is
refused (`journal_cursor`). A record that cannot be read yet (a marker written
before its record) makes the answer `partial` without `has_more`, and every later page
of the same read stays `partial` (the cursor remembers the gap): read again later. Pending
work markers never cap the read: any number of them, whatever their size, is read a page at a time. A request reads a bounded number of them; while the order of a long backlog is still being found it answers `partial` with `has_more` and no entries, and the `next_cursor` resumes the search (a cursor whose search was lost is refused, `journal_cursor`: read again). Current space read authorization precedes
disclosure. `from`/`to` filter journal operation time; file/section filters
return only declared attributions. Results omit section bodies and disclose
count/byte limits and incomplete local coverage. No write or purge MCP tool.
See [the full reader, CLI and offline purge contract](CONSOLIDATION_JOURNAL.md).

## Recoverable SHORT trash — `short_trash_list`, `short_trash_read`, `short_trash_restore`

Consumed SHORT notes are retained, byte-exact, before consolidation deletes
them, for `SHORT_TRASH_RETENTION_DAYS` (default 30) from trash entry.
`short_trash_list` (read; `query`, `agent`, `category`, `cursor`, `limit` 1–50;
every entry is reachable page by page, the newest are never dropped for the size
of the trash)
and `short_trash_read` (read; at most 10 `entry_ids`) re-check space read
access after their storage reads. `short_trash_restore` (write; manage for
another agent's note, rechecked at each effect; at most 10 `entry_ids`)
recreates the exact original key and bytes once (create-once); the journal
gives reappearing notes a new generation, so the next consolidation infers them
afresh,
without MID rollback or consolidation. AUTH17 managed
restore is `auth17_commit_unqualified`; all three are
`local_mode_unclassified`. See [the trash contract](SHORT_TRASH.md).

## Complete Matrix — Tools × Permissions (all 84 direct tools)

Permission is the **minimum** scope that satisfies the call; higher scopes inherit
it (`admin ⊃ manage ⊃ write ⊃ read`). "Dest." = `destructiveHint=True`. "Confirm" =
a runtime guard parameter (`confirm`/`dry_run`/`revoked_only`) that must be set to
actually mutate. The **canonical alias** column gives the `short_*`/`mid_*`/`long_*`
name registered (additive, live, never a rename of the historical name);
"—" = keeps historical name only.

| # | Tool | MCP baseline | Read | Write | Manage | Admin | Dest. | Confirm | Canonical alias (live) |
| - | ---- | :----------: | :--: | :---: | :----: | :---: | :---: | ------- | -------------------------- |
| 1 | `system_health` | ✅ | | | | | | — | — |
| 2 | `system_about` | ✅ | | | | | | — | — |
| 3 | `system_whoami` | | ✅ | | | | | — | — |
| 4 | `space_create` | | | | ✅ | (✅) | | — | — |
| 5 | `space_update` | | | ✅ | | | | — | — |
| 6 | `space_update_rules` | | | | ✅ | | | — | — |
| 7 | `space_list` | | ✅ | | | | | — | — |
| 8 | `space_info` | | ✅ | | | | | — | — |
| 9 | `space_rules` | | ✅ | | | | | — | — |
| 10 | `space_summary` | | ✅ | | | | | — | — |
| 11 | `space_export` | | ✅ | | | | | — | — |
| 12 | `space_delete` | | | | ✅ | (✅) | yes | `confirm=True` | — |
| 13 | `space_invite_token` | | | | ✅ | (✅) | | — | — |
| 14 | `token_create` | | | | ✅ | (✅) | | — | — |
| 15 | `live_note` | | | ✅ | | | | — | `short_note` |
| 16 | `live_read` | | ✅ | | | | | — | `short_read` |
| 17 | `live_search` | | ✅ | | | | | — | `short_search` |
| 18 | `bank_read` | | ✅ | | | | | — | `mid_read` |
| 19 | `bank_read_all` | | ✅ | | | | | — | `mid_read_all` |
| 20 | `bank_list` | | ✅ | | | | | — | `mid_list` |
| 21 | `bank_consolidate` | | | ✅* | (✅) | (✅) | | — | `mid_consolidate` |
| 22 | `bank_consolidation_status` | | ✅ | | | | | — | — |
| 23 | `bank_consolidation_queues` | | ✅ | | | | | — | — |
| 24 | `bank_stale_spaces` | | ✅ | | | | | — | — |
| 25 | `bank_repair` | | | | ✅ | | | `dry_run=False` to apply | — |
| 26 | `bank_write` | | | | ✅ | | | — | `mid_write` |
| 27 | `bank_delete` | | | | ✅ | (✅) | yes | `confirm=True` | `mid_delete` |
| 28 | `bank_compact` | | | | ✅ | | | `dry_run=False` to apply | — |
| 29 | `graph_connect` | | | ✅ | | | | — | `long_connect` |
| 30 | `graph_push` | | | ✅ | | | | — | `long_push` |
| 31 | `graph_status` | | ✅ | | | | | — | `long_status` |
| 32 | `graph_disconnect` | | | ✅ | | | | — | `long_disconnect` |
| 33 | `backup_create` | | | ✅ | | | | — | — |
| 34 | `backup_list` | | ✅ | | | | | — | — |
| 35 | `backup_restore` | | | | ✅ | (✅) | yes | `confirm=True`; shared recovery also needs `unsafe_recovery=True` | — |
| 36 | `backup_download` | | ✅ | | | | | — | — |
| 37 | `backup_delete` | | | | ✅ | (✅) | yes | `confirm=True` | — |
| 38 | `admin_create_token` | | | | | ✅ | | — | — |
| 39 | `admin_list_tokens` | | | | | ✅ | | — | — |
| 40 | `admin_revoke_token` | | | | | ✅ | yes | — | — |
| 41 | `admin_delete_token` | | | | | ✅ | yes | — | — |
| 42 | `admin_purge_tokens` | | | | | ✅ | yes | `confirm=True` (total purge) | — |
| 43 | `admin_update_token` | | | | | ✅ | | — | — |
| 44 | `admin_bulk_update_tokens` | | | | | ✅ | | — | — |
| 45 | `admin_gc_notes` | | | | | ✅ | yes | `confirm=True` (else dry-run); delete also requires prior-set token | — |
| 46 | `admin_audit_recent` | | | | | ✅ | | — | — (cross-cutting) |
| 47 | `long_query` | | ✅ | | | | | — | — (net-new) |
| 48 | `long_ingest` | | | ✅ | (✅) | | | `mode=apply` deferred; `include_volatile` needs `manage` | — (net-new) |
| 49 | `long_reindex` | | | | ✅ | (✅) | | — | — (hidden operator maintenance) |
| 50 | `inference_self_test` | | | | ✅ | (✅) | | — | — (hidden operator readiness probe) |
| 51 | `ontology_list` | | ✅ | | | | | — | — (net-new) |
| 52 | `ontology_get` | | ✅ | | | | | — | — (net-new) |
| 53 | `ontology_validate` | | ✅ | | | | | — | — (net-new) |
| 54 | `long_ingest_async` | | | | ✅ | (✅) | | batch async ingestion; `manage` required; volatile opt-in audits | — (net-new) |
| 55 | `long_ingest_status` | | ✅ | | | | | query async ingestion job status | — (net-new) |
| 56 | `long_ingest_list` | | ✅ | | | | | list async ingestion jobs | — (net-new) |
| 57 | `long_ingest_cancel` | | | ✅ | | | | cooperative cancellation request | — (net-new) |
| 58 | `long_document_list` | | ✅ | | | | | list indexed documents in long memory | — (net-new) |
| 59 | `long_document_get` | | ✅ | | | | | get indexed document metadata and content | — (net-new) |
| 60 | `mid_archive_retry` | | | | ✅ | (✅) | | explicit retry now of an exact failed retained capture (in backoff) | — (hidden operator maintenance) |
| 61 | `space_activity_summary` | | ✅ | | | | | — | — (hidden operator read, #697) |
| 62 | `space_activity_operations` | | ✅ | | | | | — | — (hidden operator read, #697) |
| 63 | `space_personal` | | | | | | | current AUTH17 user-linked caller only; no resource grant implied | — (native P provisioner) |
| 64 | `publication_draft` | | | ✅ | | | | managed linked agent with Write on the personal space; owner confirmation is separate | — (managed workflow, #714) |
| 65 | `publication_revise` | | | ✅ | | | | invalidates confirmations/approvals | — (managed workflow, #714) |
| 66 | `publication_submit` | | | ✅ | | | | needs the human source confirmation | — (managed workflow, #714) |
| 67 | `publication_cancel` | | | ✅ | | | | before the destination commit point only | — (managed workflow, #714) |
| 68 | `publication_get` | | ✅ | | | | | source owner side, or destination manager (redacted view) | — (managed workflow, #714) |
| 69 | `publication_list` | | ✅ | | | | | own publications, or a managed space's submissions | — (managed workflow, #714) |
| 70 | `publication_review` | | | | ✅ | (✅) | | `manage` on the destination; binds the reviewed hash | — (managed workflow, #714) |
| 71 | `publication_policy_get` | | ✅ | | | | | `manage` on the space | — (managed workflow, #714) |
| 72 | `publication_policy_set` | | | | ✅ | (✅) | | `manage` on the space | — (managed workflow, #714) |
| 73 | `publication_apply` | | | ✅ | | | | owner's publishing agent or destination manager; `recover` needs `manage`; idempotent | — (managed workflow, #1531) |
| 74 | `journal_query` | | ✅ | | | | | — | — |
| 75 | `long_pending_list` | | ✅ | | | | | — | — |
| 76 | `space_auto_consolidation` | | | | ✅ | | | — | — |
| 77 | `admin_configuration` | | | | | ✅ | | — | — |
| 78 | `short_trash_list` | | ✅ | | | | | — | — |
| 79 | `short_trash_read` | | ✅ | | | | | — | — |
| 80 | `short_trash_restore` | | | ✅ | (✅) | | | manage for another agent's note; managed: `auth17_commit_unqualified` | — |
| 81 | `space_hourly_summaries` | | ✅ | | | | | every source re-authorized | — (hidden operator read, #1457) |
| 82 | `space_hourly_sources` | | ✅ | | | | | every source re-authorized | — (hidden operator read, #1457) |
| 83 | `long_archive_reindex` | | | | ✅ | (✅) | | — | — (hidden archive maintenance, #2028) |
| 84 | `long_ontology_set` | | | | ✅ | (✅) | | — | — (hidden empty-corpus selection, #2071) |

* `bank_consolidate`: `write` is sufficient to consolidate your own notes
(`agent=caller`, omitted, or `null`). `manage`/`admin` is required to consolidate
all notes (`agent=""` explicitly supplied) or another agent's notes
(`agent=other`). Shown as `write`
minimum with `(✅)` manage/admin for the cross-agent path.

**Manage-vs-conservative-minimum footnote.** Rows 12, 27, 35, 37 show `manage` (real
`check_manage_permission()`) with `(✅)` admin because admin inherits manage.
The original spec recorded the conservative minimum for these as `admin`
(rows 12, 25) and the prose minimum for rows 23/24/26 as `write`; the code in fact
calls `check_manage_permission()` for all of `space_delete`, `bank_repair`,
`bank_write`, `bank_delete`, `bank_compact`, `space_update_rules`, `backup_restore`,
`backup_delete` (`auth/context.py:194-218`). Where the inventory and the code-level
detail differ, both are surfaced; neither softens a gate.

Rows 4, 13, and 14 are governed by ADR-0022. They use actor-aware persisted
caller revalidation in addition to the tool-level `manage` gate. The original
tool inventory predates those semantics and is not a current minimum-permission
authority for them.

**Destructive tools (8):** `space_delete`, `bank_delete`, `backup_restore`,
`backup_delete`, `admin_revoke_token`, `admin_delete_token`, `admin_purge_tokens`,
`admin_gc_notes` (all `destructiveHint=True`). Six enforce an explicit `confirm`
runtime gate (`space_delete`, `backup_restore`, `backup_delete`, `bank_delete`,
`admin_purge_tokens` total-purge, `admin_gc_notes` dry-run vs execute); GC delete
also requires the opaque exact-set token from a prior dry run. Token revoke/delete
rely on admin scope. `bank_repair` and
`bank_compact` are not destructive-flagged but mutate only when `dry_run=False`.

---

## Compatibility & deprecation expectations

This section governs the long-term relationship between the **historical tool names**
(`live_*`, `bank_*`, `graph_*`) and the **canonical tier grammar**
(`short_*`, `mid_*`, `long_*`).

### Stage A — current (indefinite)

- The 13 canonical aliases (`short_note`, `short_read`, `short_search`,
  `mid_read`, `mid_read_all`, `mid_list`, `mid_write`, `mid_consolidate`,
  `mid_delete`, `long_connect`, `long_push`, `long_status`, `long_disconnect`)
  are **registered and callable**. They are thin
  re-registrations of the **identical implementation function** — no divergent
  copy, no behavior difference.
- The historical `live_*` / `bank_*` / `graph_*` names are **compatibility
  aliases supported indefinitely**. There is no removal date and no timer.
  Callers using the historical names will continue to work without change.
- New integrations should prefer the canonical `short_*` / `mid_*` / `long_*`
  names — they are the recommended grammar going forward.
- The 49 direct no-alias tools (`space_*`, `token_*`, `system_*`, `backup_*`,
  `admin_*`, bank ops/supervision, plus direct-only long/ontology tools) have no tier
  alias now and keep their names as canonical.
- `long_ingest`, `long_ingest_async`, `long_ingest_status`, `long_ingest_list`, `long_ingest_cancel`, `long_document_list`, `long_document_get`, `long_query`, hidden operator-only `long_reindex`, and ontology tools
  (`ontology_list`, `ontology_get`, `ontology_validate`) are direct long-tier
  registrations with no historical `graph_*` twin and no alias.
- Hidden manage-only `inference_self_test` is a direct cross-cutting system
  registration with no tier alias.

### Stage B — soft deprecation (future, ADR-gated)

Any future soft deprecation of a historical name requires an explicit
**Architecture Decision Record** (currently governed by **ADR-0005**,
`docs/adr/0005-compatibility-aliases.md`). A Stage B soft-deprecation must last
**at least one published release** before any removal consideration. Stage B may
add in-tool notices (e.g., response metadata, server banner) for the affected
names, but must not break callers.

Per-tool "Legacy" or "deprecated" markings in individual tool descriptions or
metadata are a Stage-B concern and are **out of scope for Stage A**. No such
markings appear in this document today.

### Stage C — removal (future, ADR-gated)

Removal of a historical name, if ever needed, is **never date-triggered or
release-number-triggered automatically**. It requires a separate ADR decision
after Stage B has run for at least one published release. Any Stage C removal
will be communicated through the standard ADR process and changelog.

> **Summary for integrators:** historical `live_*` / `bank_*` / `graph_*` calls
> are safe indefinitely. The canonical `short_*` / `mid_*` / `long_*` names are
> preferred for new work. No removal is planned, contemplated, or will happen
> without an explicit ADR and a Stage B soft-deprecation period.

---

*See the contract-revision banner at the top of this file.*
