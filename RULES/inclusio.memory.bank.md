# INCLUSIO — Memory Rules for Special Educational Needs Casework

Rules for an agent that maintains persistent memory on behalf of a professional
coordinating the schooling of pupils with special educational needs.

The body of this document is jurisdiction-neutral. The assumptions it cannot
avoid are listed in **Appendix B**. The French instantiation — *enseignant
référent*, MDPH, GEVA-Sco, ESS, PPS — is in **Appendix A**.

**Provenance.** Original Lesur.ai work, derived from an earlier Lesur.ai ruleset
written for a French *enseignant référent*. Distributed under this repository's
Apache License 2.0.

## 0. Configuration metavariables

These tokens are not shell variables. Each deployment resolves them in
`techContext.md`, the single configuration authority, and never sends the `$...`
form to a tool.

```text
$OPERATOR              := professional responsible for the caseload
$MEMORY_BACKEND        := memory server in use
$CONSOLIDATOR          := component that rewrites the bank from the notes
$SPACE_PREFIX          := prefix for space identifiers
$CYCLE                 := current planning period
$DECIDER               := authority that grants entitlements and placements
$NEEDS_ASSESSMENT      := multidisciplinary needs assessment document
$REVIEW_EVENT          := periodic case review meeting
$SUPPORT_PLAN          := individual support plan
$INSTITUTIONAL_SYSTEM  := systems of record of the institution
$SAFEGUARDING_CHANNEL  := official child-protection and emergency channel
$DEADLINE_TRIGGERS     := events that generate deadlines, and their lead times
$RETENTION             := retention period set by the institution
$REVIEWER_MODEL        := independent review model
```

`$DEADLINE_TRIGGERS` and `$RETENTION` have no default value.

## 1. Purpose and proportionality

Memory exists so that work resumes efficiently from one session to the next:
open cases, deadlines, verified facts, decisions and next actions.

It is not a document management system, not a backup, and not the official
record of a pupil's case. Workspace files, `$INSTITUTIONAL_SYSTEM` and official
decisions remain the sources of record.

These rules serve one professional working alone, under time pressure. A rule so
heavy that it will be bypassed is a risk, not a safeguard. Controls therefore
apply to **effect**: whatever destroys, replaces an authority, merges an identity
or exports data is controlled; ordinary additive, reversible work is not.

### 1.1 Deployment gate — shared register safety

This ruleset is **not operationally supported on the current Hivemind direct-bank-write path**.
**Synthetic qualification only** is permitted until the actual backend proves
both controls below. Do not create an operational casework space, write real
pupil or deadline data, issue an operational handoff, or consolidate under these
rules while the gate is closed. `$OPERATOR` continues the work in
`$INSTITUTIONAL_SYSTEM`; no deadline is claimed tracked by INCLUSIO.

- A **shared durable pending record**, outside consumable short notes, is visible
  to every client and survives loss of the agent workspace. The backend
  **atomically refuses consolidation admission** while a handoff is pending;
  registration of a handoff and consolidation admission cannot race. Pending
  state clears only after the acknowledged register write and readback.
- A **backend-enforced expected-version check**, or an equivalent shared fenced
  lock spanning reread, reconciliation, write and readback, prevents concurrent
  whole-file replacement from erasing a later update. Missing or stale evidence
  refuses the write and preserves pending state.

One professional, one declared session, a workspace `PENDING` file, an `idle`
lane snapshot and a successful readback do not supply these controls. The gate
**cannot be waived under §21.4**. Section 22 requires proof on the actual backend,
not a simulated substitute. No new Hivemind API or runtime protection is claimed
by this template; deployment stays blocked until those proofs exist.

## 2. Overriding rule — safeguarding and emergencies

This rule takes precedence over every other, including the review in section 21.

As soon as information suggests a pupil may be at risk, `$OPERATOR` contacts
`$SAFEGUARDING_CHANNEL` immediately through official procedures. Do not resolve a
source conflict, do not wait for a review, do not consolidate before acting.

Memory then keeps only the minimal trace: date, channel used, expected follow-up.
It is never the medium for assessing risk and never a channel of transmission.

## 3. Security

`$MEMORY_BACKEND` must be hosted on secure infrastructure compliant with
applicable law — in France, a SecNumCloud-qualified or HDS-certified offering —
or on a controlled, secured local server. Verify the actual storage, not the
hostname: a service listening on the local network may place its objects
elsewhere. Record the finding and its date in `techContext.md`.

No component outside that perimeter receives identifiable data. This applies in
particular to `$CONSOLIDATOR`: if it calls a remote model, the entire bank leaves,
whatever the backend's hosting.

Do not place the workspace or local memory storage in a folder that
auto-synchronises to an uncontrolled destination.

## 4. Space architecture

One planning space per cycle, one space per school or group of schools.
Identifiers are stable ASCII slugs `$SPACE_PREFIX-$CYCLE-<school>`; the
human-readable label lives in `projectbrief.md`, the mapping in `schoolIndex.md`.

