# Memory operations

Operator reference for the memory lifecycle of a space: consolidation retries,
automatic consolidation and compaction, retained MID captures and their
projection into LONG, archive retries, and the contracts behind them. This
text was previously part of the README; it is unchanged in substance and is
kept here so the README stays an entrypoint. The complete tool contracts are
in the [MCP tool specification](MCP_TOOLS_SPEC.md); maintenance through a
signed-in Portal session is in [Portal maintenance](PORTAL_MAINTENANCE.md).

## Operator safety guards

Normal agents usually need only `short_note`, `short_read`, `short_search`,
`mid_read_all`, `mid_consolidate`, `long_push`, `long_status` and
`long_query`. The following advanced operations keep explicit authorization
or confirmation gates:

| Tool | Guard |
| --- | --- |
| `bank_compact` | `manage`; dry-run by default; apply is DirectLocal-only |
| `bank_repair` | `manage`; dry-run by default |
| `mid_write` (`bank_write`) | `manage`; writes a bank file directly |
| `mid_delete` (`bank_delete`) | `manage`; requires `confirm=True` |
| `backup_restore` | `manage`; requires `confirm=True`; shared/unsafe recovery also requires `unsafe_recovery=True` |
| `backup_delete` | `manage`; requires `confirm=True`; compaction preimages are retained |
| `admin_purge_tokens` | `admin`; destructive modes require confirmation |
| `long_push` (`graph_push`) | `include_volatile=True` is opt-in and requires `manage` |
| `long_status` (`graph_status`) | `include_graph` is opt-in; `archive=True` reads the existing Memory Vault without provisioning (default: documentary memory) |

## Compaction preimages and MID archive projection

| `long_status` (`graph_status`) | `include_graph` is opt-in |

Compaction preimages use the existing `timestamp-<operation_id>` backup identity.
The legacy backup profile lists, downloads and restores them, including
preimages created by 1.5.x. Native authority-store backup tools currently return
`backup_profile_unavailable`; retention in storage is not proof that those API
operations are qualified. `backup_delete` refuses their deletion even when a
compaction was interrupted or its backup metadata is incomplete. This retention
protects the source for MID-to-LONG projection; it does not itself index it in LONG.
Every attempt retains a full-space snapshot, without automatic purge or deletion
through the backup tool. Stored volume and backup-listing work grow with the
number of captures; direct storage maintenance remains a separate operator action.

