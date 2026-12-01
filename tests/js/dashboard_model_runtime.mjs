import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import path from 'node:path';

const modelPath = process.argv[2];
const root = process.cwd();
const PAYLOADS = JSON.parse(fs.readFileSync(path.join(root, 'tests/e2e/fixtures/dashboard-698-payloads.json'), 'utf8'));
const clone = value => JSON.parse(JSON.stringify(value));
const ctx = { console };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(modelPath, 'utf8'), ctx);
const M = ctx.PortalDashboardModel;
const UTC = { timeZone: 'UTC' };
const j = value => JSON.parse(JSON.stringify(value)); // values built inside the vm realm compare by structure only
const same = (actual, expected, message) => assert.deepStrictEqual(j(actual), j(expected), message);

// ═══════════════ Closed sets ═══════════════
assert.ok(Object.isFrozen(M));
same(j(M.WINDOWS), ['24h', '7d', '30d']);
same(j(M.FAMILIES), ['short', 'consolidation', 'compaction', 'long_document', 'long_archive']);
same(j(M.OP_FAMILIES), ['consolidation', 'compaction', 'long_document', 'long_archive'], 'SHORT admissions are not operations');
same(j(M.ACTIVE), ['queued', 'running', 'blocked']);
same(j(M.DURATION_EDGES_S), [0, 30, 60, 120, 300, 600, 900, 1800, 3600], 'the contract histogram edges');

// ═══════════════ Filters: unknown values never reach the server ═══════════════
same(j(M.normalizeFilters(undefined)), j(M.defaultFilters()));
same(j(M.normalizeFilters({ window: '1y', space: 'x', family: 'bogus', outcome: 'nope', rankBy: 'cost' })), { window: '7d', space: 'x', family: '', outcome: '', rankBy: 'operations' });
for (const hostile of ['../etc', 'a b', '<img src=x>', '-leading', 'x'.repeat(65), '', 5, null, { toString: () => 'ok' }]) {
    assert.equal(M.normalizeFilters({ space: hostile }).space, '', `space ${String(hostile).slice(0, 20)} is refused`);
}
assert.equal(M.normalizeFilters({ space: 'a'.repeat(64) }).space.length, 64);
assert.equal(M.normalizeFilters({ outcome: 'active' }).outcome, 'active');
assert.equal(M.isDefaultFilters({}), true);
assert.equal(M.isDefaultFilters({ window: '24h' }), false);
same(j(M.summaryArgs({})), { window: '7d', space_ids: '', families: '', outcomes: '', rank_by: 'operations', compare: true });
same(j(M.summaryArgs({ window: '30d', space: 'billing-api', family: 'compaction', outcome: 'active', rankBy: 'notes_received' })),
    { window: '30d', space_ids: 'billing-api', families: 'compaction', outcomes: 'blocked,queued,running', rank_by: 'notes_received', compare: true });

// ═══════════════ Table: overrides, ranges and durations are validated ═══════════════
const range = { from: '2026-10-12T10:00:00.000Z', to: '2026-10-12T11:00:00.000Z', label: 'x' };
same(j(M.normalizeTable({ range }).range), range);
for (const bad of [{ from: range.to, to: range.from }, { from: range.from, to: range.from }, { from: 'x', to: range.to },
    { from: '2026-09-01T00:00:00Z', to: '2026-10-12T00:00:00Z' }, null, 'range']) {
    assert.equal(M.normalizeTable({ range: bad }).range, null, 'reversed, empty, unparsable or over 31 days is refused');
}
assert.equal(M.normalizeTable({ range: { from: '2026-09-11T00:00:00Z', to: '2026-10-12T00:00:00Z' } }).range.label, '', 'exactly 31 days is allowed');
same(j(M.normalizeTable({ minDuration: 10, maxDuration: 5 })), { ...j(M.defaultTable()) }, 'min above max drops both');
assert.equal(M.normalizeTable({ minDuration: -1 }).minDuration, null);
assert.equal(M.normalizeTable({ limit: 7 }).limit, 50);
assert.equal(M.normalizeTable({ limit: 100 }).limit, 100);
assert.equal(M.normalizeTable({ origin: 'robot' }).origin, '');
assert.equal(M.normalizeTable({ family: 'short' }).family, '', 'the table has no SHORT family');
assert.equal(M.normalizeTable({ family: 'compaction', space: '../x' }).space, '');

// ═══════════════ Operations arguments ═══════════════
same(j(M.operationsArgs({}, {})), { limit: 50, window: '7d' });
{
    const args = j(M.operationsArgs({ window: '24h', space: 'a', family: 'consolidation', outcome: 'failed' },
        { range, origin: 'manual', minDuration: 30, maxDuration: 59.9, limit: 25 }, 'cursor-1'));
    same(args, { limit: 25, from_time: range.from, to_time: range.to, space_ids: 'a', families: 'consolidation', outcomes: 'failed', origin: 'manual',
        min_duration_s: 30, max_duration_s: 59.9, cursor: 'cursor-1' });
    assert.equal('window' in args, false, 'window and from/to are exclusive on the server');
}
assert.equal(M.operationsArgs({ space: 'a', family: 'consolidation' }, { space: 'b', family: 'compaction' }).space_ids, 'b', 'the table override wins');
assert.equal(M.operationsArgs({ space: 'a', family: 'consolidation' }, { space: 'b', family: 'compaction' }).families, 'compaction');
assert.equal('cursor' in M.operationsArgs({}, {}, ''), false);
assert.equal('cursor' in M.operationsArgs({}, {}, 42), false);
assert.equal(M.operationsApplicable({ family: 'short' }, {}), false);
assert.equal(M.operationsApplicable({ family: 'short' }, { family: 'compaction' }), true, 'an override lifts the SHORT limit');
assert.equal(M.operationsApplicable({ family: 'consolidation' }, {}), true);
same(j(M.activeWorkArgs({})), { window: '24h', families: 'consolidation,compaction', outcomes: 'blocked,queued,running', limit: 100 });
same(j(M.activeWorkFamilies({ family: 'compaction' })), ['compaction']);
same(j(M.activeWorkFamilies({ family: 'long_document' })), []);
assert.equal(M.activeWorkArgs({ space: 'a' }).space_ids, 'a');

