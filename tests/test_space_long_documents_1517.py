"""#1517 SV-LONG: the documents module's lifecycle witness and its guard mutations.

The node witness drives the pure model and the session store over the real SV-BASE
controller. Each mutant removes one guard from a private copy of the source and must
make the witness fail, so the guards cannot silently rot."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "frontend/portal/src/shell/space-base"
WITNESS = ROOT / "tests/js/space_long_runtime.mjs"
STORE = "long/documents-store.js"
MODEL = "long/documents-model.js"


def run(base):
    return subprocess.run([shutil.which("node"), str(WITNESS), str(base)], cwd=ROOT, capture_output=True, text=True)


def test_long_documents_lifecycle_witness_passes():
    result = run(BASE)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Space LONG documents lifecycle: ok" in result.stdout


@pytest.mark.parametrize("file,old,new", [
    # A late first-page answer of an older criteria epoch is applied.
    (STORE, "if (myEpoch !== epoch || myTicket !== ticket) { if (!flight.again)", "if (false) { if (!flight.again)"),
    # A "load more" of a superseded catalogue is appended to the new one.
    (STORE, "if (myEpoch !== epoch || myTicket !== ticket || state.next !== offset)", "if (false)"),
    # A late reader answer for a document that is no longer open is shown.
    (STORE, "if (mine !== readerTicket || state.reader?.id !== wanted.id) continue;", ""),
    # Any other tab (SHORT, MID, the Memory Vault) triggers document requests.
    (STORE, "      tab: 'documents',\n      async read(context) {", "      tab: '*',\n      async read(context) {"),
    # Refresh forgets the pages that were loaded.
    (STORE, "const pages = stable ? Math.max(1, state.pages) : 1;", "const pages = 1;"),
    # An automatic refresh re-reads a deeply paged catalogue on every tick.
    (STORE, "if (context.automatic && state.pages > MAX_AUTO_REFRESH_PAGES && (stable || flights.load || state.busy)) return { status: 'ok', skipped: true };", ""),
    # A skipped automatic refresh takes a ticket first and supersedes in-flight work.
    (STORE, "const stable = state.hasLoaded && sameCriteria(state.loadedCriteria, state.criteria);\n        if (context.automatic && state.pages > MAX_AUTO_REFRESH_PAGES && (stable || flights.load || state.busy)) return { status: 'ok', skipped: true };\n        const myEpoch = epoch;\n        const myTicket = (ticket += 1);", "const stable = state.hasLoaded && sameCriteria(state.loadedCriteria, state.criteria);\n        const myEpoch = epoch;\n        const myTicket = (ticket += 1);\n        if (context.automatic && state.pages > MAX_AUTO_REFRESH_PAGES && (stable || flights.load || state.busy)) return { status: 'ok', skipped: true };"),
    # Rows of other criteria are kept by the automatic skip.
    (STORE, "(stable || flights.load || state.busy)) return", "(true)) return"),
    # The skip ignores that loaded rows no longer belong to the current criteria.
    (STORE, "const stable = state.hasLoaded && sameCriteria(state.loadedCriteria, state.criteria);\n        if (context.automatic", "const stable = state.hasLoaded;\n        if (context.automatic"),
    # "Load more" pages rows read under other criteria with the old offset.
    (STORE, "if (!sameCriteria(state.loadedCriteria, state.criteria)) { await loadFirst(); return; }", ""),
    # An alert's criteria are set on an unbound store and lost at the first attach.
    (STORE, "if (identity) bind(identity);", ""),
    # The default view trusts the server's namespace order instead of sorting by date.
    (MODEL, "  if (!by) return shown;", "  if (!by || (sort.key === 'ingested' && sort.order === 'desc')) return shown;"),
    (MODEL, "const sign = sort.order === 'asc' ? 1 : -1;", "const sign = 1;"),
    # A partial empty answer replaces the last complete reading.
    (STORE, "outcome.partial && !outcome.rows.length && state.hasLoaded", "false"),
    # A filtered total becomes the space document count.
    (STORE, "catalogTotal: !hasCriteria(criteria) && !outcome.partial", "catalogTotal: !outcome.partial"),
    # A new query rewrites the FilterBar's own chips.
    (STORE, "emit({ criteria, busy: true });\n    void loadFirst();", "emit({ criteria, conditions: conditionsFor(criteria).concat(state.local), busy: true });\n    void loadFirst();"),
    # Identity change keeps the previous space's rows.
    (STORE, "    state = initialState();\n    if (notify)", "    if (notify)"),
    # The server's offset/limit/count echoes are trusted blindly.
    (MODEL, "if (own(result, 'offset') && result.offset !== offset) return { kind: 'error' };", ""),
    (MODEL, "if (own(result, 'limit') && result.limit !== limit) return { kind: 'error' };", ""),
    (MODEL, "if (own(result, 'count') && result.count !== result.documents.length) return { kind: 'error' };", ""),
    (MODEL, "result.documents.length > 0 && result.total_count < offset + result.documents.length", "false"),
    # Another document is shown under the requested identity.
    (MODEL, "result.document.document_id !== id ||", "false ||"),
    # A graph node counts as this document without an exact source link.
    (MODEL, "node.node_type === 'document' && node.document_id === id", "node.node_type === 'document'"),
    # Provenance is inferred instead of read from the server's origin field.
    (MODEL, "const known = typeof value === 'string' && own(ORIGIN_LABELS, value);", "const known = true;"),
    # Binary content is shown as text.
    (MODEL, "if (raw) return { kind: 'binary'", "if (false) return { kind: 'binary'"),
    # A row is deduplicated away incorrectly / duplicated across pages.
    (MODEL, "return [...loaded, ...page.rows.filter(row => !known.has(row.key))];", "return [...loaded, ...page.rows];"),
    # Server filters are applied again locally as if they were complete.
    (MODEL, "else if (field) local.push(condition);", ""),
    # #2769, the archive list against contract points 1 to 12 (the named cases and the sequence explorer):
    # a refresh that fails, is refused or is incomplete empties or merges into a loaded list;
    (STORE, "if (archive && state.hasLoaded && ['denied', 'waiting', 'error', 'incomplete'].includes(outcome.kind))", "if (false)"),
    # with nothing loaded, an incomplete refresh commits a list it does not have;
    (STORE, "    if (archive && outcome.kind === 'incomplete') { emit({ busy: false }); return; }", ""),
    # a read never ends on its budget;
    (STORE, "while (consumed < pages + READ_THROUGH_PAGES + extra) {", "while (true) {"),
    # a partial page passes for a complete one, or an unconfirmed end for the catalogue's end;
    (STORE, "if (last.partial) return { kind: 'incomplete' };", ""),
    (STORE, "if (!ended && (!last.more || passedAt === null || consumed - passedAt < extra)) return { kind: 'incomplete' };", ""),
    # "Load more" completes on its boundary without the page past it;
    (STORE, "(!last.more || passedAt === null || consumed - passedAt < extra)", "(!last.more || passedAt === null)"),
    # an empty page short of the total passes for the page past the boundary (round 7).
    (STORE, "(!last.more || passedAt === null || consumed - passedAt < extra)", "(passedAt === null || consumed - passedAt < extra)"),
    # a read keeps reading for a list left behind or after a deliberate read took over;
    (STORE, "const isCurrent = () => frameCurrent() && mine();", "const isCurrent = () => frameCurrent();"),
    # a refresh or a Retry runs beside a read the person started;
    (STORE, "if (state.load === 'idle' || deliberatePending()) return { status: 'ok', skipped: true };", "if (state.load === 'idle') return { status: 'ok', skipped: true };"),
    (STORE, "if (archive && deliberatePending()) return flights.load?.promise ?? Promise.resolve();", ""),
    # a read left behind when Long was left holds back the list shown again;
    (STORE, "const ofThisEpoch = flight => !!flight && flight.epoch === epoch;", "const ofThisEpoch = flight => !!flight;"),
    # a first read asked for before Long was left is read again for a list no longer shown;
    (STORE, "    if (archive && flights.load) flights.load.again = false;", ""),
    # an automatic read marks the shelf busy;
    (STORE, "if (!automatic) emit({ busy: true });", "emit({ busy: true });"),
    # an answer of a read left behind or superseded clears the busy of the read shown now;
    (STORE, "{ if (myEpoch === epoch) emit({ busy: false }); return; }", "{ emit({ busy: false }); return; }"),
    (STORE, "      if (myEpoch !== epoch || myTicket !== ticket) return { status: 'ok', superseded: true };\n      if (outcome.kind === 'superseded') { if (!automatic) emit({ busy: false }); throw new Error('Stale Space request'); }",
     "      if (outcome.kind === 'superseded') { if (!automatic) emit({ busy: false }); throw new Error('Stale Space request'); }\n      if (myEpoch !== epoch || myTicket !== ticket) return { status: 'ok', superseded: true };"),
    # a frozen list still offers "Load more".
    (STORE, "warnings: outcome.warnings, ...(archive && { more: false }) }); return;", "warnings: outcome.warnings }); return;"),
])
def test_long_documents_guards_are_mutation_proven(tmp_path, file, old, new):
    copy = tmp_path / "space-base"
    shutil.copytree(BASE, copy)
    target = copy / file
    source = target.read_text()
    assert source.count(old) == 1, old
    target.write_text(source.replace(old, new, 1))
    result = run(copy)
    assert result.returncode != 0 and ("AssertionError" in result.stderr or "Error" in result.stderr), result.stdout + result.stderr