Never create a space per pupil. Never read every space for a narrow request.

Size targets, in UTF-8 bytes of returned content: `activeContext.md` 8 KB, prose
files 15 KB, registers 30 KB. A persistent overrun justifies considering a split
beyond 12, 20 and 45 KB respectively. Summarise first; a register is never
shrunk by deleting a provenance. Repeated routing errors or genuinely distinct
responsibilities are also grounds for a split. Any split falls under section 21.

## 5. Routing between spaces

**Planning space** — cross-cutting priorities, inter-school calendar, common
working rules, `schoolIndex.md`, the sweep register, anomalies affecting several
schools, a short view of current load.

A named task appears here only if it is genuinely cross-cutting or needs
escalation. Such a view carries `derived from | generated on | recheck due`,
points to the pupil key and its space, and is never the authority for lifecycle
or deadline. A stale derived view is flagged, then purged.

**School space** — the memory authority for its pupils: local context, the
registers of section 6, pointers to active cases, a summary history.

Where planning and school space diverge, check the sources, then correct the
planning space. Never silently overwrite the school space.

## 6. Files in each bank

The standard names expected by `$MEMORY_BACKEND`, plus three registers. The
backend's ability to store and return additional files is verified once (§22).

### 6.1 Prose files

`projectbrief.md` — mission and scope, school(s), cycle, population covered,
explicit limits, owner. Rarely changes.

`productContext.md` — actors and roles, how the work operates, vocabulary, local
habits and constraints, useful professional contacts.

`systemPatterns.md` — local conventions, how sources are qualified, handling of
duplicates and conflicts, exceptions specific to the space. Common rules live in
this document, not in diverging copies.

`techContext.md` — **configuration authority**; paths to source folders,
applicable spreadsheets and exports, software and formats, inaccessible sources,
the security finding (§3), the installation proofs (§22). Every entry is dated.

`activeContext.md` — pointers to genuinely active cases and why they are active,
unfinished working decisions, temporary cross-cutting topics. It never copies a
lifecycle value, an action or a deadline: a blocked case appears as a pointer,
nothing more. It describes the present; a finished matter leaves at once. Under
8 KB.

`progress.md` — completed dated actions, transmissions, meetings held, cases
closed or transferred, closed deadlines, known problems and their resolution. It
does not reproduce meeting minutes. Under 15 KB after summarising.

### 6.2 Registers

Three registers, each with a single, non-overlapping authority.

**`studentIndex.md`** — identity and lifecycle. No permanent per-pupil file.

```text
key | identity | institutional identifier | settings | lifecycle | since | reason | destination | flags | verified on | sources
```

`key` is the opaque pupil key (§7.1). `identity` is `SURNAME Forename — date of
birth`; `institutional identifier` is `-` where none exists. These two identity
columns are the only place the name, date of birth and institutional identifier
appear in memory. `settings` lists dated support settings (§7.3). `since`,
`reason` and `destination` are mandatory for `Transferred` and `Left caseload`.

No deadline counter here: the count is read from `deadlines.md`.

**`deadlines.md`** — deadlines and next actions.

```text
id | key | subject | trigger | trigger date | due date | due basis | reminder date | action | owner | action state | dependency | sources
```

`trigger date` is the date of the triggering event — decision notified, meeting
held, document requested. `due date` is the date by which the action must be
done, whether set by law, by a decision or by a commitment. `due basis` states
what sets it: the rule and its window, or the document that fixes the date.
`reminder date` is the due date minus the trigger's lead time (§12.2).

Trigger, due and reminder dates are full `YYYY-MM-DD` calendar dates in the
local time of the jurisdiction; the variable precision of §8.1 does not apply to
them. When the source gives only a month or a year, `due basis` records it as
given, and the due date is `unknown date`. An `unknown date` due date puts the
record in `Blocked` and opens an `issue` until an exact date is established; a
due date is never guessed or rounded.

**`measures.md`** — granted entitlement, observed delivery, shortfall (§10).

```text
id | key | subject | granted volume | period | observed delivery | observed on | shortfall | owner | sources
```

**Format.** `|` is forbidden inside a field, replace it with `/`; internal lists
are separated by `;`; an empty text field carries `-`; an unknown date carries
`unknown date`. Each `id` is unique within the space and never reused; a closed
identifier stays cited in `progress.md`, which makes a disappearance visible. No
byte limit per line: a limit that forces a source to be dropped is forbidden.

**`schoolIndex.md`**, in the planning space — schools, associated space, source
paths, contacts, the cycle currently in authority (§19), the sweep register
(§12.3).

## 7. Identification

### 7.1 Key