// ═══════════════ Response classification ═══════════════
assert.equal(M.classifySummary(clone(PAYLOADS.summary_admin_7d)).kind, 'ok');
{
    const partial = clone(PAYLOADS.summary_admin_7d); partial.status = 'partial';
    assert.equal(M.classifySummary(partial).kind, 'partial');
}
assert.equal(M.classifySummary({ status: 'disabled' }).kind, 'disabled');
assert.match(M.classifySummary({ status: 'unavailable', reason: 'index_warming' }).message, /warming up/);
assert.match(M.classifySummary({ status: 'unavailable', reason: 'surprise' }).message, /unavailable/);
assert.equal(M.classifySummary({ status: 'error', code: 'invalid_argument', message: 'x'.repeat(900) }).message.length, 400, 'server text is bounded');
for (const status of ['truncated', 'rate_limited', 'read_only']) assert.equal(M.classifySummary({ status, message: 'm' }).kind, 'error');
{
    const weird = clone(PAYLOADS.summary_admin_7d); weird.status = 'weird';
    assert.equal(M.classifySummary(weird).kind, 'invalid', 'an unknown status is never read as data, whatever the shape');
    assert.equal(M.classifyPage({ status: 'weird', rows: [], scope: {}, coverage: {} }).kind, 'invalid');
}
for (const bad of [null, undefined, 'ok', [], { status: 'weird' }, { status: 'ok' }, { status: 'ok', window: { buckets: [] }, coverage: {}, scope: {}, kpis: {}, series: {} }]) {
    assert.equal(M.classifySummary(bad).kind, 'invalid', `shape ${JSON.stringify(bad)}`);
}
{
    const badBucket = clone(PAYLOADS.summary_admin_7d); badBucket.window.buckets[2] = 'not a date';
    assert.equal(M.classifySummary(badBucket).kind, 'invalid');
    const tooMany = clone(PAYLOADS.summary_admin_7d); tooMany.window.buckets = Array(40).fill(PAYLOADS.summary_admin_7d.window.buckets[0]);
    assert.equal(M.classifySummary(tooMany).kind, 'invalid', 'more buckets than the contract allows');
    const noKpis = clone(PAYLOADS.summary_admin_7d); delete noKpis.kpis;
    assert.equal(M.classifySummary(noKpis).kind, 'invalid');
}
// A section the server could not build is null and named in errors[]: the other sections are still read; a null nobody explains is not.
for (const section of ['kpis', 'series']) {
    const failed = clone(PAYLOADS.summary_admin_7d); failed[section] = null; failed.status = 'partial';
    failed.errors = [{ section, code: 'section_failed' }];
    const classified = M.classifySummary(failed);
    assert.equal(classified.kind, 'partial', `${section} failed server-side`);
    assert.equal(classified.data.ranking.rows.length > 0, true, 'healthy sections stay in the answer');
    const silent = clone(failed); silent.errors = [];
    assert.equal(M.classifySummary(silent).kind, 'invalid', `a null ${section} without an error entry is a contract violation`);
    const other = clone(failed); other.errors = [{ section: 'ranking', code: 'section_failed' }];
    assert.equal(M.classifySummary(other).kind, 'invalid', `an error naming another section does not explain a null ${section}`);
    const noList = clone(failed); delete noList.errors;
    assert.equal(M.classifySummary(noList).kind, 'invalid');
}
{
    const failed = clone(PAYLOADS.summary_admin_7d); failed.series = null; failed.status = 'partial'; failed.errors = [{ section: 'series', code: 'section_failed' }];
    let tiles;
    assert.doesNotThrow(() => { tiles = M.kpiTiles(M.classifySummary(failed).data); });
    assert.equal(tiles.length, 6);
    assert.ok(tiles.every(tile => tile.series === null), 'no trend without a series');
    assert.equal(tiles.find(tile => tile.key === 'notes_received').display, M.fmtCount(PAYLOADS.summary_admin_7d.kpis.notes_received.value), 'the figures stay');
    const noKpis = clone(PAYLOADS.summary_admin_7d); noKpis.kpis = null; noKpis.status = 'partial'; noKpis.errors = [{ section: 'kpis', code: 'section_failed' }];
    let blank;
    assert.doesNotThrow(() => { blank = M.kpiTiles(M.classifySummary(noKpis).data); });
    assert.ok(blank.every(tile => tile.display === '—' && tile.reason === 'Not reported'), 'a failed KPI section shows no figure');
}
{
    const page = M.classifyPage(clone(PAYLOADS.operations_admin_7d_page1));
    assert.equal(page.kind, 'ok'); assert.equal(page.rows.length, 25); assert.equal(page.next, 'cursor-admin-7d-page-2');
    assert.equal(M.classifyPage(clone(PAYLOADS.operations_admin_7d_page2)).next, 'cursor-admin-7d-page-3');
    const last = clone(PAYLOADS.operations_admin_7d_page1); last.next_cursor = null;
    assert.equal(M.classifyPage(last).next, null);
    last.next_cursor = ''; assert.equal(M.classifyPage(last).next, null, 'an empty cursor ends pagination');
    const refused = M.classifyPage({ status: 'error', code: 'cursor_invalid', message: 'no longer applies' });
    assert.equal(refused.cursorRefused, true);
    assert.equal(M.classifyPage({ status: 'error', code: 'invalid_argument' }).cursorRefused, false);
    assert.equal(M.classifyPage({ status: 'ok', rows: 'x', scope: {}, coverage: {} }).kind, 'invalid');
    const junk = clone(PAYLOADS.operations_admin_7d_page1); junk.rows = [null, 3, 'x', ...junk.rows.slice(0, 2)];
    assert.doesNotThrow(() => M.classifyPage(junk), 'a malformed row never throws into the view');
    assert.equal(M.classifyPage(junk).rows.length, 2, 'non-object rows are dropped');
}

