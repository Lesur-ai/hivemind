# Durable maintenance worker

In authority-store mode, `hivemind-worker` executes queued maintenance jobs.
The API admits work and returns a job ID; admission is not completion. The
worker and API must use the same authority database and memory storage. Run
one worker service per deployment. Compose defines the `hivemind-worker`
service; apply the same deployment overlays and environment as Core, except do
not provide the Core Mesh signing key `HIVEMIND_MESH_PRIVATE_KEY` to the worker,
including in deployments outside Compose. The bundled Compose configuration
masks it for the worker.

Core verifies the audit trail at startup and in full daily, and the worker
verifies it once at startup, replaying from the last usable checkpoint or
from the audit anchor if none is available.

For example, with the authority overlay configured:

```sh
docker compose -f docker-compose.yml -f docker-compose.auth17.yml up -d hivemind hivemind-worker
docker compose -f docker-compose.yml -f docker-compose.auth17.yml logs --tail=100 hivemind-worker
```

The authority overlay reads everything it needs from the Core private volume;
do not put credentials in commands or logs. After changing `.env`, recreate
both services as above: `docker compose restart` keeps the environment a
container was created with. The worker re-admits every job with its own
settings; in particular, without `AUTH_RUNTIME_OAUTH_POLICY_FILE` it logs an
error at start when the authority store holds live OAuth connections or Claude
organization trust, and refuses jobs requested by OAuth agents with the
`permanent` cause `oauth_policy_missing` after one attempt. In
local auth-off mode the worker service remains idle and the local in-process
consolidation path continues to be used.

The deployment worker runs one durable FIFO lane per space. Manual and
automatic consolidation, standalone compaction and reviewed GC share that
lane. Compaction triggered by a consolidation remains part of its job.
Other eligible spaces can run concurrently. A lane stays occupied through
handler cleanup, including when its job lease expires. Database and provider
capacity can affect dispatch and completion latency.