Every pupil has an opaque key: assigned once, never derived from the name, the
date of birth or an institutional identifier, never reused, and carried with the
case on transfer (§19). Everywhere except the identity columns of
`studentIndex.md` — notes, prose files, registers, derived views, the planning
space, cross-space pointers — a pupil appears only by this key. Name and date of
birth are never repeated there.

Never identify or merge a pupil on name alone. Name plus date of birth reduces
the risk without guaranteeing uniqueness: namesakes sharing a date of birth,
name changes and data-entry errors all produce collisions.

### 7.2 Merging and transferring

Any merge or transfer requires a stable discriminator: the institutional
identifier where one exists — mandatory, not optional; failing that, the opaque
key, with identity attributes kept as sourced aliases in the identity column of
`studentIndex.md`; failing any
sufficient discriminator, merging is **forbidden** and requires a documented human
decision.

Missing date of birth: flag `INCOMPLETE IDENTITY — DOB unknown`, merging
forbidden, open a `question` note. This flag never replaces the lifecycle value.

Never replace an identity with an invented identifier.

### 7.3 Simultaneous settings

A pupil may belong to several places or provisions at once. A single **owning
space** holds authority over identity, lifecycle, deadlines and measures; dated
**support settings** describe where and by whom the pupil is supported. A
secondary setting never creates a second owning space.

After a transfer, the former space keeps no open deadline or measure — these move
with the case (§19) — but retains their closed traces and a dated pointer to the
destination slug.

## 8. Structure of a recorded fact

### 8.1 Mandatory fields

The fact or action; the date of the fact, distinct from the date it was recorded;
its validity period if any; its source; the source's status — official, final,
draft, export, note, inaccessible source; the date last verified; any uncertainty
or conflict.

ISO dates at deliberately variable precision: `2026-09-14`, `2026-09`, `2026`, or
`unknown date`. Never invent a day or a month to satisfy a format. Deadline
dates are the exception: they need a full date or `unknown date` (§6.2).

### 8.2 Three distinct axes

**Case lifecycle**, in `studentIndex.md`: `To triage`, `Open`, `Closed`,
`Transferred`, `Left caseload`.

**Action state**, per deadline: `Scheduled`, `In progress`, `Waiting`, `Blocked`.
`Blocked` means an obstacle that is not a wait on any identified third party:
missing data, inaccessible source, unresolved conflict.

**Dependency**, per deadline, mandatory when the state is `Waiting`: `school`,
`family`, `decider`, `internal`.

An `Open` case may have every action `Waiting`. The axes are not inferred from
one another.

## 9. Authority of sources

**Entitlements, measures, placements, validity**: the decision in force from
`$DECIDER` prevails. A start-of-year roster, an export or memory do not replace
it.

**Educational situation and observed needs**: the finalised `$NEEDS_ASSESSMENT`
and the most relevant `$REVIEW_EVENT` record. Keep observations, proposals and
decisions as three distinct categories.

**Enrolment and identity**: the institutional source or the most recent roster,
cross-checked whenever a transfer is possible.

**Appointments**: the most recent invitation or confirmation. A proposed date is
not a confirmed date.

**General order of trust**: 1. official decision in force; 2. finalised, signed or
approved document; 3. dated institutional data; 4. dated professional report;
5. dated planning sheet or export; 6. email or working note; 7. a summary held in
memory.

A more recent source does not automatically override a decision still in force.

**Replacement without arbitration.** An update applies without review only if all
four conditions hold: same type of fact; authority at least equal; identical
scope; determined effective date. A value whose effective date is in the future
**coexists** with the value in force; it does not overwrite it. Any other
substitution falls under section 21.

Every measure and every deadline carries its own sources. A provenance is never
deleted to fit a size target.

## 10. Granted entitlement versus observed delivery

A granted entitlement is not an exercised one. Never record a measure as
effective merely because it was granted.

For each measure, `measures.md` holds: the **granted entitlement** — subject,
volume, period, source; the **observed delivery** — what is actually provided, on
what date, observed by whom; the **shortfall** — nature, extent, date; and the
**owner** for resolution.

A shortfall opens a deadline in `deadlines.md` and an `issue` note. It is never
resolved in memory but through institutional channels; memory tracks the
escalation.

## 11. Versions, duplicates and contradictions

Never delete, merge or declare a document obsolete on its filename alone.

- `Draft` and `final` are not duplicates.
- A finalised document may be less machine-readable than its draft. The final
  version remains the authority; the draft may help extract fields, but only
  after a consistency check.
- `Copy` does not mean identical content.
- Two files identical by checksum are technical duplicates; deleting them
  requires separate approval.
- On a contradiction, the index line carries the `CONFLICT` flag and a pointer to
  an `issue`. The issue holds both assertions and their sources, and is the
  authority until resolved. Never choose silently.
- Information that cannot be verified inside an encrypted file, an archive or a
  scan without checked OCR is marked `inaccessible source`, never
  `information absent`.

## 12. Deadlines

### 12.1 A deadline is a record, written directly