After a DirectLocal compaction captures verified preimages, a durable
pending record lets the background worker project those historical MID sources
into LONG. New captures use an automatically constructed ontology: the complete
first capture supplies the initial catalogue, then later captures reuse it
without recalculation. Documents keep their own ontology choice; both remain
searchable within the same space. No extra service or configuration is needed.
In native auth-on mode, retained v2 captures use a system profile limited to
their verified bytes and derived archive, without an open session (#1882).
The existing jobs, conditional MID writes and audited LONG tickets apply;
pause, space lifecycle and mode/epoch changes still stop new effects. This
requires matching Core and Graph readers: after system/capture audit events
exist, older binaries cannot verify the audit and refuse startup. Preserve a
consistent pre-deployment checkpoint; restoring it is a separate recovery
decision because it discards later state.
Each destination's durable local archive binding is separate from the connection
configuration. Reconnecting to the same parent keeps the initial capture and
catalogue, with archives readable immediately without waiting for the worker.
Earlier pending records retain their original destination; this does not migrate
or reclassify existing graphs. The worker resumes after restarts, checks document
identity before retrying,
and keeps the raw source even after successful indexing. A failed compaction
attempt can also leave a historical capture; its provenance does not claim that
MID was changed. `long_status.mid_archive_projection` reports pending captures,
the age of the oldest one, and a safe failure code. If the first catalogue is
blocked, later captures also wait with their raw sources retained: inspect that
status and correct repairable source or route faults before retrying. If local
state was lost or externally corrupted, an orphaned, unfrozen archive requires
restoring its original binding/checkpoint from a verified backup or operator
investigation; retries alone cannot repair it. The worker never skips an invalid
capture to bootstrap from another one. If archives are
unavailable, documentary query/search/list results remain available with
`partial: true` and warnings scoped to `mid_archive`; they are not a complete
archive result. LONG availability never decides MID apply or recovery.
Continuous ontology evolution and shared-space compaction remain separate work;
this wiring does not qualify large-volume ingestion.

**After an embedding profile change.** During a maintenance window, inspect
`long_status` and rebuild each incompatible index. Use the existing
`long_reindex(space_id)` or **Documents → Reindex…** for documents. For the
space's pinned embedded archive, use `long_archive_reindex(space_id)`, CLI
`graph archive-reindex SPACE`, or **Spaces → [space] → Memory → Long →
Memory Vault → Rebuild Memory Vault index…**. Rebuilding requires `manage`.
While the Vault reports that it needs a rebuild, the Portal shows the reason and
the action above the archives in **Memory → Long**, and **Documents** links to it:
reindexing documents does not rebuild the Vault index.
Check status before repeating a request whose outcome is unconfirmed.

While the Vault index reports `reindex_required`, the worker holds affected
captures without submitting LONG jobs or changing existing retry history.
`long_status.mid_archive_projection.hold` and the affected
`long_pending_list.captures[].hold` report the cause and operator action.
**Activity → Pending files** links to the Vault and disables capture retry
while the hold applies. Once activation is verified, eligible captures resume
under their existing schedule and stored-document checks.

**Retrying a failed MID archive.** Admission or a running job is not
successful indexing: failure accounting is reset only after stored-document
SHA verification or guarded operator resumption. Three `invalid_output` cycles
pause the capture. A confirmed `unresolved_relation_endpoints` rejection means
exact relation endpoints remain absent after the bounded extraction correction,
document merge and lookup in the same memory. Its job exposes that fixed code;
the archive records `invalid_output` with that rejection reason. Earlier
availability failures do not count toward the three-rejection limit. A later
write-stage `graph_relation_endpoint_missing` remains an indexing availability
failure and does not spend that extraction-output budget. No endpoint names or
model output appear in this diagnosis. Resolve the cause, then use the existing
capture retry; sources, provenance and pinned destination are retained.
Rollback compatibility: a capture containing the new rejection reason is
retained but unreadable by a Core version older than #2029, whose validator
fails closed on unknown reasons. Resume with a compatible version; do not edit
or discard the capture to make an older image accept it.

A latest `inference_timeout` also pauses it after at least
three unresolved failed capture cycles; those cycles need not all be timeouts.
Rate-limit and availability failures keep their capped backoff. A paused capture
retains its sources and admitted construction calls, including across restarts.

**The time one pass may take.** All the LONG calls one capture makes in a
projection pass share one budget:
`MID_ARCHIVE_PROJECTION_TIMEOUT_SECONDS`, 60 seconds when unset, from 60 to
3600. A pass that exhausts it records `projection_unavailable` and waits for its
capped backoff. A manual retry does not follow the setting: it answers an
interactive request, so its LONG probes keep a fixed 60 seconds. When they
exhaust it, the retry is refused with `failure_reason: projection_unavailable`
and changes nothing: the retry state is as it was, and a paused capture stays
paused.

Raise the budget when a pass makes progress and still runs out of time: LONG is
reachable, its calls answer one after the other, and the pass ends about one
budget after it started. The time then goes to the sum of those calls and of
the storage reads and writes between them, during which the budget keeps
running. A larger budget does not help one LONG request that is itself too
slow: each request keeps its own timeout, which this setting does not change, and a LONG error
records `projection_unavailable` too. The time a pass ends is a hint, not a
proof: before raising the value, check in the LONG service's log that the
requests of the pass were answered until the pass was cancelled. Core reads the
value at startup. Under Compose, recreate the
container, for example
`docker compose up -d hivemind`: `docker compose restart` does not reload `.env`.
Then read **LONG projection deadline** under **Platform Ops → Configuration**
to confirm the value in effect.

The budget bounds the LONG calls, not the pass. A pass holds the space's
lifecycle lock from its first read to its last write, storage reads and writes
included, and a write already begun is completed after the budget expires.
Operations that take that lock on the same space wait for the whole pass, among
them `short_note_once`, `short_note_receipt`, space deletion and restore, and
LONG connection, ontology and Memory Vault reindex requests. Keep the value as
low as the captures allow.

Inspect `long_status.mid_archive_projection`: `blocked` counts the captures that
have failed three times or more and `retrying` every failing capture: none is paused,
the system tries each again at `next_attempt_at` (the delay doubles from 30 seconds
up to one hour, or up to twelve hours after an invalid model output or a timeout,
which cost paid model calls: such a capture is retried 11 times in its first 24 hours (and once at the start), then twice a day at most. A retry
repeats one ingestion of the document that fails, and each model call of it can be
attempted up to four times by LONG, so the cost of a retry depends on the document
(in frozen mode one call per chunk): the retries are bounded, not the calls inside one).
`error`, `failures`, `next_attempt_at` and `rejection_reason` explain pending
work. `readable: false` means the backlog could not be read; an indexing error
can coexist with `readable: true` and a healthy LONG connection. The optional
`diagnostic` describes the selected last failure: phase, safe inference category
and structural reason, correlation, affected file/job/capture when known, and
observation time. Old records or unknown metadata have no inferred diagnosis.
The Portal shows the explanation in LONG Overview and Active work, with support
details folded under **Indexing diagnostic** and a link to archive ingestion
jobs. HTTP success or job admission never establishes successful indexing.
The CLI displays `PAUSED`. The selected diagnosis need not identify every
paused capture; use **Pending files** to select the exact retained capture.

**Pending files**, reachable from LONG Overview, lists retained file versions
by capture, path and SHA, including before job admission or after job-history
loss. `long_pending_list` is a space-scoped read-only operator tool: up to 50
files per page, within the first 100 capture records (256 KiB metadata per
record). Incomplete reads have unknown totals and an explicit warning; pagination
covers the read inventory. The tool never reads preimage content or starts work.
Only an exact recorded job ID, source path, SHA and unchanged destination may
annotate a file from the latest 100 jobs of that destination. Missing history
does not erase retained files; a succeeded job still awaits stored-document
verification. Documentary files separately reuse the latest 50 process-local
jobs, with the latest observed version per path/SHA. That history is not an
exhaustive durable inventory. The panel records freshness and requires manual
refresh; it does not add polling.

With `manage` on the space, choose **Retry indexing** on the capture, then
confirm **Request retry**. The confirmation names the entire capture and its
remaining-file count, lists files on the current page and explicitly includes
any files outside that page. It schedules the existing worker's next pass
for both paused failures and failed captures
waiting for automatic backoff. It does not compact again or reset the catalogue.
The Portal distinguishes requested, already pending, already queued/running,
refused and unknown outcomes. Refresh to observe progress; a request or job
admission is not ingestion success. An ambiguous response is never resent
automatically. Read-only profiles have no retry control.

The CLI uses the same server control. The backup list also supplies full IDs,
but includes ordinary backups; a non-capture ID is refused.

```bash
uv run python scripts/mcp_cli.py graph status my-proj
uv run python scripts/mcp_cli.py backup list --space-id my-proj
uv run python scripts/mcp_cli.py bank archive-retry my-proj PREIMAGE_ID
```

Replace `PREIMAGE_ID` with the complete ID, including its space prefix. Retry
requires `manage` permission and rechecks the space, destination, DirectLocal
route and every retained source hash. It schedules the existing worker; it
neither compacts again nor immediately ingests. `MID_AUTO_ARCHIVE=false`
refuses the request. Repeating a request for a capture already pending/running
does not schedule another attempt. The API's `outcome` is `accepted`, `pending`,
`already_running`, `refused` or `unknown`; `resumed=true` means only that the
retry state was changed. Correct the cause before retrying. Changes to an
unfinished construction's profile, input allowance or incompatible checkpoint
bindings remain refused; this command does not bypass them. Preserve the bank,
preimage, pending record and checkpoint before any separately authorized recovery.
Older binaries can refuse new error categories and do not preserve the new
timeout pause policy; rollback is not an automatic recovery strategy.

LONG archives are historical evidence. Results carry `preimage_id`, `bank_path`,
`captured_at`, source SHA and `ingested_at`. Capture/indexing dates do not prove
when a fact became valid or whether it is still current. Consumers answering
questions about the current state should read the current MID file and recent
SHORT notes alongside dated historical sources; LONG does not resolve temporal
conflicts automatically. See the [archive tool contract](MCP_TOOLS_SPEC.md).

## Durable consolidation maintenance

After a successful non-empty consolidation, the same per-space lock covers the
existing optional MID compaction, whoever started the job, as in 1.6
(#2287).
A Portal session compacts under its own maintenance identity. After any other
job, an agent's or an automatic one (#3721), the instance policy compacts: its
effects are audited as the deployment
(`system`/`system`), only on compaction keys (compacted bank files, the
retained preimage, one archive capture), and are rechecked at each effect
against the current space incarnation, an active tenant, `MID_AUTO_COMPACT` and
a local route.
The caller lends no right and gains none; `bank_compact` still requires manage
and remains refused to agent credentials.
Compaction retains the complete verified preimage and schedules the existing
Core archive projector. A compaction failure remains in the separate maintenance outcome; the committed
consolidation stays successful, as on the legacy path. Automatic control retains
its pending hold. Already consumed SHORT notes are never replayed. Before
maintenance begins, the committed result is retained in the durable job. A worker
interruption in that window preserves the full MID success on lease
reclamation, with a separate cancelled/recovery-required maintenance outcome.
New fenced native jobs also preserve that success if its checkpoint response
is lost. A verified prefix alone is never a full result.

Full preimage copies have a separate 512 MiB source-volume budget, with at
least 1 KiB charged per object and an independent 32,768-object inventory bound.
The copies are sequential; the larger volume does not increase inventory memory.
They no longer spend the MID edit allowance. Automatic consolidation sizes its effect budget from the
actual packet: `2*N + 14*B + 4` units for N notes and B journal batches. Compaction
sizes its own apply/rollback/capture budget from the observed bank inventory
(`2*bank_files + 1`, plus finalization), instead of using a fixed remainder from
consolidation. The full snapshot coverage and readback checks are unchanged. These are operational bounds, not retention or
pruning rules: a capacity refusal preserves all source data. Every retained
preimage can add up to 512 MiB of storage; available target capacity is not
preflighted, and previous copies are not automatically pruned.

Running jobs expose sanitized phase and batch counters, and completed jobs
retain the downstream compaction outcome. Deploy matching Core and worker
binaries together. Older readers do not understand the new job payload fields;
after such jobs have been written, downgrading either or both processes to an
older reader is unsupported. Preserve these rows and use compatible binaries;
a binary downgrade is not a recovery procedure. No authority
schema or backup format changes are involved.

## Consolidation retries and MID generation

In v1.5.0, `CONSOLIDATION_TRANSIENT_RETRIES=0..3` (default `3`) controls
normal consolidation retries for chat timeout, rate-limit and temporary
unavailability failures before batch writes, after 60, 120 and 300 seconds.
Logs show cause, wait and resumption; the job stays `running` in
`batch_retry_wait`. Each batch permits four main-generation requests,
or five including the single model correction. This reduces manual restarts,
but each batch can incur extra paid calls and up to **2 h 38 min** of main-call
and retry-wait time at the default 1800-second timeout, before auxiliary work.
The same-space lock remains held; other jobs for that space wait, and manual
compaction or GC may refuse while it is busy. Other spaces have separate lanes.
See the [MCP tool reference](MCP_TOOLS_SPEC.md) for the complete budget.

In 1.7, normal-generation requests and retry waits also share one operation
allowance. It is calculated from the admitted original batches and their possible
single-note fallback units, using the existing correction and retry limits.
It is not a five-call limit for a healthy large run. A durable consolidation job
reserves calls and waits in its existing payload before sending or sleeping;
requeueing the job retains those reservations. `bank_consolidation_status`
reports `inference_budget` (version, opaque selection fingerprint, units,
transient retry limit, calls and wait seconds). These are possible attempts,
not a claim of provider billing: absent provider token usage remains unknown.
Progress callbacks do not own or replenish this allowance.
If new SHORT notes arrive before a transient retry, the same job may admit
them with its existing verified source references unchanged. The allowance
is resized for that additional work; spent calls and waits remain spent.
Changing or removing an earlier source cannot refill it.
Changing the grouping of earlier notes cannot enlarge it either; growth is
limited to the work contributed by newly admitted sources.

`batch_budget_exhausted` stops further generation; `batch_budget_invalid`
refuses an incompatible plan or an attempted historical job without a spending
record. Unprocessed notes remain available. Old queued, never-attempted jobs
can initialize the new allowance. Fenced native consolidation jobs can continue
an eligible interrupted/partial attempt using the same job and allowance;
current authority, exact original sources, journal and indexed effect receipts
are checked again. Missing or changed proof refuses continuation. Historical
attempted jobs without the checkpoint retain their no-replay policy.
There is no schema or account migration. Older workers do not enforce this
allowance and old status readers do not recognize its terminal error codes:
stop/drain current work before considering rollback, and retain the current
build for inspecting new budget refusals. Never erase accounts or job records
to make an older worker accept them.

Normal SHORT→MID generation on an `openai-compatible` chat profile uses a JSON
Schema for both the initial plan and its single correction. The endpoint must
support schema-constrained output; a refusal never triggers a silent downgrade.
The failed batch's notes remain available. Schema conformance describes the
output's structure, not the accuracy of its contents: the result still passes
all strict parsing and pre-write checks. Other profile identities, text merging
and compaction retain their existing generation mode.

Each MID generation also carries a fresh opaque request identifier, so a retry,
correction or restarted job sends a different request body to a response cache.
This applies to consolidation, compaction and MID maintenance. A reasoning-only
response remains an error; cache diagnostics do not turn it into usable output.
See [inference profiles](INFERENCE_PROVIDER_PROFILES.md#mid-generation-freshness-and-response-cache-diagnostics)
for the profile boundary, diagnostics and provider-specific limits.

A successful job accounts for every processed note as integrated or explicitly
discarded with a reason; unprocessed notes remain available. This verifies
disposition and persisted bytes, not the completeness or accuracy of the
model's summary. Review important bank changes and keep authoritative source
records separately. A storage failure can leave earlier writes in the same
batch applied: normal consolidation has no batch-wide rollback, and retains
the failed batch's source notes for diagnosis.

The [`.env.example`](../.env.example) selects the recipe profile
`Qwen/Qwen3.8-27B-FP8`, `LLMAAS_EFFORT=low`, context `500000`, output `200000`,
temperature `0.6` and batches of `2`. These explicit values differ from some
internal defaults (including batch size `3`); upgrading does not overwrite an
existing `.env`. Keep one complete inference configuration family. Split
profiles use `INFERENCE_CHAT_EFFORT` with `openai` or `openai-compatible`.
`COMPACT_THRESHOLD` and `CONSOLIDATION_LEGACY_FRENCH_PROMPTS` are removed; stale
values are ignored.

Context and output allowances must match the actual provider/model. Recipe
values are not universal model capabilities. Leave enough generation headroom:
splitting an input cannot make a growing catalogue fit an undersized output
allowance. Qualify a representative copy before changing an existing profile.

**Language change for existing spaces:** newly generated bank prose and the
residual synthesis are now requested in English, even when your notes, rules
or existing bank are French. Required headings, exact terms, identifiers,
URLs and quotations are preserved; untouched content is not translated just
to change its language. An existing French bank can therefore become bilingual
as it is updated. The removed French-prompt setting cannot restore French
generation. Back up and review a representative copy before upgrading a
language-sensitive workflow.

## Automatic compaction and automatic consolidation

For 1.6.0, automatic compaction and MID archive transfer are enabled by default.
After a queued consolidation successfully processes notes, the server calls the
existing compactor once, under the same space lock, for files exceeding
`BANK_FILE_MAX_SIZE`. `MID_AUTO_COMPACT=false` disables this follow-up;
`MID_AUTO_ARCHIVE=false` pauses LONG transfer while retaining raw captures and
pending work for resumption. These are independent server settings loaded at
startup. Manual `bank_compact` remains available with `manage` permission.
Shared/unsafe routes remain ineligible. Direct MID edits and zero-note jobs do
not trigger compaction.

### Restricting MID archive transfer to listed spaces

`MID_AUTO_ARCHIVE_SPACES` limits the automatic transfer to exact space IDs. It
is a JSON list loaded at startup; changing it in `.env` requires recreating Core
and the worker, which applies it (`docker compose up -d hivemind hivemind-worker`).
The recreated worker waits for the previous worker's 60-second lease to expire:
until then it exits with `worker_already_active` and Docker restarts it. These
restarts stop on their own within about a minute of the old worker stopping.

| Configuration | Spaces whose captures are transferred |
| --- | --- |
| `MID_AUTO_ARCHIVE=false` (any list) | None: the global pause wins |
| `MID_AUTO_ARCHIVE=true`, list unset | Every eligible space (default, unchanged) |
| `MID_AUTO_ARCHIVE=true`, `MID_AUTO_ARCHIVE_SPACES=[]` | None |
| `MID_AUTO_ARCHIVE=true`, `MID_AUTO_ARCHIVE_SPACES=["space-a"]` | `space-a` only, if otherwise eligible |

Matching is exact and case-sensitive. An ID that names no live space matches
nothing. Startup fails on any other value: `null`, an empty value, a bare or
comma-separated string, malformed JSON, an invalid space ID or a duplicate.
A `.env` line holding only the key (no `=`) is refused too when Core reads
that file itself. There is no fallback to every space.

Docker Compose `env_file` is different. There, a bare key is Compose's
passthrough syntax: the value comes from the host shell, and if the shell does
not set it, Compose removes the variable before Core starts. Core then receives
a genuinely absent setting, which means every space. This holds for every
setting, including `MID_AUTO_ARCHIVE` itself (a bare line falls back to
`true`). In a Compose `.env`, always write the key with its value
(`MID_AUTO_ARCHIVE_SPACES=[...]`). After a restart, confirm the effective
scope: the operator configuration inventory shows the loaded list, and an
unlisted control space reports `archive_eligibility: not_allowlisted`.

The list only withholds admission. A capture of an excluded space keeps its
bytes, provenance, retry state and pinned LONG destination; the worker does not
list it and submits no LONG work for it. `mid_archive_retry` refuses such a
capture with `failure_reason: archive_not_allowlisted` without changing it,
while the global pause still answers `archive_disabled`. Once the space is
listed again (or the list is unset), the next worker pass resumes its pending
captures through the usual source verification and idempotency checks.

Per-space status (`graph_status`/`long_status` `mid_automation` and the
`long_pending_list` `automation` field) reports the effective value:
`archive_enabled` is false for an excluded space, and `archive_eligibility` is
`eligible`, `global_pause`, `not_allowlisted` or `space_disabled`.
`archive_override` is true, false or null for the space's saved preference.
The deployment bounds still apply to a space set to On. The configured list
itself is never echoed into a space's status.

Single-space configuration, for example a dev pilot:

```bash
MID_AUTO_ARCHIVE=true
MID_AUTO_ARCHIVE_SPACES=["<pilot-space-id>"]
```

To restore the global pause, set `MID_AUTO_ARCHIVE=false` (the list may stay)
and recreate Core and the worker together, for example
`docker compose up -d hivemind hivemind-worker`: the worker reads both settings
and `docker compose restart` does not reload `.env`. The new worker restarts
on `worker_already_active` until the previous worker's lease expires, as
described above. Pending captures in every space are retained.

Automatic consolidation starts at `AUTO_CONSOLIDATION_THRESHOLD=50` eligible
SHORT notes on classic DirectLocal spaces. Set `0` to disable it. This one
instance default is inherited unless a manage-level operator sets
`space_auto_consolidation(space_id, threshold=75)`; `threshold="default"`
restores inheritance and `0` disables it for that space. The CLI equivalent is
`space auto-consolidation <id> --threshold 75` (or `default`). The server checks
every 30 seconds, admits only an idle space lane and respects the existing
cooldown. It uses the configured inference provider and may incur inference
costs. `space_info` and the Portal show the effective threshold, source and
automatic state; jobs identify the note-threshold trigger. On native AUTH17
spaces the deployment runs automatic consolidation itself, under the instance
policy's maintenance identity (#3721): no user consent and no user right, and
every space without its own setting inherits `AUTO_CONSOLIDATION_THRESHOLD`.
The space's setting is saved by a current Google/OIDC or local user session
with space manage/read/write rights (an operator can only stop it) and does not
depend on that user afterwards. Each effect re-checks the effective threshold,
an active tenant, the active space incarnation outside Mesh, and maintenance
pauses, and is audited `system`/`system` with the deployment ID and the worker
fence. In authority-store mode, the automatic
effect budget scales with the actual note packet and compaction inventory; the
50-note default is not refused because of the former fixed 64-unit allowance.
Manual authority-store compaction uses the same inventory-based sizing.
There is no run quota and no automatic-only limit on bank effects per batch:
each effect is admitted, journaled and audited one by one. A run that
fails before consuming any note is retried after one hour; an uncertain run
stays blocked until the manual recovery. Real storage/inference capacity refusals remain
explicit and preserve all sources. Save `0` to stop new work. Legacy-v3,
auth-off local mode and shared/Mesh routes remain ineligible. See
[Portal maintenance](PORTAL_MAINTENANCE.md) for capacity and rollback limits.
An eligible native continuation retains the same automatic pending job and
charged run across restart; it does not create a new authorization or reset
its inference budget. A permanently refused, unproven or unrecoverable run
keeps automatic admission paused. Inspect that job and complete successful manual global
consolidation with maintenance, or manual compaction, to resume. Changing the
threshold alone does not clear this pause. Manual `mid_consolidate` remains
available under its existing permission rules.
An ordinary run selects eligible notes in the caller's scope and processes
that fixed snapshot in small batches. In authority-store mode one run takes a
window of at most 480 selected notes or 16 MiB, in key order, with unfinished
journal sources first; notes of other agents are read only to be filtered.
The size of the backlog is never a reason to refuse: when notes remain after a
successful manual job, the same transaction queues a follow-up job with the
same identity and selection, which starts after the last examined note
(`follow_up_job_id` in the result). The chain ends when the backlog is drained.
An automatic job takes one window; the threshold policy admits the next one.
Each request reads the complete MID bank. Its files do not consume the 512
auxiliary-observation slots. Bank contents and UTF-8 keys share the existing
32 MiB non-SHORT observation budget with auxiliary reads. Each bank entry
reserves another 1,024 bytes for its map entry and eventual ETag. Empty files
and absent preimages have the same reservation. The SHORT window, individual
object limits and model context checks still apply. An input refusal keeps its
sources for retry and leaves the bank complete.
`CONSOLIDATION_BATCH_SIZE` bounds each LLM request. A batch that exceeds the source capacity of the journal is split
before inference. A source that cannot fit on its own is kept unchanged in
SHORT and excluded from ordinary and automatic consolidation while that
condition holds. Consolidation results report these sources in
`quarantined_notes`, with counts by capacity reason. Following eligible notes
can still be processed. An exact GC consolidation selection that includes a
quarantined source is refused in full. Unfinished journal work keeps its
original recovery path. Native continuations retain these two bounded counts
with the selected cohort. Drain in-flight native jobs before rolling back to
a build that predates this optional checkpoint field. The legacy setting
`CONSOLIDATION_MAX_NOTES` (default `200`) now bounds only one exact GC
selection; a larger set of old notes is reviewed and cleaned in successive GC
runs (`more_old_notes`), as is a delete-only GC above 512 old notes. The automatic threshold is not a cap or
a second cycle setting. Compaction examines every bank filename strictly over
the UTF-8-byte limit, including custom and nested paths.

`long_status.mid_automation` exposes both settings; `/` and
`scripts/mcp_cli.py` show them alongside pending captures and indexing errors.
Consolidation jobs carry a separate timestamped `auto_compaction` outcome:
completed consolidation is not undone by failed maintenance. This job history
is process-local. Zero pending captures does not prove that every current MID
file is indexed. The displayed documentary graph is separate from MID archives.
A compacted file may remain above the threshold and be compacted again after a
later consolidation. Each attempt can retain a full-space backup and a distinct
LONG capture; this version adds neither cross-capture deduplication nor retention.

## What compaction produces

Compaction refines medium-term memory so a new chat can understand the situation and resume
useful work. It deliberately summarizes secondary detail. The program separates
recent and undated passages from older dated history; the model extracts useful
historical lessons, then writes a concise Markdown handoff. Dates guide reading
priority and do not prove which statement is correct. The recent-input boundary
keeps passages of the same date together, even above the advisory byte marker.

`BANK_FILE_MAX_SIZE` remains a positive per-file threshold in persisted UTF-8
bytes. It also guides the recent-input and output reservations; it imposes no
summary length or retention ratio. A result must be non-empty and strictly
smaller, but may remain above the threshold. Original H1 headings and file paths
are owned by the code. One corrective generation per file is allowed for unusable
model responses, shared across stages; timeouts and other provider failures
remain terminal. Generated summary bodies are checked against the normal
editor's Markdown grammar to support subsequent consolidation edits.

Upgrading from 1.5.0 requires no new environment variable or storage migration.
Compaction can now produce a summary smaller than 5% of its source: it keeps
useful working context rather than a minimum quantity of text. Review a
representative copy before applying it to an important bank.

Apply is DirectLocal-only: all candidates are prepared before the existing
verified backup, writes, readback and bounded rollback. Shared Project Mesh
routes refuse before inference or mutation. Context-incompatible requests fail
before that request is sent. Compaction has no multipart persistence or
crash-durable resume. In 1.6.0, verified pre-compaction captures are retained