// ═══════════════ Formatters: a missing value is a dash, zero is observed zero ═══════════════
for (const missing of [null, undefined, NaN, Infinity, 'x']) {
    assert.equal(M.fmtCount(missing), '—'); assert.equal(M.fmtBytes(missing), '—'); assert.equal(M.fmtDuration(missing), '—');
    assert.equal(M.fmtPercent(missing), '—'); assert.equal(M.fmtDecimal(missing), '—'); assert.equal(M.fmtSigned(missing), '—');
    assert.equal(M.fmtDurationShort(missing), '—'); assert.equal(M.fmtCoverage(missing), '—');
}
assert.equal(M.fmtCount(0), '0'); assert.equal(M.fmtBytes(0), '0 B'); assert.equal(M.fmtDuration(0), '0 s'); assert.equal(M.fmtPercent(0), '0%');
assert.equal(M.fmtCount(1234567), '1,234,567');
assert.equal(M.fmtBytes(1023), '1023 B'); assert.equal(M.fmtBytes(1536), '1.5 KB'); assert.equal(M.fmtBytes(5 * 1048576), '5.0 MB'); assert.equal(M.fmtBytes(-40), '−40 B', 'an increase stays a negative gain');
assert.equal(M.fmtBytes(3 * 1073741824), '3.0 GB');
assert.equal(M.fmtDuration(4.46), '4.5 s'); assert.equal(M.fmtDuration(9.96), '10 s'); assert.equal(M.fmtDuration(59.4), '59 s');
assert.equal(M.fmtDuration(95), '1 min 35 s'); assert.equal(M.fmtDuration(3725), '1 h 02 min'); assert.equal(M.fmtDuration(-1), '—');
assert.equal(M.fmtDurationShort(30), '30s'); assert.equal(M.fmtDurationShort(120), '2m'); assert.equal(M.fmtDurationShort(3600), '1h');
assert.equal(M.fmtPercent(0.8333), '83.3%'); assert.equal(M.fmtPercent(1), '100%'); assert.equal(M.fmtPercent(-0.05), '−5%');
assert.equal(M.fmtSigned(5), '+5'); assert.equal(M.fmtSigned(-5), '−5'); assert.equal(M.fmtSigned(0), '0'); assert.equal(M.fmtSigned(-2048, M.fmtBytes), '−2.0 KB');
assert.equal(M.fmtCoverage(0.003), 'under 1%', 'a small covered share is never rounded to none');
assert.equal(M.fmtCoverage(0.999), '99%', 'an incomplete period is never rounded up to complete');
assert.equal(M.fmtCoverage(1), '100%'); assert.equal(M.fmtCoverage(0), '0%'); assert.equal(M.fmtCoverage(1.5), '—');
assert.equal(M.fmtMeasure({ sum: null, reported: 0, of: 3 }), '—', 'no reporter is not zero');
assert.equal(M.fmtMeasure({ sum: 0, reported: 3, of: 3 }), '0');
assert.equal(M.measureCoverage({ sum: 4, reported: 2, of: 3 }), '2 of 3 reported');
assert.equal(M.measureCoverage({ sum: 4, reported: 3, of: 3 }), '');
assert.equal(M.fmtRatioParts(5, 6), '5 of 6'); assert.equal(M.fmtRatioParts(null, 6), '');
assert.equal(M.codeLabel('submission_refused'), 'Submission refused'); assert.equal(M.codeLabel('some_new_code'), 'Some new code'); assert.equal(M.codeLabel(''), ''); assert.equal(M.codeLabel(null), '');
assert.equal(M.codeLabel('__proto__'), 'Proto', 'unknown codes never resolve through the prototype chain');
assert.equal(M.fmtInstant('2026-10-12T10:05:01Z', UTC), '2026-10-12 10:05 UTC+00:00');
assert.equal(M.fmtInstant('2026-10-12T10:05:01Z', { timeZone: 'Asia/Kolkata' }), '2026-10-12 15:35 UTC+05:30');
assert.equal(M.fmtInstant('not a date', UTC), '—'); assert.equal(M.fmtInstant(null, UTC), '—');
assert.equal(M.bucketLabel('2026-10-12T00:00:00Z', 'day'), '12 Oct');
assert.equal(M.bucketLabel('2026-10-12T00:00:00Z', 'day', { long: true }), 'Mon, 12 Oct 2026 (UTC day)');
assert.equal(M.bucketLabel('2026-10-12T00:00:00Z', 'hour', UTC), '00:00');
assert.equal(M.bucketLabel('2026-10-12T00:00:00Z', 'hour', { timeZone: 'Asia/Kolkata' }), '05:30', 'hourly buckets follow the browser zone');
assert.equal(M.bucketLabel('x', 'day'), '—');

// ═══════════════ KPI tiles ═══════════════
{
    const summary = M.classifySummary(clone(PAYLOADS.summary_admin_7d)).data;
    const tiles = M.kpiTiles(summary);
    same(tiles.map(tile => tile.key), ['notes_received', 'consolidations_executed', 'notes_per_consolidation', 'compactions_executed', 'long_ingestions', 'success_rate']);
    const by = key => tiles.find(tile => tile.key === key);
    assert.equal(by('notes_received').display, '983');
    assert.equal(by('notes_received').detail, '4,885 processed');
    assert.equal(by('notes_received').previous.display, '887');
    assert.equal(by('notes_received').previous.direction, 'up');
    assert.equal(by('notes_received').previous.delta, '+96 (+10.8%)');
    assert.equal(by('success_rate').display, '88.5%');
    assert.match(by('success_rate').detail, /^230 of 260 executed · 10 failed$/);
    assert.equal(by('success_rate').previous.delta, '+1.4 pts', 'a share is compared in points');
    assert.equal(by('notes_per_consolidation').display, '32.8');
    assert.match(by('notes_per_consolidation').detail, /notes over 149 consolidations$/);
    assert.equal(by('notes_per_consolidation').previous.delta, '−0.3 (−0.8%)', 'a decimal metric keeps one decimal');
    assert.equal(by('notes_received').series.length, 7);
    assert.equal(by('long_ingestions').series.length, 7);
    assert.equal(by('success_rate').series, null);
    assert.ok(tiles.every(tile => tile.display !== 'NaN' && !tile.display.includes('undefined')));
}
{
    // Comparison only when the server returned one; a reason otherwise; a zero base has no percentage.
    const summary = clone(PAYLOADS.summary_admin_7d);
    summary.kpis.notes_received.previous = null; summary.kpis.notes_received.previous_reason = 'collection_too_recent';
    summary.kpis.consolidations_executed.previous = null; summary.kpis.consolidations_executed.previous_reason = 'insufficient_coverage';
    summary.kpis.compactions_executed.previous = null; summary.kpis.compactions_executed.previous_reason = 'compare_disabled';
    summary.kpis.long_ingestions.previous = 0;
    delete summary.kpis.success_rate.previous;
    const tiles = M.kpiTiles(summary); const by = key => tiles.find(tile => tile.key === key);
    assert.equal(by('notes_received').previous.display, null);
    assert.match(by('notes_received').previous.note, /collection started too recently/);
    assert.match(by('consolidations_executed').previous.note, /coverage is too low/);
    assert.match(by('compactions_executed').previous.note, /Comparison is off/);
    assert.equal(by('long_ingestions').previous.delta, '+33', 'no percentage over a zero base');
    assert.equal(by('success_rate').previous, null, 'a tile without a previous key draws no comparison');
}
{
    // Filtered out and uncollected tiles are blank with a reason, never zero; an uncollected series is withdrawn.
    const summary = clone(PAYLOADS.summary_admin_7d);
    summary.kpis.compactions_executed = { value: null, unit: 'operations', reason: 'filtered_out' };
    summary.kpis.notes_received = { value: null, unit: 'notes', reason: 'not_collected' };
    summary.series.long_archive = null;
    summary.kpis.success_rate = { value: null, unit: 'ratio', numerator: 0, denominator: 0, failures: 0, families: [], previous: null, previous_reason: 'insufficient_coverage' };
    const tiles = M.kpiTiles(summary); const by = key => tiles.find(tile => tile.key === key);
    assert.equal(by('compactions_executed').display, '—'); assert.equal(by('compactions_executed').reason, 'Filtered out');
    assert.equal(by('notes_received').display, '—'); assert.equal(by('notes_received').reason, 'Not collected');
    assert.equal(by('long_ingestions').series, null, 'a family missing from the series withdraws the combined series');
    assert.equal(by('success_rate').display, '—'); assert.match(by('success_rate').reason, /No executed operation/);
    assert.equal(by('success_rate').value, null);
    summary.kpis = {};
    assert.ok(M.kpiTiles(summary).every(tile => tile.display === '—' && tile.reason === 'Not reported'));
}