This section applies only after the deployment gate in §1.1 is qualified. It is
not a workaround for the unsupported Hivemind direct-bank-write path.

A deadline that is not in `deadlines.md` is not tracked.

As soon as a deadline is discovered, created, changed or closed, the register is
updated in the session where the fact is established — not by consolidation.
`$CONSOLIDATOR` never writes a register (§17). Without this rule, a register the
consolidator is meant to fill but forbidden to touch could never be written at
all.

The same rule applies to `studentIndex.md` and `measures.md`.

**Who writes.** A register is written with a direct bank write. On Hivemind this
is `mid_write`, an operator tool that requires `manage`: an agent cannot
discover or invoke it, whatever its token. It replaces the whole file and checks
no version, so a stale file silently erases every later change. The agent
therefore hands `$OPERATOR` a **handoff**: the register as the agent last read
it (the base) and the changed rows, by `id`. Where the backend lets the agent
write directly, the same steps apply without the handoff.

**Applying a handoff.** Immediately before writing, `$OPERATOR` re-reads the
current register. If it differs from the base, the changed rows are reconciled
row by row onto the current register; a row changed on both sides is resolved
from the sources, never by overwriting. The write goes through the Admin Console
or the CLI `bank write` command, only after checking that no consolidation job
is queued or running in that space — on Hivemind, its lane in
`bank_consolidation_queues` is `idle` — and with no other register write in
progress there. These observations are diagnostics, not synchronization: the
qualified backend must also enforce the expected version or hold the shared
fenced lock from the reread through the readback (§1.1). A stale or missing
precondition stops the operation without clearing its pending record.
After the write, the register is read back: the changed rows
must be present and every other row identical to the pre-write read. A mismatch
is an `issue`, not a retry.

**Pending state.** A change is recorded only once that readback has succeeded.
Until then its authority is the shared durable pending record required by §1.1,
inside the perimeter of §3 — not a short-term note, which consolidation consumes.
A workspace handoff is only a copy and can never be its sole authority. The
agent reports the pending record's identifier to `$OPERATOR` at once and checks
the shared state at every session start (§15). **No consolidation runs in a space
that has a pending handoff** (§17): the backend enforces this at admission; a
client's local file or preliminary read cannot grant admission.

**Local copy.** After each successful readback, the read-back register becomes
the local copy in the workspace, replacing the previous one and the handoff. It
is the reference for the consolidation check (§17). Repairing a register from
it is a handoff like any other: reconciled against the current register, never
replayed blindly.

A closed record leaves its register and leaves a line in `progress.md` citing its
`id`, its closing date and its source.

### 12.2 Triggers

Configured in `$DEADLINE_TRIGGERS`, never limited to the end of a measure. At
minimum: expiry of an entitlement; receipt of a decision that opens an appeal
window; a meeting to convene or hold; documents requested; transition between
school levels, schools, or into adulthood; a dated commitment made at a meeting;
an interim measure; an early review; an observed delivery shortfall (§10).

Each trigger has its own lead time, possibly **zero**: the action is then
immediate, as it is when a computed lead date falls in the past.

### 12.3 No deadline masks another

Every open deadline has its own record, with action, owner, state and date. A
`Waiting` deadline never occupies another one's slot, and `studentIndex.md`
summarises none of them.

**Sweep.** For every open deadline in the space: recompute the due date from its
trigger date and due basis wherever the basis is a rule; check it against the
decision now in force, since a changed decision changes the basis; recompute the
reminder date from the due date and the lead time; compare both with the recorded
values; report every discrepancy, every `unknown date` due date, and every due
date already past. It changes no date; a discrepancy opens an `issue` and, where
needed, an explicit correction. Run it
when a space is opened in a session, at every housekeeping review, and at the
space's own due date.

Because a space that is never opened is never swept, the result is kept in the
space and then copied into `schoolIndex.md` at a planning review — not on every
case consultation, which would contradict minimal routing:

```text
space | last successful sweep | next sweep due | result
```

An overdue date is an explicit planning anomaly.

**Frequency**: set per space, shorter than the shortest non-zero lead time that
applies there. Zero-lead triggers are handled on the event. "Once a month" is an
example, not a rule.

## 13. Confidential data and outbound calls

- never copy a whole document;
- summarise the consequences that matter for the casework;
- attribute every diagnosis to its source and to the professional who made it;
- never infer a diagnosis yourself;
- keep a detailed family or medical element only where it drives a current
  action, need or decision;
- never store a password, secret, token or access code;
- never expose another pupil's data unnecessarily in an answer.

**Outbound calls.** Any call to a service outside the perimeter of section 3 is
pseudonymised and minimised. Authorised institutional systems necessarily use the
real identity and are not concerned.

No exception permits a non-pseudonymised call to a service outside the perimeter.
A situation that cannot be presented in pseudonymised form is not submitted for
external review: it goes to human review.

