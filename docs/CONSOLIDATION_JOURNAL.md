# Local consolidation history

Each new DirectLocal consolidation batch retains its exact SHORT sources and
the model's declared attribution/discard decisions under `SPACE/journal/`.
The **History** disclosure in **Memory → MID** opens a small read-only timeline.
It loads only when opened, uses the current session's read permission, and has
no polling. Expand a batch to read its notes and edited file/section references.
Source text is displayed literally, including any markup.

Existing spaces require no migration. An empty journal is normal: recording
starts with this version; previous consolidations are unavailable. Existing
notes, banks, space rules and backups remain readable. Installing this version
does not replace existing space rules with the updated templates.

## Reading

`journal_query(space_id, text?, file?, section?, from?, to?, limit=20)` is the
single MCP tool. It requires current `read` access to the space, checked again
after the storage read. A permitted unknown space also has an empty history;
authorization or storage failures never become an empty success.

- `text`: case-insensitive substring of retained source bodies. A complete
  64-character hexadecimal batch ID selects that batch directly, at any age.
- `file`: exact bank filename. `section` requires `file` and is an exact Markdown
  heading. With these filters, notes are restricted to the model's attribution
  for the matching edits; no semantic relationship is inferred.
- `from` / `to`: inclusive ISO 8601 operation times with a UTC offset; a date
  alone means midnight UTC. These filter `recorded_at`, not note or validity dates.
- Results sort newest first, with the batch ID as stable tie-breaker. `limit`
  is 1–100. The canonical JSON projection is bounded to 2 MiB; `has_more` and
  `partial` disclose limits. An oversized batch can yield no displayed entries
  with `partial=true`; this does not mean there is no history. There is no
  pagination cursor in v1. Each request scans at most 200 recent preparations
  and 8 MiB of preparation bodies; exhaustion is explicitly partial. `to`
  seeks directly into the chronological lookup keys, allowing older windows
  without reading newer records. A selective search can be incomplete even
  with no matches. Narrow the operation dates or use an exact known batch ID.

Each entry includes the batch ID, recording time, note text and metadata,
dispositions, closed discard reasons, and proposed file/section/operation
references. Section bodies are omitted from this projection. Reasons and
attribution are **the model's decisions**, not independently proven lineage.
There is no fabricated replacement-note link for `superseded`.

`application_status` is `pending` without a result, `partial` with incomplete
effects, or `applied` after all planned bank bytes were read back and the result
was durably recorded. Edit verification refers to those bytes **at application
time**; it does not assert that the current bank has never changed since then.
These records are not a bank replay API.

The CLI uses exactly the same authorized reader:

```sh
python scripts/mcp_cli.py journal list SPACE --limit 10
python scripts/mcp_cli.py journal list SPACE --file facts.md --section '## Status' --text budget --from 2026-10-01
python scripts/mcp_cli.py journal show SPACE CONSOLIDATION_ID
```

All responses explicitly carry `history_complete=false`. History is local to
this node. It is not a global Project Mesh history.

## Persistence and interrupted work

Version 1 uses create-once JSON objects: `ID.prepare.json` retains exact sources,
proposed edits, prepared bank bytes and frozen synthesis, before/after hashes
(including the preimages of any legacy alias cleanup),
and a checksum over the complete preparation. `ID.result.json` binds its digest
to verified effects. The first incomplete application can retain an immutable
`ID.partial.json`; successful retry adds the result without replacing it.
Each object is bounded to 1 MiB. The ID hashes selected ordered source keys and
their content digests; there is no new sequence allocator or transaction engine.
BankCommit references are absent on the current local path.

Two small auxiliary records avoid scanning history during consolidation:
`pending/ID.json` freezes the source group before preparation; a conditional
delete retires it only after applied proof and observed source consumption.
`recent/REVERSE_TIME-REVERSE_ID.json` is an immutable chronological lookup key.
Only unfinished groups are examined for retry; accumulated applied history
does not consume the native facade's mutable-observation budget. Active work
is bounded to 1,000 markers / 8 MiB (the native inventory can refuse earlier
at its existing 512-object bound). Historical growth alone cannot block new
consolidations. `history_start` remains unknown; no full-history scan computes it.

Preparation is persisted and read back before any bank write. Result persistence
precedes admission to the existing deferred source-deletion path. A conditional
create must be supported; there is no overwrite fallback. Native writes use the
existing MID ticket/owner authority and current final-commit checks.