// ═══════════════ Coverage ═══════════════
{
    const complete = M.classifySummary(clone(PAYLOADS.summary_admin_24h)).data;
    const full = M.coverageView(complete, UTC);
    assert.equal(full.complete, true);
    same(j(full.notes.filter(note => !/pending history export|dropped/.test(note))), [], 'a complete period has no coverage note');
    const gappy = M.classifySummary(clone(PAYLOADS.summary_admin_7d)).data;
    const view = M.coverageView(gappy, UTC);
    assert.equal(view.complete, false);
    assert.match(view.notes[0], /^Collected since 2026-08-20 00:00 UTC\+00:00$/);
    assert.match(view.notes[1], /^98% of the period covered$/);
    assert.ok(view.notes.includes('1 collection gap'));
    assert.equal(view.gaps[0].label, 'Server was down');
    assert.equal(view.gaps[0].space, '');
    const odd = clone(gappy);
    odd.coverage = { ratio: 0.5, complete: false, collection_started_at: null, gaps: [{ from: 'a', to: 'b', cause: '__proto__', space_id: '<x>' }, null, 7],
        gap_count: 3, history_unverified: ['a', 'b'], history_unverified_count: 2, dropped_records: 4, pending_records: 1, families: { short: { collected: true, complete: true, ratio: 1 } } };
    const strange = M.coverageView(odd, UTC);
    assert.ok(strange.notes.includes('Collection has not started'));
    assert.ok(strange.notes.includes('2 spaces without verified history'));
    assert.ok(strange.notes.includes('4 records dropped')); assert.ok(strange.notes.includes('1 record pending history export'));
    assert.equal(strange.gaps.length, 1, 'non-object gaps are dropped');
    assert.equal(strange.gaps[0].label, 'Collection gap', 'an unknown cause never resolves through the prototype chain');
    assert.equal(strange.gaps[0].space, '', 'a hostile space id is dropped');
    same(j(strange.families.compaction), { collected: false, complete: false, ratio: null }, 'a family the server did not describe is not collected');
}

// ═══════════════ Timeline, drill-down ranges ═══════════════
{
    const summary = M.classifySummary(clone(PAYLOADS.summary_admin_7d)).data;
    const series = M.timelineSeries(summary, ['compaction']);
    same(series.map(item => item.family), M.FAMILIES.slice());
    assert.equal(series.find(item => item.family === 'compaction').visible, false);
    assert.equal(series.find(item => item.family === 'short').values.length, 7);
    const uncollected = clone(summary); uncollected.series.compaction = null; uncollected.series.long_archive = [1, 2];
    const odd = M.timelineSeries(uncollected, []);
    assert.equal(odd.find(item => item.family === 'compaction').values, null, 'uncollected stays null, not a row of zeros');
    assert.equal(odd.find(item => item.family === 'long_archive').values, null, 'a series of the wrong length is refused');
    delete uncollected.series.short;
    assert.ok(!M.timelineSeries(uncollected, []).some(item => item.family === 'short'), 'a filtered-out family has no series');
    const range = M.bucketRange(summary, 3, UTC);
    assert.equal(range.from, '2026-10-09T00:00:00.000Z'); assert.equal(range.to, '2026-10-10T00:00:00.000Z');
    assert.match(range.label, /UTC day/);
    const hourly = M.classifySummary(clone(PAYLOADS.summary_admin_24h)).data;
    const hour = M.bucketRange(hourly, 23, UTC);
    assert.equal(Date.parse(hour.to) - Date.parse(hour.from), 3600 * 1000);
    for (const bad of [-1, 7, 1.5, '3', null, undefined, NaN]) {
        assert.doesNotThrow(() => M.bucketRange(summary, bad, UTC), `index ${String(bad)} never throws`);
        assert.equal(M.bucketRange(summary, bad, UTC), null);
    }
    assert.ok(Date.parse(range.to) - Date.parse(range.from) <= 31 * 24 * 3600 * 1000);
    same(j(M.normalizeTable({ range }).range), { from: range.from, to: range.to, label: range.label }, 'every produced range is accepted by the table');
}
{
    same(j(M.durationBinRange(null, 0)), { min: 0, max: 30 - 1e-9, label: 'Under 30 s' });
    const third = M.durationBinRange(null, 3);
    assert.equal(third.min, 120); assert.ok(third.max < 300 && third.max > 299.99);
    const last = M.durationBinRange(null, 8);
    assert.equal(last.min, 3600); assert.equal(last.max, null); assert.equal(last.label, '1 h 00 min or more');
    for (const bad of [-1, 9, 0.5, '2', null]) assert.equal(M.durationBinRange(null, bad), null);
    assert.equal(M.durationBinLabel(null, 1), '30 s to 1 min 00 s');
}