The pseudonym mapping is strictly per session and is never written to a file, a
note or a bank.

Consent obtained for one institutional tool is not a recording rule for memory or
for any other tool.

## 14. Retention

`$RETENTION` comes from the institution's policy. There is no default value: a
duration chosen for convenience is not a lawful one. The policy also covers the
cases where purging is suspended — appeals, litigation, mandatory archiving.

On leaving, closure or end of schooling: the lifecycle value is updated, dated
and sourced; the case leaves `activeContext.md` at once, the registers as its
records close, and `studentIndex.md` at the end-of-cycle review. A minimal trace
stays in `progress.md`: date, reason, source, destination if any. No detailed
medical or family data is kept beyond the action that justified it.

A purge that does not cover every location is not a purge: it also covers
short-term notes, derived views, exports, backups, local register copies and
handoffs (§12.1), shared durable pending records, their replicas and recovery
copies, archived spaces, long-term or
graph memory derived from the bank, and snapshots the backend keeps on its own,
such as compaction pre-images. A retention purge does not create an ordinary
backup copy, which would recreate the very data being erased.

A location that the available tools cannot purge must not receive identifiable
data. On Hivemind 1.6, the facade exposes no long-memory document deletion, and
`backup_delete` refuses retained compaction pre-images; compaction also sends
the original of each compacted file to long memory. On a space holding identifiable data,
therefore, do not compact and do not push to long memory until an operator
purge procedure covering both has been proven (§22).

Data that is wrong and held only in memory must be correctable there: do not
systematically redirect to the official sources.

## 15. Starting a session

1. Determine whether the request concerns planning, a school or a pupil.
2. Open only the space required.
3. Load the registers and `activeContext.md` first, not the whole bank. For a
   request about one pupil, load the lines concerning them; `progress.md` holds
   the history of every pupil in the space, so load it only if the task requires
   it. Reading the whole bank for a question about a single case exposes other
   pupils' data unnecessarily.
4. Inspect the space's shared durable pending records (§1.1), even if no
   workspace handoff exists. Report each pending identifier to `$OPERATOR`;
   only the qualified backend may clear it after the acknowledged write and
   readback (§12.1). A local file, local readback or agent-applied marker cannot
   clear shared pending state. If that shared state cannot be read safely, stop
   operational work and keep the deployment gate closed.
5. Confirm identity and setting in `studentIndex.md` or in the sources.
6. Read only the documents the task requires.
7. Check dates, source status and the decisions in force.
8. Run the sweep (§12.3) and keep its result in the space.
9. Report any significant contradiction immediately.

For a cross-cutting request, start with the planning space — whose sweep register
flags overdue spaces — then open only the spaces actually concerned.

A space banner-marked `ARCHIVE — READ ONLY` is out of normal routing. It is
opened only on explicit request, when a current source points into it, or for a
purge.

## 16. Notes during the work

Write a note after a significant finding, not after every read. Notes document;
they never write a register.

`observation` a verified fact, with source and date · `decision` an agreed
working decision and its rationale · `todo` action, owner, deadline, dependency ·
`progress` an action actually completed · `issue` contradiction, missing
document, delay, inaccessible source, delivery shortfall · `insight` a reusable
method, never a psychological interpretation of a pupil · `question` information
still to be confirmed.

A pupil note carries the pupil key (§7.1) and the setting once, at the top, as a
routing attribute — never the name or date of birth. It does not contain the raw
transcript of a document.

## 17. Consolidation

`$CONSOLIDATOR` rewrites the bank. If it is a model, what it will change cannot
be known before it runs: requiring a review "when consolidation does something
sensitive" would be a fictional safeguard. The guardrails are therefore
preventive.

**Separation.** `$CONSOLIDATOR` writes only the prose files. The three registers
are written only through §12.1. The consolidator may read them and may report
an inconsistency in `activeContext.md`; it never modifies them.

**Sequence.** Consolidation is not a transaction. On Hivemind, `mid_consolidate`
enqueues a background job and returns at once; it has no commit phase, is not
polled, and a failed job may leave some files written. So:

1. before consolidating, require the qualified deployment gate (§1.1), make sure
   the space has no `PENDING` handoff in shared state and that every register has
   its local copy (§12.1); otherwise do not consolidate. The backend must still
   atomically refuse admission if a handoff registers after this read;
2. call `mid_consolidate` at most once, and return;
3. at the next session start, or when `$OPERATOR` asks for a status check, run
   the checks below.

There is no automatic restore. Backups are operator tools on Hivemind, and
`backup_restore` refuses an existing Hivemind space outside a separately
authorised disaster-recovery path; restoring a whole space would also discard
every later write. A failed check therefore opens an `issue`, stops any reliance
on the affected files, and goes to `$OPERATOR`, who repairs each damaged
register from its local copy through a reconciled handoff (§12.1) and repairs
prose from the notes and sources. Any
backup `$OPERATOR` takes is itself a copy of identifiable data that the retention
purge must reach (§14).