An identical verified batch reuses its durable proof without another model call
or bank write while it is unfinished (its pending marker is held, for example
while applied sources still await cleanup). Once the marker was retired after
observed consumption, the same exact sources reappearing — restored from the
SHORT trash or a backup — are new work: they receive the next **generation**
(an optional `generation` field, 1–99, in the preparation and marker; the
identifier hashes it with the sources) and are inferred again. Generation 0 is
the unchanged v1 identifier and format, so existing records need no migration;
history is never rewritten. For a pending/partial batch, every current bank/synthesis value
must equal its retained before or after hash; then the exact prepared bundle
can be reapplied. Changed batch size, added notes or partial source consumption
do not change the original logical batch. The original selected live sources
must remain in scope; retry never widens an agent selection. Unknown bank drift,
changed sources or missing unproven sources refuse before further effects.

The bank and synthesis are shared by all agents. While any batch remains
non-applied, **no other consolidation may overtake it**, including another
agent's default own-note run. This barrier is checked before inference or bank
effects under the existing per-space queue/lock. A pending marker without a
preparation also holds the barrier. Applied batches awaiting source cleanup do
not hold it, because their retries perform no bank write.

`journal_selection_required` explains how to resume:

1. Retry with the complete original selection (normally the original caller's
   `mid_consolidate` without `agent`). Once successful, other callers can retry.
2. If the original lot spans agents, the caller is unavailable, or a bounded GC
   selection excludes part of it, a currently authorized space manager must
   explicitly call the existing `mid_consolidate` with `agent=""` (`manage`
   required). This global run also processes other currently eligible notes.
   A write-only caller cannot take this scope; its sources remain intact.

Ordinary runs process every eligible note in their scope through the existing
small batches; they have no 200-note total ceiling. An older unrelated backlog
therefore cannot hide an eligible pending batch from a manager's global run.
`CONSOLIDATION_MAX_NOTES` remains only for exact GC selections. Receipt/
publication deferrals, GC allowlists and storage/inference safety limits still
apply; pending history never overrides those eligibility or authority checks.

