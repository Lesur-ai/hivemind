# Hourly space summaries (1.7.0, #1456)

An opt-in background worker writes at most one short factual summary for each
completed, nonempty UTC hour `[H, H+1h)` of a space, using the configured chat
role of the shared inference runtime. Summaries are **derived** material owned
by the instance. They are never SHORT, MID, `BANK_COMMIT`, Graph or protocol
truth, their text never feeds numeric analytics, and they are never fed back
into a later summary. Only the model tokens each summary request costs are
counted, for the space, in the one-hour work usage of
`space_activity_summary` (#2170); a request that fails counts as an unmeasured
call.

The only public read is the Home feed (#1457, [below](#public-read-feed-1457)):
two read-only operator tools that decide access before anything reaches the
internal adapter (`live_mem.core.hourly.get_reader()`). No REST route is added.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `HOURLY_SUMMARIES_ENABLED` | `false` | Starts generation. Requires `ANALYTICS_ENABLED=true` and a configured chat role; never runs with `HIVEMIND_AUTH=off`. When on but blocked (analytics off, local mode off, no chat role), startup logs one warning and Configuration shows the effective state and reason (`live_mem.core.hourly.state.hourly_effective_state`). |
| `HOURLY_SUMMARIES_RETENTION_DAYS` | `30` (1–62) | Days a summary may be served. |
| `HOURLY_SUMMARIES_CONCURRENCY` | `1` (1–4) | Concurrent provider requests. |

Enabling the worker sends bounded excerpts of SHORT notes (at most 1,500
characters per note, 48,000 per hour) to the configured chat provider, as
consolidation already does with complete notes. With the feature disabled, or
in local mode, the worker only runs the daily maintenance below and serves
nothing.

## What is generated

- Only completed hours, at least 10 minutes after their end, and only inside a
  24-hour lookback. Nothing older is ever generated: no backfill after enable,
  restore, re-enable or downtime. An empty hour makes no provider request and
  no object.
- Late sources (for example Project Mesh imports) are observed at two
  checkpoints, 6 and 23 hours after the hour end. They produce at most **one**
  revision per hour; anything beyond is only counted (`late_unsummarized`,
  bound to the served revision), never regenerated. Arrivals after the last
  checkpoint are not observed.
- A summary has a title (≤ 80 characters) and one or two sentences (≤ 280
  characters each). Each sentence carries a closed state (`proposed`,
  `implemented`, `tested`, `blocked`, `observed`) and cites the notes that
  state it. Contributors and source references are computed by the server.
- Notes are untrusted input. The prompt fences them as data, and the output is
  refused when it is not the exact JSON grammar, contains links, control
  characters or the request nonce, cites unknown notes, uses a number that no
  cited note contains, or claims a state that none of the cited notes'
  categories supports (a `todo` cannot become `implemented` or `tested`).

## Budgets

| Bound | Value |
| --- | --- |
| Sources per summary | 64 (more → `partial`, counted) |
| Listing per hour | 256 keys per prefix; 128 objects read |
| Output | ≤ 512 tokens (clamped by the profile), ≤ 8 KiB text |
| Deadline | 60 s per provider request, including the adapter's bounded retry |
| Queue | 256 space-hours per 300 s cycle; hours already settled for their due checkpoint take no slot, and the window rotates across cycles so every space is reached |
| Revisions / attempts | 2 revisions per hour, 2 provider requests per revision |
| Per space per UTC day | 32 requests and 200,000 tokens (process-local throttle) |
| Pause | after `rate_limited`, `timeout`, `unavailable`: 5 min doubling to 60 min; after `auth`, `quota_exhausted`, `unsupported`: 60 min |

The structural ceiling is four provider requests per space-hour, whatever the
number of restarts or processes. The daily throttle is process-local; a restart
resets it but not the structural ceiling. Exactly-once billing is **not**
claimed: a crash after a provider charged but before the outcome is stored can
lead to the second attempt of that revision.

## Storage and lifecycle

Objects are created once (`If-None-Match: *`) under
`_system/hourly/v1/h/<space>/<generation>/<YYYYMMDD>/<HH>/`:

| Object | Content |
| --- | --- |
| `rev-<r>.json` | Accepted revision: interval, prompt version, source-set digest, source lineage and capture coverage |
| `rev-<r>-att-<n>.json` | Attempt claim written before each provider request, with a lease |
| `rev-<r>-out.json` | Terminal outcome: the summary, or `failed` with a closed category |
| `late.json` | Count of late sources beyond the revision budget |

The generation is the space's analytics generation
(`PORTAL_ANALYTICS_V170.md` §6.6): a deleted, recreated, restored or
Mesh-imported space starts a new one, so earlier summaries are never served
again. `_system/` is outside every backup, restore, Mesh export and
`space_delete`.

Objects hold **references, not note text**. A source is identified by its
SHORT key and the SHA-256 of its bytes; consolidation copies a note byte-exact
into the SHORT trash under the same key, so the identity survives
consolidation and trash restore. Lineage also records the author label, the
stable agent id and owner when the note carries AUTH17 or local authorship, the
category and the stamp.

Each read re-verifies the space generation and resolves every source now
(`live`, `consolidated`, `missing`, `expired`): one listing of the hour's
`live/` and `trash/` prefixes, plus one GET per live source of the recorded
size to compare its SHA-256 (a trash entry key already embeds the digest). The summary text is returned
only while every source is still available under its existing policy; a note
deleted by GC, changed, or whose trash copy is past the SHORT trash retention
withholds the summary. Retention therefore never extends source access.

Daily maintenance (after 02:00 UTC) deletes on positive evidence only: the
directories of a closed or superseded generation, days older than the
retention, and hours older than the lookback whose sources are proven missing
or expired. Unreadable listings or ambiguous generation evidence delete
nothing. Disabling the feature keeps that maintenance running.

## Public read (FEED, #1457)

Two read-only operator tools, on the shared MCP and Portal `/api/tool`
transport (session cookie, CSRF, body and rate limits unchanged). They are
callable by exact name, not advertised in agent discovery, allowlisted for
read-only Portal sessions (`ADMIN_CONSOLE_DESIGN.md` §7.1.4, §17.8), handled
as `READ` for managed AUTH17 credentials, and refused as
`local_mode_unclassified` with `HIVEMIND_AUTH=off`.

### `space_hourly_summaries(space_ids="", limit=10, days=2)`

| Argument | Bound |
| --- | --- |
| `space_ids` | ≤ 100 comma-separated ids; empty means every space the credential can read now (first 100 by id; the rest counted in `coverage.spaces_omitted`, status `partial`) |
| `limit` | 1–10 entries |
| `days` | 1–7 UTC days looked back, never beyond the summary retention |

Response: `status` (`ok`, `partial`), `as_of`, `content: "untrusted_data"`,
`entries`, `scope {spaces, denied}` and `coverage {spaces_omitted,
unverified, days, limit}`. `denied` lists only requested ids that are not
readable; unknown and forbidden ids are indistinguishable. No count of hidden
entries exists anywhere.

Each entry: `space_id`, `interval {from, to}` (UTC ISO 8601, `[from, to)`),
`ref` (opaque identity of the served revision in this space incarnation),
`revision`, `status`, `generated_at` when an outcome exists, `failure` (closed
category) when failed, `coverage` (`listed`, `captured`, `omitted`,
`unreadable`, `truncated`, `late_unsummarized`, `revision_pending`,
`partial`), `sources` and, only for `ok`, `title`, `sentences [{text, state,
sources}]` and `contributors`. Statuses: `ok`, `pending` (accepted, not yet
generated), `failed`, `source_unavailable`, `provenance_expired`,
`unverifiable`. Source reference: `index` and `availability` (`live`,
`consolidated`, `missing`, `expired`, `unverifiable`), plus `at`, `agent` and
`category` only for `live` and `consolidated`. Storage keys, digests, trash ids,
stable agent ids and owners are never returned. The hour in progress is never
listed.

Order: newest hour first, ties by space id. **Selection happens after
authorization**: an entry is a candidate only when every source key lies under
its space's `live/` prefix and the caller can read that space now. One failing
source removes the whole entry, which then never takes a slot. Being the author
of a note grants nothing. There is no cursor: the newest ten are one page.

### `space_hourly_sources(space_id, hour, entry, sources)`

`hour` is a listed `interval.from`, `entry` its `ref`, and `sources` ≤ 4
indexes of that entry. The same space, generation and all-source checks run
for that hour. When another revision or incarnation is served now, the answer
is `unavailable/entry_changed` and the caller lists again: an index is never
read against other sources than the listed ones. Then each
source is returned with its availability and labels and, only when available
now, the original note file (front matter included, ≤ 16,384 characters,
`truncated`): a `live` note whose SHA-256 still equals the recorded digest, or
a `consolidated` trash entry that validates, matches that identity and is
unexpired under the SHORT trash retention (and HOUR's `stamp + retention`).
Expired, missing or unreadable sources return no text. Unknown or forbidden
spaces, absent hours and inadmissible entries all return `not_found`.

### Decisions on every read

Nothing is cached: no response, decision or cursor cache across requests
(admission memoizes one decision per space within a request). Each decision
takes the credential's current view — a revoked or rescoped v2 token
(invalidation tombstone) is refused, otherwise its fresh middleware copy is
used, and a legacy-v3 identity is re-projected — then the readable spaces (v2 allowlist, admin,
legacy-v3 projection or managed current read right), the generation of each
space from a fresh `_meta.json`, the all-source admission and the current
source availability. After the last awaited read (the final generation read
comes first), a changed readable set returns
`unavailable/scope_changed` and a changed generation drops the space, so a
revocation, deletion, recreation, restore or Mesh import during the read
exposes nothing. The only shared state read is the analytics space inventory
(existence, invalidated by space lifecycle), which never decides access.

States and errors reuse the analytics contract: `disabled` (feature off),
`unavailable` (`not_started`, `busy` beyond 2 concurrent reads per process,
`inventory_unavailable`, `scope_changed`, `entry_changed`), `error` with `invalid_argument`,
`permission_denied` or `not_found`. No path calls inference or writes
storage. Rendering belongs to Home; responses carry inert text, never
instructions or action authorization.

## Observability and diagnostics

`live_mem.core.hourly.status()` returns the worker state (`running`, `paused`,
`no_provider`, `maintenance_only`, `stopped`) and closed counters, for example
`empty_hours`, `provider_requests`, `provider_<category>`, `output_rejected`,
`budget_exhausted`, `queue_overflow`, `claim_lost`, `late_revisions`,
`publication_abandoned` and `purged_<reason>`. Logs under `live_mem.hourly`
carry closed codes only, never note text, prompts, completions or provider
messages. No health or tool surface exposes the status yet.

## Rollback

Set `HOURLY_SUMMARIES_ENABLED=false`. Stored objects are inert derived data;
an older server ignores `_system/hourly/`. Deleting the prefix loses only
summaries.