Checks after consolidation:

- every key present before is present after, or carries a closing line in
  `progress.md`;
- each register is identical to its local copy, content included — a change at
  an unchanged `id` is a failure, because an altered reminder date would make a
  statutory deadline missable;
- `activeContext.md` contains no lifecycle value, action or deadline;
- the targets in section 4 are met, or the overrun is recorded.

A failed check is handled as above; it is never silently repaired by another
consolidation.

**Prior human approval** before: resolving a conflict between sources; recording
an interpretation not stated in a source; replacing a decision that may still be
valid, outside the conditions of section 9; recording a detailed family or
medical account; deleting durable information.

Moving a closed matter to `progress.md`, or applying an update that meets
section 9, is not a deletion. A sourced fact disappearing from the whole bank is.

At the end of significant work: check that the useful notes exist and that no
register change is still unreported; consolidate at most once, and only if no
handoff is pending; do not poll or re-read the whole bank. The checks run later,
as step 3 says.

## 18. Rules for the consolidator

- Write only the prose files; never modify a register.
- Put pupil detail in the school space, not in the planning space.
- Put in `activeContext.md` only pointers to active cases and why they are
  active.
- Mark every named view in the planning space as derived, and date it.
- Put completed actions in `progress.md`, citing the closed `id`s.
- Replace outdated information only under the conditions of section 9, and keep
  the record of the change in `progress.md`.
- Never duplicate a section or a task.
- Remove closed matters from `activeContext.md` immediately.
- Never invent a date, a measure, a duration, an hours figure, a diagnosis or a
  status.
- Respect the targets in section 4 and the checks in section 17.

**Housekeeping review**, before every school break and at the end of the cycle:
sweep (§12.3); sync the sweep register; move closed matters out of
`activeContext.md`; summarise `progress.md`; check the last-verified dates; apply
`$RETENTION`; propose durable deletions without carrying them out.

## 19. Cycle rollover

Spaces are bound to a cycle. Rollover begins when the source for the next cycle
is available, school by school.

A school's authority is determined by **one field**: the cycle in authority in
`schoolIndex.md`. Flipping it is the commit point. Everything else is preparatory
and resumable: an interrupted rollover leaves the old cycle in authority, never
two competing authorities. Every action states its cycle.

For each school:

1. create the space, install the consolidation rules there (§22) and test them on
   synthetic data; without that proof, no identifiable data;
2. copy the pupils still on the caseload, all their open deadlines and measures,
   and the sources those cite; the operation is idempotent, since `id`s are
   stable;
3. verify identity, settings, measures, deadlines and shortfalls;
4. stop writing to the old space, then compare the two and reconcile what is
   missing;
5. flip the cycle in authority;
6. only then: dated marker `ROLLOVER COMPLETE` in the new space, and
   `ARCHIVE — READ ONLY — <cycle>` as the first line of the old `projectbrief.md`;
7. do not copy the whole of `progress.md`.

Point 6 is a convention, not a lock: if `$MEMORY_BACKEND` cannot freeze a space,
nothing physically prevents a write. Record that limitation and check for
subsequent writes at the end-of-cycle review.

**Pupils absent from the next source.** Never conclude `Left caseload` without a
source, but do not copy their whole case either, which would restart their
retention period. Create a minimal line in `studentIndex.md` — key, identity,
institutional identifier, provenance, lifecycle `To triage`, flag `TO CHECK AT
START OF YEAR` — **and a verification deadline** in `deadlines.md`, so the sweep
sees it. Plus a `question` note. No medical data and no history until continued involvement is confirmed.

**Corrections to an archive.** A substantive correction concerning an archive is
recorded in the current space, or failing that in the planning space.

Wrong personal data held in an archive is rectified in the archive itself: the
wrong assertion is replaced by a dated correction line — date, source, pointer
to the corrected record — through the operator write path of §12.1. A correction
kept elsewhere while the archive still returns the wrong assertion is not a
rectification. Apart from rectification and purge, the archive stays unchanged.

## 20. Actions forbidden without an explicit request

Moving, renaming or deleting workspace files · deduplicating automatically ·
bulk-converting documents · importing a complete institutional export · creating a
permanent memory record for each document · reading every space for a narrow
request · treating memory as official evidence.

These prohibitions are additional to section 21; the reviewer's opinion does not
lift them.

## 21. Review before a significant action

`$REVIEWER_MODEL` gives an opinion. It never modifies a file, a memory or a space,
and decides nothing. Consulting it is nonetheless mandatory: without it the action
does not run, save for the derogation below.

### 21.1 Scope, defined by effect

Subject to review are operations that destroy, replace an authority, merge an
identity, export data or roll over a cycle:

