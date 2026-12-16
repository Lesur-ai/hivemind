# Memory maintenance with a Portal session

The same Google/OIDC or local password + TOTP session can run manual memory
maintenance on a space where the user currently has **manage** access. A
session creates no agent and gains no rights from signing in. Losing the grant,
logging out or expiring the session prevents new work and new commit effects.

In **Settings → Maintenance**:

- **Check size** scans the MID bank. **Compact bank** confirms LLM compaction;
  the result reports actual byte sizes and the retained preimage, including
  recovery status on a failed or partial apply. A native snapshot includes the
  whole space, including journal/trash. In authority-store mode, manual and
  automatic compaction size apply/rollback/capture work from the complete MID
  inventory. Snapshot copies have a separate **512 MiB** charged source-volume
  bound, at least **1 KiB per object**, a separate **32,768-object** inventory
  bound and **1 MiB per object**, with exact readback and source-drift checks.
  Copies are sequential; the larger volume does not increase inventory memory.
  Known over-capacity snapshots return `compaction_preimage_capacity` before any
  copy or bank change.
  Inspect the reported snapshot capacity before retrying. Completed copies
  from failed attempts remain retained; no automatic pruning is added. Plan
  storage for every retained preimage (up to 512 MiB per run); this path does
  not check available target capacity or prune previous copies.
- **Check files** previews misnamed files and duplicates. **Apply repairs** runs
  the existing copy-before-delete repair and reports its actual result.
- **Review trash** lists retained SHORT notes. Select a note and confirm
  **Restore original note** to restore its original key, bytes and attribution.
  This does not roll MID back. The next consolidation considers the note again.
  A failed response may leave the original active and its trash entry retained;
  refresh and retry the same entry to reconcile it without creating another note.

A successful native manual consolidation now uses the same configured
post-consolidation compaction follow-up as automatic/classic consolidation. It
can incur a separate model call, retain a whole-space preimage and consume the
same inventory-based allocation; the result reports consolidation and follow-up
separately. The follow-up uses the manual session's current space maintenance
rights through the existing #1615 compaction owner. Acknowledged consolidation
is preserved and pending recovery is not cleared by a skipped follow-up.

In **Memory → Short**, a human manager consolidates **All agents** explicitly;
there is no human “my agent” identity. Admission returns the existing job ID.
**Activity** and the manual status path report the job outcome. In authority-store
mode the [durable worker](DURABLE_WORKER.md) keeps queued jobs across restart
and cancels an interrupted consolidation without replaying its ID. Local
auth-off mode retains the process-local, best-effort queue. Do not infer
completion from admission or automatically resubmit an unknown result.

The existing **Retry shown captures…** action requests another worker pass for
exact blocked MID captures. `accepted` means the retry schedule was durably
reset, not that LONG ingestion completed. `pending` and `already_running` do not
submit duplicate work. The original destination, source hashes and any active
job are preserved; the existing capture status remains the result path.