Use `bank_consolidation_status(job_id)` to inspect an admitted job and
`bank_consolidation_queues` for per-space activity. A caller needs the
corresponding space access; jobs belonging to another caller require manage
access. Store-mode status reports `queued`, `running`, `succeeded`, or
`dead_letter`, with bounded error codes and safe result aggregates. A
`dead_letter` also reports the legacy status `failed`. The job remains in the
authority database across process restart. The worker retries an ordinary
failure up to three attempts, unless its cause is recognized as permanent
(see the diagnostic below). A newly admitted, globally fenced native
consolidation retains its exact selection, shared inference allowance and
journal/receipt references in the existing job. It may continue an eligible
partial or interrupted attempt through the same FIFO lane. Every attempt
reconstructs current principal, grants, consent/authorization ID, incarnation
and selection before and after object reads; a result or diagnostic grants
nothing. Verified prepared work is reused without inference. A missing source
requires both its applied journal bytes and this job's DELETE receipt of
exactly those bytes, settled `committed` by the worker or `refused` by an
operator (#3192); an unsettled DELETE or a restored/changed source does not
qualify. Receipts are read with every settlement the authority accepts: the
worker's own outcome, the restart reconciliation's refusal and the operator's
decision. A unit applied by an earlier job (for example a job that ended in
`dead_letter` before removing its notes) is finished by the next job of the
same agent without inference: its remaining notes are removed, a note already
gone is neither counted nor removed again, and the bank files it wrote may have
been rewritten since by other agents. The bank must still hold the post-image
of every unit the resumed job wrote itself; any other change stops it as a
divergence. Metadata
finalization uses an exact pre/post plan and counts each original note once.
Historical jobs without this proof keep the terminal partial/no-replay policy.
Each refusal of a continuation check logs one line,
`Consolidation continuation refused: space=<space-id> job=<job-id> attempt=<n> check=<check> key=<object> marker=<batch-id> event=<event-id> code=<code>`,
with no note content; `key`, `marker` and `event` are `-` when the check has
none.
Diagnose the reported error and the
underlying service before submitting new work; do not assume a failed or
missing response means no effect occurred.

A job requested by an agent belongs to that agent, not to the credential that
carried the request (#2925). The job keeps the credential's ID, never its
secret or hash, as the reference to the authorization the request was made
under: the agent's own grants for a static agent credential, the grant family
and its client for a standard OAuth token, the member's binding, organization
trust and client for a Claude Auto-connect token. At each start, retry and
continuation checkpoint the worker checks that authorization and the agent's
current rights, with the request's OAuth scope as a ceiling, exactly as the
API does for a live request, except for the lifetime of that one bearer. An
access token that expires (900 seconds for Claude) or that the client
refreshes therefore no longer stops a queued or running job. Effects are
audited as the agent's, with the requesting credential's ID.

A job stops when that authorization is withdrawn, not when a credential is.
These changes stop it, after one attempt, with the cause
`authorization_revoked`: a revoked OAuth or Claude access token (revoking one
OAuth token revokes its grant family, as does disabling the client); the client
disabled or revised; the Claude organization trust or member binding revised;
any change to the agent, a suspension included, which grows its revision.
A grant family past its end stops it with `authorization_expired`. A suspended
member, a right removed from the space or a tenant made inactive keeps the
ordinary `authority_refused` and its retries, since an operator can restore
them. An expired Claude access that a queued or running job names is kept until
that job ends, then housekeeping deletes it.

For a static agent credential the agent itself is the authorization: revoking
or rotating that credential does not stop the jobs it already queued, which
keep running under the agent's current grants. After revoking a leaked static
token, disable the agent (or remove its grants) to stop those jobs, then issue
it a new credential and enable it again; a re-enabled agent has a new revision,
so the earlier jobs stay stopped.

A historical consolidation without a native continuation checkpoint that was
still running when its worker stopped is never executed again. After lease
expiry, quarantine and effect reconciliation, it
reports `progress.phase: cancelled` and `error: lease_expired` with the
existing terminal `failed` status (`dead_letter` in the store). If the
consolidation result had already been saved, the job reports `succeeded` with
that result and a separate cancelled compaction outcome requiring attention.
The queue retains admitted jobs and their order. To continue consolidation,
submit a fresh request through the usual admission path. Confirmed MID files,
SHORT deletions and journal evidence are retained. An unfinished batch's
sources are kept until its writes can be verified; a new job can reuse the
existing journal, including the exact prepared bytes of a partially applied
batch.

A busy authority store alone does not leave a write unsettled. When the worker
settles a memory write it has just verified and another writer holds the
store past its lock timeout (5 seconds on SQLite and PostgreSQL), the worker
appends the same settlement again, starting no new try after 15 seconds, off
its event loop, so
its job and deployment heartbeats keep running and the job then completes
without a restart (#3163). Each try runs under the same job and worker fence,
which the store re-checks, so nothing is written once either lease is lost. A
row already recorded for that write is accepted only when it is exactly this
settlement (a lost commit reply); a different row, any other store refusal or
an unexpected error is not retried. A try that could not start within the
budget, for example behind other work on the authority threads, is dropped
without writing anything and reported as `not_started`. A settlement that
needed a retry logs
`Memory effect settlement retried: producer=<worker|core> job=<job-id|-> space=<space-id> attempt=<event-id> effect=<put|delete> outcome=<committed|uncertain|refused> error=conflict exception=StoreError tries=<n>`;
one that still fails logs the same fields as a warning,
`Memory effect settlement failed`, with the closed error code (`conflict`
after the budget, `not_started`, `lease_lost`, `constraint`,
`evidence_mismatch`, `cancelled`, …) and the exception class name. Neither line carries the object
key, content, an error message or a credential. Core settles its own SHORT and
MID writes the same way.

An unsettled effect keeps its space out of dispatch, even if the expired job
still appears running because its row cannot be closed. When its own terminal
write is refused for this reason, the worker records the `intervention`
diagnostic `effect_unsettled` (phase `settlement`) on the job, which stays
`running`, ends the job's lease, and logs `Durable job held:
reason=effect_unsettled` with the space and job.

The running worker then settles its own unsettled effect without a restart
(#3133). It keeps, in memory, each write it attempted whose settlement it has
not seen recorded. About every 15 seconds, for such a write whose job no longer
runs in the process, it applies the startup rules below once 40 seconds have
passed since the job's lease ended: every worker request checks a live job lease
just before it starts and is bounded by the 35-second physical deadline, so no
request of that job can still land. The store re-checks that condition, the
worker's own lease and term and the attempt itself before it writes. A settled
write logs `Worker effect reconciled without restart: space=<space-id>
job=<job-id> event=<event-id> effect=put outcome=<committed|refused>`; the
space is then offered to a claim at once, which closes the held job by the
rules of a reclaimed job below, and the next queued job of the space runs. A
held job therefore leaves `running` about a minute after the hold. A worker
that cannot read storage evidence logs a warning and tries again at the next
sweep. Settlement rows keep the existing vocabulary (`committed`, or `refused`
with reason `takeover`), whether startup or the running worker wrote them.

A write whose `attempted` row was appended but whose outcome is not known yet
leaves one warning line naming why, before its settlement:
`Memory effect interrupted: producer=<worker|core> job=<job-id|-> space=<space-id> attempt=<event-id> effect=<put|delete> outcome=uncertain error=<code> exception=<class>`
(at info level when the outcome is `refused`), and an `attempted` append that
failed with an unknown result logs `Memory effect attempt not recorded: …` with
the same fields. Like the settlement lines, they carry no object key, content,
error message or credential.

A missing object after an unknown DELETE never settles the attempt, at startup
or in the running worker: it logs `Worker DELETE needs operator settlement`
with its space, job and event once, and the job stays held. Core's `/health`
reports `degraded` with `services.jobs.held_jobs` once a running job's lease
ended more than five minutes ago, and the Portal's Space overview shows the
held consolidation as `Needs attention` with the operator procedure named.
Startup reconciliation still runs once the previous worker's lease and the
quarantine have passed. A clean restart remains a way to trigger it, with the
stop allowance below; until the stopped worker's lease expires, the new worker
exits with `worker_already_active` and Compose restarts it. The restart
interrupts the worker for every space. Startup reconciliation records an
attempted PUT as committed when the stored bytes match its recorded size and
digest, and as refused when the object is missing or different. It leaves an
attempted DELETE unsettled. It examines only attempts that no
committed row settles; the new worker reads them from the audit trail during the
quarantine. Committed history is not examined: a commit that contradicts its
attempt is refused when a job of its space is claimed, which stops the worker.
It logs `Worker startup recovery started` and `Worker startup recovery finished`
(or `stopped`) with the counts and the duration, quarantine included, and no job
is dispatched in between. While it runs,
Core's `/health` reports `degraded` with `services.jobs.recovering: true`: the
worker leaves the marker `worker-recovery.json` on the operational volume it
shares with Core, and Core shows it only while the live worker lease is that
worker's. Core samples health every 30 seconds, so a shorter recovery may not
appear there. The operator steps are in
[Troubleshooting](product/operate/troubleshooting.md#a-consolidation-stays-running-and-later-jobs-of-its-space-wait).
Until reconciliation or an authorized operator settlement resolves the effect,
the affected lane stays blocked while other eligible spaces continue. Use the
space, job and event in the worker log to locate the evidence, then use the
[online memory pause and settlement procedure](UPGRADE_1_6_TO_1_7.md#store-backed-online-memory-pause).
After settlement, a native job with valid continuation proof may be claimed
again under current admission; an older job is closed without executing it.
A running worker offers a blocked space to a claim again 2 seconds after the
claim that found it blocked, then after a delay that doubles up to 60 seconds,
so a space settled without a restart runs again within about a minute. A
restarted worker offers it at once, and the next job of a space whose claim
closed its previous job is not delayed.
An unavailable exact read stops startup before dispatch. Divergence, revoked
authority, invalid checkpoint/budget or an unresolved effect never permits
automatic replay. Standalone compaction and GC retain their existing policy.

SIGTERM first stops new claims and requests a cooperative stop before the next
native generation/unit/finalization effect. An already owned submitted effect
still drains through its existing fence, including a settlement retry. No
try starts after its 15-second budget and a try still queued for an authority
thread at that point is dropped unrun. A try or readback that has started is
always waited for, because it may still commit; it lasts as long as the store
call. The store bounds its lock waits (5 seconds on SQLite; on PostgreSQL 5
seconds per lock and per connection), so when those calls end within these
timeouts the settlement ends within about 32 seconds, inside the drain. A
PostgreSQL command or commit that stalls without a lock wait is not bounded,
for this call as for any other authority call of the worker. An uncooperative run is cancelled at
the existing 35-second physical-request bound; a second SIGTERM cancels sooner.
The shipped Compose worker allows 45 seconds before SIGKILL, covering that bound
and shutdown cleanup. Keep the same allowance for manual stops:
`docker compose stop -t 45 hivemind-worker`. A shorter Docker stop timeout can
interrupt the drain and requires the forced-stop recovery below.
Forced process termination still requires lease/quarantine/effect reconciliation.

An eligible native continuation keeps the same automatic pending job and
charged run, without granting a new consent or refund. A permanently refused,
spent, unproven or unrecoverable run keeps the attention hold. After the space
is safe, a new authorized manual global consolidation can
clear the hold under the existing [Portal recovery procedure](PORTAL_MAINTENANCE.md).
It must process at least one SHORT note, and the follow-up must succeed, be
unneeded, or be disabled. If SHORT is empty, the hold remains until there is
new work. This does not refund the run. The persisted state and error vocabulary is
unchanged for historical rows. Older workers cannot enforce the new checkpoint
and shared allowance: stop/drain before rollback and retain the current build
to inspect started new-format work. No DDL or account reset is required.

If a worker stops after a compaction effect was attempted, the job is not
replayed. Once its effect evidence is reconciled it enters `dead_letter` with
`compaction_partial` and `recovery_required`; inspect the retained compaction
preimage and follow the approved recovery procedure before submitting new work.
Known consolidation batch failures report a bounded reason such as
`batch_llm_failed` or `batch_write_failed`. When present, isolated-batch
counts and the failed batch and note indices are retained; unclassified
exceptions report `worker_failed` without provider details.

A stopped job also reports an optional `diagnostic` beside its result: a
closed `cause`, its `category` (`transient`, `permanent`, `intervention` or
`unknown`), the `phase`, and when known the generation attempts and the
acquired and remaining notes and batches. The field list is in
[MCP_TOOLS_SPEC.md](MCP_TOOLS_SPEC.md). It carries closed codes and bounded
integers only. A job whose cause is recognized as `permanent` (for example
invalid space metadata, a capacity bound met while reading, an unfinished
batch that needs its original selection, or a provider refusal that is not
retryable) is closed after its first attempt instead of running three times;
`transient` and `unknown` causes keep the three attempts. A context window
exhausted by the batch's original prompt is `permanent`; one exhausted only
by the prompt that corrects a refused answer is `correction_window_exhausted`,
not established, and keeps the three attempts, because that prompt carries
the model's own rejected output and a later run starts from the original
prompt. A fixed-code
refusal that stopped a job before it produced a result keeps `worker_failed`
and gains its cause, for example `capacity_exceeded` or `authority_refused`.
Every failed attempt leaves one worker log line, `Durable job attempt failed`,
with the job ID, kind, space, attempt, closed error code, phase, cause and the
resulting state; it carries no message, credential or note content.
A refusal met while writing or finalizing (for example a maintenance pause or
an unsettled effect) is reported as that cause on the partial result.

The diagnostic describes the last observed stop and nothing more. It is never
read to lease, requeue or resume a job; submit new work through the usual
admission path. When the store itself ends a job (`lease_expired`, or
`compaction_partial` on reclaim), the earlier attempt's diagnostic is dropped.
When an unsettled effect refuses a job's terminal write, the owning worker
records `effect_unsettled` on the still-running row so the status says why
it stays open.

The diagnostic is stored in its own optional key of the job payload. The
`result`, `progress` and `error_code` vocabularies are unchanged, so earlier
rows read as before and an earlier build still reads rows written by this
one; it ignores the diagnostic and would run a `permanent` failure three
times again.
GC reports `gc_reviewed_set_changed` or `eligible_set_proposal_required`
without retrying; obtain and review a new eligible-set proposal before
submitting another GC job.

Operations and Analytics read these jobs from the authority store. A worker
restart or lease change does not create another operation for the same job.
The queued and first-start times remain stable through retries; the terminal
outcome appears after the worker commits it. Compaction run as a consolidation
follow-up appears under its parent operation. Garbage collection uses the
consolidation family with origin `gc` in Operations. Delete-only jobs keep
their own outcome; only GC jobs that ran consolidation contribute to
consolidation figures. Refusals are recorded as skipped with the refusal code.
The overall success rate covers executed operations in the selected families,
including delete-only GC.
A partial operation with confirmed recovery requirements shows
`recovery_required` alongside its outcome.

The read is restricted to the Analytics generation verified at admission and
the retention window. Work without a verified binding cannot be attributed
to the current generation; it leaves a gap for the affected space, family and
time. Unavailable or over-limit history is reported as incomplete, and the
authority read does not fill gaps in Core's Analytics writer coverage.
Only bounded measures and machine codes are exposed; note names and provider
text are not included.

A lease prevents two workers from executing concurrently. A replacement
waits for the previous lease to expire and for the physical-effect quarantine
before recovery. Unresolved or ambiguous effect evidence stops processing
rather than replaying a possibly completed write in that space; other spaces
can continue. The 40-second quarantine and 35-second effect deadline assume at
most five seconds of clock skew between worker hosts. Keep host clocks
synchronized when using a shared PostgreSQL authority. Inspect the worker logs and
audit evidence, and use the deployment's approved maintenance and recovery
procedure; do not edit jobs, leases, audit records or storage objects directly
to force progress. Job and lease changes do not change the policy snapshot
version. Admission and dead-letter events are audited separately from memory
write attempts and outcomes.

Terminal job rows are currently retained without automatic cleanup; a
successful job retains only the fields needed for status, while dead-letter
jobs retain their work payload for recovery. Worker-attempt history is scanned
at startup and when an interrupted compaction is reclaimed. A claim also scans
the audit history of its space while holding a write transaction; for a blocked
space the worker repeats that claim at most once a minute once its delay has
grown, instead of on every dispatch pass (#3168). Audit
retention is normally 90 days, but unresolved jobs pin evidence and unavailable
exports can delay pruning, so it is not a hard bound on scan size. Monitor
authority database growth, claim latency and worker startup time. Retention and
scan-cost work is tracked in #1795, including the impact on Analytics queries
that filter historical job payloads; do not delete records manually.

Pre-release authority stores and snapshots created before this jobs schema are
incompatible. Recreate only the development stores covered by the approved
transition; do not apply that instruction to production data.
