# Personal-to-target publication workflow (PUB-1)

The workflow requires the native AUTH17 runtime. Under
`HIVEMIND_AUTH=off`, with legacy credentials or without a committed personal
space, every publication route and tool is absent or refuses.

A person can publish chosen content from their personal space into another
space. Nothing becomes visible to the destination until the person has
confirmed, in their own browser session, the exact snapshot and the exact
destination. The destination then decides under its own policy. This page
covers selection, confirmation, submission, approval, withdrawal and how an
approval is applied (#1531, see [Application](#application)). The writes to the
destination themselves (SHORT/LONG, receipts, crash reconciliation) are PUB-2,
see [AUTH17_PUBLICATION_APPLY](AUTH17_PUBLICATION_APPLY.md).

## Roles

| Role | Who | May |
| --- | --- | --- |
| Source owner | the human whose committed personal binding holds the content, in an authenticated #707 browser session that has opened its personal space; submitting and withdrawing need **Write** on that personal space (#2782) | confirm, submit, withdraw, read their own publications |
| Delegate | an agent linked to that user whose calling credential holds **Write** on the personal space (scope and grants) to draft, revise, submit or withdraw, and Read to read (#2782); there is no `publish` scope | draft, revise, submit, withdraw, read; **never confirm** |
| Proposer | a user or group admitted by the destination manager | have a snapshot submitted to that destination; gains no read or write there |
| Destination manager | a principal holding `manage` on the destination (a user in a browser session, or a managed agent with `manage` in its credential ceiling) | read the submitted snapshot only, approve or reject, set the policy |

Standalone agents, service-account agents, legacy credentials and members of
the destination group never become the source owner or the human confirmer.

## Snapshot

A draft selects 1–50 items from the caller's own personal space: SHORT notes,
MID passages (a line range of a bank file) and UTF-8 text documents. The server
reads them once and stores an immutable snapshot with a canonical SHA-256 over
the disclosed fields, a revision number and the destination. Limits: 64 KiB per
note or passage, 256 KiB for the whole payload (so a text document may use the
whole bound), no NUL characters. Larger or binary documents are refused with
`publication_capacity`.

Source content is treated as data. It is returned in `text` fields marked
`content_is_data` and rendered HTML-escaped on a page that runs no script; it
is never executed, never passed to a model by this workflow and never an
instruction to any caller.

A revision's text diff is shown to a destination only against a previous
revision that was confirmed and submitted to **that same destination**; a
revision that changes the destination never carries the earlier destination's
text or labels.

The destination's view contains only each item's kind, label, text, hash, size
and origin (agent identity, display label, creation time), the publisher's
identity and display label, the submission and the decision. It never contains
the personal space identifier, note file names, bank file names, document paths
or locators; those stay in the source-side record.

## States and transitions

States: `draft`, `source_confirmed`, `submitted`, `approved`, `rejected`,
`cancelled`, `applying`, `completed`, `recovery_required`.

| Action | From | To | Role |
| --- | --- | --- | --- |
| `confirm` | `draft` | `source_confirmed` | source owner, browser session only |
| `submit` | `source_confirmed` | `submitted` | source owner or delegate |
| `authorize_direct` | `submitted` | `approved` | the destination's direct policy (same write as `submit`) |
| `approve` | `submitted` | `approved` | destination manager |
| `reject` | `submitted`, `approved` | `rejected` | destination manager |
| `cancel` | `draft`, `source_confirmed`, `submitted`, `approved` | `cancelled` | source owner or delegate |
| `revise` | `draft`, `source_confirmed`, `submitted`, `approved` | `draft` (revision + 1) | source owner or delegate |
| `begin_apply` | `approved`, `recovery_required` | `applying` | applier (records PUB-2's truth, see [Application](#application)) |
| `complete` | `applying` | `completed` | applier |
| `recover` | `applying` | `recovery_required` | applier |
| `reconcile` | `recovery_required` | `completed` | applier |
| `release` | `applying` | `approved` | applier, store mode only (#1732) |

Each record keeps at most 200 history entries. Capacity is reserved so that no
valid record can be trapped: edits stop 8 entries before the bound, the
confirm/submit/approve steps 2 before it, and the applier's `begin_apply` 2 before
it (room for one `recover` and one `reconcile`); withdrawal, rejection and the
settling steps `complete`, `reconcile` and `release` may use the whole bound. A record that
can no longer be edited can therefore always still be withdrawn or rejected, and
an `applying` or `recovery_required` record can always still be settled. Start a
new publication when `publication_capacity` stops an edit.

`rejected`, `cancelled` and `completed` have no exit. Nothing reaches `applying`
except an `approved` (or `recovery_required`) record whose confirmation,
submission and authorization still bind the current snapshot. The applier
transitions only record what PUB-2 durably reports; no tool or route invokes
them directly.

### Binding

Each of the confirmation, the submission and the authorization names
`(revision, payload hash, destination)`. Every action except `cancel` and
`revise` must carry the triple the caller reviewed and is refused with
`publication_stale` if it differs from the stored one. Editing the selection or
the destination creates a new revision, clears all three claims in the same
write and removes the destination's access to the old snapshot; the person must
confirm again. Rejecting or withdrawing an approved revision is never silent
(see the approved-revision document below).

## Destination policy

By default a destination admits nobody and requires manager approval. A manager
with `manage` on the space sets, with `publication_policy_set`:

- `mode`: `approval` (default) or `direct`;
- `proposers`: up to 64 users or groups (never agents) allowed to have a
  snapshot submitted. This permission is distinct and bounded: it grants no
  read, write or enumeration of the destination.

The effective mode of one submission is `direct` only when the policy says
`direct` **and** the submitter currently holds write on the destination
(credential ceiling included for an agent); any other admitted proposer goes
through approval. A manager who disables direct mode before application stops
a direct publication. An absent, personal, unadmitted or unavailable
destination answers the same refusal.

## Revalidation

Rights are read from the current registry on every step, never from the record:

- **Source and delegate:** the user is active, the personal binding is
  committed and is the recorded space, no drain fence (user, groups, the personal
  space itself) is blocking, and every stored delegate (the author agent and the
  submitting agent) is active, auth17, linked to that user (the author at the
  recorded association revision) **and still holds a live credential that reads
  the personal space**. The source tools that change a publication (draft,
  revise, submit, withdraw) also need **Write** on the personal space for the
  calling credential or session at the call (#2782). Any current credential
  of the agent suffices, so a credential rotation keeps the delegation, while a
  revoked or expired credential, a removed scope or a reduced ceiling stops it.
- **Destination:** a committed space that is not a personal space.
- **Approver:** `manage` on the destination now (user grants, groups and
  projects; an agent's grants intersected with its linked user's and with a live
  credential's ceiling). An agent approver may not be the publication's author or
  submitter.
- **Fences:** every stored-principal check evaluates the deny-first fences of the
  principal, its groups and linked user, the destination space and its projects,
  the deployment, and local drain blocks, exactly as a request in hand would. A
  target permission reduction that is still draining therefore stops review,
  policy changes, direct publication and application.
- **Before application**: source, destination and approver (or, for direct
  mode, the policy, the proposer admission and the submitter's write) all hold
  again, immediately before the destination commit (the applier's `gate`).

A suspended owner, a removed grant, a reassociated agent or a withdrawn policy
therefore stops the publication before any target effect.

The merged applier (PUB-2) consumes `approved.json` without calling PUB-1, so the
delegation rule is shared code rather than a PUB-1 convention:
`core/publication.py` (`live_credentials`, `credential_actions`, `fenced`) is used
by PUB-1's authority adapter and by the applier's `check_authority`, at every
apply step, at SHORT ticket registration and in the final commit decision. An
authoring agent must still hold a live credential with personal read;
an agent approver or direct submitter must hold a live credential carrying the
needed target right; the personal space's deny-first fence must be ready.
Revoking the credential, dropping the scope or lowering the ceiling after
approval therefore ends the application. Two conditions are not re-checked by
the applier because `approved.json` and the target marker do not carry them: the
submitting agent when it differs from the author and the approver (a proposer
holds no authority over the target; the person's confirmation and the approver's
decision bind the effect), and the author's association revision (a re-link to
the same owner with a new live credential is treated as the same
delegate; an unlink always fails the linkage check). Since #1531 the workflow's
own revalidation, which checks both, runs as the applier's `gate` immediately
before the destination commit.

## Interfaces

Tools (managed AUTH17 callers only): `publication_draft`,
`publication_revise`, `publication_submit`, `publication_cancel`,
`publication_get`, `publication_list`, `publication_review`, `publication_apply`,
`publication_policy_get`, `publication_policy_set`. There is no confirm tool. See [MCP_TOOLS_SPEC](MCP_TOOLS_SPEC.md#9-publication--personal-to-target-publication-714-managed-auth17-only).

Pages (the #707 browser session cookie and a double-submit CSRF value):

- `GET /publications`: your publications, and a form to open a space you manage;
- `GET /publications/<id>`: the snapshot, its revision diff and the actions
  offered to your role;
- `GET /publications/review?space=<id>`: snapshots submitted to a space you manage;
- `POST /publications/<id>/{confirm,submit,cancel,approve,reject,apply}`:
  urlencoded, exact `Origin`, no query string, the form CSRF value, and the
  displayed `revision`, `payload_sha256` and `destination_space_id`; `apply`
  also accepts `recover=1` (a destination manager's explicit recovery).

The pages send their own self-only Content-Security-Policy with no script source
(behind the bundled WAF its global policy, `script-src 'self'`, applies instead and
still forbids inline script).

A snapshot too large to read whole on the page cannot be confirmed, approved or
rejected there (`publication_capacity`). Behind the bundled WAF, the optional
rejection reason is ordinary form text and is subject to its request-body
inspection like any other form field, and the HTML response is subject to its
response-body rules: a snapshot whose text matches an outbound signature can
answer an empty 403 and then cannot be read, hence not confirmed (fail closed).
A WAF exclusion for these responses is possible but is not part of this change.

Errors are `{"status":"error","error":"<code>","message":"<fixed text>"}` with
`publication_input`, `publication_not_found`, `publication_authority`,
`publication_destination`, `publication_state`, `publication_stale`,
`publication_capacity`, `publication_withdrawal_pending`,
`publication_recovery_required` or `publication_unavailable`. A refusal never
carries content, identifiers or backend text.

## Store basis (#1732)

With the authority store (`runtime.authority`), the same workflow, roles,
binding and transition table run on store adapters
(`core/publication_store.py`); the ledger description in the next two sections
applies only to ledger mode, which #1731 removes.

- **State.** The `publications` row is the state (`state`, `revision`,
  `record_version`, `confirmed_by`, `submitted_at`, `approved_by`,
  `receipt_event_id`); each revision has one immutable `publication_revisions`
  row whose `snapshot_ref` names a self-verifying object (its SHA-256 is
  `payload_sha256`). The full record is an immutable content-addressed object
  under `_publication-workflow/store/<id>/`, bound to the row by the digest the
  transition's audit row carries. A row, audit row and object that disagree
  refuse with `publication_recovery_required`. Nothing is deleted.
- **One audit row per transition**, in the same store transaction as the row:
  action `publication.<action>` (`publication.submit+authorize_direct` for a
  direct submission, which is one write), actor and credential (the browser
  session, the agent credential, or `system` for the applier), target the
  publication id, detail `revision`, `space_id`, `object_digest` and, for
  `recover`, `reason`. Two writes from the same `record_version` cannot both
  commit.
- **Authority.** Re-derived from the current authority snapshot at every step:
  the source owner is an active, live member of an active tenant with exactly
  one personal space; a delegate is the owner's active `owned` agent with a live
  credential that reads that space (the store has no `publish` flag, ceiling or
  fence). `publication_draft`, `publication_revise`, `publication_submit` and
  `publication_cancel`, and the browser **Submit** and **Withdraw**, need
  **Write** on the personal space for the calling credential (its scope
  included) or the owner's session; reading and confirming need Read (#2782).
  The stored delegate's re-check at application still asks for Read only, so an
  owner-confirmed and approved snapshot does not depend on the agent's later
  write right. A removed member's history grants nothing. A draft names a delegate
  agent and a destination that exists in the publication's tenant
  (`publication_destination` otherwise); the destination is an active `common`
  space at submission and approval. Destination policies stay under
  `_publication-workflow/policy/`.
- **Application.** See
  [AUTH17_PUBLICATION_APPLY](AUTH17_PUBLICATION_APPLY.md#store-basis-1732). The
  claim is the `begin_apply` transition, so a withdrawal and an application
  never both commit; `release` (`applying` → `approved`, applier only) gives the
  claim back when the sink proves it wrote nothing. Approved and withdrawn
  marker documents are not written.

## Persistence and the contract with the applier

Workflow state lives under `_publication-workflow/` (records, advisory index
pointers, per-space policy), outside every space prefix. The destination's
pointer is written only when a snapshot is submitted to it (a draft is never
announced to its destination) and listings are filtered before any limit is
applied. A listing is paged newest first by the time of a record's latest successful transition (the
audit event committed with it, read by the indexed target lookup; the identifier only breaks a tie, so records
made before time-ordered identifiers stay in chronological order) with 200 records a page, read in
bounded database pages that filter by owner or destination, ordered inside a page by
last update, newest first, with an opaque cursor
(`next_cursor`, `has_more`; the Portal shows "Show older"), so every record is
reachable. A person has no lifetime count of publications: only 500 open
(non-terminal) records at once are refused with `publication_capacity`, as an
abuse bound; closed records never count. Nothing is written to
a source or destination space. Each record is validated on load (closed keys,
recomputed hash, state invariants); a corrupt or hand-edited record fails closed
as `publication_recovery_required`. Updates use one lock per record and a
`record_version` check in a single process: the supported deployment is one
server process (see [SECURITY](SECURITY.md)) and this is the model of the other
durable non-auth services; running several workers would need a conditional-write
store. Index pointers and markers are never deleted.

When a revision becomes `approved` the record is written first, then one
create-once document `_publications/<id>/r<revision, 6 digits>/approved.json`
(canonical JSON: `version`, `publication_id`, `revision`,
`destination_space_id`, `payload_sha256`, `items`, `publisher`, `submission`,
`authorization`, `approved_at`). `payload_sha256` is the SHA-256 of the
canonical JSON of `{"version":1,"items":items}` and can be recomputed from the
document alone. If a crash separates the two writes, `ensure_approved_marker`
rewrites identical bytes; different bytes already present refuse with
`publication_recovery_required` and are never overwritten.

Withdrawing, revising or rejecting an approved revision first writes
`_publications/<id>/r<revision>/withdrawn.json` (`{"version":1,"publication_id",
"revision","withdrawn":true}`) and then lists that prefix. An applier that has
already claimed the revision (any object other than the two documents above)
makes the call answer `publication_withdrawal_pending`: the marker stays, the
record stays `approved`, and the applier's own status decides whether the
revision was withdrawn or too late. A `completed.json` makes the withdrawal
refuse outright (`publication_state`) without writing the marker.

## Application

Since #1531 an approval is applied at once, through the same boundary for both
policies: `review(approve)` (browser **Approve** or MCP `publication_review`) and a
direct-policy `submit` (browser **Submit** or MCP `publication_submit`) call PUB-2
after the record and `approved.json` are durable, without holding the record
lock.

- **Authority.** The approval is the authority to write that exact snapshot; the
  caller who approved or submitted only triggers it. Every write runs as the
  publication's authoring agent and is admitted by the re-derived approval, never
  by a caller's or the agent's own target grant (see
  [AUTH17_PUBLICATION_APPLY](AUTH17_PUBLICATION_APPLY.md#authority-re-derived-each-time)).
  A person approving in the browser therefore needs no agent, and nobody gains a
  SHORT write right. A missing or revoked authority answers a truthful refusal
  and grants nothing.
- **Recording PUB-2's truth.** After each trigger the workflow reads PUB-2's
  read-only `facts` and records them: the record stays `approved` (still
  withdrawable) until PUB-2 reports the destination commit point as passed, then
  becomes `applying` (documents not yet observed ingested), `completed`, or
  `recovery_required`. These steps need no current authority (they record facts),
  are idempotent and use the reserved history capacity.
- **Progress and resume.** `publication_apply(publication_id, revision,
  payload_sha256, destination_space_id, recover=False)` (MCP) and **Continue
  applying** (browser, `POST /publications/<id>/apply`) continue an approved,
  applying or completed revision, for example after a lost wake-up, an
  interrupted request, a restart or while documents are ingesting. They are open
  to the source owner or their publishing agent and to a current destination
  manager, and never duplicate a note, document, receipt or completion.
  `recover=True` (**Recover and continue**) needs current destination `manage`
  and only resumes PUB-2's resumable reasons; a timeout alone never authorizes
  it. There is no background worker or queue: progress needs one of these
  authenticated mutations.
- **Reporting.** `publication_review`, `publication_submit`, `publication_apply`
  and `publication_get` return `application: {status, reason}` with PUB-2's
  outcome (`approved`, `applying`, `completed`, `retryable`, `refused`,
  `withdrawn`, `recovery-required` and its reason). The pages show the same
  truth. `GET`, `list` and `get` never advance an application.
- **Withdrawal.** Unchanged protocol (above); when PUB-2 reports the withdrawal
  as effective, the withdrawal, revision or rejection completes instead of
  staying `publication_withdrawal_pending`.

## Not included

A page to manage the policy; React-shell integration; binary or larger
documents; Mesh routes; a cross-process lock; a background worker; any release,
tag or deployment.
