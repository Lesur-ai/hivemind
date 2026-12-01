"""Statistical Dashboard model (#698): pure data semantics, mutation-proven.

The runtime drives the real ``dashboard-model.js`` in a node:vm context against
real answers of the delivered read surface (tests/dashboard_698_payloads.py).
Each guard below is removed from a copy of the source and must be caught.
"""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODEL = ROOT / 'src/live_mem/static/js/admin/dashboard-model.js'
RUNTIME = ROOT / 'tests/js/dashboard_model_runtime.mjs'


def _run(path):
    return subprocess.run([shutil.which('node'), str(RUNTIME), str(path)], cwd=ROOT, capture_output=True, text=True)


def test_dashboard_model_runtime():
    result = _run(MODEL)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'dashboard model runtime: ok' in result.stdout


@pytest.mark.parametrize("old,new", [
    # Arguments: nothing unknown or hostile reaches the server.
    ("space: typeof value.space === 'string' && SPACE_ID_RE.test(value.space) ? value.space : '',\n            family: FAMILIES.includes", "space: typeof value.space === 'string' ? value.space : '',\n            family: FAMILIES.includes"),
    ("space: typeof value.space === 'string' && SPACE_ID_RE.test(value.space) ? value.space : '',\n            range,", "space: typeof value.space === 'string' ? value.space : '',\n            range,"),
    ("window: WINDOWS.includes(value.window) ? value.window : '7d',", "window: value.window,"),
    ("&& Date.parse(value.range.to) - Date.parse(value.range.from) <= MAX_RANGE_MS", "&& true"),
    ("&& Date.parse(value.range.from) < Date.parse(value.range.to)", "&& true"),
    ("const ordered = min !== null && max !== null && min > max;", "const ordered = false;"),
    ("limit: PAGE_SIZES.includes(value.limit) ? value.limit : 50,", "limit: value.limit,"),
    ("family: OP_FAMILIES.includes(value.family) ? value.family : '',", "family: text(value.family),"),
    ("if (t.range) { args.from_time = t.range.from; args.to_time = t.range.to; } else args.window = f.window;", "args.window = f.window; if (t.range) { args.from_time = t.range.from; args.to_time = t.range.to; }"),
    ("const space = t.space || f.space;", "const space = f.space || t.space;"),
    ("return normalizeTable(table).family !== '' || normalizeFilters(filters).family !== 'short';", "return normalizeFilters(filters).family !== 'short';"),
    ("return f.family ? wanted.filter(family => family === f.family) : wanted;", "return wanted;"),
    ("if (typeof cursor === 'string' && cursor) args.cursor = cursor;", "if (cursor) args.cursor = cursor;"),
    # #1458 Operations route query: bounded, whitelisted, reported.
    ("const QUERY_MAX = 1024;", "const QUERY_MAX = 4096;"),
    # #1459: neither an uncollected LONG family nor non-executed terminal
    # buckets may be silently promoted to complete executed statistics.
    ("const known = families.length > 0 && families.every(family => family?.collected === true && isCount(family.executed));", "const known = true;"),
    ("selectedOutcomes.length > 0 && selectedOutcomes.every(state => ['succeeded', 'partial', 'failed'].includes(state))", "true"),
    ("entry.notes_reported > entry.operations || entry.tokens_reported > entry.operations", "false"),
    ("const emptyDay = history.partial ? null : 0;", "const emptyDay = 0;"),
    ("summary.coverage?.pending_records !== 0 || summary.coverage?.dropped_records !== 0", "false"),
    ("const state = TERMINAL.includes(row.state) || ACTIVE.includes(row.state) ? row.state : '';", "const state = own(OUTCOME_LABELS, row.state) ? row.state : '';"),
    ("if (raw.length > QUERY_MAX) {", "if (raw.length >= QUERY_MAX) {"),
    ("if (raw.length > QUERY_MAX) { out.rejected.push('query'); return out; }", "if (raw.length > QUERY_MAX) { return out; }"),
    ("const raw = typeof search === 'string' ? search.replace(/^\\?/, '') : '';", "const raw = typeof search === 'string' ? search : '';"),
    ("            } catch (_) { rejected.add('other'); }", "            } catch (_) { }"),
    ("if (all.length > 1) { rejected.add(key); return null; }", "if (all.length > 1) return all[0];"),
    ("accept('space', v => SPACE_ID_RE.test(v))", "accept('space', v => true)"),
    ("accept('window', v => WINDOWS.includes(v))", "accept('window', v => true)"),
    ("accept('family', v => FAMILIES.includes(v))", "accept('family', v => true)"),
    ("accept('outcome', v => TERMINAL.includes(v) || v === 'active' || v === 'all_terminal' || v === 'executed')", "accept('outcome', v => true)"),
    ("accept('origin', v => ORIGINS.includes(v))", "accept('origin', v => true)"),
    ("PAGE_SIZES.includes(Number(v)));", "true);"),
    ("const ISO_UTC_RE = /^\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(?:\\.\\d{1,3})?Z$/;", "const ISO_UTC_RE = /^.*$/;"),
    ("const DURATION_RE = /^\\d{1,7}(?:\\.\\d{1,3})?$/;", "const DURATION_RE = /^.*$/;"),
    ("if ((from === null) !== (to === null)) { rejected.add(from === null ? 'from' : 'to'); }", "if ((from === null) !== (to === null)) { }"),
    ("if ((from === null) !== (to === null)) {", "if (false) {"),
    ("if (range) table.range = range; else { rejected.add('from'); rejected.add('to'); }", "table.range = range;"),
    ("{ rejected.add('min'); rejected.add('max'); }", "{ }"),
    ("if (pairs.some(pair => !QUERY_KEYS.includes(pair[0]))) rejected.add('other');", ""),
    ("out.rejected = [...rejected].sort();", "out.rejected = [...rejected];"),
    ("if (f.window !== d.window) add('window', f.window);", "add('window', f.window);"),
    ("if (t.limit !== dt.limit) add('limit', String(t.limit));", "add('limit', String(t.limit));"),
    ("params.push(`${key}=${encodeURIComponent(v)}`)", "params.push(`${key}=${v}`)"),
    ("const space = t.space || f.space, family = t.family || f.family;", "const space = f.space || t.space, family = f.family || t.family;"),
    ("String(Math.floor(Math.min(v, 9999999) * 1000) / 1000)", "String(Math.floor(v * 1000) / 1000)"),
    ("String(Math.floor(Math.min(v, 9999999) * 1000) / 1000)", "String(Number(Math.min(v, 9999999).toFixed(3)))"),
    # #2118: a hand-off opens the Activity of exactly one valid space, or nothing.
    ("const space = SPACE_ID_RE.test(p.space || '') ? p.space : f.space;", "const space = f.space || p.space;"),
    ("const space = SPACE_ID_RE.test(p.space || '') ? p.space : f.space;", "const space = p.space || f.space;"),
    ("        if (!space) return null;\n", ""),
    ("const family = Object.hasOwn(ACTIVITY_FAMILIES, p.family || '') ? p.family : f.family;", "const family = f.family || p.family;"),
    ("long_document: 'source=documents&family=indexing', long_archive: 'family=capture',\n    });\n    function activityHandoff", "long_document: 'family=indexing', long_archive: 'family=capture',\n    });\n    function activityHandoff"),
    # Response classification.
    ("default: return { kind: 'invalid', message: 'The server answer is not readable.' };", "default: return null;"),
    ("&& window.buckets.length >= 1 && window.buckets.length <= 31", "&& window.buckets.length >= 1"),
    ("&& window.buckets.every(value => Number.isFinite(Date.parse(value)))", "&& true"),
    ("const next = typeof response.next_cursor === 'string' && response.next_cursor ? response.next_cursor : null;", "const next = response.next_cursor;"),
    ("if (envelope) return { ...envelope, cursorRefused: envelope.code === 'cursor_invalid' };", "if (envelope) return { ...envelope, cursorRefused: false };"),
    ("response.rows.filter(isObj).map(operationRow)", "response.rows.map(operationRow)"),
    # A section the server could not build is null and named in errors[]; nothing else may be null.
    ("|| !sectionPresent(response, 'kpis') || !sectionPresent(response, 'series')", "|| !isObj(response.kpis) || !isObj(response.series)"),
    ("return response[name] === null && Array.isArray(response.errors)\n            && response.errors.some(item => isObj(item) && item.section === name);", "return response[name] === null;"),
    ("&& response.errors.some(item => isObj(item) && item.section === name);", "&& response.errors.length > 0;"),
    ("const kpis = isObj(summary.kpis) ? summary.kpis : {};", "const kpis = summary.kpis;"),
    # Missing is not zero.
    ("return isNum(value) ? Math.round(value).toLocaleString('en-US') : DASH;", "return Math.round(Number(value || 0)).toLocaleString('en-US');"),
    ("const sign = value < 0 ? MINUS : '';", "const sign = '';"),
    ("if (ratio > 0 && ratio < 0.01) return 'under 1%';", ""),
    ("return `${Math.min(99, Math.round(ratio * 100))}%`;", "return `${Math.round(ratio * 100)}%`;"),
    ("        if (typeof value !== 'string' || !value) return DASH;\n        const date = new Date(value);\n        if (!Number.isFinite(date.getTime())) return DASH;\n        const zone", "        const date = new Date(value);\n        if (!Number.isFinite(date.getTime())) return DASH;\n        const zone"),
    ("const known = entry.value !== null && entry.value !== undefined;", "const known = !!entry.value;"),
    ("if (own(tile, 'reason') && !isNum(tile.value)) {", "if (false) {"),
    ("if (!present.length || present.some(value => value === null)) return null;", "if (!present.length) return null;"),
    ("if (!isNum(tile.previous) || !isNum(tile.value)) {", "if (false) {"),
    ("if (kind === 'ratio') {", "if (false) {"),
    ("const percent = tile.previous > 0 ?", "const percent = true ?"),
    ("if (!own(tile, 'previous')) return null;", "if (false) return null;"),
    ("if (!isNum(tile.value)) out.reason = 'No executed operation in this period';", ""),
    # Coverage.
    ("        if (!complete) {\n            notes.push(started", "        if (false) {\n            notes.push(started"),
    ("label: own(GAP_CAUSES, gap.cause) ? GAP_CAUSES[gap.cause] : 'Collection gap',", "label: GAP_CAUSES[gap.cause] || 'Collection gap',"),
    ("space: typeof gap.space_id === 'string' && SPACE_ID_RE.test(gap.space_id) ? gap.space_id : '',", "space: text(gap.space_id),"),
    ("if (own(CODE_LABELS, code)) return CODE_LABELS[code];", "if (CODE_LABELS[code]) return CODE_LABELS[code];"),
    # Ranges and rows.
    ("if (!Number.isInteger(index) || index < 0 || index >= buckets.length) return null;", ""),
    ("const max = isNum(next) ? next - 1e-9 : null;", "const max = isNum(next) ? next : null;"),
    ("const family = FAMILIES.includes(row.family) && row.family !== 'short' ? row.family : '';", "const family = FAMILIES.includes(row.family) ? row.family : '';"),
    ("const space = typeof row.space_id === 'string' && SPACE_ID_RE.test(row.space_id) ? row.space_id : '';", "const space = text(row.space_id);"),
    ("filter(key => isNum(measures[key]) && own(MEASURE_LABELS, key))", "filter(key => isNum(measures[key]))"),
    ("const when = state && ACTIVE.includes(state) ? (row.started_at || row.queued_at) : (row.finished_at || row.started_at || row.queued_at);", "const when = row.finished_at || row.started_at || row.queued_at;"),
    ("if (typeof space === 'string' && SPACE_ID_RE.test(space) && Array.isArray(cells) && cells.length === width && cells.every(isCount)) {", "if (typeof space === 'string' && Array.isArray(cells)) {"),
    ("return Math.min(4, Math.ceil((count / max) * 4));", "return Math.min(4, Math.floor((count / max) * 4));"),
    ("const counts = h && Array.isArray(h.counts) && h.counts.length === DURATION_EDGES_S.length && h.counts.every(isCount) ? h.counts : null;", "const counts = h && Array.isArray(h.counts) ? h.counts : null;"),
    ("const values = Array.isArray(raw) && raw.length === summary.window.buckets.length && raw.every(isCount) ? raw : null;", "const values = Array.isArray(raw) ? raw : null;"),
    (".filter(row => isObj(row) && typeof row.space_id === 'string' && SPACE_ID_RE.test(row.space_id) && isCount(row.value))", ".filter(row => isObj(row) && isCount(row.value))"),
])
def test_dashboard_model_guards_are_mutation_proven(tmp_path, old, new):
    source = MODEL.read_text()
    assert source.count(old) == 1, old
    mutant = tmp_path / MODEL.name
    mutant.write_text(source.replace(old, new))
    result = _run(mutant)
    assert result.returncode != 0, 'Model mutation survived: ' + old
    assert 'AssertionError' in result.stderr, result.stdout + result.stderr