// ═══════════════ Operation rows ═══════════════
{
    const page = M.classifyPage(clone(PAYLOADS.operations_admin_7d_page1));
    const failed = page.rows.find(row => row.state === 'failed');
    assert.ok(failed); assert.equal(failed.severity, 'error'); assert.equal(failed.active, false);
    assert.equal(failed.when, failed.finishedAt, 'a terminal operation is dated at its end');
    const active = M.classifyPage(clone(PAYLOADS.operations_active)).rows;
    assert.equal(active.length, 6);
    assert.ok(active.every(row => row.active && row.severity === 'active'));
    const running = active.find(row => row.state === 'running' && row.family === 'consolidation');
    assert.equal(running.when, running.startedAt, 'an active operation is dated at its start');
    const base = clone(PAYLOADS.operations_admin_7d_page1.rows[0]);
    const corrupt = M.classifyPage({ status: 'ok', scope: {}, coverage: {}, rows: [{ ...base, state: 'running', started_at: '2026-10-12T09:00:00Z', finished_at: '2026-10-12T09:30:00Z' }] }).rows[0];
    assert.equal(corrupt.when, '2026-10-12T09:00:00Z', 'an active operation is dated at its start even if an end time is present');
    const unknown = M.classifyPage({ status: 'ok', scope: {}, coverage: {}, rows: [{ ...base, state: 'unknown', started_at: '2026-10-12T09:00:00Z', finished_at: null, queued_at: '2026-10-12T08:59:00Z' }] }).rows[0];
    assert.equal(unknown.when, '2026-10-12T09:00:00Z');
    const row = M.classifyPage({ status: 'ok', scope: {}, coverage: {}, rows: [{ ...base, family: 'consolidation', space_id: '<b>x</b>', state: 'weird', origin: 'robot', op_id: '<i>', measures: { notes_processed: 3, notes_total: 8, evil: 1, bytes: 'x' } }] }).rows[0];
    assert.equal(row.space, '', 'a hostile space id is dropped'); assert.equal(row.state, ''); assert.equal(row.stateLabel, 'Unknown state'); assert.equal(row.origin, '');
    const sentinel = M.classifyPage({ status: 'ok', scope: {}, coverage: {}, rows: [{ ...base, state: 'all_terminal' }] }).rows[0];
    assert.equal(sentinel.stateLabel, 'Unknown state', 'a filter sentinel is not an operation state');
    assert.equal(row.op, '<i>', 'the id is data, escaped by the renderer');
    same(j(row.measures.map(item => item.key)), ['notes_processed', 'notes_total'], 'only known numeric measures are drawn');
    assert.equal(row.volume, '3 of 8 notes');
    const short = M.classifyPage({ status: 'ok', scope: {}, coverage: {}, rows: [{ ...base, family: 'short' }] }).rows[0];
    assert.equal(short.family, '', 'SHORT is not an operation family');
    const volumes = (family, measures) => M.classifyPage({ status: 'ok', scope: {}, coverage: {}, rows: [{ ...base, family, measures }] }).rows[0].volume;
    assert.equal(volumes('consolidation', {}), '—');
    assert.equal(volumes('consolidation', { notes_total: 5 }), '5 notes selected');
    assert.equal(volumes('compaction', { compacted_bytes_before: 2048, compacted_bytes_after: 1024 }), '2.0 KB → 1.0 KB');
    assert.equal(volumes('compaction', { compacted_bytes_before: 100, compacted_bytes_after: 140 }), '100 B → 140 B', 'an increase is shown as it is');
    assert.equal(volumes('compaction', { files_compacted: 1 }), '1 file');
    assert.equal(volumes('long_document', { documents_submitted: 2, bytes_submitted: 4096 }), '2 documents · 4.0 KB');
    assert.equal(volumes('long_archive', { documents: 1 }), '1 document');
    assert.equal(volumes('long_archive', null), '—');
}

// ═══════════════ Ranking, matrix, distributions, backlog ═══════════════
{
    const summary = M.classifySummary(clone(PAYLOADS.summary_admin_7d)).data;
    const ranking = M.rankingRows(summary);
    assert.equal(ranking.rankBy, 'operations'); assert.equal(ranking.rows[0].space, 'billing-api'); assert.equal(ranking.rows[0].value, 62);
    const odd = clone(summary);
    odd.ranking = { rank_by: 'cost', rows: [{ space_id: '<x>', value: 1 }, { space_id: 'ok', value: -1 }, { space_id: 'fine', value: 3 }, null], others: { spaces: 'x', value: 1 } };
    const cleaned = M.rankingRows(odd);
    same(j(cleaned.rows.map(item => item.space)), ['fine']); assert.equal(cleaned.others, null); assert.equal(cleaned.rankBy, 'operations');
    odd.ranking = null; assert.equal(M.rankingRows(odd), null);

    const map = M.heatmapView(summary);
    assert.equal(map.rows.length, 12); assert.equal(map.max, 17); assert.equal(map.omitted, 0);
    const bad = clone(summary);
    bad.heatmap = { spaces: ['a', '<x>', 'c'], cells: [[1, 2, 3, 4, 5, 6, 7], [1, 2, 3, 4, 5, 6, 7], [1, 2]], omitted: 2 };
    const kept = M.heatmapView(bad);
    same(j(kept.rows.map(r => r.space)), ['a'], 'a hostile space or a row of the wrong width is dropped');
    bad.heatmap = null; assert.equal(M.heatmapView(bad), null);
    same([0, 1, 5, 9, 17].map(count => M.heatLevel(count, 17)), [0, 1, 2, 3, 4]);
    assert.equal(M.heatLevel(1, 1000), 1, 'any activity is at least level one');
    assert.equal(M.heatLevel(0, 0), 0); assert.equal(M.heatLevel(-1, 5), 0); assert.equal(M.heatLevel(2.5, 5), 0);

    const dist = M.distributionView(summary, 'consolidation');
    assert.equal(dist.collected, true); assert.equal(dist.counts.length, 9); assert.equal(dist.execution.n, 165);
    assert.equal(M.distributionView({ distributions: { compaction: null } }, 'compaction').collected, false);
    assert.equal(M.distributionView({ distributions: {} }, 'compaction').present, false);
    assert.equal(M.distributionView({ distributions: { compaction: { execution_s: { p50: 'x' }, histogram: { counts: [1], edges_s: [] } } } }, 'compaction').counts, null, 'a histogram of the wrong size is refused');

    const items = M.backlogItems(summary, UTC);
    assert.equal(items.find(item => item.key === 'short_pending').display, '317');
    assert.equal(items.find(item => item.key === 'mid_bytes').display, '12.8 MB');
    assert.match(items.find(item => item.key === 'oldest_pending_at').display, /^2026-10-\d\d \d\d:\d\d UTC\+00:00$/);
    const missing = clone(summary);
    missing.backlog.short_pending = { value: null, reporting: 0, missing: 3 }; missing.backlog.mid_files = { value: 0, reporting: 3, missing: 0 };
    const gaps = M.backlogItems(missing, UTC);
    assert.equal(gaps.find(item => item.key === 'short_pending').display, '—'); assert.equal(gaps.find(item => item.key === 'short_pending').note, '0 of 3 spaces reporting');
    assert.equal(gaps.find(item => item.key === 'mid_files').display, '0', 'an observed zero is a zero');
    missing.backlog = { collected: false, reason: 'not_collected' }; assert.equal(M.backlogItems(missing, UTC), null);
}

