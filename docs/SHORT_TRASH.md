# Recoverable SHORT trash

Consolidation turns SHORT notes into MID bank files, then removes the notes it
consumed. A model can still summarize incompletely or declare a useful note
useless. From 1.7.0, every note consumed by a DirectLocal consolidation is first
copied into a space-scoped **trash** and kept restorable for one instance-wide
retention window. This limits the consequence of an incomplete summary; it does
not make an unreliable model reliable.

## Choose the model first

A technically successful consolidation is not proof that every fact survived.
Select the inference model with the
[Hivemind FIDELIS qualification](https://lesur.ai/research/index.html#hivemind-fidelis-benchmark),
which weighs semantic fidelity, duration and cost for the exact
model/effort/provider configuration. Known response-quality problems of a given
model are not compensated by extra retries or consolidation redesigns; the trash
is a recovery window, not a fidelity guarantee.

## What is retained

For each consumed note — integrated **or** declared useless by the model — the
consolidator writes one immutable object `SPACE/trash/T-H.json` holding the exact
original note file (front matter included), its source key, SHA-256, the
model's disposition and closed discard reason, and the entry time. `T` is the
note's `YYYYMMDDTHHMMSS` filename prefix and `H` hashes the source key and
bytes, so a retry or restart always targets the same entry.

The entry is created with `If-None-Match: *` and read back; only then is the
active note deleted. An existing entry for the same key and bytes is reused
only while it is unexpired; an expired one (for example after a long-failed
delete or a shortened retention) is replaced by a fresh entry first. If retention fails or its outcome is ambiguous, the note
stays active, the run is `partial` with `failure_reason: trash_retention_failed`
and `notes_trash_failed` counts the kept notes. A later consolidation retries
them normally. Unrelated pending notes are never touched.

The trash is invisible to `short_read`, `short_search`, pending counters,
automatic consolidation thresholds, prompts and future consolidation selection:
those read only `SPACE/live/`. It is local data of the space: backups and
`space_export` include it, `space_delete` removes it, and Project Mesh never
exports or imports it. Shared Mesh spaces cannot be consolidated, so they have
no trash. Operator note GC that deletes without consolidating
(`delete_only`) is not covered.

## Retention

`SHORT_TRASH_RETENTION_DAYS` — whole days, default **30**, accepted **1–3650**,
one value for every space of the instance (no per-space policy). An entry
expires at its recorded entry time plus the **current** setting:

- Changing the setting (then restarting) applies to existing entries at their
  next evaluation. Shortening it can expire entries immediately; lengthening
  extends entries that still exist. Physically removed entries never return.
- Expired entries are hidden and refused immediately by the tools.
- Physical removal is done by the system (#3759): a Core task runs a pass a
  few minutes after start and then every 24 hours. Each pass visits every
  space and reads its whole trash, page by page, with no per-pass cap; it
  deletes every entry that validates and is expired under the current setting.
  An expired entry is therefore removed within a day, whether or not its space
  is consolidated again. Consolidation itself no longer deletes trash entries.
  Invalid and unexpired entries are never deleted automatically.
- In authority-store mode each delete is a memory effect of the deployment
  itself (audit actor `system`/`system`), admitted at every effect like other
  system maintenance: tenant active; space active, same incarnation, not
  Mesh-bound; no maintenance pause. Its only admitted effect is the delete of
  one `SPACE/trash/<id>.json` entry. A space that is not admitted is skipped
  and counted (`skipped_tenant_inactive`, `skipped_space_inactive`,
  `skipped_mesh_bound`, `skipped_refused`); a refused delete is counted
  (`failed`) and retried at the next pass. Under local mode `off` each delete
  proves the admitted epoch and the maintenance pause. The pass logs one line
  of counters, never a key or content.

The trash is not secure erasure. The local consolidation journal
(`journal/`, see [CONSOLIDATION_JOURNAL.md](CONSOLIDATION_JOURNAL.md)) keeps
its own copy of consumed sources until an operator purge, backups keep theirs,
and S3 versioning or provider retention may keep earlier object versions.

## Finding and restoring missing information (agents)

Use these tools only when information appears to be missing from MID or SHORT;
nothing from the trash is ever injected into ordinary context.

- `short_trash_list(space_id, query?, agent?, category?, cursor?, limit=20)` —
  read access. Newest first, 1–50 entries, metadata plus a 240-character
  preview; `query` is a case-insensitive substring of the original note.
  Continue with `next_cursor`. A call reads at most 200 entries / 8 MiB, so
  `has_more` can be true with few matches. Every entry is reachable page by page,
  whatever the size of the trash: the listing keeps only keys, newest first, and
  `inventory_complete` is always `true` (kept for existing callers).
- `short_trash_read(space_id, entry_ids)` — read access, at most 10
  comma-separated IDs. `raw` is the exact original note file.
- `short_trash_restore(space_id, entry_ids)` — write access; **manage** when the
  note's agent is not the caller (as for consolidating another agent's notes).
  At most 10 IDs per call.

Restoration recreates the exact original note key and bytes in `live/`
(create-once, never overwriting), then removes the trash entry. The
consolidation journal identifies a batch by its note keys and bytes; it reuses a
recorded decision only while that batch is unfinished. Once a batch was fully
consumed, the same notes reappearing form a new journal generation, so a
restored note is always inferred afresh instead of replaying the earlier
discard or integration. Per entry it reports `restored`, `already_active` (identical note already
active: an interrupted earlier restore, or an original whose deletion failed),
`conflict` (a different note occupies the key; nothing is overwritten),
`expired`,
`not_found`, `invalid`, `forbidden` (`manage_required`),
`pending_consolidation` (an unfinished journal batch still holds the source:
let it finish first; this also applies to a restored copy consumed again whose
deletion failed — a marker merely left behind by an interrupted cleanup, with an
applied outcome and every source absent, is retired by the restore itself) or `failed` (ambiguous write: retry, which resolves to
`restored` or `already_active` on the same key, never a second copy). `busy` means a consolidation or GC holds the
space. Restoration never rolls MID back and never starts a consolidation. The
restored note is pending SHORT again; **a later consolidation with the same
model may omit it again**, so fix the model choice or record the missing fact
explicitly.

Authentication modes:

- Ordinary token authentication: all three tools.
- AUTH17 managed callers: list and read; restore is refused with
  `auth17_commit_unqualified` (no qualified ticketed path re-creates a SHORT
  note on behalf of its original author yet). Consolidation itself retains
  entries through the existing MID ticket owner, with create-once writes and
  conditional deletes only.
- `HIVEMIND_AUTH=off` (local mode): the three tools are
  `local_mode_unclassified` until a later ticket classifies them (unlike
  `journal_query`, a profile L read since #1666); entries are still retained.

## Earlier versions: conditional S3-versioning workaround (v1.6.3)

Hivemind v1.6.3 has no trash. Its source cleanup calls `delete_object` without
a `VersionId`. **If** standard S3 versioning was enabled on the bucket when the
deletion happened, the provider kept the previous object version behind a
delete marker, and an operator with version-list/read permissions can retrieve
the original bytes by version ID. This holds only when the S3-compatible
backend implements these semantics, the version still exists, and no lifecycle
rule or explicit permanent deletion removed it. Enabling versioning afterwards
recovers nothing; suspended or disabled versioning gives no such protection.

Prefer exporting the old version for inspection. Making it active again
changes the consolidation backlog: use a controlled recovery procedure (stop
writers, back up, restore the exact key), especially with Project Mesh.
Removing a delete marker is not automatically a safe application-level restore.
