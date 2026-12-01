import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import path from 'node:path';

// Optional arguments let the mutation proof substitute one file: charts, then panels.
const root = process.cwd();
const dir = path.join(root, 'src/live_mem/static/js/admin');
const chartsPath = process.argv[2] || path.join(dir, 'dashboard-charts.js');
const panelsPath = process.argv[3] || path.join(dir, 'dashboard-panels.js');
const PAYLOADS = JSON.parse(fs.readFileSync(path.join(root, 'tests/e2e/fixtures/dashboard-698-payloads.json'), 'utf8'));
const clone = value => JSON.parse(JSON.stringify(value));
const esc = value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#x27;');
const ctx = { console, esc,
    statusDot: (kind, label) => `<span data-severity="${kind}">${esc(label)}</span>`,
    renderTimestamp: value => `<time>${esc(value)}</time>` };
vm.createContext(ctx);
for (const file of [path.join(dir, 'dashboard-model.js'), chartsPath, panelsPath]) vm.runInContext(fs.readFileSync(file, 'utf8'), ctx);
const M = ctx.PortalDashboardModel, C = ctx.PortalDashboardCharts, P = ctx.PortalDashboardPanels;
const j = value => JSON.parse(JSON.stringify(value));
const same = (actual, expected, message) => assert.deepStrictEqual(j(actual), j(expected), message);
const UTC = { timeZone: 'UTC' };
const summary = (key = 'summary_admin_7d') => M.classifySummary(clone(PAYLOADS[key])).data;
const count = (html, pattern) => (html.match(pattern) || []).length;
const HOSTILE = '<img src=x onerror=alert(1)>';
// No output may carry script, remote asset or inline handler: the CSP and the no-CDN rule rest on it.
const clean = html => {
    const skeleton = html.replace(/="[^"]*"/g, '=""'); // attribute values are inert text: judge the tags themselves
    assert.doesNotMatch(skeleton, /<script|<[a-z][^>]*\son\w+\s*=/i, 'no script or inline handler in any real tag');
    assert.doesNotMatch(html.replace(/xmlns="[^"]*"/g, ''), /javascript:|https?:\/\//i, 'no script URL and no remote reference');
    assert.doesNotMatch(html, /NaN|undefined|\[object/, 'no leaked value');
    assert.doesNotMatch(html, /<img src=x/, 'hostile text is escaped');
    return html;
};

async function main() {
// ═══════════════ Scales and sparkline ═══════════════
same([0, 1, 2, 3, 7, 11, 101, 5000, 5001].map(C.niceCeil), [1, 1, 2, 5, 10, 20, 200, 5000, 10000]);
same(C.ticks(10), [10, 5, 0]); same(C.ticks(1), [1, 0]); same(C.ticks(5), [5, 0], 'no fractional tick');
assert.equal(C.sparkline([1], 'x'), ''); assert.equal(C.sparkline(null, 'x'), ''); assert.equal(C.sparkline([1, NaN], 'x'), '');
{
    const html = clean(C.sparkline([0, 3, 1, 8, 2], 'Notes received'));
    assert.match(html, /role="img" aria-label="Notes received: 14 in the period, peak 8 per bucket"/);
    assert.equal(count(html, /<polyline/g), 1); assert.equal(html.match(/<polyline[^>]*points="([^"]+)"/)[1].split(' ').length, 5);
    clean(C.sparkline([0, 0, 0], 'flat'));
    assert.match(C.sparkline([0, 0], `${HOSTILE}`), /&lt;img/, 'the label is escaped');
}

// ═══════════════ Timeline ═══════════════
{
    const s = summary();
    const html = clean(C.timeline(s, { hidden: [], selected: null, timeZone: 'UTC' }));
    assert.equal(count(html, /<button type="button" class="dash-bucket/g), 7, 'one control per bucket');
    assert.equal(count(html, /data-roving-item[^>]*tabindex="0"/g), 1, 'one tab stop');
    assert.equal(count(html, /data-roving-item[^>]*tabindex="-1"/g), 6);
    assert.match(html, /data-roving-id="timeline"/);
    assert.equal(count(html, /class="dash-series-toggle"/g), 5, 'a toggle per family');
    assert.equal(count(html, /aria-pressed="true"/g) >= 5, true);
    assert.match(html, /data-lane="notes"/); assert.match(html, /data-lane="operations"/);
    const first = html.match(/<button[^>]*data-action="dash-bucket" data-index="0"[^>]*aria-label="([^"]+)"/)[1];
    assert.match(first, /^Sat, 6 Oct 2026 \(UTC day\)|^\w{3}, 6 Oct 2026 \(UTC day\): SHORT notes \d+, Consolidations \d+, Compactions \d+, LONG documents \d+, LONG archives \d+\. Press Enter to open its operations\.$/);
    // Units never mix: the notes lane has its own scale.
    const opsTop = C.niceCeil(Math.max(...s.series.consolidation.map((_, i) => ['consolidation', 'compaction', 'long_document', 'long_archive'].reduce((sum, f) => sum + s.series[f][i], 0))));
    assert.match(html.split('data-lane="operations"')[1], new RegExp(`<div class="dash-yaxis" aria-hidden="true"><span>${M.fmtCount(opsTop)}</span>`), 'the operations scale ignores notes');
    assert.match(html, /data-index="6"[^>]*tabindex="0"/, 'the default tab stop is the latest bucket');
    const notesTop = Math.max(...s.series.short);
    const notes = html.split('data-lane="operations"')[0];
    assert.match(notes, new RegExp(`<span>${M.fmtCount(C.niceCeil(notesTop))}</span>`));
    // Selection.
    const selected = clean(C.timeline(s, { hidden: [], selected: 3, timeZone: 'UTC' }));
    assert.match(selected, /class="dash-bucket is-selected"[^>]*data-index="3"[^>]*tabindex="0"[^>]*aria-pressed="true"/);
    assert.match(selected, /data-rest="[^"]*\(UTC day\)/, 'the readout rests on the selected bucket');
    assert.equal(count(selected, /data-roving-item[^>]*tabindex="0"/g), 1);
    // Toggles remove their series from the bars, labels and lanes, not from the table.
    const noNotes = C.timeline(s, { hidden: ['short'], selected: null });
    assert.doesNotMatch(noNotes, /data-lane="notes"/);
    assert.doesNotMatch(noNotes, /aria-label="[^"]*SHORT notes \d/);
    assert.match(noNotes, /data-family="short"[^>]*aria-pressed="false"/);
    assert.match(C.timeline(s, { hidden: M.FAMILIES.slice(), selected: null }), /No series selected\./);
    assert.doesNotMatch(C.timeline(s, { hidden: M.OP_FAMILIES.slice() }), /data-lane="operations"/);
    // An uncollected family is not a row of zeros.
    const missing = clone(s); missing.series.compaction = null;
    const gap = clean(C.timeline(missing, { hidden: [] }));
    assert.match(gap, /Compactions not collected/);
    assert.match(gap, /data-family="compaction"[\s\S]*?<span class="dash-series-total">—<\/span>/);
    // Geometry: stacked bars stay inside their lane.
    for (const rect of html.matchAll(/<rect class="dash-bar[^>]*y="([\d.]+)"[^>]*height="([\d.]+)"/g)) assert.ok(Number(rect[1]) >= 0 && Number(rect[1]) + Number(rect[2]) <= 100.01);
    // Hourly buckets: browser zone note; thinned axis labels.
    const hourly = clean(C.timeline(summary('summary_admin_24h'), { hidden: [], timeZone: 'UTC' }));
    assert.equal(count(hourly, /data-action="dash-bucket"/g), 24);
    assert.match(hourly, /Hourly buckets in your browser time zone \(UTC\+00:00\)\./);
    assert.ok(count(hourly, /dash-xlabel-skip/g) > 0 && count(hourly, /dash-xlabel-skip/g) < 24);
    // The table equivalent lists every series and bucket, whatever the toggles.
    const table = clean(C.timelineTable(s, UTC));
    assert.equal(count(table, /<tr><th scope="row">/g), 7); assert.equal(count(table, /<th scope="col" class="num">/g), 5);
    assert.match(clean(C.timelineTable(missing, UTC)), /<td class="num">—<\/td>/);
}

// ═══════════════ Ranked bars, histogram, matrix ═══════════════
{
    const html = clean(C.barList([{ key: 'a', name: 'alpha', value: 10, detail: 'last activity today', hint: 'Filter.' }, { key: 'b', name: HOSTILE, value: 0 }, { key: 'c', name: 'c', value: 1 }], { action: 'dash-space', label: 'operations' }));
    assert.equal(count(html, /<button type="button" class="dash-bar-row"/g), 3);
    assert.match(html, /data-action="dash-space" data-key="a"/);
    assert.match(html, /aria-label="alpha: 10 operations, last activity today\. Filter\."/);
    assert.match(html, /class="dash-bar-fill" x="0" y="0" width="100"/); assert.match(html, /class="dash-bar-fill" x="0" y="0" width="0"/, 'zero is an empty bar');
    assert.match(html, /class="dash-bar-fill" x="0" y="0" width="10"/);
    assert.match(clean(C.barList([{ name: 'x', value: 1, key: 'x' }], { label: 'things' })), /role="group" aria-label="x: 1 things"/, 'without an action the row is not a control');
    assert.match(clean(C.barList([{ name: 'x', value: 2, key: 'x' }], { label: 'b', action: 'dash-space', format: v => `${v} ms` })), /2 ms/);
    assert.match(C.barList([{ name: 'big', value: 1000, key: 'big' }, { name: 'tiny', value: 1, key: 'tiny' }], { action: 'dash-space', label: 'x' }), /width="2" height="8"/, 'a small positive value stays visible');
    assert.doesNotMatch(C.barList([{ name: 'keyless', value: 3 }], { action: 'dash-space', label: 'x' }), /<button/, 'a row without a key is not a control');
}
{
    const view = M.distributionView(summary(), 'consolidation');
    const html = clean(C.histogram('consolidation', view));
    assert.equal(count(html, /<button type="button" class="dash-bin"/g) + count(html, /dash-bin-empty/g), 9, 'nine bins');
    assert.equal(count(html, /data-roving-item[^>]*tabindex="0"/g), 1, 'one tab stop, on the first populated bin');
    assert.match(html, /data-bin="0"[^>]*tabindex="0"[^>]*aria-label="Under 30 s: 13 operations\. Press Enter to open their activity\."/);
    assert.match(html, /<span class="dash-bin dash-bin-empty" role="img" aria-label="1 h 00 min or more: 0 operations">/, 'an empty bin is described, not a control');
    assert.match(html, /aria-label="Consolidations by execution time, 165 operations"/);
    assert.match(html, /<span>30s<\/span><span>1m<\/span><span>2m<\/span>/);
    assert.match(C.histogram('consolidation', { ...view, counts: null }), /Distribution not reported/);
    assert.match(clean(C.histogram('compaction', { ...M.distributionView(summary(), 'compaction'), counts: [0, 0, 0, 0, 0, 0, 0, 0, 1] })), /data-bin="8"[^>]*tabindex="0"/);
}
{
    const s = summary();
    const view = M.heatmapView(s);
    const html = clean(C.heatmap(s, view, { selected: { space: 'billing-api', index: 2 }, timeZone: 'UTC' }));
    assert.match(html, /<table class="dash-matrix" data-roving="grid" data-roving-id="matrix"/);
    assert.equal(count(html, /<th scope="col" class="dash-heat-col"/g), 7); assert.equal(count(html, /<th scope="row">/g), 12);
    assert.equal(count(html, /<button type="button" class="dash-cell/g), 12 * 7);
    assert.equal(count(html, /data-roving-item[^>]*tabindex="0"/g), 1);
    const billing = view.rows.find(row => row.space === 'billing-api').cells[2];
    assert.match(html, new RegExp(`class="dash-cell dash-heat-${M.heatLevel(billing, view.max)} is-selected"[^>]*data-space="billing-api" data-index="2"[^>]*aria-pressed="true"`), 'the selected cell is marked, at its own intensity');
    assert.match(html, new RegExp(`aria-label="billing-api, \\w{3}, 8 Oct 2026 \\(UTC day\\): ${billing} operations\\. Press Enter to open its operations\\."`));
    assert.equal(count(html, /is-selected/g), 1);
    assert.match(html, /data-action="dash-space" data-key="billing-api"[^>]*aria-label="Filter the Dashboard to billing-api"/);
    for (const cell of html.matchAll(/<button[^>]*class="dash-cell dash-heat-(\d)[^"]*"[^>]*>(\d*)<\/button>/g)) {
        assert.equal(cell[1] === '0', cell[2] === '', 'only a zero cell is blank, and it is level zero');
    }
}

// ═══════════════ Filters and scope ═══════════════
{
    const bar = clean(P.filterBar(M.defaultFilters(), ['alpha', 'beta']));
    assert.match(bar, /<option value="" selected>All spaces<\/option><option value="alpha">alpha<\/option>/);
    assert.match(bar, /data-window="7d"[^>]*aria-pressed="true"/); assert.match(bar, /data-window="24h"[^>]*aria-pressed="false"/);
    assert.match(bar, /data-action="dash-reset"[^>]* disabled>/, 'nothing to reset at the defaults');
    const filtered = clean(P.filterBar({ ...M.defaultFilters(), space: 'gone', family: 'compaction', outcome: 'active' }, ['alpha']));
    assert.match(filtered, /<option value="gone" selected>gone \(not available\)<\/option>/);
    assert.match(filtered, /<option value="compaction" selected>Compactions<\/option>/); assert.match(filtered, /<option value="active" selected>Active/);
    assert.doesNotMatch(filtered, /data-action="dash-reset"[^>]* disabled>/);
    assert.match(clean(P.filterBar(M.defaultFilters(), [HOSTILE])), /&lt;img/);
    // #1458: Operations names its own filters and decides alone when there is something to reset (its table scope counts).
    assert.match(bar, /role="group" aria-label="Dashboard filters"/, 'the default group name');
    const named = clean(P.filterBar(M.defaultFilters(), ['alpha'], { label: 'Operations filters', pristine: false }));
    assert.match(named, /role="group" aria-label="Operations filters"/);
    assert.doesNotMatch(named, /data-action="dash-reset"[^>]* disabled>/, 'a table scope on default filters can be reset');
    assert.match(clean(P.filterBar({ ...M.defaultFilters(), window: '24h' }, ['alpha'], { pristine: true })), /data-action="dash-reset"[^>]* disabled>/, 'pristine decides, not the filters');
    assert.match(clean(P.filterBar({ ...M.defaultFilters(), window: '24h' }, ['alpha'], {})), /aria-label="Dashboard filters"[\s\S]*data-action="dash-reset"(?![^>]* disabled>)/, 'without pristine the filters decide');
    assert.match(clean(P.filterBar(M.defaultFilters(), [], { label: '"><img src=x>' })), /aria-label="&quot;&gt;&lt;img src=x&gt;"/, 'the label is escaped');
    // A refused view (local mode, round 1 F1) disables every control; without the option none is disabled.
    const refused = clean(P.filterBar(M.defaultFilters(), ['alpha'], { disabled: true, pristine: false }));
    for (const control of ['data-filter="space"', 'data-filter="family"', 'data-filter="outcome"', 'data-action="dash-window"', 'data-action="dash-reset"']) {
        assert.match(refused, new RegExp(`${control}[^>]* disabled`), `${control} is disabled when refused`);
    }
    assert.doesNotMatch(clean(P.filterBar({ ...M.defaultFilters(), window: '24h' }, ['alpha'], { pristine: false })), / disabled/, 'nothing is disabled otherwise');
    const tableOff = clean(P.operationsPanel(M.defaultFilters(), M.defaultTable(), { state: 'unavailable', rows: [], hasNext: false, index: 0, message: 'x' }, [], { disabled: true }));
    assert.match(tableOff, /data-filter="origin"[^>]* disabled/); assert.match(tableOff, /data-filter="limit"[^>]* disabled/);
    assert.doesNotMatch(clean(P.operationsPanel(M.defaultFilters(), M.defaultTable(), { state: 'unavailable', rows: [], hasNext: false, index: 0, message: 'x' }, [])), /data-filter="(origin|limit)"[^>]* disabled/);
    const line = clean(P.scopeLine({ ...M.defaultFilters(), window: '24h' }, { updatedAt: '2026-10-12T10:05:01Z', stale: false, summary: summary('summary_admin_24h') }, UTC));
    assert.match(line, /12 spaces · Last 24 hours · All families · All results/); assert.match(line, /Updated 2026-10-12 10:05 UTC\+00:00/);
    assert.match(P.scopeLine(M.defaultFilters(), { updatedAt: '2026-10-12T10:05:01Z', stale: false, summary: summary() }, UTC), /Last 7 days \(UTC days\)/);
    assert.match(P.scopeLine({ ...M.defaultFilters(), space: 'alpha', outcome: 'failed' }, { stale: true, summary: null }, UTC), /Space alpha · Last 7 days.*Failed only[\s\S]*Not updated yet[\s\S]*Refresh failed: showing the last data/);
    assert.match(P.scopeLine(M.defaultFilters(), { updatedAt: null, stale: false, summary: null }, UTC), /Authorized spaces/);
    const tidy = summary('summary_admin_24h'); tidy.coverage.pending_records = 0; tidy.coverage.dropped_records = 0;
    assert.equal(P.coverageBanner(tidy, UTC), '', 'a complete period has no banner');
    const banner = clean(P.coverageBanner(summary(), UTC));
    assert.match(banner, /role="note"/); assert.match(banner, /98% of the period covered/); assert.match(banner, /Collection gaps \(1\)/); assert.match(banner, /Server was down/);
}

// ═══════════════ KPI row, results, ranking ═══════════════
{
    const html = clean(P.kpiRow(summary()));
    assert.equal(count(html, /class="dash-kpi"/g), 6);
    assert.match(html, /aria-label="Success rate: 88\.5%, 230 of 260 executed · 10 failed"/);
    assert.match(html, /vs 887 in the previous 7d/); assert.equal(count(html, /class="dash-spark"/g), 4, 'four tiles have a trend');
    const odd = clone(summary()); odd.kpis.notes_received = { value: null, reason: 'not_collected', unit: 'notes' }; odd.kpis.success_rate.previous = null; odd.kpis.success_rate.previous_reason = 'insufficient_coverage';
    const gap = clean(P.kpiRow(odd));
    assert.match(gap, /Notes received: —/); assert.match(gap, /Not collected/); assert.match(gap, /No comparison: coverage is too low/);
}
{
    const s = summary();
    const html = clean(P.resultsPanel(s));
    assert.match(html, /Notes received<\/dt><dd>983<\/dd>/); assert.match(html, /<li>decision <span class="mono-data">190<\/span><\/li>/);
    assert.match(html, /data-action="dash-outcome" data-family="consolidation" data-outcome="succeeded"[^>]*>138<\/button>/);
    assert.match(html, /data-family="consolidation" data-outcome="active"[^>]*>5<\/button>/, 'active states are one filterable count');
    assert.match(html, /<td class="num text-muted">0<\/td>/, 'an observed zero is a plain zero');
    assert.doesNotMatch(html, /<th scope="col" class="num">Skipped</, 'a rare outcome column appears only when observed');
    assert.match(html, /<th scope="col" class="num">No action<\/th>/);
    assert.match(html, /<td class="num" title="succeeded \/ \(succeeded \+ partial \+ failed\)">/);
    const odd = clone(s); odd.families.compaction = { collected: false, reason: 'not_collected' }; odd.families.consolidation.outcomes.unknown = 2; odd.families.short.categories = { [HOSTILE]: 1 }; odd.families.long_document.active = { queued: 1 };
    const out = clean(P.resultsPanel(odd));
    assert.match(out, /Compactions<\/th><td colspan="\d+" class="text-muted">Not collected for this period\./);
    assert.match(out, /<th scope="col" class="num">Unknown<\/th>/);
    assert.match(out, /LONG documents<\/th>[\s\S]*?<td class="num">—<\/td><td class="num"[^>]*>/, 'a partial active breakdown is unknown, not zero');
    const short = clone(s); short.families.short = { collected: false, reason: 'not_collected' };
    assert.match(P.resultsPanel(short), /SHORT notes<\/span><p class="dash-line text-muted">Not collected/);
    const filtered = clone(s); delete filtered.families.short;
    assert.doesNotMatch(P.resultsPanel(filtered), /SHORT notes/);
}
{
    const s = summary();
    const html = clean(P.rankingPanel(s, M.defaultFilters()));
    assert.equal(count(html, /data-action="dash-space"/g), 12); assert.match(html, /<option value="operations" selected>Operations<\/option>/);
    assert.doesNotMatch(html, /more space/, 'no remainder line when no space is left out');
    const alt = clone(s); alt.ranking.rank_by = 'notes_received';
    assert.match(P.rankingPanel(alt, { ...M.defaultFilters(), rankBy: 'notes_received' }), /<option value="notes_received" selected>/);
    alt.ranking.others = { spaces: 3, value: 9 };
    assert.match(P.rankingPanel(alt, M.defaultFilters()), /3 more spaces, 9 in total\./);
    alt.ranking.rows = []; assert.match(P.rankingPanel(alt, M.defaultFilters()), /No space has activity in this period\./);
    alt.ranking = null; assert.match(P.rankingPanel(alt, M.defaultFilters()), /The ranking is not available\./);
}

// ═══════════════ Durations, compaction, LONG ═══════════════
{
    const s = summary();
    const html = clean(P.durationsPanel(s));
    assert.equal(count(html, /class="dash-dist"/g), 4);
    assert.match(html, /Execution \(n = 165\)<\/dt><dd>1 min 40 s <span class="text-muted">p50<\/span> · 6 min 22 s/);
    assert.equal(count(html, /class="dash-hist"/g), 4);
    assert.match(html, /seconds \(3 decimals\): 100\.206 \/ 382\.279 \/ 1,493\.704/, 'quantile detail exposes seconds alongside rounded durations');
    const odd = clone(s); odd.distributions.compaction = null; odd.distributions.long_archive.execution_s = { p50: null, p95: null, max: null, n: 0, excluded: 3 }; odd.distributions.long_archive.wait_s.n = 0;
    const out = clean(P.durationsPanel(odd));
    assert.match(out, /Compactions<\/h3><p class="dash-line text-muted">Not collected/);
    assert.match(out, /LONG archives[\s\S]*Execution \(n = 0\)<\/dt><dd>—<\/dd>/, 'no sample is a dash, not 0 s');
    assert.doesNotMatch(out.split('LONG archives')[1], /class="dash-hist"/, 'no histogram without a sample');
    assert.match(out, /3 without a valid duration excluded\./);
    assert.match(P.durationsPanel({ distributions: {} }), /No duration in this period\./);
}
{
    const s = summary();
    const html = clean(P.compactionPanel(s));
    assert.match(html, /data-action="dash-inspect" data-family="compaction"/);
    assert.match(html, /Automatic<\/dt><dd>64 executed/); assert.match(html, /Gain<\/dt><dd>\+3\.9 MB \(\+26\.6%\)/);
    assert.match(html, /content reduction, not freed storage/); assert.match(html, /Whole bank: 59\.4 MB → 54\.4 MB over 64 operations\./);
    assert.match(html, /Exact bytes: [\d,]+ → [\d,]+\./, 'whole-bank sizes retain byte precision');
    assert.match(html, /data-action="dash-space" data-key="docs-portal"/);
    const neg = clone(s); neg.compaction.gain = { bytes_before: 100, bytes_after: 140, gain_bytes: -40, ratio: -0.4, n: 1 }; neg.compaction.gains_by_space = [{ space_id: 'x', gain_bytes: -40, n: 1 }, { space_id: HOSTILE, gain_bytes: 1, n: 1 }];
    const negative = clean(P.compactionPanel(neg));
    assert.match(negative, /Gain<\/dt><dd>−40 B \(−40%\)/, 'an increase stays negative'); assert.doesNotMatch(negative, /data-key="&lt;img/, 'a hostile space id is not drawn');
    neg.compaction.gain = { bytes_before: 0, bytes_after: 0, gain_bytes: 0, ratio: null, n: 1 };
    assert.match(P.compactionPanel(neg), /Gain<\/dt><dd>0 B<\/dd>/); assert.doesNotMatch(P.compactionPanel(neg), /Gain<\/dt><dd>0 B \(/, 'an unknown ratio is not drawn as 0%');
    neg.compaction.gain = { bytes_before: null, bytes_after: null, gain_bytes: null, ratio: null, n: 0 };
    assert.match(P.compactionPanel(neg), /No successful compaction reported content sizes\./);
    neg.compaction.files_examined = { sum: 5, reported: 2, of: 4 };
    assert.match(P.compactionPanel(neg), /5 <span class="text-muted">\(2 of 4 reported\)<\/span>/, 'a partial sum says so');
    neg.compaction = { collected: false, reason: 'not_collected' }; assert.match(P.compactionPanel(neg), /Not collected for this period\./);
    neg.compaction = null; assert.match(P.compactionPanel(neg), /could not be built \(section_failed\)/);
    delete neg.compaction; assert.equal(P.compactionPanel(neg), '', 'a family filtered out has no panel');
}
{
    const s = summary();
    const html = clean(P.longPanel(s));
    assert.match(html, /<h3>Documents<\/h3>/); assert.match(html, /<h3>MID archives<\/h3>/);
    assert.match(html, /Entities created<\/dt><dd>700 <span class="text-muted">\(11 reporting jobs\)<\/span>/, 'creations are counted per Graph job');
    assert.match(html, /Projection delay/); assert.match(html, /Graph volumes \(2 destinations\)/);
    assert.match(html, /Snapshots, not creations in the period/);
    const none = clone(s); none.long.destinations = []; none.long.destinations_omitted = 0;
    assert.doesNotMatch(P.longPanel(none), /Graph volumes/, 'an administrator with no destination sees no empty table');
    const odd = clone(s); delete odd.long.destinations; odd.long.archives.errors = { [HOSTILE]: 2, projection_unavailable: 1 }; odd.long.documents.shared_job_operations = 4;
    const out = clean(P.longPanel(odd));
    assert.doesNotMatch(out, /Graph volumes/, 'a scoped caller has no destination volumes');
    assert.match(out, /Projection unavailable <span class="mono-data">1<\/span>/); assert.match(out, /4 operations share a Graph job/);
    const scoped = clean(P.longPanel(summary('summary_scoped_7d')));
    assert.doesNotMatch(scoped, /Graph volumes/);
    odd.long.archives = { collected: false, reason: 'not_collected' }; odd.long.documents = null;
    const gone = clean(P.longPanel(odd));
    assert.match(gone, /MID archives<\/h3><p class="dash-line text-muted">Not collected/); assert.match(gone, /Documents<\/h3><div class="dash-state dash-state-error"/);
    assert.match(P.longPanel({ long: null }), /could not be built/); assert.equal(P.longPanel({}), '');
}

// ═══════════════ Matrix, backlog, service ═══════════════
{
    const s = summary();
    assert.match(clean(P.matrixPanel(s, { cell: null }, UTC)), /class="dash-matrix"/);
    const odd = clone(s); odd.heatmap.omitted = 4;
    assert.match(P.matrixPanel(odd, { cell: null }, UTC), /4 more spaces not shown\./);
    odd.heatmap = { spaces: [], cells: [], omitted: 0 }; assert.match(P.matrixPanel(odd, { cell: null }, UTC), /No space has activity in this period\./);
    odd.heatmap = null; assert.match(P.matrixPanel(odd, { cell: null }, UTC), /The space matrix is not available\./);
    const backlog = clean(P.backlogPanel(s, { ...M.defaultFilters(), space: 'billing-api' }, UTC));
    assert.match(backlog, /Pending notes<\/dt><dd>317/); assert.match(backlog, /href="#\/spaces\/billing-api\/documents\/jobs"/);
    assert.match(clean(P.backlogPanel(s, M.defaultFilters(), UTC)), /Select a space to open its LONG ingestion jobs/);
    assert.match(backlog, /data-action="dash-space" data-key="[\w-]+"/); assert.match(backlog, /Snapshots taken hourly/);
    const partial = clone(s); partial.backlog.short_pending = { value: null, reporting: 0, missing: 12 }; partial.backlog.sizes[0].short_bytes_change = 2048; partial.backlog.sizes[0].mid_bytes_change = 0;
    const out = clean(P.backlogPanel(partial, M.defaultFilters(), UTC));
    assert.match(out, /Pending notes<\/dt><dd>—<span class="body-small text-muted"> · 0 of 12 spaces reporting/); assert.match(out, /\+2\.0 KB/);
    const row = out.slice(out.indexOf(`data-key="${partial.backlog.sizes[0].space_id}"`)).split('</tr>')[0];
    assert.match(row, /\+2\.0 KB/); assert.doesNotMatch(row, /<span class="body-small text-muted"> 0/, 'an unchanged size shows no change');
    partial.backlog = { collected: false, reason: 'not_collected' }; assert.match(P.backlogPanel(partial, M.defaultFilters(), UTC), /Not collected/);
    partial.backlog = null; assert.match(P.backlogPanel(partial, M.defaultFilters(), UTC), /could not be built/);
}
{
    const s = summary();
    const html = clean(P.servicePanel(s, { open: [] }, UTC));
    assert.match(html, /<details class="dash-service" data-details="service">/); assert.match(html, /administrators only/);
    assert.match(html, /Requests refused before the metrics layer \(failed authentication\) are not counted\. No availability figure is derived\./);
    assert.match(P.servicePanel(s, { open: ['service'] }, UTC), /data-details="service" open>/);
    assert.match(html, /<th scope="row"><span class="mono-data">\/api\/tool<\/span>/); assert.match(html, /≤ 500 ms/);
    const odd = clone(s); odd.service.paths = { [HOSTILE]: { requests: 1, errors_4xx: 0, errors_5xx: 0, latency_ms_avg: null, latency_ms_p95_bucket: null } }; odd.service.dependencies = { [HOSTILE]: { latest: 'ok', latest_at: null, samples: { ok: 1 } } };
    const out = clean(P.servicePanel(odd, { open: [] }, UTC));
    assert.match(out, /Dependency/); assert.match(out, /<td class="num">—<\/td>/);
    odd.service = { collected: false, reason: 'not_collected' }; assert.match(P.servicePanel(odd, { open: [] }, UTC), /Not collected/);
    odd.service = null; assert.match(P.servicePanel(odd, { open: [] }, UTC), /could not be built/);
    assert.equal(P.servicePanel(summary('summary_scoped_7d'), { open: [] }, UTC), '', 'no service panel and no placeholder for a scoped caller');
}

// ═══════════════ Operations table ═══════════════
{
    const page = M.classifyPage(clone(PAYLOADS.operations_admin_7d_page1));
    const ok = { state: 'ok', rows: page.rows, hasNext: true, index: 0, stale: false };
    const html = clean(P.operationsPanel(M.defaultFilters(), M.defaultTable(), ok, ['alpha']));
    assert.equal(count(html, /class="dash-op-row/g), 25); assert.match(html, /Newest first/);
    assert.match(html, /<caption class="sr-only">Operations, newest first<\/caption>/);
    assert.equal(count(html, /data-action="dash-op"/g), 25);
    assert.match(html, /data-action="dash-newer"[^>]* disabled>/); assert.doesNotMatch(html, /data-action="dash-older"[^>]* disabled>/);
    assert.match(html, /Page 1/);
    assert.match(P.operationsPanel(M.defaultFilters(), M.defaultTable(), { ...ok, index: 2, hasNext: false }, []), /Page 3[\s\S]*data-action="dash-older"[^>]* disabled>/);
    const withChips = P.operationsPanel(M.defaultFilters(), M.normalizeTable({ family: 'compaction', space: 'alpha', origin: 'manual', limit: 25,
        range: { from: '2026-10-12T10:00:00.000Z', to: '2026-10-12T11:00:00.000Z', label: 'Mon 12 Oct 10:00' }, minDuration: 30, maxDuration: 59.999999999 }), ok, []);
    for (const field of ['family', 'space', 'range', 'duration']) assert.match(withChips, new RegExp(`data-action="dash-clear-table" data-field="${field}"`));
    assert.match(withChips, /<option value="manual" selected>Manual<\/option>/); assert.match(withChips, /<option value="25" selected>25 rows<\/option>/);
    assert.match(withChips, /Duration 30 s to 1 min 00 s/);
    const active = page.rows.find(row => row.active); const failed = page.rows.find(row => row.state === 'failed');
    assert.match(P.operationRow(active, 0), /^<tr class="dash-op-row dash-op-row--active"/); assert.match(P.operationRow(failed, 1), /^<tr class="dash-op-row dash-op-row--failed"/);
    assert.match(P.operationRow(failed, 1), /data-severity="error">Failed/); assert.match(P.operationRow(active, 0), /data-severity="warn">/);
    const hostile = { ...failed, op: HOSTILE, space: '', error: HOSTILE, familyLabel: HOSTILE };
    clean(P.operationRow(hostile, 0));
    for (const [state, pattern] of [['skipped', /SHORT admissions are not operations/], ['loading', /Loading operations/], ['unavailable', /warming/], ['error', /could not be read[\s\S]*data-action="dash-retry"/]]) {
        const out = clean(P.operationsPanel(M.defaultFilters(), M.defaultTable(), { state, rows: [], hasNext: false, index: 0, message: state === 'unavailable' ? 'warming up' : 'Operations could not be read.' }, []));
        assert.match(out, pattern); assert.doesNotMatch(out, /data-action="dash-op"/);
    }
    assert.match(P.operationsPanel(M.defaultFilters(), M.defaultTable(), { state: 'ok', rows: [], hasNext: false, index: 0 }, []), /No operation matches these filters\./);
    assert.match(P.operationsPanel(M.defaultFilters(), M.defaultTable(), { ...ok, stale: true }, []), /Refresh failed: showing the last page/);
}
{
    const rows = M.classifyPage(clone(PAYLOADS.operations_admin_7d_page1)).rows;
    const consolidation = rows.find(row => row.family === 'consolidation' && !row.active && row.measures.length);
    const html = clean(P.operationDetail(consolidation, { readOnly: false }));
    assert.match(html, /Operation<\/dt><dd><span class="mono-data">/); assert.match(html, /Recorded measures/); assert.match(html, /derived and non-authoritative/);
    assert.match(html, /data-route="\/spaces\/[\w-]+\/consolidation"/);
    assert.doesNotMatch(P.operationDetail(consolidation, { readOnly: true }), /Open Consolidation/);
    assert.match(P.operationDetail(consolidation, { readOnly: true }), /Open space/);
    const archive = { ...consolidation, family: 'long_archive' };
    assert.match(P.operationDetail(archive, { readOnly: true }), /data-route="\/spaces\/[\w-]+\/documents\/jobs"/);
    assert.doesNotMatch(P.operationDetail({ ...consolidation, family: 'compaction' }, {}), /Open Consolidation|LONG ingestion jobs/);
    const odd = clean(P.operationDetail({ ...consolidation, space: '', op: HOSTILE, parent: HOSTILE, requestedBy: HOSTILE, error: HOSTILE, reason: HOSTILE, measures: [] }, {}));
    assert.doesNotMatch(odd, /Open space/, 'no link without a valid space'); assert.match(odd, /No measure was recorded/);
}
}
// An unexpected exception is a failed assertion: the mutation proof must not mistake a crash for noise.
try { await main(); } catch (error) {
    if (error instanceof assert.AssertionError) throw error;
    assert.fail(`unexpected ${error.name}: ${error.message}`);
}
console.log('dashboard panels runtime: ok');