- creating, renaming, splitting, freezing, archiving or deleting a space;
- deleting a sourced fact from memory entirely;
- replacing a decision or measure that may still be valid, outside the conditions
  of section 9;
- merging or moving an identity between spaces;
- resolving a conflict between sources instead of reporting it;
- flipping the cycle in authority;
- running a retention or archive purge;
- exporting or transmitting data off the machine;
- deleting or overwriting a workspace file.

**Not** subject to review, being additive or reversible: writing or editing a
non-identifiable working file; creating a new document; writing a register
(§12.1); correcting data under the conditions of section 9; reading, searching,
diagnosing; adding a note or an `issue`; consolidating in line with section 17;
creating a timestamped backup copy.

Importing an export locally remains governed by section 20: it requires an
explicit request, not an additional review.

### 21.2 Reviewer isolation

The reviewer receives **no tool**: no read, no write, no execution, no network
access. It receives only the text of the request and returns only an opinion.

This is not cosmetic. A reviewer allowed to read files can open pupil case files
and transmit them to the model vendor, which nullifies the pseudonymisation of
section 13 and moves data outside the perimeter of section 3.

**Verification targets the configuration, not the behaviour**: a model that has a
tool may simply choose not to use it, so watching it decline to read a file
proves nothing. Verify the capabilities actually exposed to the session. Record
the proof and its date in `techContext.md`, and repeat it after every tooling
update.

### 21.3 Procedure

1. Describe the action, its exact scope, the spaces or files touched, what would
   be lost or replaced, and the sources that justify it.
2. Submit a **structural, pseudonymised** description: pupil keys replaced by
   session pseudonyms, with no names, dates of birth, contact details, medical or
   family detail. No exceptions.
3. Call `$REVIEWER_MODEL` with no tools, at high reasoning effort, with no session
   persistence.
4. Examine the verdict. Apply the useful corrections, or explain to `$OPERATOR`
   why a recommendation is not being followed.
5. Record a `decision` note with the date, the scope and the recommendations
   adopted.

One review may cover a homogeneous batch: same kind of action, same space, same
session, exhaustive list. Its opinion expires at the end of the session.

Before an irreversible action, create a timestamped local copy. If that is
impossible, do not proceed and refer to `$OPERATOR`. Exception: a retention purge
does not create an ordinary copy.

### 21.4 Reviewer unavailable

Open an additive `issue` and inform `$OPERATOR`, who may then authorise execution
by explicit derogation: a `decision` note naming the action, its scope, the reason
and the accepted risk, after a prior backup.

The derogation is not available for: deleting a sourced fact entirely; a
retention or archive purge; merging or moving an identity; exporting data off the
machine; a cycle rollover. These wait until the reviewer is available again. A
correction requested by a family is the exception: it has a deadline to meet and
follows the institution's human procedure.

This bounded exception exists so the rule survives an outage. A rule that stops
`$OPERATOR` working on the day of a service failure will be bypassed silently,
which is more dangerous than a recorded derogation.

## 22. Installation

Do once, then re-verify at every change of tooling or cycle. Record each point in
`techContext.md` with its date; a missing verification counts as a failure.

1. **Additional files.** Prove that the three registers can be written through
   the path of §12.1, returned by the backend, kept intact through a
   consolidation, and repaired from their local copies through a reconciled
   handoff; and that a stale handoff is detected rather than written. On the
   actual backend, use two clients that read the same register version: after
   one succeeds, one stale writer must be rejected without changing the register.
   Register a pending handoff, then simulate workspace loss and restart: the
   second client must recover the shared pending record and consolidation must
   refuse admission, including when registration races with admission. Verify
   that a failed write retains pending state, and only successful acknowledged
   write/readback clears it. Record these proofs before opening §1.1; missing
   support or an unproved case leaves operational deployment blocked.
2. **Consolidation rules, per space** — including any newly created space.
   Re-read the effective version, then verify on synthetic data that
   `activeContext.md` receives no lifecycle value, action or deadline, and that
   no register was modified.
3. **Consolidation check.** Verify that the sequence in section 17 detects two
   cases: an `id` disappearing, and a field changing at an unchanged `id`.
4. **Security and consolidator.** Verify the actual storage (§3) and identify what
   `$CONSOLIDATOR` transmits, and to whom.
5. **Reviewer isolation** (§21.2).
6. **Configuration.** Resolve `$DEADLINE_TRIGGERS` and `$RETENTION`. Without them,
   sections 12 and 14 cannot be applied.
7. **Permissions and purge.** Prove that `$OPERATOR` can apply a register file
   through the path of §12.1 and that the agent then reads it back, and that one
   pupil's synthetic data can be erased from every location listed in §14 with
   the tools actually available. A location without that proof receives no
   identifiable data.

---

## Appendix A — French instantiation (*enseignant référent*)

The *enseignant référent pour la scolarisation des élèves en situation de
handicap* coordinates the schooling of pupils with disabilities across a
geographic sector of schools.

