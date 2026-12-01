# LONG through the Portal session

## Where LONG lives in a space

Memory and documentary knowledge have separate homes (#1693, #1937):

| Surface | Corpus | Controls |
| --- | --- | --- |
| **Memory → Long** (`#/spaces/<id>/memory/long`; legacy tab *Long memory*, `#/spaces/<id>/long/<overview\|ontology\|graph\|pending>`) | **Memory Vault**: past versions of your Memory Bank, preserved and searchable (MID captures indexed into LONG) | Ask and Relations, capture status, archive and ontology drawers, with an explicit rebuild action for managers when a pinned embedded index needs it |
| **Documents** (`#/spaces/<id>/documents`, `…/documents/jobs`, `…/documents/graph`) | documents ingested by people and agents | catalogue, filters, reader, upload and reindex, the documentary status (connection, binding, volumes) with its diagnostics on demand, ingestion jobs, ontology drawer, and **Document graph** with Ask and Relations |

The form offers **Both**, **Memory only**, and **Documents only** in a
segmented control. The current page's corpus starts selected. Both searches
both corpora for a single answer. Changing selection withdraws
previous results, including late replies. Typing and inspecting loaded
relations trigger no query.

Questions use the explicit `long_query.answer_scopes` mode through the current Portal session. The server
resolves the document binding or existing pinned MID archive; the browser never
chooses a remote memory ID. Core passes bounded excerpts to the configured chat
provider and returns an answer with validated source references. Memory is first
searched over the latest capture of each bank file; when that finds nothing or no
answer, one more search covers its full history and the provider is called once
more. The
submitted question appears above the answer and each cited source is labeled
Memory or Documents below it. If generation is unavailable, the retrieved
passages remain accessible. Drawers show only returned passages/metadata;
historical evidence is explicitly distinguished from current MID content.
Failed, refused and partial results are not shown as empty or complete.

In the graph explorer, asking about the displayed corpus temporarily fits the canvas to the answer.
It shows the cited document versions, entities named in the answer that those documents mention,
and relationships whose indexed provenance identifies one of those sources. A historical relationship
with no retained provenance in the cited capture can be absent. This selection can reach beyond the initial preview.
When only documents can be identified, they appear on their own. Dismiss or edit the answer's
question to return to the previous graph view.

Relationship explorers stay separate even when a question searches both corpora.
Search, neighbors, sources, fit/zoom and keyboard controls reuse the shared bounded
projection. **Ask about this concept** fills the form with that graph selected.
A concept outside the snapshot is identified as such. Refresh clears selection
because projection IDs may be renumbered.

The compact header keeps metadata and the existing graph preview under **Space details**. Opening it adds no graph read. The ontology definition and archive reader open in contextual drawers. Action confirmations keep their existing safeguards.

The status sits beside the content it describes and reads nothing of its own: it
is derived from the `graph_status` answer the Space already reads (#1871).

- **Documents** shows one compact line (connection, binding, documents, entities,
  relations) above the catalogue. It ends with the destination's single Activity
  entry, *View indexing in Activity*, which follows a submission's progress, and a
  *Diagnostics* button that opens, on demand, the binding and explicit
  configuration (URL credentials and query values are redacted), entities by
  type, derived watermark and projection history (#1946). The document ontology
  follows on one line (name, mode, state, *View document definition*, which opens
  the definition drawer, and, while the corpus is empty, *Change ontology*, #2071);
  it is the corpus's only ontology view since Settings dropped its card (#2121).
  The **Catalogue** view keeps the Space V2 layout: one toolbar (search, filters,
  coverage, *Upload document…* and *Reindex…* when permitted), then the table; its
  sibling **Document graph** view holds Ask and Relations (#1937). Rows, filters and the
  reader name document states as documents (*Indexed*, *Indexing*, *Replaced*,
  *Failed*, *Cleanup pending*); the wire values and job outcomes are unchanged.
  The reader shows provenance once, as its origin badge, then a compact *What
  Hivemind learned* section whose entities are read on demand from the bounded
  graph view and listed only when that view links them to this exact document.
- **Memory → Long** adds *Capture to LONG* to the Vault card: pending captures,
  oldest capture, automatic transfer and compaction, and, when indexing needs
  attention, the reason with a diagnostic. It comes from the documentary status
  and appears only when that status carries the automation policy.

An unknown, missing or unreadable value is shown as unknown or unavailable, never
as healthy or zero; a status read that failed is an error with a *Refresh*, and a
stale answer is kept and flagged. The manual *Send MID files to LONG…* sits beside
the Vault's capture summary, whatever the automatic transfer says: it is the
Overview's confirmed action (write permission, confirmation, one request per
view, a partial answer is never success). Ingestion jobs, pending files, the
graph and the ontology keep their own pages until their screens move.
The graph card in the space header has no selector. On **Documents** it is the
documentary graph, on **Memory → Long** the Memory Vault. On every other tab (the
Overview preview) it is the Memory Vault, unless the documentary status the
Overview already reads reports indexed documents: then it is the documentary
graph. The Memory Vault preview identifies its source and links to Memory →
Long when shown on another tab. The documentary preview starts with the graph
drawing when it is available. The decision uses no extra request: the graph is
read once, for the memory chosen. The header *Documents* count is always the
documentary count.

Legacy links stay in React: `long/graph` opens the memory explorer and
`documents/graph` the documentary explorer; `long/ontology` opens Memory → Long
and `documents/ontology` Documents (#2121), while jobs/pending links open Activity. `long/overview` and `long` open
Memory/Long; `documents/overview` opens Documents. Catalogue/reader and guarded
operations remain available in their current homes.

No historical captures, unbound, disconnected, unavailable and unauthorized are
distinct. Reading an absent archive never creates it or falls back to documents.
Without `answer_scopes`, `long_query` performs retrieval only. Omitting `scope`
retains combined retrieval; explicit `document` or `mid_archive` selects one
corpus. Graph memory remains derived, non-authoritative.

## Ontology reads

The effective ontology read uses the same native session and current space-read
right as LONG reads, including an automatic ontology already calculated and
frozen. The shared model catalogue is a separate stateless library: scoped reads
require access to that space; precreation browser reads require the current
deployment operator capability. This never authorizes editing a configured
ontology or reading another space's automatic definition (#1691).

Each effective ontology is shown with its corpus: the Memory Vault ontology on
**Memory → Long**, the document ontology on **Documents**, each with its own read
and, while its corpus is empty, its own choice. Space Settings shows neither
(#2121). The historical `long/ontology` route opens **Memory → Long** and
`documents/ontology` opens **Documents**; their URLs are kept for Back and
Forward.

## LONG jobs through the Portal session

Space → Documents submits a supported document to the existing
`long_ingest_async` job engine. Upload uses the current Portal session, exact
content checksum and a stable source path. Replacing the document at that path
requires the explicit replace option. The browser limit is 45 MiB so base64 and
JSON fit within the existing request budget. Formats remain unchanged.

The first upload into an eligible unbound space provisions its embedded primary
memory and publishes the sentinel binding through a conditional metadata commit.
It needs no manual connection, pasted token, separate login or SHORT note.
Existing custom/external bindings require their existing operator journey;
this session adapter supports the configured embedded primary memory only.
Legacy display markers alone do not qualify a native mutation binding.

| Action | Required current space rights | Additional boundary |
| --- | --- | --- |
| Upload; push the existing MID projection | read + write | Embedded primary memory |
| Cancel | read + write | Own job; manage permits another owner's job |
| Reindex; include volatile content | read + write + manage | Existing commit checks |
| Rebuild Memory Vault index | read + write + manage | Exact pinned embedded archive in `reindex_required` |

Core rechecks the same session and current grants at admission and existing
commit boundaries. Controls use per-space capabilities even when the shell's
global session tier is read-only. Graph receives operation-bound identifiers
through the installed machine transport, never browser cookies or ingest
credentials. Readers and writers see only their own jobs; managers can inspect other owners’
jobs in the same space. Queued work retains its submitter binding; it does not inherit
another request's identity. Logout, expiry or rights withdrawal before a queued
job's first effect can stop that job; completed content is retained. OIDC and local password/TOTP sessions use this same
contract, including the local session's absent OIDC binding.

Submission is not completion. Use Check job, Activity and the LONG catalogue.
Cancellation is cooperative and does not undo completed content. Revocation
prevents new effects at existing authority checks while previously submitted
work remains owned and drains through the ticket protocol. Missing Core report
acknowledgement produces an uncertain/held result, even if a document became
active. Inspect before repeating: the Portal does not automatically resubmit.
Process-local job history can disappear after restart while durable documents
remain. A missing job never proves absence of content.

Before the first binding, the Documents catalogue shows **Waiting for LONG
indexing**. With LONG bound but no document, it shows **No LONG documents yet**. `long_document_list` returns `status: not_configured` with
`code: long_not_bound` for an existing, valid unbound space with an embedded
runtime configured. It supplies no documents or counts: no remote catalogue
has been inspected. This read never initializes LONG or creates a secret.
The first ingestion still establishes the binding; refresh then reads the
normal catalogue. Missing spaces, invalid bindings and runtime failures retain
their errors. Archive-only reads retain their existing destination checks.

## Compatibility and rollback

Core and Graph must be upgraded together. Agent Graph writes use current space
grants intersected with the owner's rights and retain the existing ticket
representation. Async Ingest uses Write, including its first common-space
binding and automatic ontology; no credential capability flag is required.
Browser owners use a separate `user:` namespace; no Graph user registry, persisted job schema,
new ingestion engine or SHORT authoring permission is introduced.

The adapter consumes #1612's existing persisted session-ticket variant and
metadata payload, without a new discriminator. It newly qualifies plain remote
Graph registrations and an exclusive `graph_memory` metadata delta. The delta includes the existing derived push ledger/watermark bookkeeping;
these fields never supply protocol truth. Binding identity
permits only the configured embedded URL, primary memory ID and sentinel, with
no secret reference or change to an existing destination. Original preimage,
conditional-write, journal, replay, fencing and reduction checks still apply.

A #1612-only or older binary rejects these newly qualified registration/payload
contents after they are written. There is no in-place downgrade across that
boundary. Roll forward with a compatible Core/Graph pair, or use the existing
operator recovery procedure to restore a complete, consistent pre-change
snapshot including authority history, private store/keys and all document,
graph and vector stores. Do not remove pending tickets, delete journal entries,
or infer a worker fence from restart. Such operator recovery remains a separate
explicitly authorized operation.