These operations keep their existing DirectLocal support. Mesh/staged routes,
reservations, unsafe state and unavailable storage qualification fail closed.
The interface distinguishes missing rights from a temporarily unavailable
capability; no token, extra login or legacy administrator workaround is used.
In **Settings → Automatic consolidation** (also the Configuration space panel),
a current manager saves the space's own threshold, or **default** to follow the
instance setting again (#3721). Automatic consolidation follows the instance
policy: every space without its own setting uses `AUTO_CONSOLIDATION_THRESHOLD`,
and the deployment runs it under its own maintenance identity (audited
`system`/`system`, with the worker fence), with no user consent and no user
right. The space's setting is stored in the authority store
(`space_auto_consolidation`, schema step 7), names no user, and survives the
removal of the person who saved it. Save `0` to stop new admission and effects. A deployment
operator can also stop it without a grant on the space, which writes `0`; only a
manager can enable or retune it (#2196).
During an active automatic run, non-zero/default policy edits are refused. Explicit
0 remains available: it stops new effects and can leave partial/pending work that
requires the existing manual recovery procedure.
In authority-store mode, automatic resource sizing follows the server-planned
packet. Consolidation budgets `2*N + 14*B + 4` effect units for N eligible notes
and B actual journal batches. For example, 50 notes in batches of 3 require 342
units; this is the planned allowance, not a refusal against the old fixed 64.
The status keeps `capacity_model: store_effect_budget`, `budget_units`,
`available_units` and `required_units`. Threshold-based status is a preview;
eligibility and input preflight recompute the actual selected packet before
inference. An oversized model plan still refuses before journal/bank writes.

The instance policy, the space's lifecycle (tenant active, space active, same
incarnation, outside Mesh), conditional writes and the verified journal remain
the admission authority, re-checked at every effect. Resource sizing grants no
additional rights. There is no run quota: a fourth or a tenth run starts like
the first, and an automatic batch writes as many bank files as a manual one: each
bank effect is still admitted, journaled and audited one by one. A run
that fails before consuming any note is retried after one hour; a run that
consumed notes or whose outcome is uncertain keeps its pending marker until the
manual recovery. At most four automatic jobs are queued
at a time; ready spaces take turns in a rotating order.
Sources and unresolved work are never dropped to fit an allowance.

Automatic compaction sizes apply, possible rollback and retained capture from
its actual bank inventory (`2*bank_files + 1`, plus finalization). It does not
spend the remainder of a fixed consolidation ceiling. Full preimage copies
keep their separate 512 MiB charged source-volume bound, at least 1 KiB per object,
and the unchanged 32,768-object inventory bound,
with exact readback and source-drift checks. A real capacity refusal happens
before compaction inference/copying and preserves all sources. Manual store
compaction uses the same inventory sizing. The retired user-fence
ledger is neither counted nor reconstructed for these store operations.

The durable worker runs the qualified compaction follow-up and retains its
separate outcome. Failed maintenance does not undo acknowledged consolidation;
the pending hold and preimage/recovery evidence remain. Completed captures
feed the existing Core archive projector automatically; no manual LONG push is
part of that lifecycle. These display fields are observational, never source
consumption or recovery authority.

The existing 30-second producer, cooldown, per-space lane and bank lock govern
execution. Provider work may incur inference costs. Humans still cannot author
SHORT notes directly, and original notes retain their agents' attribution.

The panel exposes enabled/disabled/waiting/running and pending/failure states,
plus the last durably recorded automatic result. That bounded display result
survives restart; Activity and the existing journal/status paths provide detail.
An uncertain run retains its inhibition marker across policy edits and restart
when the marker write committed. Do not retry it by saving another threshold.
The existing store-mode recovery is a successful manual
global consolidation initiated from the Portal under current maintenance
rights. It must process at least one note, and its follow-up maintenance must
finish without a failure or recovery-required result. The MCP agent route does
not have the managed maintenance identity needed to clear this marker. Manual
compaction also cannot clear it because its `compact` purpose does not authorize
control-record writes. A failed compaction retains the marker and leaves the
space paused. If the process restarts before an uncertain
MID marker attempt is settled, its process-local retry record is lost. The
durable worker checks the exact storage bytes against the retained attempt.
Use the [worker recovery procedure](DURABLE_WORKER.md) for unresolved evidence.
Losing authority can prevent result cleanup too: a pending marker never proves
that nothing was written.
Automatic follow-up retains the same inventory sizing and snapshot resource
bounds above. Capacity refusal may follow a successfully consolidated batch; the
consolidation result is retained and automatic admission remains paused until
verified manual maintenance. No automatic pruning, new scheduler or recovery
engine is introduced.

## Persistence and rollback

Maintenance uses the existing #1612 user/session-owned MID tickets, fences,
conditional commit owner, worker ACKs, journal and recovery paths. Each
maintenance payload has a closed purpose and key/effect scope; a SHORT restore
PUT also binds the retained original entry. Compaction snapshot copies reuse
a closed compact-purpose subtype of the existing exact-source payload under
the session's current manage right. Existing personal-agent payloads are unchanged.
No new queue, maintenance algorithm, recovery protocol or agent credential is
created. Agent operations and plain MID session payloads keep their formats.

The first maintenance payload adds a variant that older binaries cannot decode;
they reject it rather than bypassing its authority. A binary rollback therefore
requires a coordinated pre-feature authority and data backup. Restoring only
an old registry after subsequent memory writes is not a lossless rollback.
There is no dedicated maintenance-admission switch. Withdrawing a user's current
space manage grant or revoking its session stops its new work; pending tickets
still need the existing drain/recovery procedure.

If authority is lost after some bank writes, the existing compactor can report
`partial`, `recovery_required` and an unverified rollback. The retained preimage
remains; the revoked session cannot authorize recovery. An operator with current
space authority must inspect the reported preimage/result and use the existing
recovery procedure. The Portal does not automatically retry or regain rights.
No live restore or migration is implied by these compatibility notes.

Automatic MID effects use the instance policy's maintenance identity and reuse
the maintenance payloads above; a durable automatic job stores only the space,
its incarnation and the purpose. Jobs queued before #3721 under a consent are
resumed under the policy identity. Native control objects stay readable in
versions 1 to 3 and are written as version 1 or 2. Source/journal/ACK evidence
remains the authority for consumption, settlement and uncertain recovery.

Fresh authority genesis includes the additive collection even while it is empty,
so a newly installed deployment already requires a compatible binary. Existing
pre-feature roots remain readable until a new consent/ticket/control variant is
written; after that older binaries must fail closed. Disable native policies
before an operational rollback. Binary rollback
after writes requires a compatible pre-feature authority **and** space backup,
coordinated under explicit operator authorization. Restoring an old authority
root alone after later memory writes can lose or orphan state and is not a
rollback procedure. No rollback, restore, deployment or live operation is
performed by this implementation.
