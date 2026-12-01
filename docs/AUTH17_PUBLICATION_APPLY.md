# Applying a personal publication (PUB-2, #715; PUB-3, #1531)

Status: 1.7.0 integration on `main`. This page covers how an **approved**
revision is applied to its destination and resumed after a failure. Drafting,
source-owner confirmation, submission, approval policy and withdrawal belong
to PUB-1 (#714), which produces the approved revision. Since #1531, PUB-1
calls this service as soon as a revision is approved (see
[the workflow](AUTH17_PUBLICATION_WORKFLOW.md#application)), and
`publication_apply` (MCP) or **Continue applying** (browser) resumes it.

## Store basis (#1732)

With the authority store, the approved revision is applied from the store row
(`core/publication_store.py`, `StoreApplier`); the rest of this page describes
ledger mode, which #1731 removes.

1. **Before any effect**, still `approved` and withdrawable: a revision with a
   document is refused (`publication_long_unavailable`: Graph commit tickets
   have no store admission yet); a non-`DIRECT_LOCAL` destination is refused
   (`publication_route_unsupported`, no Mesh SHORT or LONG); the workflow's own
   revalidation and the current-snapshot authority below must hold.
2. **Claim**: the `begin_apply` transition (one store transaction and audit
   row). A withdrawal of the same `record_version` can no longer commit.
3. **Effect**: one note under the deterministic key of the revision, written by
   the #1728 SHORT sink (`ShortCommitAdapter._store_effect`: one conditional
   create, one `short.write` audit row whose `event_id` is bound to the exact
   bytes). It runs as the authoring agent with its first live credential that
   reads the personal space; it is labelled for that agent. The sink re-checks,
   immediately before the PUT, the owner, the delegates, the destination and the
   approver's `manage` (or, for direct policy, the submitter's `write`).
4. **Receipt**: `complete`, with `publications.receipt_event_id` set to the
   note's committed audit event, in the same transaction as its audit row.

Before every new effect, including on resume, the workflow's whole
revalidation (policy and proposers for direct publication) runs again while
the destination's policy updates are held until the effect settles (a policy
update itself keeps that hold until its write settles, even if cancelled), then the
sink's own check (rights, and for direct publication the policy mode and the
owner's current proposer admission) runs immediately before the PUT. A definite refusal before the PUT (authority,
maintenance pause, route) takes `release` back to `approved` and writes
nothing; an ambiguous result stays `applying` and reports `retryable`. Nothing
is decided about a note key while an earlier attempt's write on it may still
land (a cancelled request frees its lock, never its write). **Resume**
(`publication_apply` or **Continue applying**) on an `applying` revision first
looks at the target: a note whose body (after the front matter, so a renamed
agent changes nothing) matches the revision is receipted without a second
write; if a crash lost its audit row, that row is recorded from the evidence,
with no PUT and no live credential needed. A different object at the key is
`recovery-required` / `target_conflict` (operator). `completed` is reported
again without any write or transition. Consolidation consumes a publication
note only once its publication is `completed` with exactly that note's audit
event as receipt; until then the note stays in SHORT. Authority is the
approval re-derived from the current snapshot at the claim and at the sink; the
trigger never authorizes.

## Input

PUB-1 writes one immutable object per approved revision:
`_publications/{publication_id}/r{revision:06d}/approved.json`.

- The object is canonical JSON.
- It includes `payload_sha256`, the SHA-256 of
  `{"version":1,"items":items}`. PUB-2 recomputes this hash, together with each
  item's `text_sha256` and size.
- Any object that does not decode strictly, or whose hash does not match, is
  never applied. It is reported as `not_found`, because its parties cannot be
  known and nothing may be disclosed.
- It contains no source space id, no source key and no source path.

## What is applied

- **Notes and MID passages** are written to target SHORT as **one** new note,
  under a key derived from the revision. That note's commit is the target
  commit point. The note is then consolidated normally.
  - The note body presents the items as quoted data, never as instructions.
  - Its front matter carries a `publication:` line with stable identifiers
    only: publication id, revision, payload hash, destination, owner,
    authoring agent, and authorization kind and principal.
- **Documents** go through the target's existing LONG ingestion and ontology
  path. Each uses the source path
  `.hivemind/publications/{id}/r{revision:06d}/{index}-{label}` and carries
  `metadata.provenance = "publication"`.
  - Approved documents are UTF-8 text, so the final suffix is always a text
    parser: a label such as `report.pdf` becomes `01-report.pdf.md`.
  - The destination must already have an embedded LONG binding. Managed
    ingestion never provisions one. Otherwise the apply is refused with
    `publication_long_unavailable` before any effect.