Only flat `SPACE/live/NAME` keys are SHORT sources, as in the exact-key GC
allowlist. A nested object under `live/` (for example a legacy
`live/_origin/...` restored into a non-Hivemind space) is listed but never
read, so an unreadable or non-UTF-8 body cannot block the run. It is never
selected, journaled, retained in trash or deleted: it stays in place, the run logs a
`nested_live_key_ignored` warning with its count, and the job result carries
`nested_live_objects_ignored`. Flat notes in the same space still consolidate
(#1408). On a confirmed Hivemind space, the expected `live/_origin/` provenance
sidecars are skipped first and are not counted.

Native run selection validates source identities and the existing 512-reference
per-run bound. Newly written native bank/synthesis files use a version-2
provenance envelope with one `{kind: "consolidation", consolidation_id, key}`
reference. Its size does not grow with the space's lifetime history. Existing
version-1 inline envelopes remain readable with their original 512-reference /
256-KiB limits; they are converted only when a file is normally rewritten.

Before that first rewrite, the existing preparation retains `provenance_before`
for every input bank file and synthesis: observed content hash and exact decoded
prior envelope, including legacy author and association references. Later records
retain the previous version-2 link instead of copying the entire ancestry.
The same preparation checksum and 1-MiB limit cover this field before any bank
effect. If the transition cannot fit, the source is preserved and the run refuses;
there is no truncation or conversion of a known author to an unclaimed source.
Native listing/observation and per-run effect bounds still apply; a large run
can stop partially. These are operational run bounds, not a lifetime provenance
ceiling. Result selected/applied/discarded references keep their existing shape.

Use `journal_query(text=consolidation_id)` or the existing CLI `journal show` to
read a referenced batch at any age. New entries also expose historical write
hashes, retained prior links/envelopes, and source authorship/association metadata.
Follow prior links with the same space-scoped reader; each request stays bounded.
A link verifies the corresponding preparation, retained prepared bytes and
recorded file readback. Missing, corrupted, foreign-space or mismatched file
proof refuses. Checking one link does not claim that every ancestor was scanned.
The reference describes historical inputs and the model's declared attribution;
it is neither a hash of the current body nor proof of semantic correctness.
Compaction preserves the reference while legitimately changing the body.

The system never widens a caller's selection or purges evidence to unblock it.
An ordinary transient fault with unchanged retained preimages needs this
authorized retry, not offline operator recovery. Out-of-band changes to the
bank or missing sources remain the distinct unknown-state case below.

For `journal_recovery_required`, preserve sources and all records. Under the
existing separately authorized offline maintenance procedure, stop/exclude
writers, retain a backup, inspect the preparation's keys/hashes and current
bytes, and classify the discrepancy. A normal retry is appropriate only once
the exact retained before/after states are established; unrelated human edits
require a human recovery decision. This feature supplies no blind repair,
rollback, historical replay command or journal-purge shortcut to unblock work.

The journal is never included in consolidation prompts or exposed as an LLM
tool to the consolidator. Internal reads only protect immutable retries and
read back persistence. The journal is never protocol, membership or recovery
truth. Graph/LONG storage is unchanged; Mesh replication does not copy it.
The existing refusal to consolidate shared spaces remains effective.

## Refused provenance and retained legacy inputs

Opaque legacy bank objects (for example `notes.txt` or `.hidden.md`) remain
untouched inputs. Recording their prior hash/envelope does not impose the
Markdown filename rules used for new writes; their presence alone cannot block
consolidation. This does not authorize rewriting or deleting those legacy objects.

A missing or inconsistent prior v2 proof refuses the new preparation before MID
writes. Operator logs report a closed `Consolidation journal preparation refused`
reason, without note/model/backend text: `journal_unavailable` for missing or
unreadable evidence, `journal_binding` for a space/file/hash mismatch,
`journal_document` for malformed data, or `journal_capacity` for the retained
record bound. Other unknown backend failures remain `journal_unavailable`.
An invalid input link can hold the whole space: its history cannot safely be
ignored merely because the new edit targets a different file.

Keep the bank, SHORT, journal and complete backups. Read the header's ID with
`journal_query(text=ID)` / `journal show`, compare the recorded file key and
historical write proof, and inspect the matching full backup/preimage. Retry an
availability failure after service restoration. Missing or altered evidence
requires the existing separately authorized operator investigation/compatible
restore procedure; no automatic repair is supplied. Do not delete the header,
replace a known author with an unclaimed source, or use Graph as a substitute.
The response bound is 2 MiB so an accepted 1-MiB preparation's retained v1
provenance can be read through exact-ID lookup; multi-entry reads still disclose
`partial`/`has_more` when that total bound is reached.

## Operator purge and backups

There is no purge MCP tool, Portal action or operator command in 1.7.0. The
offline maintenance installation that carried the former `--journal-purge`
command was removed with the ledger engine (#1731); that command was no longer
reachable from `python -m live_mem.core.maintenance_cli`. Active journal
objects therefore stay until a reviewed purge procedure exists.

Existing backups and S3 versions may also retain these sources, and restoring a
backup may reintroduce its journal. Their deletion follows existing
backup/version retention procedures; nothing here makes a physical or global
erasure guarantee. Ordinary local backups already copy the space prefix,
including the journal. A MID-only export carries its reference but lacks the
history it points to. Moving that file alone to another space does not move or
rebind its proof. A complete, supported restore must retain the journal and space
identity; a content copy is not such a restore. Old backups without a journal
have no invented historical proof. Core and worker readers must both support
version 2 before new writes; older binaries cannot read these envelopes, so an
in-place binary downgrade is not a recovery procedure. Graph/archive projection
keeps exact source bytes and transmits the short reference as derived metadata;
it does not acquire authority. No LONG archive format change is required.

A synthetic run through the actual consolidator (20 notes / 22,430 source
bytes, initial bank 8,120 bytes) retained 58,578 journal bytes in three objects
after consumption; peak with the pending marker was 60,693 bytes. One ordinary
backup retained another 58,578 bytes: 117,156 total. The implementation plan and
PR evidence bind the fixture and source hashes. This is not a production
estimate or a retention guarantee. Repeated prepared bank values and source
text make the overhead material; size the active prefix and backups together.

## Adopting temporal rules

The six shipped templates distinguish recording dates from explicit validity
dates and preserve source-authority rules. A late historical value must not
overwrite an established newer value of the same fact and scope. Missing dates
or conflicting sources preserve uncertainty for verification. Only wholly
superseded useful content qualifies for wholesale discard.

Adopt a template explicitly through the existing rule-review process. Caller
agents may use file/section history before contradicting a bank fact, or text
search to find a discarded note. Empty history is not proof that a fact never
existed. These instructions do not give the consolidator a history-search tool.