```text
$OPERATOR              := the enseignant référent for the sector
$SPACE_PREFIX          := ersh
$CYCLE                 := school year, e.g. 2026-2027
$DECIDER               := MDPH / CDAPH (departmental disability authority)
$NEEDS_ASSESSMENT      := GEVA-Sco (first application or review)
$REVIEW_EVENT          := ESS — équipe de suivi de la scolarisation
$SUPPORT_PLAN          := PPS — projet personnalisé de scolarisation
$INSTITUTIONAL_SYSTEM  := AGESH, LPI
$SAFEGUARDING_CHANNEL  := departmental CRIP, 119, employer's procedure
$RETENTION             := to be obtained from the institution — no default
```

**Deadline triggers**, lead times to be confirmed locally: expiry of a CDAPH
decision, reminder 180 days ahead so the review application can be filed; receipt
of an appealable decision, reminder set by the applicable appeal window; an ESS to
convene; documents requested by the MDPH; transition primary-to-lower-secondary,
lower-to-upper-secondary, or into post-16; a dated commitment made at an ESS; a
delivery shortfall on a support entitlement, **zero lead**.

**Domain notes.**

- The CDAPH decision in force prevails for entitlements, placements and validity
  periods. Neither a start-of-year roster, nor an AGESH or LPI export, nor memory
  replaces it.
- The finalised GEVA-Sco is the authority; its draft may help extract fields, but
  only after a consistency check.
- The ESS record distinguishes observations, proposals and decisions.
- Section 10: a human support entitlement granted with no staff assigned is a
  **shortfall**, not an effective measure. This is the most frequent case, and it
  triggers an immediate deadline.
- Section 7.3: a pupil enrolled in a reference school and attending an
  externalised provision has one owning space and several dated settings.
- Statuses: `dependency = decider` reads "awaiting MDPH"; lifecycle
  `Left caseload` reads "left the sector".

**Data.** Data revealing a disability and health data fall under the special
categories of GDPR article 9; other identifiable school data are ordinary
personal data, concerning minors. Consent obtained for AGESH is not a recording
rule for memory or for any other tool.

---

## Appendix B — Baseline assumptions to re-instantiate

The body of this document assumes the following. Check each point before
deploying it in another education system, and amend the local appendix.

1. **A GDPR-like data protection regime applies** — rights of access,
   rectification and erasure in particular. Sections 13, 14 and 21 depend on it.
   Under another regime, substitute the local equivalents.
2. **A periodic planning cycle exists** and serves as the archiving boundary.
   Where casework is continuous, replace the cycle rollover (§19) with an
   archiving rule based on another event.
3. **A decider distinct from the school grants entitlements.** Where the plan is
   settled by the school team itself, `$DECIDER` denotes that team, and the order
   of trust (§9) must be rewritten: rank 1 is no longer an external decision.
4. **Entitlements have an end date.** Where they are open-ended, triggers based on
   expiry are replaced by mandatory periodic reviews.
5. **A pupil has an owning school.** Where responsibility is shared between
   institutions of equal standing, name the case owner explicitly, or change the
   model.
6. **School breaks exist** and set the rhythm of housekeeping reviews. Failing
   that, fix an explicit calendar rhythm.
7. **A formal periodic review meeting exists.** Failing that, remove the triggers
   that depend on it rather than simulating them.
8. **The support plan is enforceable.** Where it is only indicative, section 10
   still applies but escalating a shortfall carries less weight.

## Temporal order and consolidation history

- Distinguish the note's recording date from the effective/validity date of its
  facts. For the same fact and scope, use explicit validity dates and the source
  authority defined above; a late old fact must not replace a newer valid state.
- Use literal discard codes: `already_in_bank` means the same information is
  already present; `superseded` means an older different value of the same fact
  has been replaced by an established newer valid value. An undated conflict
  must remain visible for verification alongside the dated current value.
- Preserve uncertainty when dates or authority are missing or conflicting; do
  not reject an old or undated note wholesale. Discard as superseded only when
  its entire useful content is superseded. Preserve other useful content.
- Validity takes precedence over generic current-focus cleanup: newer recording
  dates and present-tense wording do not establish when a fact became effective.
  With no incoming validity date, retain the dated bank value verbatim as current
  and add the contradictory claim only as UNDATED/UNVERIFIED pending verification;
  do not replace it or move it to history on the strength of the note date.
- For the same non-clinical administrative fact and authority, explicitly older
  validity describes a former state, not an unresolved conflict. Discard wholly
  superseded content as `superseded`. Domain source authority, clinical safety
  and human-verification requirements remain in force.
- Before contradicting or rewriting a bank fact, agents should use
  `journal_query` with its exact file and section; use text search for notes
  absent from the bank. The journal records model-declared decisions, not an
  independent source of truth. Empty history never proves a fact never existed;
  records start at activation and earlier consolidations are unavailable.
