/** Statistical Dashboard charts (#698, contract §10): pure string builders for
 * the SVG/HTML chart primitives. No library, no remote asset, no DOM access and
 * no inline script; every dynamic value is escaped at its sink. Each interactive
 * element is a real control carrying a `data-action`, an accessible name that
 * states its value, and a table equivalent is always rendered next to it by the
 * panels (keyboard and screen-reader parity). */
(function () {
    'use strict';

    const M = () => globalThis.PortalDashboardModel;
    const e = value => esc(value == null ? '' : String(value));

    // ── scales ───────────────────────────────────────────────────────

    function niceCeil(value) {
        if (!(value > 1)) return 1;
        if (value <= 2) return 2;
        const power = 10 ** Math.floor(Math.log10(value));
        for (const step of [1, 2, 5, 10]) if (value <= step * power) return step * power;
        return 10 * power;
    }

    function ticks(top) {
        const mid = top / 2;
        return top >= 2 && Number.isInteger(mid) ? [top, mid, 0] : [top, 0];
    }

    // ── sparkline ────────────────────────────────────────────────────

    function sparkline(values, label) {
        if (!Array.isArray(values) || values.length < 2 || !values.every(Number.isFinite)) return '';
        const w = 96, h = 28, pad = 2;
        const peak = Math.max(...values, 1);
        const step = (w - pad * 2) / (values.length - 1);
        const point = (value, i) => `${(pad + i * step).toFixed(1)},${(h - pad - (value / peak) * (h - pad * 2)).toFixed(1)}`;
        const line = values.map(point).join(' ');
        const area = `${pad},${h - pad} ${line} ${(pad + (values.length - 1) * step).toFixed(1)},${h - pad}`;
        const total = values.reduce((sum, value) => sum + value, 0);
        const name = `${label}: ${total} in the period, peak ${Math.max(...values)} per bucket`;
        return `<svg class="dash-spark" viewBox="0 0 ${w} ${h}" role="img" aria-label="${e(name)}" focusable="false">`
            + `<polygon class="dash-spark-area" points="${area}"/><polyline class="dash-spark-line" points="${line}"/></svg>`;
    }

    // ── timeline (two lanes: notes are not operations, units never mix) ──

    const LANE_W = 20;
    const LANE_H = 100;

    function lane({ id, title, unit, series, buckets }) {
        const visible = series.filter(item => item.visible && item.values);
        if (!visible.length) return '';
        const totals = buckets.map((_, i) => visible.reduce((sum, item) => sum + item.values[i], 0));
        const top = niceCeil(Math.max(...totals, 0));
        const bars = buckets.map((_, i) => {
            let base = LANE_H;
            return visible.map(item => {
                const count = item.values[i];
                if (!count) return '';
                const height = Math.max(2, (count / top) * LANE_H);
                base -= height;
                return `<rect class="dash-bar dash-fam-${e(item.family)}" x="${i * LANE_W + 3}" y="${base.toFixed(2)}" width="${LANE_W - 6}" height="${height.toFixed(2)}"/>`;
            }).join('');
        }).join('');
        const axis = ticks(top).map(value => `<span>${e(M().fmtCount(value))}</span>`).join('');
        const grid = ticks(top).map(value => `<line class="dash-gridline" x1="0" x2="${buckets.length * LANE_W}" y1="${(LANE_H - (value / top) * LANE_H).toFixed(2)}" y2="${(LANE_H - (value / top) * LANE_H).toFixed(2)}"/>`).join('');
        return `<div class="dash-lane" data-lane="${e(id)}"><div class="dash-lane-title"><span>${e(title)}</span><span class="text-muted">${e(unit)}</span></div>`
            + `<div class="dash-lane-plot"><div class="dash-yaxis" aria-hidden="true">${axis}</div>`
            + `<svg class="dash-lane-svg" viewBox="0 0 ${buckets.length * LANE_W} ${LANE_H}" preserveAspectRatio="none" aria-hidden="true" focusable="false">${grid}${bars}</svg></div></div>`;
    }

    function bucketText(summary, series, index, options) {
        const m = M();
        const parts = series.filter(item => item.visible).map(item => `${item.label} ${item.values ? m.fmtCount(item.values[index]) : 'not collected'}`);
        return `${m.bucketLabel(summary.window.buckets[index], summary.window.bucket, { ...options, long: true })}: ${parts.join(', ') || 'no series selected'}`;
    }

    const readout = rest => `<p class="dash-readout body-small" data-readout-target data-rest="${e(rest)}" role="status" aria-live="polite">${e(rest)}</p>`;

    // `ui`: { hidden: family[], selected: bucket index | null, timeZone }.
    function timeline(summary, ui) {
        const m = M();
        const options = { timeZone: ui && ui.timeZone };
        const hidden = ui && Array.isArray(ui.hidden) ? ui.hidden : [];
        const series = m.timelineSeries(summary, hidden);
        const buckets = summary.window.buckets;
        const notes = series.filter(item => item.family === 'short');
        const ops = series.filter(item => item.family !== 'short');
        const legend = series.map(item => {
            const total = item.values ? item.values.reduce((sum, value) => sum + value, 0) : null;
            return `<button type="button" class="dash-series-toggle" data-action="dash-series" data-family="${e(item.family)}" data-focus-key="series:${e(item.family)}" aria-pressed="${item.visible ? 'true' : 'false'}">`
                + `<span class="dash-swatch dash-fam-${e(item.family)}" aria-hidden="true"></span><span>${e(item.label)}</span>`
                + `<span class="dash-series-total">${item.values ? e(m.fmtCount(total)) : e(m.DASH)}</span></button>`;
        }).join('');
        const lanes = lane({ id: 'notes', title: 'Notes received', unit: 'notes per bucket', series: notes, buckets })
            + lane({ id: 'operations', title: 'Operations finished', unit: 'operations per bucket', series: ops, buckets });
        const selected = ui && Number.isInteger(ui.selected) ? ui.selected : null;
        const rove = selected !== null && selected < buckets.length ? selected : buckets.length - 1;
        const cells = buckets.map((_, i) => {
            const label = bucketText(summary, series, i, options);
            return `<button type="button" class="dash-bucket${selected === i ? ' is-selected' : ''}" data-action="dash-bucket" data-index="${i}"`
                + ` data-roving-item data-focus-key="bucket:${i}" tabindex="${i === rove ? '0' : '-1'}" aria-pressed="${selected === i ? 'true' : 'false'}"`
                + ` data-readout="${e(label)}" aria-label="${e(label + '. Press Enter to open its operations.')}"></button>`;
        }).join('');
        const every = buckets.length > 24 ? 5 : buckets.length > 12 ? 4 : 1;
        const labels = buckets.map((value, i) => `<span${i % every === 0 ? '' : ' class="dash-xlabel-skip"'}>${e(m.bucketLabel(value, summary.window.bucket, options))}</span>`).join('');
        const zone = summary.window.bucket === 'day' ? 'Daily buckets are UTC days.'
            : `Hourly buckets in your browser time zone (${m.fmtInstant(buckets[0], options).split(' ').pop()}).`;
        return `<div class="dash-chart dash-timeline" data-chart="timeline" data-buckets="${buckets.length}">`
            + `<div class="dash-legend" role="group" aria-label="Series">${legend}</div>`
            + (lanes ? `<div class="dash-chart-scroll"><div class="dash-chart-inner" data-buckets="${buckets.length}"><div class="dash-lanes">${lanes}<div class="dash-bucket-row" role="toolbar" aria-label="Buckets" aria-orientation="horizontal" data-roving="row" data-roving-id="timeline" data-buckets="${buckets.length}">${cells}</div></div>`
                + `<div class="dash-xaxis" data-buckets="${buckets.length}" aria-hidden="true">${labels}</div></div></div>`
                : '<p class="state-empty-line text-muted">No series selected.</p>')
            + readout(selected !== null && selected < buckets.length ? bucketText(summary, series, selected, options) : zone) + '</div>';
    }

    // Table equivalent of the timeline: every series and bucket, nothing hidden by a toggle.
    function timelineTable(summary, options) {
        const m = M();
        const series = m.timelineSeries(summary, []);
        const head = series.map(item => `<th scope="col" class="num">${e(item.label)}</th>`).join('');
        const rows = summary.window.buckets.map((value, i) => `<tr><th scope="row">${e(m.bucketLabel(value, summary.window.bucket, { ...options, long: true }))}</th>`
            + series.map(item => `<td class="num">${item.values ? e(m.fmtCount(item.values[i])) : e(m.DASH)}</td>`).join('') + '</tr>').join('');
        return `<div class="table-scroll dash-table-scroll"><table class="data-table dash-data-table"><caption class="sr-only">Activity per bucket</caption>`
            + `<thead><tr><th scope="col">Bucket</th>${head}</tr></thead><tbody>${rows}</tbody></table></div>`;
    }

    // ── ranked bars ──────────────────────────────────────────────────

    function barList(rows, { action, label, format }) {
        const top = Math.max(1, ...rows.map(row => row.value));
        const fmt = format || M().fmtCount;
        return `<ol class="dash-bars-list">${rows.map(row => {
            const width = Math.max(row.value > 0 ? 2 : 0, Math.round((row.value / top) * 100));
            const text = `${row.name}: ${fmt(row.value)} ${label}${row.detail ? ', ' + row.detail : ''}`;
            const body = `<span class="dash-bar-name">${e(row.name)}</span>`
                + `<svg class="dash-bar-svg" viewBox="0 0 100 8" preserveAspectRatio="none" aria-hidden="true" focusable="false"><rect class="dash-bar-track" x="0" y="0" width="100" height="8" rx="4"/><rect class="dash-bar-fill" x="0" y="0" width="${width}" height="8" rx="4"/></svg>`
                + `<span class="dash-bar-value">${e(fmt(row.value))}</span>`;
            return action && row.key
                ? `<li><button type="button" class="dash-bar-row" data-action="${e(action)}" data-key="${e(row.key)}" data-focus-key="${e(action)}:${e(row.key)}" aria-label="${e(text + (row.hint ? '. ' + row.hint : ''))}">${body}</button></li>`
                : `<li><div class="dash-bar-row" role="group" aria-label="${e(text)}">${body}</div></li>`;
        }).join('')}</ol>`;
    }

    // ── duration histogram ───────────────────────────────────────────

    // `view` comes from distributionView(); one control per bin, one tab stop (roving).
    function histogram(family, view) {
        const m = M();
        if (!view.counts) return '<p class="body-small text-muted">Distribution not reported.</p>';
        const top = Math.max(1, ...view.counts);
        const total = view.counts.reduce((sum, count) => sum + count, 0);
        const rove = Math.max(0, view.counts.findIndex(count => count > 0));
        const bins = view.counts.map((count, i) => {
            const label = `${m.durationBinLabel(view.edges, i)}: ${m.fmtCount(count)} operation${count === 1 ? '' : 's'}`;
            const height = count ? Math.max(3, Math.round((count / top) * 40)) : 0;
            const inner = `<svg class="dash-hist-svg" viewBox="0 0 12 40" preserveAspectRatio="none" aria-hidden="true" focusable="false"><rect class="dash-bar dash-fam-${e(family)}" x="1" y="${40 - height}" width="10" height="${height}"/></svg>`
                + `<span class="dash-hist-count">${e(m.fmtCount(count))}</span>`;
            return count
                ? `<button type="button" class="dash-bin" data-action="dash-bin" data-family="${e(family)}" data-bin="${i}" data-roving-item data-focus-key="bin:${e(family)}:${i}" tabindex="${i === rove ? '0' : '-1'}" aria-label="${e(label + '. Press Enter to open their activity.')}">${inner}</button>`
                : `<span class="dash-bin dash-bin-empty" role="img" aria-label="${e(label)}">${inner}</span>`;
        }).join('');
        const edge = view.edges.slice(0, m.DURATION_EDGES_S.length).map(value => `<span>${e(m.fmtDurationShort(value))}</span>`).join('');
        return `<div class="dash-hist" data-roving="row" data-roving-id="hist-${e(family)}" role="group" aria-label="${e(`${m.FAMILY_LABELS[family]} by execution time, ${m.fmtCount(total)} operations`)}">`
            + `<div class="dash-hist-bins">${bins}</div><div class="dash-hist-edges" aria-hidden="true">${edge}</div></div>`;
    }

    // ── space × time matrix (a real table; cells are the roving controls) ──

    function heatmap(summary, view, ui) {
        const m = M();
        const options = { timeZone: ui && ui.timeZone };
        const buckets = summary.window.buckets;
        const selected = ui && ui.selected ? ui.selected : null;
        const head = buckets.map((value, i) => `<th scope="col" class="dash-heat-col" title="${e(m.bucketLabel(value, summary.window.bucket, { ...options, long: true }))}">${e(m.bucketLabel(value, summary.window.bucket, options))}</th>`).join('');
        let first = true;
        const rows = view.rows.map((row, r) => {
            const cells = row.cells.map((count, i) => {
                const level = m.heatLevel(count, view.max);
                const label = `${row.space}, ${m.bucketLabel(buckets[i], summary.window.bucket, { ...options, long: true })}: ${m.fmtCount(count)} operation${count === 1 ? '' : 's'}`;
                const rove = first ? 0 : -1;
                const isSelected = selected && selected.space === row.space && selected.index === i;
                first = false;
                return `<td><button type="button" class="dash-cell dash-heat-${level}${isSelected ? ' is-selected' : ''}" data-action="dash-cell" data-space="${e(row.space)}" data-index="${i}" data-row="${r}" data-col="${i}" data-roving-item data-focus-key="cell:${e(row.space)}:${i}" tabindex="${rove === 0 ? '0' : '-1'}" aria-label="${e(label + '. Press Enter to open its operations.')}" aria-pressed="${isSelected ? 'true' : 'false'}">${count ? e(m.fmtCount(count)) : ''}</button></td>`;
            }).join('');
            return `<tr><th scope="row"><button type="button" class="dash-space-link" data-action="dash-space" data-key="${e(row.space)}" data-focus-key="matrix-space:${e(row.space)}" aria-label="${e('Filter the Dashboard to ' + row.space)}">${e(row.space)}</button></th>${cells}</tr>`;
        }).join('');
        return `<div class="table-scroll dash-matrix-scroll"><table class="dash-matrix" data-roving="grid" data-roving-id="matrix" data-buckets="${buckets.length}"><caption class="sr-only">Operations finished per space and bucket</caption>`
            + `<thead><tr><th scope="col">Space</th>${head}</tr></thead><tbody>${rows}</tbody></table></div>`;
    }

    globalThis.PortalDashboardCharts = Object.freeze({ niceCeil, ticks, sparkline, timeline, timelineTable, barList, histogram, heatmap });
})();
