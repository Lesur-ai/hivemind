/** Statistical Dashboard panels (#698, contract §10): pure HTML renderers, one
 * per region, each handling its own states (loading, zero activity, not
 * collected, section error, restricted). They take already validated view-models
 * and return strings; the view owns I/O, request ownership and painting. A
 * renderer never throws into its neighbours: the view guards each call and
 * degrades only that panel. */
(function () {
    'use strict';

    const M = () => globalThis.PortalDashboardModel;
    const C = () => globalThis.PortalDashboardCharts;
    const e = value => esc(value == null ? '' : String(value));
    const own = (object, key) => object !== null && typeof object === 'object' && Object.prototype.hasOwnProperty.call(object, key);
    const NF = 'Not collected for this period.';

    // ── shell ────────────────────────────────────────────────────────

    function section(id, title, { hint = '', actions = '', body = '', wide = false } = {}) {
        return `<div class="dash-panel${wide ? ' dash-panel--wide' : ''}" data-panel="${e(id)}">`
            + `<div class="dash-panel-head"><div><h2 id="dash-${e(id)}-title">${e(title)}</h2>${hint ? `<p class="body-small text-muted">${e(hint)}</p>` : ''}</div>${actions}</div>`
            + `<div class="dash-panel-body" aria-labelledby="dash-${e(id)}-title">${body}</div></div>`;
    }

    const line = text => `<p class="dash-line text-muted">${e(text)}</p>`;
    // Every table scrolls inside its own panel: the page never scrolls sideways.
    const scroller = html => `<div class="table-scroll dash-table-scroll">${html}</div>`;
    const loading = text => `<div class="dash-state dash-state-loading" role="status"><span class="spinner" aria-hidden="true"></span><span>${e(text || 'Loading…')}</span></div>`;
    const unavailable = text => `<div class="dash-state dash-state-unavailable"><span class="micro-label">Not available</span><p>${e(text)}</p></div>`;

    function failedSection(code) {
        return `<div class="dash-state dash-state-error" role="status"><p>This section could not be built${code ? ` (${e(code)})` : ''}. The other panels are unaffected.</p></div>`;
    }

    const dot = (severity, label) => (typeof statusDot === 'function' ? statusDot(severity, label) : e(label));
    const instant = value => (value && typeof renderTimestamp === 'function' ? renderTimestamp(value) : e(M().DASH));
    const SEVERITY_DOT = { ok: 'ok', warn: 'warn', error: 'error', neutral: 'neutral', active: 'warn' };

    // ── filters and scope ────────────────────────────────────────────

    function option(value, label, selected) {
        return `<option value="${e(value)}"${selected ? ' selected' : ''}>${e(label)}</option>`;
    }

    // `options`: { label, pristine } — Operations names its own filters and also resets its table scope.
    function filterBar(filters, spaces, options = {}) {
        const m = M();
        const off = options.disabled ? ' disabled' : '';
        const known = new Set(spaces);
        const spaceOptions = option('', 'All spaces', !filters.space)
            + (filters.space && !known.has(filters.space) ? option(filters.space, `${filters.space} (not available)`, true) : '')
            + spaces.map(id => option(id, id, id === filters.space)).join('');
        const windows = m.WINDOWS.map(name => `<button type="button" class="dash-seg" data-action="dash-window" data-window="${e(name)}" data-focus-key="window:${e(name)}"${off} aria-pressed="${filters.window === name ? 'true' : 'false'}">${e(name)}</button>`).join('');
        const families = option('', 'All families', !filters.family) + m.FAMILIES.map(f => option(f, m.FAMILY_LABELS[f], filters.family === f)).join('');
        const outcomes = option('', 'All results', !filters.outcome)
            + option('executed', 'Executed results', filters.outcome === 'executed')
            + option('all_terminal', 'All terminal results', filters.outcome === 'all_terminal')
            + m.TERMINAL.map(o => option(o, m.OUTCOME_LABELS[o], filters.outcome === o)).join('')
            + option('active', 'Active (queued, running, blocked)', filters.outcome === 'active');
        return `<div class="dash-filters" role="group" aria-label="${e(options.label || 'Dashboard filters')}">`
            + `<label class="dash-field"><span class="micro-label">Space</span><select class="form-input" data-filter="space" data-focus-key="filter:space"${off}>${spaceOptions}</select></label>`
            + `<div class="dash-field"><span class="micro-label" id="dashPeriodLabel">Period</span><div class="dash-segment" role="group" aria-labelledby="dashPeriodLabel">${windows}</div></div>`
            + `<label class="dash-field"><span class="micro-label">Family</span><select class="form-input" data-filter="family" data-focus-key="filter:family"${off}>${families}</select></label>`
            + `<label class="dash-field"><span class="micro-label">Result</span><select class="form-input" data-filter="outcome" data-focus-key="filter:outcome"${off}>${outcomes}</select></label>`
            + `<button type="button" class="btn btn-secondary btn-sm dash-reset" data-action="dash-reset" data-focus-key="reset"${(options.disabled || (options.pristine ?? m.isDefaultFilters(filters))) ? ' disabled' : ''}>Reset</button></div>`;
    }

    // `meta`: { updatedAt, stale, summary (data or null) }.
    function scopeLine(filters, meta, options) {
        const m = M();
        const parts = [];
        const data = meta.summary;
        if (data) {
            const count = data.scope && Number.isSafeInteger(data.scope.spaces_count) ? data.scope.spaces_count : null;
            parts.push(filters.space ? `Space ${filters.space}` : count === null ? 'Authorized spaces' : `${m.fmtCount(count)} space${count === 1 ? '' : 's'}`);
        } else parts.push(filters.space ? `Space ${filters.space}` : 'Authorized spaces');
        parts.push(`Last ${m.WINDOW_LABELS[filters.window]}${filters.window === '24h' ? '' : ' (UTC days)'}`);
        parts.push(filters.family ? m.FAMILY_LABELS[filters.family] : 'All families');
        parts.push(filters.outcome === 'active' ? 'Active only' : filters.outcome ? `${m.OUTCOME_LABELS[filters.outcome]} only` : 'All results');
        const fresh = meta.updatedAt ? `Updated ${e(m.fmtInstant(meta.updatedAt, options))}` : 'Not updated yet';
        const stale = meta.stale ? `<span class="dash-stale" role="status">${dot('warn', 'Refresh failed: showing the last data')}</span>` : '';
        return `<p class="dash-scope body-small"><span class="dash-scope-parts">${parts.map(e).join(' · ')}</span><span class="dash-fresh text-muted">${fresh}</span>${stale}</p>`;
    }

    function coverageBanner(summary, options) {
        const view = M().coverageView(summary, options);
        if (!view.notes.length) return '';
        const gaps = view.gaps.length
            ? `<details class="dash-gaps" data-details="gaps"><summary>Collection gaps (${e(M().fmtCount(view.gapCount))})</summary><ul>${view.gaps.map(gap => `<li><span class="mono-data">${e(M().fmtInstant(gap.from, options))} → ${e(M().fmtInstant(gap.to, options))}</span> ${e(gap.label)}${gap.space ? ` · ${e(gap.space)}` : ''}</li>`).join('')}</ul></details>` : '';
        return `<div class="dash-coverage" role="note"><p>${view.notes.map(e).join(' · ')}</p>${gaps}</div>`;
    }

    // ── KPI row ──────────────────────────────────────────────────────

    function kpiRow(summary, analytics = false) {
        const m = M();
        const tiles = analytics ? m.analyticsKpis(summary) : m.kpiTiles(summary);
        const cards = tiles.map(tile => {
            const prev = tile.previous;
            let compare = '';
            if (prev && prev.display) {
                const arrow = prev.direction === 'up' ? '▲' : prev.direction === 'down' ? '▼' : '■';
                compare = `<p class="dash-kpi-compare body-small"><span aria-hidden="true">${arrow}</span> ${e(prev.delta)} <span class="text-muted">vs ${e(prev.display)} in the previous ${e(summary.window.name)}</span></p>`;
            } else if (prev && prev.note) compare = `<p class="dash-kpi-compare body-small text-muted">${e(prev.note)}</p>`;
            const spark = tile.series ? C().sparkline(tile.series, tile.label) : '';
            const reason = tile.reason ? `<p class="dash-kpi-detail body-small text-muted">${e(tile.reason)}</p>` : '';
            const detail = tile.detail ? `<p class="dash-kpi-detail body-small text-muted">${e(tile.detail)}</p>` : '';
            return `<div class="dash-kpi" role="group" aria-label="${e(`${tile.label}: ${tile.display}${tile.detail ? ', ' + tile.detail : ''}`)}" data-kpi="${e(tile.key)}">`
                + `<span class="dash-kpi-label">${e(tile.label)}</span><span class="dash-kpi-value">${e(tile.display)}</span>${detail}${reason}${compare}${spark}</div>`;
        }).join('');
        return `<div class="dash-kpis">${cards}</div>`;
    }

    // ── timeline ─────────────────────────────────────────────────────

    function timelinePanel(summary, ui, options) {
        const total = Object.values(summary.series).some(values => Array.isArray(values) && values.some(count => count > 0));
        const body = (total ? '' : line('No activity in this period.')) + C().timeline(summary, { ...ui, timeZone: options.timeZone })
            + `<details class="dash-equivalent" data-details="timeline-table"${ui.open && ui.open.includes('timeline-table') ? ' open' : ''}><summary>Show as a table</summary>${C().timelineTable(summary, options)}</details>`;
        return section('timeline', 'Activity timeline', { hint: 'Notes received are not operations: they are drawn on their own scale.', body, wide: true });
    }

    // ── results by family ────────────────────────────────────────────

    function resultsPanel(summary) {
        const m = M();
        const short = summary.families && summary.families.short;
        let shortBlock = '';
        if (own(summary.families, 'short')) {
            if (!short || short.collected === false) shortBlock = `<div class="dash-short"><span class="micro-label">SHORT notes</span>${line(NF)}</div>`;
            else {
                const categories = short.categories && typeof short.categories === 'object'
                    ? Object.keys(short.categories).sort().map(name => `<li>${e(name)} <span class="mono-data">${e(m.fmtCount(short.categories[name]))}</span></li>`).join('') : '';
                shortBlock = `<div class="dash-short"><span class="micro-label">SHORT notes</span><dl class="dash-dl">`
                    + `<div><dt>Notes received</dt><dd>${e(m.fmtCount(short.notes_received))}</dd></div><div><dt>Bytes received</dt><dd>${e(m.fmtBytes(short.bytes_received))} (${e(Number.isSafeInteger(short.bytes_received) ? m.fmtCount(short.bytes_received) : m.DASH)} bytes)</dd></div>`
                    + `<div><dt>Active agents</dt><dd>${e(m.fmtCount(short.active_agents))}</dd></div></dl>${categories ? `<ul class="dash-chips" aria-label="Categories">${categories}</ul>` : ''}</div>`;
            }
        }
        const collected = m.OP_FAMILIES.filter(f => own(summary.families, f) && summary.families[f] && summary.families[f].collected !== false);
        const seen = state => collected.some(f => Number.isSafeInteger(((summary.families[f] || {}).outcomes || {})[state]) && summary.families[f].outcomes[state] > 0);
        // Core outcomes always; the rare ones only when observed; active states grouped in one column.
        const states = ['succeeded', 'partial', 'failed', 'cancelled', ...['no_action', 'skipped', 'unknown'].filter(seen)];
        const activeOf = f => {
            const a = f.active && typeof f.active === 'object' ? f.active : null;
            return a && m.ACTIVE.every(key => Number.isSafeInteger(a[key])) ? m.ACTIVE.reduce((sum, key) => sum + a[key], 0) : null;
        };
        const button = (family, state, count, label) => count > 0
            ? `<td class="num"><button type="button" class="dash-count" data-action="dash-outcome" data-family="${e(family)}" data-outcome="${e(state)}" data-focus-key="outcome:${e(family)}:${e(state)}" aria-label="${e(`${m.FAMILY_LABELS[family]}, ${label}: ${count}. Open activity.`)}">${e(m.fmtCount(count))}</button></td>`
            : `<td class="num text-muted">0</td>`;
        const rows = m.OP_FAMILIES.filter(f => own(summary.families, f)).map(family => {
            const f = summary.families[family];
            if (!f || f.collected === false) return `<tr><th scope="row">${e(m.FAMILY_LABELS[family])}</th><td colspan="${states.length + 3}" class="text-muted">${e(NF)}</td></tr>`;
            const cells = states.map(state => {
                const count = (f.outcomes || {})[state];
                return Number.isSafeInteger(count) ? button(family, state, count, m.OUTCOME_LABELS[state]) : `<td class="num">${e(m.DASH)}</td>`;
            }).join('');
            const live = activeOf(f);
            const activeCell = live === null ? `<td class="num">${e(m.DASH)}</td>` : button(family, 'active', live, 'active');
            const rate = f.success_rate && Number.isSafeInteger(f.success_rate.denominator) && f.success_rate.denominator > 0
                ? `${m.fmtPercent(f.success_rate.value)}` : m.DASH;
            return `<tr><th scope="row">${e(m.FAMILY_LABELS[family])}</th><td class="num">${e(m.fmtCount(f.requested))}</td>${cells}${activeCell}<td class="num" title="succeeded / (succeeded + partial + failed)">${e(rate)}</td></tr>`;
        }).join('');
        const head = states.map(state => `<th scope="col" class="num">${e(m.OUTCOME_LABELS[state])}</th>`).join('');
        const table = rows ? `<div class="table-scroll dash-table-scroll"><table class="data-table dash-data-table dash-results"><caption class="sr-only">Results by family</caption>`
            + `<thead><tr><th scope="col">Family</th><th scope="col" class="num">Requested</th>${head}<th scope="col" class="num">Active</th><th scope="col" class="num">Success</th></tr></thead><tbody>${rows}</tbody></table></div>` : '';
        return section('results', 'Results by family', {
            hint: 'Success = succeeded / (succeeded + partial + failed). Selecting a count filters the page.', body: shortBlock + table,
        });
    }

    // ── ranking ──────────────────────────────────────────────────────

    function rankingPanel(summary, filters) {
        const m = M();
        const data = m.rankingRows(summary);
        const picker = `<label class="dash-field dash-field--inline"><span class="micro-label">Rank by</span><select class="form-input" data-filter="rankBy" data-focus-key="filter:rankBy">${m.RANK_BY.map(key => option(key, m.RANK_LABELS[key], filters.rankBy === key)).join('')}</select></label>`;
        if (!data) return section('ranking', 'Busiest spaces', { actions: picker, body: unavailable('The ranking is not available.') });
        let body;
        if (!data.rows.length) body = line('No space has activity in this period.');
        else {
            body = C().barList(data.rows.map(row => ({
                key: row.space, name: row.space, value: row.value,
                detail: row.lastActivity ? `last activity ${m.fmtInstant(row.lastActivity)}` : '', hint: 'Filter Analytics to this space.',
            })), { action: 'dash-space', label: m.RANK_LABELS[data.rankBy].toLowerCase() });
            if (data.others && data.others.spaces > 0) body += `<p class="body-small text-muted">${e(m.fmtCount(data.others.spaces))} more space${data.others.spaces === 1 ? '' : 's'}, ${e(m.fmtCount(data.others.value))} in total.</p>`;
        }
        return section('ranking', 'Busiest spaces', { hint: `Top ${m.RANK_LABELS[data.rankBy].toLowerCase()}`, actions: picker, body });
    }

    // ── durations ────────────────────────────────────────────────────

    function quantileLine(label, q) {
        const m = M();
        if (!q.n) return `<div><dt>${e(label)}</dt><dd>${e(m.DASH)}</dd></div>`;
        return `<div><dt>${e(label)}</dt><dd>${e(m.fmtDuration(q.p50))} <span class="text-muted">p50</span> · ${e(m.fmtDuration(q.p95))} <span class="text-muted">p95</span> · ${e(m.fmtDuration(q.max))} <span class="text-muted">max</span><span class="text-muted"> · seconds (3 decimals): ${e(m.fmtDecimal(q.p50, 3))} / ${e(m.fmtDecimal(q.p95, 3))} / ${e(m.fmtDecimal(q.max, 3))}</span></dd></div>`;
    }

    function durationsPanel(summary) {
        const m = M();
        const blocks = m.OP_FAMILIES.map(family => {
            const view = m.distributionView(summary, family);
            if (!view.present) return '';
            if (!view.collected) return `<div class="dash-dist"><h3>${e(m.FAMILY_LABELS[family])}</h3>${line(NF)}</div>`;
            const excluded = view.execution.excluded ? `<p class="body-small text-muted">${e(m.fmtCount(view.execution.excluded))} without a valid duration excluded.</p>` : '';
            const waitExcluded = view.wait.excluded ? `<p class="body-small text-muted">${e(m.fmtCount(view.wait.excluded))} without a valid queue time excluded.</p>` : '';
            return `<div class="dash-dist"><h3>${e(m.FAMILY_LABELS[family])}</h3><dl class="dash-dl dash-dl--stack">${quantileLine(`Execution (n = ${m.fmtCount(view.execution.n)})`, view.execution)}${quantileLine(`Wait in queue (n = ${m.fmtCount(view.wait.n)})`, view.wait)}</dl>`
                + (view.execution.n ? C().histogram(family, view) : '') + excluded + waitExcluded + '</div>';
        }).join('');
        return section('durations', 'Durations', {
            hint: 'Exact quantiles over the filtered operations. Selecting a bar lists its operations.', wide: true,
            body: blocks ? `<div class="dash-dists">${blocks}</div>` : line('No duration in this period.'),
        });
    }

    // ── compaction ───────────────────────────────────────────────────

    function reported(measure) {
        const m = M(), n = Number.isSafeInteger(measure?.reported) ? measure.reported : null;
        const note = n === null ? '' : Number.isSafeInteger(measure?.of) ? `${m.fmtCount(n)} of ${m.fmtCount(measure.of)} reported` : `${m.fmtCount(n)} reported`;
        return note ? ` <span class="text-muted">(${e(note)})</span>` : '';
    }

    // Creations are counted once per distinct Graph job, so their coverage is a job count.
    function jobs(measure) {
        const n = measure && Number.isSafeInteger(measure.reported) ? measure.reported : 0;
        return n ? ` <span class="text-muted">(${e(M().fmtCount(n))} reporting job${n === 1 ? '' : 's'})</span>` : '';
    }

    function compactionPanel(summary) {
        const m = M();
        const data = summary.compaction;
        if (data === undefined) return '';
        const action = `<button type="button" class="btn btn-secondary btn-sm" data-action="dash-inspect" data-family="compaction" data-focus-key="inspect:compaction">Inspect</button>`;
        if (data === null) return section('compaction', 'Compactions', { body: failedSection('section_failed') });
        if (data.collected === false) return section('compaction', 'Compactions', { body: line(NF) });
        const origins = ['automatic', 'manual'].map(origin => {
            const o = data.by_origin && data.by_origin[origin];
            return `<div><dt>${e(m.ORIGIN_LABELS[origin])}</dt><dd>${e(m.fmtCount(o && o.executed))} executed</dd></div>`;
        }).join('');
        const gain = data.gain || {};
        const gainBlock = Number.isSafeInteger(gain.n) && gain.n > 0
            ? `<dl class="dash-dl"><div><dt>Content before</dt><dd>${e(m.fmtBytes(gain.bytes_before))} (${e(Number.isSafeInteger(gain.bytes_before) && gain.bytes_before >= 0 ? m.fmtCount(gain.bytes_before) : m.DASH)} bytes)</dd></div><div><dt>Content after</dt><dd>${e(m.fmtBytes(gain.bytes_after))} (${e(Number.isSafeInteger(gain.bytes_after) && gain.bytes_after >= 0 ? m.fmtCount(gain.bytes_after) : m.DASH)} bytes)</dd></div>`
              + `<div><dt>Gain</dt><dd>${e(m.fmtSigned(gain.gain_bytes, m.fmtBytes))}${gain.ratio === null || gain.ratio === undefined ? '' : ` (${e(m.fmtSigned(Math.round(gain.ratio * 1000) / 10, value => m.fmtDecimal(value, 1)))}%)`}${Math.abs(gain.gain_bytes) >= 1024 ? ` (${e(Number.isSafeInteger(gain.gain_bytes) ? m.fmtSigned(gain.gain_bytes) : m.DASH)} bytes)` : ''}</dd></div></dl>`
              + `<p class="body-small text-muted">Over ${e(m.fmtCount(gain.n))} successful compaction${gain.n === 1 ? '' : 's'} reporting both sizes. An increase stays negative. This is content reduction, not freed storage: preimages and archives are kept.</p>`
            : line('No successful compaction reported content sizes.');
        const spaces = Array.isArray(data.gains_by_space) && data.gains_by_space.length
              ? scroller(`<table class="data-table dash-data-table"><caption class="sr-only">Compaction gain by space</caption><thead><tr><th scope="col">Space</th><th scope="col" class="num">Compactions</th><th scope="col" class="num">Gain</th></tr></thead><tbody>${data.gains_by_space.filter(row => row && typeof row.space_id === 'string' && m.SPACE_ID_RE.test(row.space_id)).map(row => `<tr><th scope="row"><button type="button" class="dash-space-link" data-action="dash-space" data-key="${e(row.space_id)}" data-focus-key="gain:${e(row.space_id)}">${e(row.space_id)}</button></th><td class="num">${e(m.fmtCount(row.n))}</td><td class="num">${e(m.fmtSigned(row.gain_bytes, m.fmtBytes))}${Math.abs(row.gain_bytes) >= 1024 ? ` (${e(Number.isSafeInteger(row.gain_bytes) ? m.fmtSigned(row.gain_bytes) : m.DASH)} bytes)` : ''}</td></tr>`).join('')}</tbody></table>`) : '';
        const bank = data.bank_bytes && Number.isSafeInteger(data.bank_bytes.n) && data.bank_bytes.n > 0
            ? `<p class="body-small text-muted">Whole bank: ${e(m.fmtBytes(data.bank_bytes.before))} → ${e(m.fmtBytes(data.bank_bytes.after))} over ${e(m.fmtCount(data.bank_bytes.n))} operation${data.bank_bytes.n === 1 ? '' : 's'}. Exact bytes: ${e(Number.isSafeInteger(data.bank_bytes.before) ? m.fmtCount(data.bank_bytes.before) : m.DASH)} → ${e(Number.isSafeInteger(data.bank_bytes.after) ? m.fmtCount(data.bank_bytes.after) : m.DASH)}.</p>` : '';
        const body = `<dl class="dash-dl">${origins}<div><dt>Needed</dt><dd>${e(m.fmtCount(data.needed))}</dd></div>`
            + `<div><dt>Files examined</dt><dd>${e(m.fmtMeasure(data.files_examined))}${reported(data.files_examined)}</dd></div>`
            + `<div><dt>Over the limit</dt><dd>${e(m.fmtMeasure(data.files_over_limit))}${reported(data.files_over_limit)}</dd></div>`
            + `<div><dt>Compacted</dt><dd>${e(m.fmtMeasure(data.files_compacted))}${reported(data.files_compacted)}</dd></div></dl>${gainBlock}${bank}${spaces}`;
        return section('compaction', 'Compactions', { hint: 'Before and after sizes of compacted files', actions: action, body });
    }

    // ── LONG ─────────────────────────────────────────────────────────

    function longFamily(family, data, title) {
        const m = M();
        if (data === undefined) return '';
        if (data === null) return `<div class="dash-long"><h3>${e(title)}</h3>${failedSection('section_failed')}</div>`;
        if (data.collected === false) return `<div class="dash-long"><h3>${e(title)}</h3>${line(NF)}</div>`;
        const f = (label, value) => `<div><dt>${e(label)}</dt><dd>${value}</dd></div>`;
        const rate = data.success_rate && data.success_rate.denominator > 0 ? `${m.fmtPercent(data.success_rate.value)} <span class="text-muted">(${e(m.fmtRatioParts(data.success_rate.numerator, data.success_rate.denominator))})</span>` : e(m.DASH);
        const active = data.active ? ['queued', 'running', 'blocked'].map(s => `${m.fmtCount(data.active[s])} ${s}`).join(' · ') : m.DASH;
        const describeQuantiles = value => value?.n ? `${m.fmtDuration(value.p50)} p50 · ${m.fmtDuration(value.p95)} p95 · ${m.fmtDuration(value.max)} max · ${m.fmtCount(value.n)} samples${Number.isSafeInteger(value.excluded) ? ` · ${m.fmtCount(value.excluded)} excluded` : ''} · seconds (3 decimals): ${m.fmtDecimal(value.p50, 3)} / ${m.fmtDecimal(value.p95, 3)} / ${m.fmtDecimal(value.max, 3)}` : `${m.DASH}${Number.isSafeInteger(value?.excluded) ? ` · ${m.fmtCount(value.excluded)} excluded` : ''}`;
        const duration = describeQuantiles(data.execution_s);
        const rows = [
            f('Submitted', e(m.fmtCount(data.requested))), f('Executed', e(m.fmtCount(data.executed))), f('Success rate', rate), f('Active', e(active)),
            f('Documents', `${e(m.fmtMeasure(data.documents))}${reported(data.documents)}`), f('Bytes', `${e(m.fmtMeasure(data.bytes, m.fmtBytes))}${Number.isSafeInteger(data.bytes?.sum) ? ` (${e(m.fmtCount(data.bytes.sum))} bytes)` : ''}${reported(data.bytes)}`),
            f('Entities created', `${e(m.fmtMeasure(data.created_entities))}${jobs(data.created_entities)}`),
            f('Relations created', `${e(m.fmtMeasure(data.created_relations))}${jobs(data.created_relations)}`),
            f('Execution time', duration),
        ];
        if (family === 'long_archive') {
            const delay = describeQuantiles(data.projection_delay_s);
            rows.push(f('Projection delay', e(delay)), f('Attempts', `${e(m.fmtMeasure(data.attempts))}${reported(data.attempts)}`), f('Failed passes', `${e(m.fmtMeasure(data.failed_passes))}${reported(data.failed_passes)}`));
        }
        const shared = Number.isSafeInteger(data.shared_job_operations) && data.shared_job_operations > 0
            ? `<p class="body-small text-muted">${e(m.fmtCount(data.shared_job_operations))} operations share a Graph job: their new entities and relations are counted once.</p>` : '';
        const errors = data.errors && typeof data.errors === 'object' && Object.keys(data.errors).length
            ? `<ul class="dash-chips" aria-label="Error codes">${Object.keys(data.errors).sort().map(code => `<li title="${e(code)}">${e(m.codeLabel(code))} <span class="mono-data">${e(m.fmtCount(data.errors[code]))}</span></li>`).join('')}</ul>` : '';
        const inspect = `<button type="button" class="btn btn-secondary btn-sm" data-action="dash-inspect" data-family="${e(family)}" data-focus-key="inspect:${e(family)}">Inspect</button>`;
        return `<div class="dash-long"><div class="dash-long-head"><h3>${e(title)}</h3>${inspect}</div><dl class="dash-dl dash-dl--stack">${rows.join('')}</dl>${shared}${errors}</div>`;
    }

    function longPanel(summary) {
        const m = M();
        const data = summary.long;
        if (data === undefined) return '';
        if (data === null) return section('long', 'LONG memory', { body: failedSection('section_failed') });
        let destinations = '';
        if (Array.isArray(data.destinations) && data.destinations.length) {
            destinations = `<details class="dash-destinations" data-details="destinations"><summary>Graph volumes (${e(m.fmtCount(data.destinations.length))} destination${data.destinations.length === 1 ? '' : 's'})</summary>`
                + `<p class="body-small text-muted">Snapshots, not creations in the period. A destination shared by several spaces is listed once.</p>`
                + `<div class="table-scroll dash-table-scroll"><table class="data-table dash-data-table"><caption class="sr-only">Graph volumes by destination</caption><thead><tr><th scope="col">Destination</th><th scope="col" class="num">Documents</th><th scope="col" class="num">Entities</th><th scope="col" class="num">Relations</th><th scope="col">As of</th></tr></thead><tbody>`
                + data.destinations.filter(d => d && typeof d === 'object').map(d => `<tr><th scope="row"><span class="mono-data" title="${e(d.destination)}">${e(String(d.destination || '').slice(0, 14))}</span></th><td class="num">${e(m.fmtCount(d.documents))}</td><td class="num">${e(m.fmtCount(d.entities))}</td><td class="num">${e(m.fmtCount(d.relations))}</td><td>${instant(d.as_of)}</td></tr>`).join('')
                + `</tbody></table></div>${Number.isSafeInteger(data.destinations_omitted) && data.destinations_omitted > 0 ? `<p class="body-small text-muted">${e(m.fmtCount(data.destinations_omitted))} more not listed.</p>` : ''}</details>`;
        }
        return section('long', 'LONG memory', {
            hint: 'Documents and MID archives are separate: separate jobs, outcomes and destinations.',
            body: `<div class="dash-longs">${longFamily('long_document', data.documents, 'Documents')}${longFamily('long_archive', data.archives, 'MID archives')}</div>${destinations}`,
        });
    }

    // ── matrix ───────────────────────────────────────────────────────

    function matrixPanel(summary, ui, options) {
        const m = M();
        const view = m.heatmapView(summary);
        if (!view) return section('matrix', 'Space activity', { body: unavailable('The space matrix is not available.'), wide: true });
        if (!view.rows.length) return section('matrix', 'Space activity', { body: line('No space has activity in this period.'), wide: true });
        const legend = [0, 1, 2, 3, 4].map(level => `<li><span class="dash-heat-key dash-heat-${level}" aria-hidden="true"></span>${level === 0 ? 'none' : level === 4 ? 'most' : ''}</li>`).join('');
        const omitted = view.omitted ? `<p class="body-small text-muted">${e(m.fmtCount(view.omitted))} more space${view.omitted === 1 ? '' : 's'} not shown.</p>` : '';
        return section('matrix', 'Space activity', {
            hint: `Operations finished per space and bucket, busiest first (top ${m.fmtCount(view.rows.length)})`, wide: true,
            body: C().heatmap(summary, view, { selected: ui.cell, timeZone: options.timeZone }) + `<ul class="dash-heat-legend" aria-label="Intensity">${legend}</ul>${omitted}`,
        });
    }

    // ── backlog ──────────────────────────────────────────────────────

    function backlogPanel(summary, filters, options) {
        const m = M();
        const data = summary.backlog;
        if (data === undefined) return '';
        if (data === null) return section('backlog', 'Backlog and sizes', { body: failedSection('section_failed') });
        const items = m.backlogItems(summary, options);
        if (!items) return section('backlog', 'Backlog and sizes', { body: line(NF) });
        const grid = `<dl class="dash-dl dash-dl--grid">${items.map(item => `<div><dt>${e(item.label)}</dt><dd>${e(item.display)}${item.note ? `<span class="body-small text-muted"> · ${e(item.note)}</span>` : ''}</dd></div>`).join('')}</dl>`;
        const exactBytes = value => Number.isSafeInteger(value) && value >= 0 ? m.fmtCount(value) : m.DASH;
        const byteTotals = `<p>SHORT snapshot bytes: ${e(exactBytes(data.short_bytes?.value))} · MID snapshot bytes: ${e(exactBytes(data.mid_bytes?.value))}</p>`;
        const ageAtRead = value => {
            const start = Date.parse(value), end = Date.parse(summary.as_of);
            return Number.isFinite(start) && Number.isFinite(end) && end >= start ? m.fmtDuration((end - start) / 1000) : m.DASH;
        };
        const ages = `<dl class="dash-dl"><div><dt>Reported oldest pending timestamp age at read</dt><dd>${e(ageAtRead(data.oldest_pending_at?.value))}</dd></div><div><dt>Reported oldest archive timestamp age at read</dt><dd>${e(ageAtRead(data.archive_oldest_at?.value))}</dd></div></dl><p>Age uses the summary read time and the latest available samples; their individual sample times are unavailable and the backlog may have changed.</p>`;
        const sizes = Array.isArray(data.sizes) && data.sizes.length
            ? `<div class="table-scroll dash-table-scroll"><table class="data-table dash-data-table"><caption class="sr-only">Sizes by space</caption><thead><tr><th scope="col">Space</th><th scope="col" class="num">SHORT</th><th scope="col" class="num">MID</th><th scope="col" class="num">MID files</th></tr></thead><tbody>`
              + data.sizes.filter(row => row && typeof row.space_id === 'string' && m.SPACE_ID_RE.test(row.space_id)).map(row => `<tr><th scope="row"><button type="button" class="dash-space-link" data-action="dash-space" data-key="${e(row.space_id)}" data-focus-key="size:${e(row.space_id)}">${e(row.space_id)}</button></th>`
                  + `<td class="num">${e(m.fmtBytes(row.short_bytes))} (${e(exactBytes(row.short_bytes))} bytes)${change(row.short_bytes_change, m.fmtBytes)}${Number.isSafeInteger(row.short_bytes_change) ? ` (${e(m.fmtSigned(row.short_bytes_change))} bytes)` : ''}</td><td class="num">${e(m.fmtBytes(row.mid_bytes))} (${e(exactBytes(row.mid_bytes))} bytes)${change(row.mid_bytes_change, m.fmtBytes)}${Number.isSafeInteger(row.mid_bytes_change) ? ` (${e(m.fmtSigned(row.mid_bytes_change))} bytes)` : ''}</td><td class="num">${e(m.fmtCount(row.mid_files))}${change(row.mid_files_change, m.fmtCount)}</td></tr>`).join('')
              + `</tbody></table></div><p class="body-small text-muted">Snapshots taken hourly. Change is since the start of the period when both snapshots exist.</p>` : '';
        const link = filters.space
            ? `<p class="body-small"><a href="${e('#/spaces/' + encodeURIComponent(filters.space) + '/documents/jobs')}" data-focus-key="archive-jobs">Open LONG ingestion jobs of ${e(filters.space)}</a></p>`
            : '<p class="body-small text-muted">Select a space to open its LONG ingestion jobs and MID archive projections.</p>';
        return section('backlog', 'Backlog and sizes', { hint: 'Snapshots, not totals over the period', body: grid + byteTotals + ages + link + sizes });
    }

    function change(value, format) {
        const m = M();
        return Number.isFinite(value) && value !== 0 ? `<span class="body-small text-muted"> ${e(m.fmtSigned(value, format))}</span>` : '';
    }

    // ── service (admin only: drawn only when the server returned it) ──

    function servicePanel(summary, ui, options) {
        const m = M();
        const data = summary.service;
        if (data === undefined) return '';
        const open = ui.open && ui.open.includes('service') ? ' open' : '';
        if (data === null) return `<details class="dash-service" data-details="service"${open}><summary>Service diagnostics</summary>${failedSection('section_failed')}</details>`;
        if (data.collected === false) return `<details class="dash-service" data-details="service"${open}><summary>Service diagnostics</summary>${line(NF)}</details>`;
        const process = data.process || {};
        const fresh = data.freshness || {};
        const overview = `<dl class="dash-dl"><div><dt>Server uptime</dt><dd>${e(m.fmtDuration(process.uptime_s))}</dd></div><div><dt>Server starts in the period</dt><dd>${e(m.fmtCount(process.writer_starts))}</dd></div>`
            + `<div><dt>Last durable write</dt><dd>${instant(fresh.last_durable_at)}</dd></div><div><dt>Last seal</dt><dd>${instant(fresh.last_seal_at)}</dd></div><div><dt>Last snapshot</dt><dd>${instant(fresh.last_snapshot_at)}</dd></div>`
            + `<div><dt>Dropped (instance)</dt><dd>${e(m.fmtCount(data.dropped_instance_records))}</dd></div><div><dt>Not yet durable (instance)</dt><dd>${e(m.fmtCount(data.pending_instance_records))}</dd></div></dl>`;
        const deps = data.dependencies && typeof data.dependencies === 'object' ? Object.keys(data.dependencies).sort() : [];
        const depTable = deps.length ? `<div class="table-scroll dash-table-scroll"><table class="data-table dash-data-table"><caption class="sr-only">Dependency samples</caption><thead><tr><th scope="col">Dependency</th><th scope="col">Latest</th><th scope="col">At</th><th scope="col">Samples</th></tr></thead><tbody>${deps.map(name => {
            const d = data.dependencies[name] || {};
            const samples = d.samples && typeof d.samples === 'object' ? Object.keys(d.samples).sort().map(k => `${e(k)} ${e(m.fmtCount(d.samples[k]))}`).join(' · ') : '';
            return `<tr><th scope="row">${e(name)}</th><td>${dot(d.latest === 'ok' ? 'ok' : 'warn', d.latest)}</td><td>${instant(d.latest_at)}</td><td>${samples}</td></tr>`;
        }).join('')}</tbody></table></div>` : '';
        const paths = data.paths && typeof data.paths === 'object' ? Object.keys(data.paths).sort() : [];
        const pathTable = paths.length ? `<div class="table-scroll dash-table-scroll"><table class="data-table dash-data-table"><caption class="sr-only">HTTP requests by path bucket</caption><thead><tr><th scope="col">Path</th><th scope="col" class="num">Requests</th><th scope="col" class="num">4xx</th><th scope="col" class="num">5xx</th><th scope="col" class="num">Avg latency</th><th scope="col" class="num">p95 bucket</th></tr></thead><tbody>${paths.map(path => {
            const p = data.paths[path] || {};
            return `<tr><th scope="row"><span class="mono-data">${e(path)}</span></th><td class="num">${e(m.fmtCount(p.requests))}</td><td class="num">${e(m.fmtCount(p.errors_4xx))}</td><td class="num">${e(m.fmtCount(p.errors_5xx))}</td><td class="num">${e(Number.isFinite(p.latency_ms_avg) ? m.fmtDecimal(p.latency_ms_avg, 1) + ' ms' : m.DASH)}</td><td class="num">${e(Number.isFinite(p.latency_ms_p95_bucket) ? '≤ ' + m.fmtCount(p.latency_ms_p95_bucket) + ' ms' : m.DASH)}</td></tr>`;
        }).join('')}</tbody></table></div>${data.paths_omitted ? `<p class="body-small text-muted">${e(m.fmtCount(data.paths_omitted))} more path buckets not listed.</p>` : ''}` : '';
        return `<details class="dash-service" data-details="service"${open}><summary>Service diagnostics <span class="text-muted">· administrators only</span></summary>`
            + `<p class="body-small text-muted">Process counters and hourly dependency samples. Requests refused before the metrics layer (failed authentication) are not counted. No availability figure is derived.</p>${overview}${depTable}${pathTable}</details>`;
    }

    // ── operations table ─────────────────────────────────────────────

    // `page`: { state: 'loading'|'ok'|'unavailable'|'error'|'skipped', rows, hasNext, index, message, stale }.
    function operationsPanel(filters, table, page, spaces, options = {}) {
        const m = M();
        const off = options.disabled ? ' disabled' : '';
        const origins = option('', 'Any origin', !table.origin) + m.ORIGINS.map(o => option(o, m.ORIGIN_LABELS[o], table.origin === o)).join('');
        const sizes = m.PAGE_SIZES.map(n => option(String(n), `${n} rows`, table.limit === n)).join('');
        const chips = [];
        if (table.family) chips.push(`<button type="button" class="dash-chip" data-action="dash-clear-table" data-field="family" data-focus-key="clear-family" aria-label="${e('Clear the family filter: ' + m.FAMILY_LABELS[table.family])}">${e(m.FAMILY_LABELS[table.family])} <span aria-hidden="true">×</span></button>`);
        if (table.space) chips.push(`<button type="button" class="dash-chip" data-action="dash-clear-table" data-field="space" data-focus-key="clear-space" aria-label="${e('Clear the space filter: ' + table.space)}">${e(table.space)} <span aria-hidden="true">×</span></button>`);
        if (table.range) chips.push(`<button type="button" class="dash-chip" data-action="dash-clear-table" data-field="range" data-focus-key="clear-range" aria-label="${e('Clear the range filter: ' + table.range.label)}">${e(table.range.label)} <span aria-hidden="true">×</span></button>`);
        if (table.minDuration !== null || table.maxDuration !== null) {
            const label = `Duration ${table.minDuration !== null ? m.fmtDuration(table.minDuration) : '0 s'}${table.maxDuration !== null ? ' to ' + m.fmtDuration(Math.ceil(table.maxDuration)) : ' or more'}`;
            chips.push(`<button type="button" class="dash-chip" data-action="dash-clear-table" data-field="duration" data-focus-key="clear-duration" aria-label="${e('Clear the duration filter: ' + label)}">${e(label)} <span aria-hidden="true">×</span></button>`);
        }
        const controls = `<div class="dash-table-controls"><label class="dash-field dash-field--inline"><span class="micro-label">Origin</span><select class="form-input" data-filter="origin" data-focus-key="filter:origin"${off}>${origins}</select></label>`
            + `<label class="dash-field dash-field--inline"><span class="micro-label">Rows</span><select class="form-input" data-filter="limit" data-focus-key="filter:limit"${off}>${sizes}</select></label>${chips.length ? `<div class="dash-chips">${chips.join('')}</div>` : ''}</div>`;
        let body;
        if (page.state === 'skipped') body = line('SHORT admissions are not operations: choose another family to list operations.');
        else if (page.state === 'loading') body = loading('Loading operations…');
        else if (page.state === 'unavailable') body = unavailable(page.message);
        else if (page.state === 'error') body = `<div class="dash-state dash-state-error" role="status"><p>${e(page.message || 'Operations could not be read.')}</p><button type="button" class="btn btn-secondary btn-sm" data-action="dash-retry" data-focus-key="retry">Retry</button></div>`;
        else if (!page.rows.length) body = line('No operation matches these filters.');
        else {
            const rows = page.rows.map((row, i) => operationRow(row, i)).join('');
            body = `<div class="table-scroll dash-ops-scroll"><table class="data-table dash-ops-table"><caption class="sr-only">Operations, newest first</caption>`
                + `<thead><tr><th scope="col">Space</th><th scope="col">Family</th><th scope="col">Origin</th><th scope="col">State</th><th scope="col">Time</th><th scope="col" class="num">Duration</th><th scope="col">Volume</th><th scope="col">Result</th><th scope="col"><span class="sr-only">Details</span></th></tr></thead><tbody>${rows}</tbody></table></div>`;
        }
        const stale = page.stale ? `<p class="dash-stale body-small" role="status">${dot('warn', 'Refresh failed: showing the last page')}</p>` : '';
        const pager = page.state === 'ok' || page.state === 'error' && page.rows && page.rows.length
            ? `<div class="dash-pager"><button type="button" class="btn btn-secondary btn-sm" data-action="dash-newer" data-focus-key="pager:newer"${page.index > 0 ? '' : ' disabled'}>Newer</button>`
              + `<span class="body-small text-muted" role="status">Page ${e(m.fmtCount(page.index + 1))}</span>`
              + `<button type="button" class="btn btn-secondary btn-sm" data-action="dash-older" data-focus-key="pager:older"${page.hasNext ? '' : ' disabled'}>Older</button></div>` : '';
        return section('operations', 'Operations', {
            hint: 'Newest first. Active and failed operations are marked.', wide: true, body: controls + stale + body + pager,
        });
    }

    function operationRow(row, index) {
        const m = M();
        const severity = row.severity === 'active' ? 'warn' : row.severity;
        const result = row.error ? `<span title="${e(row.error)}">${e(m.codeLabel(row.error))}</span>` : row.reason ? `<span title="${e(row.reason)}">${e(m.codeLabel(row.reason))}</span>` : e(m.DASH);
        const space = row.space ? `<button type="button" class="dash-space-link" data-action="dash-space" data-key="${e(row.space)}" data-focus-key="op-space:${e(row.key)}">${e(row.space)}</button>` : e(m.DASH);
        return `<tr class="dash-op-row${row.active ? ' dash-op-row--active' : ''}${row.state === 'failed' ? ' dash-op-row--failed' : ''}" data-key="${e(row.key)}">`
            + `<th scope="row">${space}</th><td>${e(row.familyLabel)}</td><td>${e(row.origin ? m.ORIGIN_LABELS[row.origin] : m.DASH)}</td>`
            + `<td>${dot(SEVERITY_DOT[severity] || 'neutral', row.stateLabel)}</td><td>${instant(row.when)}</td><td class="num">${e(m.fmtDuration(row.duration))}</td><td>${e(row.volume)}</td><td>${result}</td>`
            + `<td class="actions"><button type="button" class="btn btn-secondary btn-sm" data-action="dash-op" data-index="${index}" data-focus-key="op:${e(row.key)}" aria-label="${e(`Details of ${row.familyLabel.toLowerCase()} ${row.op} in ${row.space || 'unknown space'}`)}">Details</button></td></tr>`;
    }

    // Drawer body: every recorded field, then the existing places that explain the operation.
    function operationDetail(row, identity) {
        const m = M();
        const times = [['Queued', row.queuedAt], ['Started', row.startedAt], ['Finished', row.finishedAt]];
        const dl = (label, value) => `<div><dt>${e(label)}</dt><dd>${value}</dd></div>`;
        const fields = [
            dl('Family', e(row.familyLabel)), dl('State', dot(SEVERITY_DOT[row.severity === 'active' ? 'warn' : row.severity] || 'neutral', row.stateLabel)),
            dl('Space', row.space ? e(row.space) : e(m.DASH)),
            dl('Operation', `<span class="mono-data">${e(row.op)}</span>`),
            ...(row.parent ? [dl('Parent operation', `<span class="mono-data">${e(row.parent)}</span>`)] : []),
            dl('Origin', e(row.origin ? m.ORIGIN_LABELS[row.origin] : m.DASH)), dl('Channel', e(row.channel || m.DASH)), dl('Requested by', e(row.requestedBy || m.DASH)),
            ...times.map(([label, value]) => dl(label, instant(value))),
            dl('Execution time', e(m.fmtDuration(row.duration))), dl('Wait in queue', e(m.fmtDuration(row.wait))), dl('Attempts', e(m.fmtCount(row.attempts))),
            dl('Error', row.error ? `${e(m.codeLabel(row.error))} <span class="mono-data text-muted">${e(row.error)}</span>` : e(m.DASH)),
            dl('Reason', row.reason ? `${e(m.codeLabel(row.reason))} <span class="mono-data text-muted">${e(row.reason)}</span>` : e(m.DASH)),
        ].join('');
        const measures = row.measures.length ? `<h3>Recorded measures</h3><dl class="dash-dl dash-dl--stack">${row.measures.map(item => dl(item.label, e(item.value))).join('')}</dl>` : '<p class="body-small text-muted">No measure was recorded for this operation.</p>';
        const links = [];
        if (row.space) {
            const base = '/spaces/' + encodeURIComponent(row.space);
            const go = (route, label) => `<a href="#${e(route)}" data-action="dash-go" data-route="${e(route)}">${e(label)}</a>`;
            links.push(go(base, 'Open space'));
            if (row.family === 'consolidation' && !(identity && identity.readOnly)) links.push(go(base + '/consolidation', 'Open Consolidation'));
            if (row.family === 'long_document' || row.family === 'long_archive') links.push(go(base + '/documents/jobs', 'Open LONG ingestion jobs'));
        }
        return `<dl class="dash-dl dash-dl--stack">${fields}</dl>${measures}${links.length ? `<p class="dash-links">${links.join(' · ')}</p>` : ''}`
            + '<p class="body-small text-muted">Recorded analytics, derived and non-authoritative: the operation\'s own pages remain the reference.</p>';
    }

    function analyticsPanel(chart, summary, filters, ui, options) {
        const m = M(), values = chart.rows.flatMap(row => row.values.map(value => value.value)).filter(Number.isFinite);
        const max = Math.max(1, ...values);
        const display = value => value === null ? 'Unavailable' : chart.unit === 'bytes' ? m.fmtBytes(value)
            : chart.unit === 'seconds' ? `${m.fmtDecimal(value, 2)} s` : m.fmtCount(value);
        let rows = chart.rows.map(row => `<div class="dash-analytics-row"><strong>${e(row.label)}</strong><div>${row.values.map((item, i) => {
            const value = display(item.value), label = `${row.label}, ${item.label}: ${value} ${chart.unit}`;
            const action = item.noDrill ? '' : row.from && row.to ? 'dash-analytics-day' : item.family || row.family || row.space ? 'dash-analytics-drill' : '';
            const content = `<span>${e(item.label)}</span><span class="dash-analytics-track" aria-hidden="true"><span class="dash-analytics-fill dash-analytics-color-${i % 4}" style="width:${item.value === null ? 0 : item.value / max * 100}%"></span></span><strong>${e(value)}</strong>`;
            return action && item.value !== null ? `<button class="dash-analytics-mark" type="button" data-action="${action}" data-from="${e(row.from || '')}" data-to="${e(row.to || '')}" data-family="${e(item.family || row.family || '')}" data-outcome="${e(item.outcome || row.outcome || '')}" data-space="${e(row.space || '')}" aria-label="${e(label + '. Open activity.')}">${content}</button>` : `<div class="dash-analytics-mark" aria-label="${e(label)}">${content}</div>`;
        }).join('')}</div></div>`).join('');
        if (['operations', 'tokens'].includes(chart.id) && chart.rows.length) {
            const totals = chart.rows.map(row => { const sum = row.values.every(item => item.value !== null) ? row.values.reduce((total, item) => total + item.value, 0) : null; return Number.isSafeInteger(sum) ? sum : null; });
            const scale = Math.max(1, ...totals.filter(Number.isFinite));
            const legend = chart.rows[0].values.map((item, i) => `<span><i class="dash-analytics-color-${i}" aria-hidden="true"></i>${e(item.label)}</span>`).join('');
            rows = `<div class="dash-analytics-legend">${legend}</div><div class="dash-analytics-daily-scroll"><div class="dash-analytics-daily">` + chart.rows.map((row, index) => {
                const total = totals[index], label = `${row.label}: ${row.values.map(item => `${item.label} ${display(item.value)}`).join(', ')}${row.coverage || ''}.`;
                const dayLabel = m.bucketLabel(`${row.label.slice(0, 10)}T00:00:00Z`, 'day', {});
                const content = `<strong>${e(total === null ? m.DASH : display(total))}</strong><span class="dash-analytics-daily-stack" aria-hidden="true">${row.values.map((item, i) => `<i class="dash-analytics-color-${i}" style="height:${item.value === null ? 0 : item.value / scale * 100}%"></i>`).join('')}</span><span>${e(dayLabel)}</span>${row.coverageShort ? `<small>${e(row.coverageShort)}</small>` : ''}`;
                return total === null ? `<div class="dash-analytics-day" aria-label="${e(label)}">${content}</div>`
                    : `<button class="dash-analytics-day" type="button" data-action="dash-analytics-day" data-from="${e(row.from || '')}" data-to="${e(row.to || '')}" data-family="${e(row.family || '')}" data-outcome="${e(row.outcome || '')}" aria-label="${e(label + ' Open activity.')}">${content}</button>`;
            }).join('') + '</div></div>';
        } else if (chart.id === 'results' && chart.rows.length) {
            const totals = chart.rows.map(row => { const sum = row.values.every(item => item.value !== null) ? row.values.reduce((total, item) => total + item.value, 0) : null; return Number.isSafeInteger(sum) ? sum : null; });
            const scale = Math.max(1, ...totals.filter(Number.isFinite));
            const legend = chart.rows[0].values.map((item, i) => `<span><i class="dash-analytics-color-${i}" aria-hidden="true"></i>${e(item.label)}</span>`).join('');
            rows = `<div class="dash-analytics-results"><div class="dash-analytics-legend">${legend}</div>` + chart.rows.map((row, index) => {
                const total = totals[index], label = `${row.label}: ${row.values.map(item => `${item.label} ${display(item.value)}`).join(', ')}.`;
                const content = `<span>${e(row.label)}</span><span class="dash-analytics-stack" aria-hidden="true">${row.values.map((item, i) => `<i class="dash-analytics-color-${i}" style="width:${item.value === null ? 0 : item.value / scale * 100}%"></i>`).join('')}</span><strong>${e(display(total))}</strong>`;
                return total === null ? `<div class="dash-analytics-stack-row" aria-label="${e(label)}">${content}</div>`
                    : `<button class="dash-analytics-stack-row" type="button" data-action="${row.from ? 'dash-analytics-day' : 'dash-analytics-drill'}" data-from="${e(row.from || '')}" data-to="${e(row.to || '')}" data-family="${e(row.family || '')}" data-outcome="${e(row.outcome || '')}" aria-label="${e(label + ' Open activity.')}">${content}</button>`;
            }).join('') + '</div>';
        }
        const cons = summary.families?.consolidation || {}, tokens = cons.tokens || {};
        const tokenTotal = m.TERMINAL.every(state => Number.isSafeInteger(cons.outcomes?.[state])) ? m.TERMINAL.reduce((sum, state) => sum + cons.outcomes[state], 0) : null;
        const measure = value => `${e(m.fmtMeasure(value))} ${e(m.measureCoverage(value))}`;
        const facts = items => `<dl class="dash-dl">${items.map(([label, value]) => `<div><dt>${e(label)}</dt><dd>${value}</dd></div>`).join('')}</dl>`;
        const average = m.kpiTiles(summary).find(tile => tile.key === 'notes_per_consolidation');
        const allStates = () => scroller(`<table class="data-table dash-data-table"><caption>All terminal and active states</caption><thead><tr><th>Family</th><th>Executed</th>${[...m.TERMINAL, ...m.ACTIVE].map(state => `<th>${e(m.OUTCOME_LABELS[state])}</th>`).join('')}</tr></thead><tbody>${m.OP_FAMILIES.filter(family => own(summary.families, family)).map(family => `<tr><th scope="row">${e(m.FAMILY_LABELS[family])}</th><td>${e(m.fmtCount(summary.families[family]?.executed))}</td>${m.TERMINAL.map(state => `<td>${e(m.fmtCount(summary.families[family]?.outcomes?.[state]))}</td>`).join('')}${m.ACTIVE.map(state => `<td>${e(m.fmtCount(summary.families[family]?.active?.[state]))}</td>`).join('')}</tr>`).join('')}</tbody></table>`);
        const region = (id, content) => `<div id="${id}">${content}</div>`;
        const details = {
            operations: () => region('dashTimeline', chart.error ? failedSection(chart.error) : timelinePanel(summary, ui, options)), results: () => region('dashResults', resultsPanel(summary) + allStates()),
            durations: () => region('dashDurations', durationsPanel(summary)), ranking: () => region('dashRanking', chart.error ? failedSection(chart.error) : rankingPanel(summary, filters)) + region('dashMatrix', matrixPanel(summary, ui, options)),
            notes: () => resultsPanel(summary) + facts([['Selected', measure(cons.notes_total)], ['Processed', measure(cons.notes_processed)], ['Discarded', measure(cons.notes_discarded)], ['Batches completed', measure(cons.batches_completed)], ['Batches total', measure(cons.batches_total)], ['Notes per consolidation', e(`${average.display} ${average.detail} ${average.previous?.display ? '· previous ' + average.previous.display : average.previous?.note || ''}`)]]),
            tokens: () => facts([['Prompt tokens', e(m.fmtCount(tokens.prompt))], ['Completion tokens', e(m.fmtCount(tokens.completion))], ['Reporting operations', e(tokenTotal === null ? m.fmtCount(tokens.reported) : `${m.fmtCount(tokens.reported)} of ${m.fmtCount(tokenTotal)} terminal operations`)], ['Completion tokens per operation second', e(tokens.completion_per_second == null ? m.DASH : `${m.fmtDecimal(tokens.completion_per_second, 2)} tokens/s`)]]),
            pending: () => region('dashBacklog', backlogPanel(summary, filters, options)), sizes: () => backlogPanel(summary, filters, options),
            compaction: () => region('dashCompaction', compactionPanel(summary)), long: () => region('dashLong', longPanel(summary)),
        };
        const extra = details[chart.id] ? `<details data-details="analytics-${e(chart.id)}"${ui.open?.includes(`analytics-${chart.id}`) ? ' open' : ''}><summary>Details</summary>${details[chart.id]()}</details>` : '';
        return section(`analytics-${chart.id}`, chart.title, { body: (chart.error ? failedSection(chart.error) : rows + (chart.unavailable ? line(chart.unavailable) : '') + (chart.note ? line(chart.note) : '')) + extra });
    }

    globalThis.PortalDashboardPanels = Object.freeze({
        section, line, loading, unavailable, failedSection,
        filterBar, scopeLine, coverageBanner, kpiRow, timelinePanel, resultsPanel, rankingPanel, durationsPanel,
        compactionPanel, longPanel, matrixPanel, backlogPanel, servicePanel, operationsPanel, operationRow, operationDetail, analyticsPanel,
    });
})();