- PUB-2 never overwrites target MID, never copies graph identifiers and never
  writes the source space.

## Authority, re-derived each time

**The approval is the authority (#1531).** The durable approved revision,
re-derived against the current authority snapshot, authorizes writing exactly
that snapshot to its destination. Nobody's own target grant is used for it,
and no right is granted to anyone:

- every write runs as the publication's **anchor**: its authoring agent and one
  of the live `publish` credentials that the check below already requires
  (the first by credential id). The anchor provides liveness, fences and the
  note's authorship. It is not the authority, holds no target right, and no
  secret is read: the registry stores credential hashes only;
- the SHORT note's commit ticket is admitted because its persisted payload is
  that publication's own note, written by its authoring agent, and the checks
  below pass. A Graph commit ticket of the publication's documents persists the
  approval marker in its register (`publication_ticket_register`, the only
  format added by #1531) and is admitted the same way. Both decisions are
  computed from persisted values only, so the journal's re-admission after a
  crash reaches the same answer as the live registration;
- only the applier reaches a ticket without the caller's own grant check. An
  ordinary `short_note` that copies a publication marker still needs its
  caller's target write, and is refused without it.

A revision without an authoring agent (a person-authored PUB-1 draft) keeps the
#715 contract: the managed caller executes with its own target write, and
`ingest` for documents.

`runtime.publication.apply(caller, publication_id, revision, recover=False, gate=None)`
takes a managed request (token info) or a `Trigger` resolved by PUB-1 from a
browser session. A trigger only *asks*: it must be a party of the revision (see
below), or a current target manager. `recover=True` needs the trigger's current
target `manage`. `gate` is PUB-1's own revalidation, run immediately before the
target commit; its refusal leaves the revision before the commit point.

Every check below runs against the current authority snapshot:

- the source owner's committed personal space (its deny-first fence ready) and
  active account;
- the authoring agent, if any: active, linked to the owner, and holding at
  least one live credential with the `publish` scope that can read the
  personal space today (PUB-1's delegation rule; revoking it, dropping the
  scope or lowering its ceiling ends the application);
- for `manager_approval`, the approver's current target `manage`;
- for `direct_policy`, the submitter's current target `write`, where the
  submitter is the owner or an agent linked to the owner;
- an approving or submitting agent also needs a live credential that carries
  that right now, judged exactly like a request in hand;
- the executing identity must act for one of those parties: the authoring agent
  (always so for the anchor), an agent linked to the owner, or the approver
  (that agent, or an agent linked to that user).

A trigger that is neither a party (an agent above; for a person, the owner, the
user approver or the user of an approving agent) nor a current target manager
receives `not_found`, so no other caller can tell a publication exists. These checks run when the apply starts, at SHORT ticket registration,
again in the ticket's final commit decision, and before every document
submission.

The document mutation is bound to the publication. Graph echoes that binding
on every Core commit ticket of the work it accepts. When each ticket is
registered and checked, Core re-reads the immutable revision and its
withdrawal, then re-derives the parties. A party lost, or a withdrawal made,
while a document is queued therefore stops its LONG commits too.

The parties are also part of each ticket's fencing vector, together with
their associated principals and groups. This covers the SHORT note ticket and
every Graph ticket bound to the publication. A reduction of any party
therefore drains those commits, exactly as it drains the anchor's own
commits. A revocation never completes while one of those commits can still
land.

If any party loses authority before the target commit, the apply writes
nothing. A note that is already committed is always receipted, even after a
later loss, so it is never stranded outside consolidation.

The target incarnation is the space id plus `created_at`. It is re-read under
the space lifecycle lock (`space_lifecycle`) immediately before the note
commit, and the lock is held until that commit settles, even if the caller is
cancelled. It is held through every owned SDK write on the note key, including
past a final-I/O deadline. The same lock covers the check before each document submission and
the bridge's destination resolution. Each Graph commit ticket also re-checks
the incarnation bound by the claim.

## Durable state and resume

All state is held in create-once objects; nothing is deleted or rewritten.

| Object | Written by | Meaning |
| --- | --- | --- |
| `_publications/…/claimed.json` | PUB-2 | Apply started; written before any target effect. |
| `{target}/_publication_receipts/…/prepared.json` | PUB-2 | Target note key and target incarnation, written before the note. |
| `{target}/_publication_receipts/…/committed.json` | PUB-2 | Written once the note's exact body is verified on the target. |
| `_publications/…/e{n:06d}.json` | PUB-2 | Ordered events: LONG submission, recovery-required, explicit resume. |
| `_publications/…/completed.json` | PUB-2 | Terminal success. |
| `_publications/…/withdrawn.json` | PUB-1 | Withdrawal signal. |

Until `committed.json` names the note, consolidation never consumes it.
Deferral keeps the note in SHORT; it never deletes it.

If the process stops at any boundary, calling `apply` again reconciles the
revision. It neither duplicates the note nor reports a false completion.

Possible outcomes:

- `completed`
- `applying`: some documents are not yet *observed* ingested. A queued job is
  never treated as success.
- `withdrawn`: PUB-1 withdrew the revision before the commit point. This state
  is terminal only once no apply is in flight and no SHORT ticket for the note
  is still pending. Until then, `status` reports `applying` with reason
  `withdrawal_pending`.
- `refused`: authority or route. Nothing was written.
- `retryable`: an ambiguous I/O result. Nothing was decided; call again later.
  The runtime not deciding yet is reported the same way, never as an authority
  refusal: a journal awaiting recovery, or a party drained by an uncertain
  local commit. After a crash between a note ticket's durable condition and
  its root write, the restarted runtime re-admits the ticket from persisted
  values and retains it, so its parties stay drained until AUTH17 recovery
  settles it. Until then, every trigger gets `retryable`, the revision stays
  approved and uncommitted, and nothing is written. A drain never masks an
  independent loss: `retryable` needs the approval, re-derived without any
  local block, to still hold, so an expired credential, a reduction or a lost
  grant stays `refused`.
- `recovery-required`, with one of these reasons:

| Reason | Situation | Resumable with `recover=True` |
| --- | --- | --- |
| `long_history_lost` | The volatile Graph job history was lost before the document could be proven. | Yes |
| `long_failed` | The ingestion job failed. | Yes |
| `long_unavailable` | The destination's LONG binding disappeared after the commit, or is not embedded. | Yes, once the binding is fixed |
| `authority_lost_after_commit` | A party lost authority after the note commit. The note stays and further documents are not submitted. | Yes |
| `withdrawn_after_commit` | A withdrawal arrived after the target commit point. The note stays and further documents are not submitted. | No; this is target moderation |
| `target_conflict` | Another object occupies the deterministic note key. | No; operator |
| `receipt_conflict` | A receipt does not match its revision. | No; operator |
| `target_identity_changed` | The target space was deleted and recreated. | No; operator |
| `corrupt` | A state object cannot be decoded. | No; operator |

A resumable state is resumed only by a trigger that currently holds target
`manage`. Resuming resubmits the documents; Graph deduplicates them by
`(source_path, sha256)`.

`facts(publication_id, revision)` is the server-side, read-only view of this
durable truth for PUB-1: `status`, `reason`, and `committed` (whether the target
commit point is passed; `null` when unknowable). It never writes and makes no
party check, and is not exposed to any caller.

### Withdrawal protocol with PUB-1

PUB-2 writes `claimed.json` before any target effect. It then reads
`withdrawn.json` as its last I/O before the note commit. PUB-1 does the
reverse: it writes `withdrawn.json`, then lists the revision prefix. Storage
reads are strongly consistent, so at least one side always sees the other. If
PUB-1 finds no PUB-2 object, the withdrawal is effective. Otherwise PUB-1 asks
`facts(...)`: when PUB-2 itself reports `withdrawn` (nothing committed and no
attempt or SHORT ticket that can still commit), the withdrawal is effective;
otherwise it stays `publication_withdrawal_pending`, or becomes
`recovery-required withdrawn_after_commit` once the commit passed.

## Mesh

Only a `DIRECT_LOCAL` target is supported, and this is re-checked at the final
fence, as for any SHORT write. On `main`, SHORT has no Mesh route, and LONG on
Mesh is #567 (V2). A Mesh-enrolled destination is therefore refused with
`publication_route_unsupported` before any effect. Nothing bypasses the
queue/lease/fencing/BANK_COMMIT path.

## Limits

- At most 50 items.
- At most 64 KiB per note or passage.
- At most 256 KiB in total; documents count toward this total.
- Text is UTF-8 and contains no NUL.

The single target note can therefore exceed the 100,000-character limit of the
`short_note` tool. It remains within the 1 MiB SHORT commit and MID read
bounds.
