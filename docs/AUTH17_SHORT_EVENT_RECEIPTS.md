# Durable SHORT event admission and write receipts (P3-A, #1348)

Status: 1.7.0 integration. The internal lifecycle contract is
ADR-0033 (a private design record), ratified from specification #1346. This page covers the internal interface,
the durable layout, recovery, limits, compatibility and the unsupported
profiles. P3-B (#1349) exposes `short_note_once` and `short_note_receipt` over MCP;
P3-C (#1350) owns the plugin client: its local event records, its `resolve`
and `retry` commands and its removal safety are documented with the plugin, not
here. No plugin command or Portal screen is added by the server facade. Nothing
here changes `short_note`.

Hivemind 1.7.0 does not offer receipted SHORT writes (#2500). The MCP tools
are not registered, and the capability answers `available: false` to every
caller; see the
[2026-11-14 amendment](#2026-11-14-amendment--not-offered-on-the-17-line-2500).
The internal service below stays in the release so that notes written with a
receipt by earlier builds are still settled, consolidated and collected.

The original ledger-based internal layout described below remains relevant to
the transitional ledger runtime only. For authority-store mode, the dated
amendments at the end of this page replace that layout and its recovery basis.

## MCP current rights and diagnostics

The wire schema is [MCP_TOOLS_SPEC](MCP_TOOLS_SPEC.md#short_note_once-and-short_note_receipt-native-managed-profile).
First read `system_about.capabilities.short_write_receipts`: absence or
`available: false` means unsupported. An available runtime still checks the
specific space route and current rights on every call. Do not infer access from
discovery, a retained receipt or a previous successful call.

| Current caller state | Lookup | Admission or retry |
| --- | --- | --- |
| Same native agent/association, read and write | Yes | Yes, within the event window |
| Current credential rotation, same agent/association | Yes | Current write rights required |
| Same agent, retained read but removed write | Yes | `unauthorized` |
| Lost read, revoked credential, suspended agent | No protected details | No new effect |
| Reassigned agent/changed association | `scope_changed` or refusal | Refused before conflict details |
| Other agent, including same display name | Only its own bound namespace | Cannot inherit the original event |
| Recreated space or changed installation | Different response binding; no old outcome inherited | No authority from old evidence |
| Legacy, LOCAL-NONE, unsupported owner or Mesh/STAGED/reserved/unsafe route | Unsupported | Unsupported, before mutation |

Keep the event `v1:<13-digit Unix milliseconds>:<lowercase UUIDv4>` unchanged.
Keep exact content whitespace and ordered normalized tags. Compare response
deployment, instance, space incarnation, agent and association with the intended
destination/identity; compare the semantic request digest when it is known.
The binding comes from the service's lifecycle-protected read, before any effect
or receipt disclosure; there is no post-call metadata lookup.

| Outcome/diagnostic | Safe action |
| --- | --- |
| `committed` with matching binding/digest | Record durable commit; the live note may already be consumed |
| `pending` | Keep unknown; an old effect may still land |
| `not_admitted` | Observation only; only an explicit same-event retry may be considered |
| `rejected` | Retained terminal proof that no effect can still land |
| `expired` | Keep unknown; never manufacture a new event as resolution |
| `recovery_required` | Stop automatic retry; preserve the event for operator diagnosis |
| `receipt_unavailable`, timeout, transport error or partial/mismatched response | Keep unknown; never fall back to legacy writing |
| `unauthorized`, `scope_changed`, revoked credential | Restore legitimate current access through existing administration; receipts grant nothing |
| `capacity_exceeded` | Diagnose retained/pending records and existing limits; never evict unresolved events |

Status lookup is explicit and read-only. It does not repair, collect, settle or
poll; neither this facade nor `mid_consolidate` introduces automatic replay or
polling. Queue acceptance of `mid_consolidate` still does not prove completion.
Errors and logs exclude payloads, credentials, auth proofs, storage keys and raw
backend details, including SDK argument-validation and response-serialization
failures. There is no impersonation or generic receipt search/listing API.

## What it guarantees

After a SHORT write loses its reply, the originating agent can ask the same
server for a durable, currently authorized outcome, including after a restart
and after SHORT consolidation. Repeating one admitted event with identical
content never creates a second note. Conflicting content is refused.

It is bounded event idempotency and verifiable commit status. It is not
exactly-once execution of a user's intent, universal delivery, or a guarantee
that accepted content is later represented faithfully in MID or LONG.

## Supported profile

Profile `native-auth17-direct-local-single-owner/v1`:

- a native AUTH17 managed agent, over the existing supported Bearer channel;
- an installation whose runtime is ready with the native SHORT route active
  (which implies the qualified single-owner exclusion proven at start);
- a local SHORT space whose write route is `DIRECT_LOCAL` and is neither
  reserved, being prepared for Project Mesh, unsafe nor resync-required.

Everything else is refused with `unsupported`: legacy credentials identified
only by `client_name`, LOCAL-NONE, an unready or non-native runtime, Mesh and
STAGED spaces. A process-local lock serializes the owner; it is never offered
as multi-owner safety, and a second writer on the same installation remains
unsupported.

## Internal interface (consumed by P3-B)

`runtime.short_receipts`, a `ShortReceiptService`:

| Call | Meaning |
| --- | --- |
| `capabilities()` | Profile, event grammar, window, retention, capacity and payload limits. Discovery is not authorization. |
| `admit(info, space_id, event_id, category, content, tags="")` | Admit the event or resume the same one. Current write authority is required on every call and again at the commit boundary. |
| `receipt(info, space_id, event_id)` | Read-only lookup. Requires the same agent and association and current read access. It never admits, writes or settles. |
| `recover(space_id, limit=…)` | Evidence-only settlement of already proven effects. Needs no caller authority and creates no effect. |
| `collect(space_id, limit=…)` | Bounded, resumable removal of expired terminal records. |

Results are closed dictionaries. A success is `status: "ok"` with an
`outcome`; an error is `status: "error"` with a stable `code` and no free text,
storage key, credential or backend detail.

| Outcome | Meaning |
| --- | --- |
| `committed` | The note commit is proven and the terminal record was read back. The original note may since have been consolidated. |
| `pending` | An admission or effect is unresolved. Never an acknowledgement. |
| `not_admitted` | No admission was found inside the window. An observation only: an in-flight request may still arrive; only the same event may be retried. |
| `rejected` | A retained terminal record proves no note effect can still land. |
| `expired` | Outside the window with no usable record. Never success and never safe to reissue. |
| `recovery_required` | Contradictory or corrupt evidence, or an unresolved ownership question. No automatic retry. |

Error codes: `unsupported`, `unauthorized`, `event_conflict`,
`event_time_invalid`, `capacity_exceeded`, `receipt_unavailable`,
`scope_changed`, `invalid_request`. Authorization always precedes lookup and
conflict detail, and another agent never learns that a receipt exists.

A result may carry a fixed `reason`, never free text:

| Where | Reasons |
| --- | --- |
| `pending` | `effect_unresolved` (an owned attempt or an unresolved native ticket can still land), `unsettled` (nothing is in flight and no terminal record exists yet), `effect_unconfirmed` (the commit call returned but the note is not yet readable) |
| `recovery_required` | `corrupt`, `receipt_conflict`, `target_conflict`, `proof_unavailable`, `orphan_terminal` |
| `capacity_exceeded` | `agent`, `space`, `bytes`, `inventory`, `tickets`, `active_bytes` (one note above 1 MiB; since #3744 no reason refers to the number of pending notes) |
| `receipt_unavailable` | `clock_regressed`, `unreadable`, `inventory`, `unrecognized_object`, `fence`, `space`, `write`, `delete`, `clock`, `native`, `internal` |

`committed_at` is the time the commit was durably receipted, not the object's
modification time.

## Event, identity and payload

The event ID is `v1:<13-digit Unix milliseconds>:<canonical lowercase UUIDv4>`,
generated once before the first transmission and reused for every attempt. A
different timestamp or UUID is a different event. The server binds the
deployment, space incarnation, agent ID, association revision, operation kind,
event ID and request digest. Rotating a credential keeps the event resolvable by
the same agent and association; reassignment, a same-named agent, a recreated
space or another installation cannot inherit it, and a changed association
fails closed with `scope_changed`.

The payload is the category, exact content and ordered tags. The server
recomputes its SHA-256 over canonical bytes. The same event with the same
payload returns its current outcome with no extra effect; the same event with a
different payload is `event_conflict` and replaces no byte.

## Durable layout and sequence

```text
{space}/_short_write_receipts/v1/{incarnation_digest}/
  fence.json                              monotone time fence
  {agent_id}/{event_digest}/admission.json   create-once; also the capacity reservation
  {agent_id}/{event_digest}/terminal.json    create-once; committed or rejected
```

Authority and the route are checked when a call starts and again as the first step under the lock, since a call
can wait for it behind Mesh preparation, a restore or another receipted write. They are checked once more as
the last steps before each durable action, after the awaits that lead to it: the route, then the write authority
(synchronously), then the time, immediately before the admission is created or the native commit is started.

What a call returns is judged the same way. The result of `admit` and `receipt` (an outcome, a note id, a
conflict, a recovery reason, errors included) is built from stored records, and a revocation can land during any
await on the way. So write authority (`admit`) or read authority (`receipt`) is evaluated once more, synchronously,
as the very last step before the result leaves the service, after the supported profile (a ready runtime and lane, an
owner that is ready or pending, exact storage) has been confirmed again, since an owner can become recovery-required
during the reads while the lane still serves. A caller that lost either gets `unauthorized` or `unsupported` and
nothing else. An effect that already landed stays settled from evidence; only that caller stops learning about it.

A lookup is answered while the runtime owner fences the agent for one of its own unresolved tickets (a lost reply, a
final I/O deadline), which is when it is wanted: the fence is not part of the read question, exactly as it is not part of
`admit`'s. The credential must still be valid and hold read access, and an owner that is not ready or pending still blocks it.

The whole call runs under the space lifecycle lock (`space_lifecycle`), which
space create, delete and restore also take, so the incarnation read at the start
stays current until the terminal record is written.

1. Validate the event, payload and window; check current write authority and the
   supported route.
2. Check capacity, create the admission, then read it back and compare it
   exactly.
3. Render the frozen note and commit it through the native SHORT ticket. The
   lock is held until every submitted SDK write has settled, even if the caller
   is cancelled or a deadline ends the call.
4. Verify the exact note (or the committed ticket's proof) and create the
   terminal record. Success is returned only after the terminal record is read
   back.

The note key and ID are derived from the event, so a retry targets the same
object. A note that already exists with the frozen bytes is receipted, never
rewritten. Missing note bytes after a committed outcome never cause recreation.
No second attempt starts while any earlier attempt can still land.

## Crash and restart

Every boundary has one durable outcome or stays `pending` or
`recovery_required`: before admission (nothing exists), after admission before
a ticket, during submission, after the note commit before the terminal record,
after the terminal record before the response, concurrent exact or conflicting
calls, consolidation after the commit, and restart in each phase.

`recover` and the consolidation guard finish **evidence-only settlement**: they
read the admission, the exact note or the committed ticket's proof, and create
the terminal record. They need no caller authority and create no new effect, so
a revoked initiator's historical effect is still receipted. They never
reauthorize a write and never expose a receipt. `recover` and `collect` are for
internal callers (startup or maintenance code, or P3-B on behalf of an authorized
caller); they are never reachable with a caller's own authority alone, and their counts
and failure reasons are not to be relayed to an agent.

The guard's settlement never waits, neither for the event's own lock (an admission of the same event
may hold it for a whole call) nor for the lifecycle lock: Project Mesh
preparation takes lifecycle and then consolidation, so a consumer that holds the
consolidation lock must not wait for lifecycle. It takes the lock only when it is
free and otherwise leaves the note deferred for that round.

Lookups use the monotone clock without writing. During a clock regression
beyond the tolerance, `admit` (even a replay) answers `receipt_unavailable`
while `receipt` keeps answering. The regression is judged on every fresh reading,
not only when a call starts: if the clock goes back more than the tolerance while
a call is awaiting storage (an evidence read, the fence write, a collection), the
call stops with `receipt_unavailable` / `clock_regressed` instead of admitting,
starting an attempt, writing a permanent `rejected` or removing a record. For a removal the
clock is judged as the last step before each delete is submitted (after the fence write and after the
version to delete was observed), so a rollback at any of those awaits keeps the proof that remains.
Evidence-based `committed` settlement needs no clock and is unaffected. On the
authority store (#1826), equal bytes resolve a pending write only behind a producer
fence or after the 40-second quarantine of its `uncertain` row.

A forward clock jump is not detected: the fence follows it and keeps it. Until real time catches up, new
events whose timestamps are earlier than the fence's window are refused with `event_time_invalid`, and
after the clock is corrected every strict call answers `receipt_unavailable` / `clock_regressed`. Nothing is
duplicated or lost, but receipted writes to that space pause; this release has no operator reset.

## Consolidation and other consumers

A receipted note is deferred by the consolidator's input selection (normal,
manual, GC-driven and `mid_consolidate` runs) and by native GC until its exact
terminal record is durable. Deferral never deletes. Once consumed, the retained
record answers; SHORT search and LONG are never consulted. The legacy GC already
refuses natively authored notes. Ordinary notes and PUB-2 publication notes keep
their behavior.

## Limits

| Limit | Value |
| --- | --- |
| Admission and the start of a new effect attempt | event timestamp + 24 h |
| Future skew accepted | 5 min |
| Terminal retention | ≥ 30 days after settlement, and until the window closed |
| Events per agent per space / per space | 1,000 / 10,000 |
| Metadata per event / per space | 8 KiB / 64 MiB |
| Content | 100,000 characters, 1 MiB final note |
| Tags | 64 entries, 256 characters each |
| Clock regression tolerated before stopping admission and collection | 5 s |

The window bounds the **start** of work, judged on a fresh monotone reading taken as the
last step before the action: before the admission is created and before the native commit
call is started (after the fence has followed that reading). A reading taken earlier in the
call is never trusted across storage round trips. A commit call that was already submitted
may finish after the boundary and is receipted normally; the retention of an outcome counts
from the time it was settled, not from the time the call began.

The count and byte budgets are computed from a bounded exact inventory of the
space's namespace under the lifecycle lock, so they survive restarts and
concurrent callers. New events at a limit are refused with `capacity_exceeded`
before any note mutation; admitted events still settle. A permanently unresolved
event (one whose old attempt could still land) keeps its slot. Collection never
evicts it.

Every admission, and every admission refused at a limit, costs one exact listing
of the namespace, which is at most about 20,000 objects at the caps, while the
lifecycle lock is held. The cost is proportional to the receipts a space really
holds. A deployment expecting a sustained rate near the caps should treat the
per-agent and per-space limits as the throughput budget, not as a hint.

## Settlement and collection

Under capacity pressure (and for an explicit `collect`), the service first settles
the events it can settle from evidence, then collects.

- **Settlement.** An admission that nobody resumed becomes `rejected` once its
  window closed with no unresolved native ticket, no attempt in flight and no
  note; an effect that landed becomes `committed`. An event whose old attempt
  could still land is left `pending` and keeps its slot. `rejected` is a statement
  about time, so it is never written while the clock is behind the time fence.
- **Collection.** It removes the admission and then the terminal record of an
  event only when the terminal record is retention-expired, its note is gone from
  SHORT, no native ticket for the note is unresolved, and no lookup holds the
  event. An interrupted run leaves at most an orphan terminal record, which the
  next run removes.
- **Bounds.** A pass reads at most 64 events (and removes at most 32) from a
  rotating position, so repeating it reaches every event even when the first ones
  cannot be settled or collected yet. A refused admission therefore never turns
  into thousands of sequential reads.

A settled event still holds its slot until its retention (at least 30 days)
elapses, so an agent that abandons events frees their slots one retention later.
If safe collection is unavailable the records are kept and the space reports
`capacity_exceeded`. This feature makes no global or physical S3 history claim,
and noncurrent object versions are not reclaimed by an ordinary delete.

## Backup, restore, deletion and Mesh

- **Backup** copies the namespace with the rest of the space.
- **Restore** of a backup that contains event records (or any unrecognized object
  in the namespace) is **refused** before any effect, in every restore branch,
  with `short_write_receipts_restore_unsupported`. The time fence alone does not
  block. A rollback or partial restore could present a stale `committed` or
  reopen an old event, and restoring a consistent cut is out of scope for this
  release. There is no override in this release, even once every window has
  closed: a backup taken after the first receipted write is not restorable.
  Recover such a space by creating it afresh; its older events are then unknown to
  the server.
- **Space deletion** removes the namespace with the space. A recreated space is
  a new incarnation: its path differs and it inherits nothing.
- **Project Mesh preparation** of a space that holds event records is
  **refused** (`source_has_short_write_receipts`) before any state change, after a
  bounded collection of expired records. Wait for retention to elapse and retry.
  The time fence is never removed: it holds no event, blocks neither restore nor Mesh
  preparation, and is what keeps a collected event from being readmitted.

## Identity details worth knowing

- The author block of the frozen note embeds the agent's display name. Renaming an
  agent while one of its events is pending makes the resume answer `scope_changed`
  until the window closes, after which the event settles as `rejected`.
- `capacity_exceeded` carries the reason `space` or `bytes` when other agents fill
  the shared budget; the writer already holds read access to that space.

## Compatibility and downgrade

- No signature, alias or error of the existing tools changes. The two new
  explicit tools and versioned about capability are additive.
- Upgrading adds the service. The namespace appears only after a receipted
  write.
- Downgrading to a build without the service leaves the namespace inert. The
  committed notes are ordinary SHORT notes and consolidate normally, but a build
  without the guard may consume a note whose terminal record is still pending;
  settle with `recover` before downgrading when pending events exist. Upgrading
  again resumes everything.
- Backups taken by a build without the refusal can be restored by that build;
  restore the namespace only through this release's refusal path.

## Unsupported

Multiple active owners on one installation; legacy and LOCAL-NONE credentials;
Mesh, STAGED, reserved, unsafe and resync routes; restoring a consistent
receipt cut; any quorum, hub, CRDT or Graph-derived authority; a replay queue
(P4); `mid_consolidate` idempotency.

## 2026-11-02 amendment — AUTH-STORE-4

With the authority store, a receipt is based on the exact SHORT note object and
its audit `event_id`; admission and terminal receipt objects and native commit
tickets no longer establish write success. The event marker in the note binds
the space incarnation, agent association, event and request digests. The audit
event ID is derived from the deployment, space, agent, space incarnation and
the original client event ID. The client event ID and public API stay unchanged.
Receipted notes use the client event timestamp and UUID in their filename;
agent and category segments retain the normal filename format. Before a fresh
PUT with no audit row, a bounded lookup checks the event's existing note across
categories. Matching bytes permit audit recovery; different bytes or category
are a conflict without a second note.
Replaying the same event and payload resolves to that note without a
second note; a different payload is refused before any note effect. The public
receipt states remain admitted, pending, conflicting and rejected. A committed
event records a verified note effect; its retained audit row continues to prove
the outcome after consolidation consumes the note. An ambiguous object or
audit result stays pending/uncertain. The memory audit append is audit-only and
must leave `store_version` unchanged; audit details contain no note body or
credential material.

The retained audit row carries the object key and content and request digests.
If a PUT result is uncertain, its audit row uses a distinct UUID derived from
the committed event ID and `uncertain`. A retry that verifies the exact object
appends the committed event; the uncertain row alone never proves commitment.
For MID writes, the event ID binds a caller-carried per-write attempt UUID, the
expected prior object version (JSON `null` for creation) and the operation.
Distinct writes have distinct attempts even when their content and ETag repeat;
the same logical write reuses its attempt on retry. A new write to a target with
an unresolved attempt is refused as `write_pending` until that attempt settles.
Attempt UUID uniqueness is the internal caller's obligation; the store binds the
UUID and exact request tuple rather than enforcing global uniqueness. Reusing a
UUID with a different tuple names a distinct effect and inherits no evidence.
Before a MID effect, a separate attempted audit row records its precondition,
operation and content digest. If that append fails, the effect is not submitted.

An object PUT can succeed before the audit append fails or the process stops.
The object remains readable; a matching retry appends the deterministic audit
event and resolves the receipt. A crash without retry can leave an audit gap
that `verify_audit` cannot detect. Reconciliation is assigned to #1735.
Consumers defer a receipted note until the committed audit event names its
exact key, incarnation, request digest and content digest. A missing or
contradictory audit event keeps the note in SHORT; a later matching retry can
record the audit and make it eligible for consumption.
During migration, consumers may also read a matching committed v1 terminal
sidecar without changing it. The #1730 cutover gate refuses unresolved v1
receipts, and this compatibility reader is temporary until v1 notes expire.

### 2026-11-03 amendment — audit retention and time

An uncertain, attempted or refused memory event records
`settles_event_id` as the corresponding committed event ID. An uncertain row
stays retained until a matching committed event or explicit operator recovery.
A matching definitive refusal resolves an attempted row only if no uncertain
row exists for that event. An attempted MID event uses UUIDv5 of the committed
ID and `attempted`; an uncertain event uses UUIDv5 and `uncertain`.

Memory audit actions are `short.write` and `mid.write`. Their detail binds the
space and object key, SHA-256 of the exact content, content byte count and the
space row's canonical creation time. Receipt rows add the request digest and
association revision; refused receipt rows also carry a reason. MID rows add the
operation and prior version. A DELETE uses a distinct deterministic
event ID from a PUT with the same key, digest and prior version.

Receipt capacity counts committed receipt events from the last 30 days and
unsettled attempts or uncertainties of any age, deduplicated by event. Each
event consumes the canonical detail size excluding `settles_event_id`, plus
512 bytes of headroom; note body bytes are not charged. The #1730 audit prune
must retain a committed receipt's proof while its exact note still exists,
and may release a consumed note's proof after the audit retention period.

Audit timestamps are monotone across all writers. The audit layer clamps each
timestamp to the later of the current tail and retained checkpoint time.
SHORT and MID admissions refuse a regressed wall clock; receipt admission also
checks the event window again immediately before submitting the PUT.
The checkpoint timestamp is supplied by #1730; its integration is required to
retain the fence after pruning the entire audit tail.

Mesh preparation checks both retained legacy sidecars and store audit evidence.
Any unsettled attempted or uncertain memory effect blocks preparation regardless
of age; a committed SHORT receipt for the current incarnation blocks it for
the 30-day answerability period. A contradictory settlement fails closed.
An expired v1 admission and committed terminal pair can be removed only after
the authority audit clock fence passes its retention, the corresponding note is
absent and no unsettled store event targets that note. Missing or invalid proof
remains in place. Collection uses conditional deletes and never writes the old
time fence or ledger; a partial deletion remains fail-closed.

Store memory effects and deferred consolidation require the installed maintenance
guard. A pause refuses new effects, but exact evidence for a prior attempted or
uncertain effect may be settled without another object PUT or DELETE. A write
already admitted before the pause may finish. The runtime guard implementation
and the actual store startup integration are supplied by #1730. The receipt
facade reports `maintenance_paused`, `space_unavailable`, or
`maintenance_unavailable` when the guard refuses or cannot be verified.
The pause does not stop audit-only refused events; backups require a consistent
authority-store snapshot.

If a MID attempt ID is lost, or a DELETE has an ambiguous outcome, the target
can remain fenced. The audited operator settlement command and operator guide
are assigned to #1764 before release; they are not available in this change.

In the transition to the store-only runtime, the automatic consolidation
producer and its status path remain unavailable: they still require the legacy
authority controller. #1763 ports that producer and its retained behavior to
store snapshots before #1731 removes the controller. Manual consolidation uses
the store-backed queue and MID adapter introduced here.

## 2026-11-14 amendment — not offered on the 1.7 line (#2500)

Decided on 2026-11-14, and narrowed on 2026-11-15 to removing the tools:
receipted SHORT writes are not part of the 1.7 line and move to 1.8.0 for
in-depth qualification (EPIC #2499).
Two reasons came from a read-only assessment of the same sources on `main` and
the release candidate: the tools were advertised to every native managed
caller whose capability check passed, although they were designed for one
client, and a receipted note skips the post-commit effects of the ordinary
write path (the agent roster and the analytics admission record).

On 1.7.0:

- `system_about.capabilities.short_write_receipts` is
  `{"version": 1, "available": false}` for every caller, so a client that
  follows the check above selects `short_note`.
- `short_note_once` and `short_note_receipt` are not registered: no discovery
  profile or console capability data lists them, and a call by exact name,
  over MCP or through the console proxy, is an unknown tool with no effect.
  The server refuses to start if either name is registered.
- There is no setting, environment variable or credential property that offers
  them again on 1.7.x.
- The internal service, its codec, the audit derivation, the event budgets and
  the 24-hour admission window are unchanged and stay in the release, because
  they are what settles existing receipted notes.
- A note written with a receipt by an earlier build (a pre-release or a
  development instance) stays an ordinary SHORT note: it is read, searched,
  consolidated and collected normally. The consolidator and native GC still
  resolve it from its retained audit row before removing it, and restore and
  Mesh preparation still refuse a space holding legacy
  `_short_write_receipts/v1/` records.
- An event that a client recorded as unresolved against an earlier build can
  no longer be looked up on 1.7.0. Its note, if it landed, is consumed like any
  other; the client must not resend its content through `short_note` as a
  retry of that event (the no-fallback rule above still applies).

This page's other sections describe the service, and the tools as they behave
on a line that offers them.