// ═══════════════ Operations route query (#1458): a whitelist over the validators above ═══════════════
{
    // A message is always given: assert.deepStrictEqual without one throws a TypeError, not an AssertionError, on newer Node.
    const eq = (actual, expected, message = 'operations query') => assert.deepStrictEqual(actual, expected, message);
    const parse = search => j(M.parseOperationsQuery(search));
    const defaults = { filters: j(M.defaultFilters()), table: j(M.defaultTable()), rejected: [] };
    assert.equal(M.OPERATIONS_PATH, '/operator/operations');
    // Defaults: nothing, a bare question mark, or a non-string is the default scope with nothing to report.
    for (const none of [undefined, null, '', '?', 5, {}, ['window=24h']]) eq(parse(none), defaults, `${JSON.stringify(none)} is the default scope`);
    // Every key of the whitelist is read once and nothing else; a leading question mark is optional.
    const full = 'space=billing-api&window=24h&family=consolidation&outcome=failed&origin=manual&limit=25&from=2026-10-12T10%3A00%3A00.000Z&to=2026-10-12T11%3A00%3A00.000Z&min=30&max=59.9';
    for (const search of [full, '?' + full]) {
        const parsed = parse(search);
        eq(parsed.rejected, []);
        eq(parsed.filters, { window: '24h', space: 'billing-api', family: 'consolidation', outcome: 'failed', rankBy: 'operations' });
        eq({ ...parsed.table, range: { from: parsed.table.range.from, to: parsed.table.range.to } },
            { origin: 'manual', family: '', space: '', range: { from: range.from, to: range.to }, minDuration: 30, maxDuration: 59.9, limit: 25 });
        assert.match(parsed.table.range.label, /→/, 'the chip names the range');
    }
    eq(parse('window=24h&space=billing%2Dapi').filters.space, 'billing-api', 'percent escapes are decoded');
    eq(parse('outcome=active').filters.outcome, 'active'); eq(parse('family=short').filters.family, 'short', 'a SHORT-only scope is a valid page filter');
    eq(parse('limit=100').table.limit, 100);
    eq(parse('from=2026-10-12T10:00:00Z&to=2026-10-12T11:00:00.5Z').rejected, [], 'seconds-only and fractional instants are accepted');

    // Codec: deterministic, minimal, and its own inverse.
    assert.equal(M.operationsQuery(M.defaultFilters(), M.defaultTable()), '', 'defaults are omitted');
    assert.equal(M.operationsPath(M.defaultFilters(), M.defaultTable()), '/operator/operations', 'the default scope is the bare path');
    assert.equal(M.operationsQuery({}, {}), '');
    const filters = { window: '24h', space: 'billing-api', family: 'consolidation', outcome: 'failed' };
    const table = { origin: 'manual', limit: 25, range, minDuration: 30, maxDuration: 59.9 };
    const query = M.operationsQuery(filters, table);
    assert.equal(query, '?space=billing-api&window=24h&family=consolidation&outcome=failed&origin=manual&limit=25&from=2026-10-12T10%3A00%3A00.000Z&to=2026-10-12T11%3A00%3A00.000Z&min=30&max=59.9');
    assert.equal(M.operationsPath(filters, table), '/operator/operations' + query);
    const back = parse(query);
    eq(back.rejected, []); eq(back.filters, { ...filters, rankBy: 'operations' });
    eq(back.table, { ...j(M.normalizeTable(table)), range: back.table.range }, 'the table round-trips');
    assert.equal(M.operationsQuery(back.filters, back.table), query, 'and re-encodes to the same link');
    assert.equal(M.operationsQuery({ window: '7d' }, { limit: 50 }), '', 'the default window and page size are not written');
    assert.equal(M.operationsQuery({}, { limit: 100 }), '?limit=100');
    assert.equal(M.operationsQuery({ window: 'bogus', space: '../x', family: 'nope' }, { origin: 'robot', limit: 7 }), '', 'invalid values never reach a link');
    // Table overrides win over the page filters, as they do for the read.
    assert.equal(M.operationsQuery({ space: 'a', family: 'consolidation' }, { space: 'b', family: 'compaction' }), '?space=b&family=compaction');
    assert.equal(M.operationsQuery({}, { minDuration: 9999999.5, maxDuration: 12345678 }), '?min=9999999&max=9999999', 'durations are capped to what the parser accepts');
    assert.equal(M.operationsQuery({}, { minDuration: 0.1 + 0.2 }), '?min=0.3', 'and rounded to milliseconds');

    // Bounds. The length cap counts the query without its question mark.
    const pad = length => 'zzz=' + 'a'.repeat(length - 4);
    eq(parse('?' + pad(1024)).rejected, ['other'], 'exactly 1024 characters is read');
    eq(parse('?' + pad(1025)), { ...defaults, rejected: ['query'] }, 'beyond 1024 nothing is read');
    eq(parse('window=24h&' + pad(1100)), { ...defaults, rejected: ['query'] }, 'an oversized query applies none of its pairs');
    // Ranges: at most 31 days, ordered, UTC, both ends or neither.
    const days = n => `from=2026-09-01T00%3A00%3A00Z&to=${encodeURIComponent(new Date(Date.UTC(2026, 8, 1) + n * 86400000).toISOString().replace('.000Z', 'Z'))}`;
    eq(parse(days(31)).rejected, [], 'exactly 31 days is allowed'); assert.notEqual(parse(days(31)).table.range, null);
    eq(parse(days(32)).rejected, ['from', 'to'], 'over 31 days is refused'); assert.equal(parse(days(32)).table.range, null);
    eq(parse('from=2026-10-12T11:00:00Z&to=2026-10-12T10:00:00Z').rejected, ['from', 'to'], 'reversed'); assert.equal(parse('from=2026-10-12T11:00:00Z&to=2026-10-12T10:00:00Z').table.range, null);
    eq(parse('from=2026-10-12T10:00:00Z&to=2026-10-12T10:00:00Z').rejected, ['from', 'to'], 'empty');
    eq(parse('from=2026-10-12T10:00:00Z').rejected, ['to'], 'from without to'); assert.equal(parse('from=2026-10-12T10:00:00Z').table.range, null);
    eq(parse('to=2026-10-12T10:00:00Z').rejected, ['from'], 'to without from');
    for (const bad of ['2026-10-12', '2026-10-12T10:00:00+02:00', '2026-10-12T10:00:00.1234Z', '2026-13-45T10:00:00Z', 'yesterday']) {
        const parsed = parse(`from=${encodeURIComponent(bad)}&to=2026-10-12T10:00:00Z`);
        assert.ok(parsed.rejected.includes('from'), `${bad} is not an instant`); assert.equal(parsed.table.range, null);
    }
    // Durations.
    eq(parse('min=500&max=100'), { ...defaults, rejected: ['max', 'min'] }, 'min above max drops both');
    eq(parse('min=100&max=100').table.minDuration, 100, 'equal bounds are fine');
    for (const bad of ['abc', '-1', '1e3', '1.2345', '12345678', '']) {
        assert.ok(parse(`min=${bad}`).rejected.includes('min'), `min=${bad} is refused`); assert.equal(parse(`min=${bad}`).table.minDuration, null);
        assert.ok(parse(`max=${bad}`).rejected.includes('max'), `max=${bad} is refused`);
    }
    // Closed sets and ids.
    eq(parse('limit=7'), { ...defaults, rejected: ['limit'] }); eq(parse('limit=abc').rejected, ['limit']); eq(parse('limit=1000').rejected, ['limit']);
    eq(parse('window=9y'), { ...defaults, rejected: ['window'] }); eq(parse('family=nope'), { ...defaults, rejected: ['family'] });
    eq(parse('outcome=nope'), { ...defaults, rejected: ['outcome'] }); eq(parse('origin=robot'), { ...defaults, rejected: ['origin'] });
    for (const hostile of ['../x', 'a b', '<img src=x>', '-leading', 'x'.repeat(65), '%2e%2e%2fetc']) {
        const parsed = parse('space=' + (hostile.startsWith('%') ? hostile : encodeURIComponent(hostile)));
        eq(parsed.rejected, ['space'], `space ${hostile.slice(0, 20)}`); assert.equal(parsed.filters.space, '');
    }
    // Duplicates and unknown keys are reported and never partially applied.
    eq(parse('family=consolidation&family=compaction'), { ...defaults, rejected: ['family'] }, 'a repeated key is read as none');
    eq(parse('window=24h&window=24h').rejected, ['window']);
    eq(parse('foo=1&window=24h'), { ...defaults, filters: { ...defaults.filters, window: '24h' }, rejected: ['other'] }, 'an unknown key is reported and the rest applies');
    eq(parse('foo').rejected, ['other']); eq(parse('__proto__=x&constructor=y').rejected, ['other']);
    // Malformed percent escapes drop their pair and are reported; the rest of the link applies.
    for (const malformed of ['space=%zz', 'space=%E0%A4%A', '%=1', 'window=%']) {
        const parsed = parse(`family=compaction&${malformed}`);
        eq(parsed.rejected, ['other'], malformed); assert.equal(parsed.filters.family, 'compaction'); assert.equal(parsed.filters.space, '');
    }
    eq(parse('window=9y&space=..%2Fx&bogus=1&family=a&family=b').rejected, ['family', 'other', 'space', 'window'], 'reported sorted and without repetition');

    // #2118: a hand-off opens the Activity tab of exactly one known space; otherwise there is no destination.
    const hand = (filtersIn, patch) => M.activityHandoff(filtersIn, patch);
    assert.equal(hand({}, {}), null, 'no space, no destination');
    assert.equal(hand({ window: '30d', family: 'compaction', outcome: 'failed' }, { range }), null, 'filters without a space go nowhere');
    assert.equal(hand({ space: 'a' }, {}), '/spaces/a/activity', 'the page space');
    assert.equal(hand({ space: 'a', family: 'compaction', outcome: 'failed', window: '30d' }, {}), '/spaces/a/activity?family=compaction', 'only the family travels');
    assert.equal(hand({ space: 'a', family: 'compaction' }, { space: 'b', family: 'consolidation' }), '/spaces/b/activity?family=consolidation', 'the patch wins');
    assert.equal(hand({ space: 'a' }, { family: 'long_document' }), '/spaces/a/activity?source=documents&family=indexing', 'LONG documents open Documents indexing');
    assert.equal(hand({ space: 'a' }, { family: 'long_archive' }), '/spaces/a/activity?family=capture', 'MID archives open Capture');
    assert.equal(hand({ space: 'a', family: 'short' }, {}), '/spaces/a/activity', 'SHORT notes have no Activity family');
    assert.equal(hand({ space: 'a' }, { space: '../x', family: 'nope' }), '/spaces/a/activity', 'hostile patch values are dropped');
    assert.equal(hand({}, { space: '../x' }), null, 'a hostile space is no destination');
    assert.equal(hand({ space: 'a b' }, {}), null, 'an invalid page space is no destination');
    assert.equal(hand({}, { space: 'a_b-1' }), '/spaces/a_b-1/activity');
    assert.equal(hand({ space: 'a' }, null), '/spaces/a/activity', 'a missing patch is no patch');
    // The retired Operations link keeps its duration rounding for the read path that still builds it:
    // an exclusive upper edge (300 - 1e-9) is rounded DOWN, so the 300 s operations belong to the next bin only.
    assert.equal(M.operationsQuery(M.defaultFilters(), { ...M.defaultTable(), minDuration: 120, maxDuration: 300 - 1e-9 }), '?min=120&max=299.999');
    eq(parse('?min=120&max=299.999').rejected, [], 'the rounded edge is a valid link');
    same(Object.keys(M.ACTIVITY_FAMILIES).sort(), ['compaction', 'consolidation', 'long_archive', 'long_document'], 'every operation family has an Activity family');
}
// #1459: KPI figures must use the executed population, not all terminal rows.
{
    const source = clone(PAYLOADS.summary_admin_7d);
    source.kpis.long_ingestions.value = 45; // Includes cancelled or skipped terminal operations.
    const tiles = M.analyticsKpis(source);
    same(tiles.map(tile => tile.key), ['notes_received', 'notes_processed', 'consolidations_executed', 'compactions_executed', 'long_executed', 'success_rate']);
    assert.equal(tiles.find(tile => tile.key === 'notes_processed').value, 4885);
    assert.equal(tiles.find(tile => tile.key === 'long_executed').value, 33);
    assert.equal(tiles.find(tile => tile.key === 'success_rate').detail.includes('230 of 260'), true);
    source.families.long_archive = { collected: false, executed: 0 };
    assert.equal(M.analyticsKpis(source).find(tile => tile.key === 'long_executed').value, null, 'missing family is not zero');
    source.families.consolidation.notes_processed = { sum: 0, reported: 1, of: 3 };
    const processed = M.analyticsKpis(source).find(tile => tile.key === 'notes_processed');
    assert.equal(processed.value, 0, 'a reported zero stays zero');
    assert.match(processed.detail, /1 of 3 reported/);
    source.families.long_archive = { collected: true, executed: Number.MAX_SAFE_INTEGER };
    source.families.long_document = { collected: true, executed: 1 };
    assert.equal(M.analyticsKpis(source).find(tile => tile.key === 'long_executed').value, null, 'unsafe totals are unavailable rather than rounded');
    source.filters.families = ['long_document'];
    delete source.families.long_archive;
    assert.equal(M.analyticsKpis(source).find(tile => tile.key === 'long_executed').value, 1, 'an explicitly filtered-out family is not a missing source');
}
{
    const s = clone(PAYLOADS.summary_admin_7d);
    const charts = M.analyticsCharts(s);
    same(charts.map(chart => chart.id), ['operations', 'results', 'durations', 'ranking', 'notes', 'tokens', 'pending', 'sizes', 'compaction', 'long']);
    assert.equal(charts[0].unavailable.includes('terminal'), true, 'terminal buckets must not be called executed buckets');
    assert.equal(charts[3].unavailable.includes('terminal'), true, 'terminal ranking must not be called executed ranking');
    const oldServer = clone(s); delete oldServer.consolidation_activity;
    assert.match(M.analyticsCharts(oldServer)[5].unavailable, /daily/i, 'period totals are not daily token series');
    assert.equal(charts[6].title, 'Pending notes in scope', 'an aggregate is a scoped total');
    const distributionsOnly = clone(s); distributionsOnly.families = null;
    const timings = M.analyticsCharts(distributionsOnly).find(chart => chart.id === 'durations');
    assert.equal(timings.timingFamilies.length, 4, 'a missing family-count section does not erase timing details');
    assert.ok(timings.rows.length > 0, 'the timing section has its own measurements');
    same(charts[8].rows[0].values.map(value => value.value), [s.compaction.gain.bytes_before, s.compaction.gain.bytes_after]);
    assert.equal(charts[9].rows[0].values[0].value, s.long.documents.documents.sum);
    s.long.documents.documents.sum = 1.5;
    assert.equal(M.analyticsCharts(s)[9].rows[0].values[0].value, null, 'fractional document counts are unavailable, never rounded');
    s.compaction.gain = { n: 0, bytes_before: null, bytes_after: null };
    assert.equal(M.analyticsCharts(s)[8].rows.length, 0, 'unreported compaction pairs never become zero');
}
{
    const scoped = clone(PAYLOADS.summary_infra_7d);
    const pending = M.analyticsCharts(scoped).find(chart => chart.id === 'pending');
    assert.equal(pending.rows[0].label, 'infra');
    assert.equal(pending.rows[0].values[0].value, 19, 'a selected-space snapshot uses its existing scoped gauge');
    assert.match(pending.method, /snapshot/i);
    const missing = clone(scoped); missing.backlog.short_pending.value = null;
    assert.equal(M.analyticsCharts(missing).find(chart => chart.id === 'pending').rows.length, 0, 'a missing gauge is not zero');
    const zero = clone(scoped); zero.backlog.short_pending.value = 0;
    assert.equal(M.analyticsCharts(zero).find(chart => chart.id === 'pending').rows[0].values[0].value, 0, 'a reported zero is still a sample');
}
{
    const path = M.analyticsPath({ window: '30d', space: 'infra', rankBy: 'notes_processed' });
    assert.equal(path, '/analytics?space=infra&window=30d&rank=notes_processed');
    const parsed = M.parseAnalyticsQuery(path.split('?')[1]);
    assert.equal(parsed.filters.rankBy, 'notes_processed');
    assert.equal(parsed.filters.space, 'infra');
    assert.equal(M.parseAnalyticsQuery('rank=notes_received&rank=notes_processed').filters.rankBy, 'operations');
    assert.ok(M.parseAnalyticsQuery('rank=bogus').rejected.includes('rank'));
    assert.ok(M.parseAnalyticsQuery('from=2026-10-01T00%3A00%3A00Z&to=2026-10-02T00%3A00%3A00Z').rejected.includes('other'));
    assert.equal(M.analyticsSummaryArgs({}).outcomes, 'succeeded,partial,failed');
    assert.equal(M.analyticsSummaryArgs({ outcome: 'failed' }).outcomes, 'failed');
    assert.equal(M.analyticsSummaryArgs({ outcome: 'all_terminal' }).outcomes, M.TERMINAL.join(','));
    assert.equal(M.parseAnalyticsQuery('outcome=all_terminal').filters.outcome, 'all_terminal');
    const summary = clone(PAYLOADS.summary_admin_7d);
    summary.filters.outcomes = ['succeeded', 'partial', 'failed'];
    assert.ok(M.analyticsCharts(summary)[0].rows.length, 'executed-state-filtered buckets remain usable when other terminal states exist');
    assert.equal(M.analyticsCharts(summary)[0].rows[0].outcome, 'executed');
    assert.equal(M.analyticsCharts(summary)[2].rows[0].outcome, 'executed');
    assert.equal(M.analyticsCharts(summary)[3].rows[0].outcome, 'executed');
    assert.equal(M.analyticsCharts(summary)[1].rows[0].outcome, 'all_terminal');
    const hourly = clone(PAYLOADS.summary_admin_24h);
    hourly.filters.outcomes = ['succeeded', 'partial', 'failed'];
    const days = M.analyticsCharts(hourly)[0].rows;
    assert.ok(days.length <= 2, '24 hourly buckets are grouped by UTC day');
    assert.equal(days.reduce((sum, day) => sum + day.values[0].value, 0), hourly.series.consolidation.reduce((sum, value) => sum + value, 0));
    assert.equal(days[0].from, new Date(hourly.window.from).toISOString());
    assert.equal(days.at(-1).to, new Date(hourly.window.to).toISOString());
    summary.filters.outcomes = ['cancelled'];
    assert.equal(M.analyticsCharts(summary)[0].rows.length, 0, 'non-executed outcome filters never become executed counts');
}
{
    const s = clone(PAYLOADS.summary_infra_7d);
    const result = M.analyticsActivity(s);
    assert.equal(result.available, true, 'real backend bucket totals reconcile with the family summary');
    assert.equal(result.days.reduce((sum, day) => sum + (day.processed || 0), 0), s.families.consolidation.notes_processed.sum);
    assert.equal(result.days.reduce((sum, day) => sum + (day.prompt || 0), 0), s.families.consolidation.tokens.prompt);
    const charts = M.analyticsCharts(s);
    assert.equal(charts[4].rows.at(-1).values[1].value, null, 'empty days in incomplete coverage are unknown');
    assert.equal(charts[5].rows.at(-1).values[0].value, null);
    const complete = clone(s); complete.coverage.complete = true; complete.coverage.families.consolidation.complete = true;
    complete.coverage.pending_records = 0; complete.coverage.dropped_records = 0;
    assert.equal(M.analyticsCharts(complete)[4].rows.at(-1).values[1].value, 0, 'an empty day under complete coverage is zero');
    assert.equal(M.analyticsCharts(complete)[5].rows.at(-1).values[0].value, 0);
    complete.coverage.pending_records = 1;
    assert.equal(M.analyticsCharts(complete)[4].rows.at(-1).values[1].value, null, 'pending records can hide a day of work');
    const mismatch = clone(s); mismatch.consolidation_activity.buckets[0].operations++;
    assert.equal(M.analyticsActivity(mismatch).available, false, 'section counts must reconcile');
    const malformed = clone(s); malformed.consolidation_activity.buckets[0].notes_reported = 1; malformed.consolidation_activity.buckets[0].notes_processed = null;
    assert.equal(M.analyticsActivity(malformed).available, false, 'a reported value cannot be missing');
    const overreported = clone(s);
    overreported.consolidation_activity.buckets[4].notes_reported = 0; overreported.consolidation_activity.buckets[4].notes_processed = null;
    overreported.consolidation_activity.buckets[6].notes_reported = 1; overreported.consolidation_activity.buckets[6].notes_processed = 0;
    assert.equal(M.analyticsActivity(overreported).available, false, 'reporters cannot outnumber operations');
    const unsafe = clone(s); unsafe.consolidation_activity.buckets[0].operations = Number.MAX_SAFE_INTEGER + 1;
    assert.equal(M.analyticsActivity(unsafe).available, false, 'unsafe counts cannot be displayed as exact');
    const missing = clone(s); delete missing.consolidation_activity;
    assert.equal(M.analyticsActivity(missing).available, false, 'an older server cannot invent measured series');
    const hourly = M.analyticsActivity(PAYLOADS.summary_infra_24h);
    assert.equal(hourly.available, true);
    assert.equal(hourly.days.reduce((sum, day) => sum + (day.processed || 0), 0), PAYLOADS.summary_infra_24h.families.consolidation.notes_processed.sum);
}
console.log('dashboard model runtime: ok');
