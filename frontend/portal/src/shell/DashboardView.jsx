import React, { Component, createContext, useContext, useLayoutEffect, useRef, useState } from 'react';
import {
  Badge, Banner, Button, Card, Collapsible, Link, Lozenge,
  Select, Spinner, Table, TableBody, TableCaption, TableCell, TableHead, TableHeader,
  TableRow, ToggleGroup, ToggleGroupItem,
} from '@lesur-ai/hivemind-ui';
import './dashboard.css';
import { HomeView } from './HomeView.jsx';

// The controller supplies a copied snapshot. No API calls, permission decisions,
// cursor construction, metric calculations or session ownership live in this view.
// #2118: operations are inspected in their space's Activity tab. A drill-down is offered only when
// its space is known: the page's space filter, or the row's own space.
export const M = () => window.PortalDashboardModel;
const Scoped = createContext('');
const C = () => window.PortalDashboardCharts;
export const missing = 'Not collected for this period.';
const own = (value, key) => value && Object.prototype.hasOwnProperty.call(value, key);
export const statuses = { ok: 'success', warn: 'warning', error: 'danger', active: 'information', neutral: 'neutral' };
export const choices = (values, labels) => values.map(value => ({ value, label: labels?.[value] || String(value) }));
export const fmt = value => M().fmtCount(value);
const exact = value => Number.isSafeInteger(value) && value >= 0 ? fmt(value) : M().DASH;
export const instant = value => value ? M().fmtInstant(value) : M().DASH;

export function Action({ action, children, variant = 'ghost', ...props }) {
  return <Button variant={variant} className="hm-dashboard-target" data-action={action} {...props}>{children}</Button>;
}
export function SpaceButton({ space, focusKey, target = 'the Dashboard' }) {
  return <Action action="dash-space" data-key={space} data-focus-key={focusKey} aria-label={`Filter ${target} to ${space}`}>{space}</Action>;
}
export function Notice({ children, title, status = 'information', action }) {
  return <Banner status={status} title={title} actions={action}>{children}</Banner>;
}
export function Loading({ children }) {
  return <div className="hm-dashboard-loading" role="status"><Spinner label="Loading" />{children}</div>;
}
export class RegionBoundary extends Component {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  componentDidUpdate(previous) {
    if (previous.reset !== this.props.reset && this.state.failed) this.setState({ failed: false });
  }
  render() {
    return this.state.failed ? <Notice title="This section could not be built">The other panels are unaffected.</Notice> : this.props.children;
  }
}
export function Region({ id, title, description, action, error, children, wide }) {
  return <section id={id} className={wide ? 'hm-dashboard-wide' : undefined}>
    <Card headingLevel={2} title={title} description={description} action={action}>
      <div className="hm-dashboard-body" data-panel={id.replace('dash', '').toLowerCase()}>
        {error ? <Notice title={`This section could not be built (${error})`}>The other panels are unaffected.</Notice> : children}
      </div>
    </Card>
  </section>;
}
export function Metrics({ rows }) {
  return <dl className="hm-dashboard-metrics">{rows.map(([label, value], index) => <div key={`${label}:${index}`}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>;
}
export function DataTable({ caption, heads, rows, className }) {
  return <Table density="compact" className={className}>
    <TableCaption>{caption}</TableCaption>
    <TableHeader><TableRow>{heads.map((label, i) => <TableHead key={i} scope="col">{label}</TableHead>)}</TableRow></TableHeader>
    <TableBody>{rows.map((row, i) => <TableRow key={i}>{row.map((value, col) => col === 0
      ? <TableHead key={col} scope="row">{value}</TableHead> : <TableCell key={col}>{value}</TableCell>)}</TableRow>)}</TableBody>
  </Table>;
}
export function Disclosure({ title, children, className, open, onOpenChange }) {
  // Local disclosure state survives data refresh because these nodes keep their keys.
  return <Collapsible title={title} className={className} open={open} onOpenChange={onOpenChange}>{children}</Collapsible>;
}
export function Filter({ label, name, value, options, change, disabled }) {
  return <div className="hm-dashboard-field" data-dashboard-filter={name}>
    <span className="hm-dashboard-label">{label}</span>
    <Select aria-label={label} className="hm-dashboard-target" name={`dash-${name}`} value={String(value)} options={options} disabled={disabled}
      onValueChange={next => { if (next !== null) change(name, next); }} />
  </div>;
}
export function Filters({ snapshot: s, change, label = 'Dashboard filters', pristine, disabled }) {
  const m = M(), f = s.filters;
  const spaces = s.spaces.map(space => space.space_id).sort();
  if (f.space && !spaces.includes(f.space)) spaces.unshift(f.space);
  return <Card><div id="dashFilters" className="hm-dashboard-filters" role="group" aria-label={label}>
    <Filter label="Space" name="space" value={f.space} change={change} disabled={disabled} options={[{ value: '', label: 'All spaces' }, ...choices(spaces)]} />
    <div className="hm-dashboard-field"><span className="hm-dashboard-label">Period</span>
      <ToggleGroup aria-label="Period" disabled={disabled} value={[f.window]} onValueChange={values => { if (values.length) change('window', values[0]); }}>
        {m.WINDOWS.map(value => <ToggleGroupItem key={value} value={value}>{value}</ToggleGroupItem>)}
      </ToggleGroup>
    </div>
    <Filter label="Family" name="family" value={f.family} change={change} disabled={disabled} options={[{ value: '', label: 'All families' }, ...choices(m.FAMILIES, m.FAMILY_LABELS)]} />
    <Filter label="Result" name="outcome" value={f.outcome} change={change} disabled={disabled} options={[{ value: '', label: 'All results' }, { value: 'executed', label: 'Executed results' }, { value: 'all_terminal', label: 'All terminal results' }, ...choices(m.TERMINAL, m.OUTCOME_LABELS), { value: 'active', label: 'Active (queued, running, blocked)' }]} />
    <Action action="dash-reset" variant="secondary" disabled={disabled || (pristine ?? m.isDefaultFilters(f))} data-focus-key="reset">Reset</Action>
  </div></Card>;
}
export function Coverage({ data, analytics }) {
  const view = M().coverageView(data, {});
  const truncated = (data.truncated_sections || []).filter(value => typeof value === 'string').slice(0, 8);
  const gaps = view.gaps.length ? <ul>{view.gaps.map((gap, i) => <li key={i}>{instant(gap.from)} → {instant(gap.to)} · {gap.label}{gap.space ? ` · ${gap.space}` : ''}</li>)}</ul> : null;
  return <div id="dashCoverage" className="hm-dashboard-body">
    {view.notes.length ? analytics ? <>
      {!view.complete ? <p className="hm-dashboard-muted" role="note">Partial history for the selected period.</p> : null}
      <Disclosure title="Collection details"><p>{view.notes.join(' · ')}</p>{gaps}</Disclosure>
    </> : <Notice title="Collection coverage" status="warning">
      <p>{view.notes.join(' · ')}</p>
      {gaps ? <Disclosure title={`Collection gaps (${fmt(view.gapCount)})`}>{gaps}</Disclosure> : null}
    </Notice> : null}
    {truncated.length ? <Notice>Some lists were shortened to fit the response: {truncated.join(', ')}.</Notice> : null}
  </div>;
}
function Sparkline({ values, label }) {
  if (!Array.isArray(values) || values.length < 2 || !values.every(Number.isFinite)) return null;
  const peak = Math.max(...values, 1), points = values.map((value, i) => `${2 + i * 92 / (values.length - 1)},${26 - value / peak * 24}`).join(' ');
  return <svg className="hm-dashboard-spark dash-spark" viewBox="0 0 96 28" role="img" aria-label={`${label}: ${values.reduce((a, b) => a + b, 0)} in the period, peak ${Math.max(...values)} per bucket`}>
    <polyline points={points} fill="none" stroke="currentColor" strokeWidth="1.8" />
  </svg>;
}
// #2118: administrator service diagnostics, shown in Configuration (formerly in Operations).
export function ServiceDiagnostics({ service: d }) {
  const m = M();
  return <Disclosure title="Service diagnostics · administrators only" className="hm-dashboard-service">
    {!d ? <Notice>This section could not be built (section_failed).</Notice> : d.collected === false ? <p>{missing}</p> : <>
      <p>Process counters and hourly dependency samples. Requests refused before the metrics layer (failed authentication) are not counted. No availability figure is derived.</p>
      <Metrics rows={[["Server uptime", m.fmtDuration(d.process?.uptime_s)], ["Server starts in the period", fmt(d.process?.writer_starts)], ["Last durable write", instant(d.freshness?.last_durable_at)], ["Last seal", instant(d.freshness?.last_seal_at)], ["Last snapshot", instant(d.freshness?.last_snapshot_at)], ["Dropped (instance)", fmt(d.dropped_instance_records)], ["Not yet durable (instance)", fmt(d.pending_instance_records)]]} />
      {d.dependencies ? <DataTable caption="Dependency samples" heads={['Dependency', 'Latest', 'At', 'Samples']} rows={Object.keys(d.dependencies).sort().map(name => { const dep = d.dependencies[name] || {}; return [name, <Lozenge status={dep.latest === 'ok' ? 'success' : 'warning'}>{dep.latest || m.DASH}</Lozenge>, instant(dep.latest_at), Object.keys(dep.samples || {}).sort().map(key => `${key} ${fmt(dep.samples[key])}`).join(' · ')]; })} /> : null}
      {d.paths ? <DataTable caption="HTTP requests by path bucket" heads={['Path', 'Requests', '4xx', '5xx', 'Avg latency', 'p95 bucket']} rows={Object.keys(d.paths).sort().map(path => { const p = d.paths[path] || {}; return [path, fmt(p.requests), fmt(p.errors_4xx), fmt(p.errors_5xx), Number.isFinite(p.latency_ms_avg) ? `${m.fmtDecimal(p.latency_ms_avg, 1)} ms` : m.DASH, Number.isFinite(p.latency_ms_p95_bucket) ? `≤ ${fmt(p.latency_ms_p95_bucket)} ms` : m.DASH]; })} /> : null}
      {d.paths_omitted ? <p>{fmt(d.paths_omitted)} more path buckets not listed.</p> : null}
    </>}
  </Disclosure>;
}
function Kpis({ data }) {
  const tiles = M().analyticsKpis(data), comparisons = new Map();
  const success = tiles.find(tile => tile.key === 'success_rate');
  for (const tile of tiles) {
    const note = tile.previous?.note;
    if (note) comparisons.set(note, [...(comparisons.get(note) || []), tile.label]);
  }
  return <><div id="dashKpis" className="hm-dashboard-kpis">{tiles.map(tile => {
    let detail = ['notes_received', 'success_rate'].includes(tile.key) ? '' : tile.detail;
    if (tile.key === 'notes_processed') detail = detail && tile.value !== null ? 'Partial reporting' : '';
    return <div className="hm-dashboard-kpi" key={tile.key}>
      <Card><div className="dash-kpi" data-kpi={tile.key} role="group" aria-label={`${tile.label}: ${tile.display}${detail ? ', ' + detail : ''}`}>
        <span className="hm-dashboard-label">{tile.label}</span><strong className="hm-dashboard-value dash-kpi-value">{tile.display}</strong>
        {detail ? <p>{detail}</p> : null}{tile.reason ? <p>{tile.reason}</p> : null}
        {tile.previous?.display ? <p><span aria-hidden="true">{tile.previous.direction === 'up' ? '↑' : tile.previous.direction === 'down' ? '↓' : '—'}</span> {tile.previous.delta} <span className="hm-dashboard-muted">vs {tile.previous.display} in the previous {data.window.name}</span></p> : null}
        <Sparkline values={tile.series} label={tile.label} />
      </div></Card>
    </div>;
  })}</div>
    {(success.detail || comparisons.size > 0) && <Disclosure title="KPI details">
      {success.detail && <p>Success rate: {success.detail}</p>}
      {comparisons.size > 0 && <ul>{[...comparisons].map(([note, labels]) => <li key={note}>{note} ({labels.join(', ')})</li>)}</ul>}
    </Disclosure>}
  </>;
}

// These charts reuse the #698 scales, validated series and roving-focus contract.
// Their own marks use semantic DS colors; all surrounding controls are DS exports.
function Timeline({ data, ui }) {
  const scoped = useContext(Scoped);
  const m = M(), series = m.timelineSeries(data, ui.hidden), buckets = data.window.buckets;
  const label = index => `${m.bucketLabel(buckets[index], data.window.bucket, { long: true })}: ${series.filter(item => item.visible).map(item => `${item.label} ${item.values ? fmt(item.values[index]) : 'not collected'}`).join(', ') || 'no series selected'}`;
  const selected = Number.isInteger(ui.selectedBucket) ? ui.selectedBucket : null;
  const focus = ui.roving.timeline || `bucket:${selected ?? buckets.length - 1}`;
  const rest = selected === null ? data.window.bucket === 'day' ? 'Daily buckets are UTC days.' : `Hourly buckets in your browser time zone (${instant(buckets[0]).split(' ').pop()}).` : label(selected);
  const lanes = [['notes', 'Notes received', 'notes per bucket', series.filter(item => item.family === 'short')], ['operations', 'Operations finished', 'operations per bucket', series.filter(item => item.family !== 'short')]];
  const visible = series.some(item => item.visible && item.values);
  return <div className="dash-chart dash-timeline" data-chart="timeline" data-buckets={buckets.length}>
    <div className="hm-dashboard-series" role="group" aria-label="Series">{series.map(item => <Action key={item.family} action="dash-series" data-family={item.family} data-focus-key={`series:${item.family}`} aria-pressed={item.visible}>
      <span className={`dash-swatch dash-fam-${item.family}`} aria-hidden="true" />{item.label} <span className="dash-series-total"><Badge>{item.values ? fmt(item.values.reduce((a, b) => a + b, 0)) : m.DASH}</Badge></span>
    </Action>)}</div>
    {visible ? <div className="dash-chart-scroll"><div className="dash-chart-inner" data-buckets={buckets.length}><div className="dash-lanes">
      {lanes.map(([id, title, unit, candidates]) => {
        const items = candidates.filter(item => item.visible && item.values);
        if (!items.length) return null;
        const top = C().niceCeil(Math.max(...buckets.map((_, i) => items.reduce((sum, item) => sum + item.values[i], 0)), 0));
        const ticks = C().ticks(top);
        return <div className="dash-lane" data-lane={id} key={id}><div className="dash-lane-title"><span>{title}</span><span className="hm-dashboard-muted">{unit}</span></div>
          <div className="dash-lane-plot"><div className="dash-yaxis" aria-hidden="true">{ticks.map(value => <span key={value}>{fmt(value)}</span>)}</div>
            <svg className="dash-lane-svg" viewBox={`0 0 ${buckets.length * 20} 100`} preserveAspectRatio="none" aria-hidden="true">
              {ticks.map(value => <line className="dash-gridline" key={value} x1="0" x2={buckets.length * 20} y1={100 - value / top * 100} y2={100 - value / top * 100} />)}
              {buckets.map((_, i) => { let base = 100; return items.map(item => { const count = item.values[i]; if (!count) return null; const height = Math.max(2, count / top * 100); base -= height; return <rect key={`${i}:${item.family}`} className={`dash-bar dash-fam-${item.family}`} x={i * 20 + 3} y={base} width="14" height={height} />; }); })}
            </svg>
          </div></div>;
      })}
      <div className="dash-bucket-row" role="toolbar" aria-label="Buckets" aria-orientation="horizontal" data-roving="row" data-roving-id="timeline" data-buckets={buckets.length}>
        {buckets.map((_, i) => <Button key={i} variant="ghost" className="hm-plot-bucket" data-action="dash-bucket" data-index={i} data-roving-item="" data-focus-key={`bucket:${i}`} tabIndex={focus === `bucket:${i}` ? 0 : -1} aria-pressed={selected === i} data-readout={label(i)} aria-label={scoped ? `${label(i)}. Press Enter to open its activity.` : label(i)} />)}
      </div></div><div className="dash-xaxis" data-buckets={buckets.length} aria-hidden="true">{buckets.map((value, i) => <span key={i} className={i % (buckets.length > 24 ? 5 : buckets.length > 12 ? 4 : 1) ? 'dash-xlabel-skip' : undefined}>{m.bucketLabel(value, data.window.bucket, {})}</span>)}</div>
    </div></div> : <p>No series selected.</p>}
    <p className="dash-readout" data-readout-target="" data-rest={rest} role="status" aria-live="polite">{rest}</p>
    <Disclosure title="Show as a table" className="hm-dashboard-equivalent"><DataTable caption="Activity per bucket" heads={['Bucket', ...m.timelineSeries(data, []).map(item => item.label)]}
      rows={buckets.map((value, i) => [m.bucketLabel(value, data.window.bucket, { long: true }), ...m.timelineSeries(data, []).map(item => item.values ? fmt(item.values[i]) : m.DASH)])} /></Disclosure>
  </div>;
}
function Results({ data }) {
  const scoped = useContext(Scoped);
  const m = M(), families = data.families || {};
  const seen = state => m.OP_FAMILIES.some(f => Number.isSafeInteger(families[f]?.outcomes?.[state]) && families[f].outcomes[state] > 0);
  const states = ['succeeded', 'partial', 'failed', 'cancelled', ...['no_action', 'skipped', 'unknown'].filter(seen)];
  const count = (family, state, value, label) => value == null ? m.DASH : value > 0 && scoped
    ? <Action action="dash-outcome" data-family={family} data-outcome={state} data-focus-key={`outcome:${family}:${state}`} aria-label={`${m.FAMILY_LABELS[family]}, ${label}: ${value}. Open activity of ${scoped}.`}>{fmt(value)}</Action> : fmt(value);
  const short = families.short;
  return <>
    {own(families, 'short') ? <div className="hm-dashboard-body"><h3>SHORT notes</h3>{!short || short.collected === false ? <p>{missing}</p>
      : <><Metrics rows={[["Notes received", fmt(short.notes_received)], ["Bytes received", `${m.fmtBytes(short.bytes_received)} (${exact(short.bytes_received)} bytes)`], ["Active agents", fmt(short.active_agents)]]} />
        {short.categories ? <div className="hm-dashboard-tags" aria-label="Categories">{Object.keys(short.categories).sort().map(key => <Badge key={key}>{key} {fmt(short.categories[key])}</Badge>)}</div> : null}</>}
    </div> : null}
    <DataTable caption="Results by family" heads={['Family', 'Requested', 'Executed', ...states.map(key => m.OUTCOME_LABELS[key]), 'Active', 'Success']}
      rows={m.OP_FAMILIES.filter(family => own(families, family)).map(family => {
        const f = families[family];
        if (!f || f.collected === false) return [m.FAMILY_LABELS[family], missing, ...Array(states.length + 3).fill(m.DASH)];
        const active = f.active && m.ACTIVE.every(key => Number.isSafeInteger(f.active[key])) ? m.ACTIVE.reduce((sum, key) => sum + f.active[key], 0) : null;
        return [m.FAMILY_LABELS[family], fmt(f.requested), fmt(f.executed), ...states.map(state => count(family, state, Number.isSafeInteger(f.outcomes?.[state]) ? f.outcomes[state] : null, m.OUTCOME_LABELS[state])), count(family, 'active', active, 'active'), f.success_rate?.denominator > 0 ? `${m.fmtPercent(f.success_rate.value)} (${m.fmtRatioParts(f.success_rate.numerator, f.success_rate.denominator)})` : m.DASH];
      })} />
  </>;
}
function Ranking({ data }) {
  const ranked = M().rankingRows(data);
  if (!ranked) return <Notice>The ranking is not available.</Notice>;
  if (!ranked.rows.length) return <p>No space has activity in this period.</p>;
  const top = Math.max(1, ...ranked.rows.map(row => row.value));
  return <><ol className="hm-dashboard-ranking">{ranked.rows.map(row => <li key={row.space}>
    <Action action="dash-space" data-key={row.space} data-focus-key={`dash-space:${row.space}`} aria-label={`${row.space}: ${fmt(row.value)} ${M().RANK_LABELS[ranked.rankBy].toLowerCase()}${row.lastActivity ? `, last activity ${instant(row.lastActivity)}` : ''}. Filter Analytics to this space.`}>
      <span className="dash-bar-row"><span>{row.space}</span><svg viewBox="0 0 100 8" preserveAspectRatio="none" aria-hidden="true"><rect className="hm-dashboard-bar-track" width="100" height="8" rx="4" /><rect className="hm-dashboard-bar-fill" width={Math.max(row.value > 0 ? 2 : 0, row.value / top * 100)} height="8" rx="4" /></svg><span>{fmt(row.value)}</span></span>
    </Action>
  </li>)}</ol>{ranked.others?.spaces > 0 ? <p className="hm-dashboard-muted">{fmt(ranked.others.spaces)} more spaces, {fmt(ranked.others.value)} in total.</p> : null}</>;
}
function Quantiles({ value }) {
  const m = M();
  return value?.n ? <>{m.fmtDuration(value.p50)} <span className="hm-dashboard-muted">p50</span> · {m.fmtDuration(value.p95)} <span className="hm-dashboard-muted">p95</span>{own(value, 'max') ? <> · {m.fmtDuration(value.max)} <span className="hm-dashboard-muted">max</span></> : null} <span className="hm-dashboard-muted">· {fmt(value.n)} samples{Number.isSafeInteger(value.excluded) ? ` · ${fmt(value.excluded)} excluded` : ''} · seconds (3 decimals): {m.fmtDecimal(value.p50, 3)} / {m.fmtDecimal(value.p95, 3)} / {m.fmtDecimal(value.max, 3)}</span></> : <>{m.DASH}{Number.isSafeInteger(value?.excluded) ? ` · ${fmt(value.excluded)} excluded` : ''}</>;
}
function Durations({ families, ui }) {
  const scoped = useContext(Scoped);
  const m = M();
  return <div className="hm-dashboard-distributions">{families.map(v => {
    const { family } = v;
    const sameAbsence = v.execution?.absence && v.execution.absence === v.wait.absence && v.execution.excluded === v.wait.excluded;
    const max = v.counts ? Math.max(1, ...v.counts) : 1;
    const rove = ui.roving[`hist-${family}`] || `bin:${family}:${Math.max(0, v.counts?.findIndex(count => count > 0) ?? 0)}`;
    return <section className="dash-dist hm-dashboard-subsection" key={family}><h3>{m.FAMILY_LABELS[family]}</h3>
      {!v.present ? <p>{m.TIMING_ABSENCE.unavailable}</p> : !v.collected ? <p>{missing}</p> : sameAbsence ? <p><Timing value={v.execution} /></p> : <>
        <Metrics rows={[["Execution", <Timing value={v.execution} />], ["Wait in queue", <Timing value={v.wait} />]]} />
        {!v.execution.absence ? v.counts ? <div className="dash-hist" data-roving="row" data-roving-id={`hist-${family}`} role="group" aria-label={`${m.FAMILY_LABELS[family]} by execution time, ${fmt(v.counts.reduce((a, b) => a + b, 0))} operations`}>
          <div className="dash-hist-bins">{v.counts.map((count, i) => {
            const body = <><svg className="dash-hist-svg" viewBox="0 0 12 40" preserveAspectRatio="none" aria-hidden="true"><rect className={`dash-fam-${family}`} x="1" y={40 - (count ? Math.max(3, count / max * 40) : 0)} width="10" height={count ? Math.max(3, count / max * 40) : 0} /></svg><span className="dash-hist-count">{fmt(count)}</span></>;
            const label = `${m.durationBinLabel(v.edges, i)}: ${fmt(count)} operation${count === 1 ? '' : 's'}`;
            return count && scoped ? <Button key={i} variant="ghost" className="hm-plot-bin" data-action="dash-bin" data-family={family} data-bin={i} data-roving-item="" data-focus-key={`bin:${family}:${i}`} tabIndex={rove === `bin:${family}:${i}` ? 0 : -1} aria-label={`${label}. Press Enter to open the activity of ${scoped}.`}><span className="hm-plot-bin-body">{body}</span></Button>
              : <span key={i} className="dash-bin dash-bin-empty" role="img" aria-label={label}>{body}</span>;
          })}</div><div className="dash-hist-edges" aria-hidden="true">{v.edges.slice(0, m.DURATION_EDGES_S.length).map((value, i) => <span key={i}>{m.fmtDurationShort(value)}</span>)}</div>
        </div> : <p>Distribution not reported.</p> : null}
      </>}
    </section>;
  })}</div>;
}
function Timing({ value }) {
  return value.absence ? <>{M().TIMING_ABSENCE[value.absence]}{value.excluded > 0 && ` ${fmt(value.excluded)} excluded.`}</> : <Quantiles value={value} />;
}
function Measure({ value, format, jobs }) {
  const m = M(), reporting = Number.isSafeInteger(value?.reported) ? value.reported : null;
  const coverage = reporting === null ? '' : Number.isSafeInteger(value?.of) ? `${fmt(reporting)} of ${fmt(value.of)} reported` : `${fmt(reporting)} reported`;
  return <>{m.fmtMeasure(value, format)}{format === m.fmtBytes && Number.isSafeInteger(value?.sum) ? ` (${fmt(value.sum)} bytes)` : null}{jobs ? value?.reported > 0 ? <span className="hm-dashboard-muted"> ({fmt(value.reported)} reporting job{value.reported === 1 ? '' : 's'})</span> : null
    : coverage ? <span className="hm-dashboard-muted"> ({coverage})</span> : null}</>;
}
function Compaction({ data }) {
  const m = M(), c = data.compaction;
  if (!c) return <Notice>This section could not be built (section_failed). The other panels are unaffected.</Notice>;
  if (c.collected === false) return <p>{missing}</p>;
  const g = c.gain || {};
  return <>
    <Metrics rows={[
      ...['automatic', 'manual'].map(origin => [m.ORIGIN_LABELS[origin], `${fmt(c.by_origin?.[origin]?.executed)} executed`]),
      ['Needed', fmt(c.needed)], ['Files examined', <Measure value={c.files_examined} />], ['Over the limit', <Measure value={c.files_over_limit} />], ['Compacted', <Measure value={c.files_compacted} />],
    ]} />
    {Number.isSafeInteger(g.n) && g.n > 0 ? <>
      <Metrics rows={[["Content before", `${m.fmtBytes(g.bytes_before)} (${exact(g.bytes_before)} bytes)`], ["Content after", `${m.fmtBytes(g.bytes_after)} (${exact(g.bytes_after)} bytes)`], ["Gain", <>{m.fmtSigned(g.gain_bytes, m.fmtBytes)}{g.ratio == null ? null : ` (${m.fmtSigned(Math.round(g.ratio * 1000) / 10, value => m.fmtDecimal(value, 1))}%)`} ({Number.isSafeInteger(g.gain_bytes) ? m.fmtSigned(g.gain_bytes) : m.DASH} bytes)</>]]} />
      <p>Over {fmt(g.n)} successful compaction{g.n === 1 ? '' : 's'} reporting both sizes. An increase stays negative. This is content reduction, not freed storage: preimages and archives are kept.</p>
    </> : <p>No successful compaction reported content sizes.</p>}
    {c.bank_bytes?.n > 0 ? <p>Whole bank: {m.fmtBytes(c.bank_bytes.before)} ({exact(c.bank_bytes.before)} bytes) → {m.fmtBytes(c.bank_bytes.after)} ({exact(c.bank_bytes.after)} bytes) over {fmt(c.bank_bytes.n)} operation{c.bank_bytes.n === 1 ? '' : 's'}.</p> : null}
    {c.gains_by_space?.length ? <DataTable caption="Compaction gain by space" heads={['Space', 'Compactions', 'Gain']} rows={c.gains_by_space.filter(row => m.SPACE_ID_RE.test(row.space_id)).map(row => [<SpaceButton space={row.space_id} focusKey={`gain:${row.space_id}`} />, fmt(row.n), <>{m.fmtSigned(row.gain_bytes, m.fmtBytes)} ({Number.isSafeInteger(row.gain_bytes) ? m.fmtSigned(row.gain_bytes) : m.DASH} bytes)</>])} /> : null}
  </>;
}
function LongFamily({ family, data: d, title }) {
  const scoped = useContext(Scoped);
  const m = M();
  if (d === undefined) return null;
  if (d === null) return <Notice title={title}>This section could not be built (section_failed).</Notice>;
  if (d.collected === false) return <section><h3>{title}</h3><p>{missing}</p></section>;
  const rate = d.success_rate?.denominator > 0 ? `${m.fmtPercent(d.success_rate.value)} (${m.fmtRatioParts(d.success_rate.numerator, d.success_rate.denominator)})` : m.DASH;
  const rows = [['Submitted', fmt(d.requested)], ['Executed', fmt(d.executed)], ['Success rate', rate], ['Active', d.active ? ['queued', 'running', 'blocked'].map(state => `${fmt(d.active[state])} ${state}`).join(' · ') : m.DASH],
    ['Documents', <Measure value={d.documents} />], ['Bytes', <Measure value={d.bytes} format={m.fmtBytes} />], ['Entities created', <Measure value={d.created_entities} jobs />], ['Relations created', <Measure value={d.created_relations} jobs />], ['Execution time', <Quantiles value={d.execution_s} />]];
  if (family === 'long_archive') rows.push(['Projection delay', <Quantiles value={d.projection_delay_s} />], ['Attempts', <Measure value={d.attempts} />], ['Failed passes', <Measure value={d.failed_passes} />]);
  return <section className="hm-dashboard-subsection"><div className="hm-dashboard-section-heading"><h3>{title}</h3>{scoped ? <Action action="dash-inspect" data-family={family} data-focus-key={`inspect:${family}`} aria-label={`Inspect ${title} in the activity of ${scoped}`}>Inspect</Action> : null}</div>
    <Metrics rows={rows} />
    {d.shared_job_operations > 0 ? <p>{fmt(d.shared_job_operations)} operations share a Graph job: their new entities and relations are counted once.</p> : null}
    {d.errors ? <div className="hm-dashboard-tags" aria-label="Error codes">{Object.keys(d.errors).sort().map(code => <Badge key={code}>{m.codeLabel(code)} {fmt(d.errors[code])}</Badge>)}</div> : null}
  </section>;
}
function LongMemory({ data }) {
  const d = data.long;
  if (!d) return <Notice>This section could not be built (section_failed).</Notice>;
  return <>
    <div className="hm-dashboard-long"><LongFamily family="long_document" data={d.documents} title="Documents" /><LongFamily family="long_archive" data={d.archives} title="MID archives" /></div>
    {d.destinations?.length ? <Disclosure title={`Graph volumes (${fmt(d.destinations.length)} destination${d.destinations.length === 1 ? '' : 's'})`} className="dash-destinations">
      <p>Snapshots, not creations in the period. A destination shared by several spaces is listed once.</p>
      <DataTable caption="Graph volumes by destination" heads={['Destination', 'Documents', 'Entities', 'Relations', 'As of']} rows={d.destinations.filter(Boolean).map(row => [<span title={row.destination}>{String(row.destination || '').slice(0, 14)}</span>, fmt(row.documents), fmt(row.entities), fmt(row.relations), instant(row.as_of)])} />
      {d.destinations_omitted > 0 ? <p>{fmt(d.destinations_omitted)} more not listed.</p> : null}
    </Disclosure> : null}
  </>;
}
function Matrix({ data, ui }) {
  const m = M(), v = m.heatmapView(data), buckets = data.window.buckets;
  if (!v) return <Notice>The space matrix is not available.</Notice>;
  if (!v.rows.length) return <p>No space has activity in this period.</p>;
  const focus = ui.roving.matrix || `cell:${v.rows[0].space}:0`;
  return <>
    <div className="dash-matrix-scroll"><Table className="hm-dashboard-heatmap" density="compact" data-roving="grid" data-roving-id="matrix" data-buckets={buckets.length}>
      <TableCaption>Operations finished per space and bucket</TableCaption><TableHeader><TableRow><TableHead scope="col">Space</TableHead>{buckets.map((value, i) => <TableHead key={i} scope="col"><span title={m.bucketLabel(value, data.window.bucket, { long: true })}>{m.bucketLabel(value, data.window.bucket, {})}</span></TableHead>)}</TableRow></TableHeader>
      <TableBody>{v.rows.map((row, r) => <TableRow key={row.space}><TableHead scope="row"><SpaceButton space={row.space} focusKey={`matrix-space:${row.space}`} /></TableHead>
        {row.cells.map((count, i) => <TableCell key={i}><Button variant="ghost" className="hm-plot-cell" data-action="dash-cell" data-space={row.space} data-index={i} data-row={r} data-col={i} data-roving-item="" data-focus-key={`cell:${row.space}:${i}`} tabIndex={focus === `cell:${row.space}:${i}` ? 0 : -1} aria-pressed={ui.cell?.space === row.space && ui.cell.index === i || false} aria-label={`${row.space}, ${m.bucketLabel(buckets[i], data.window.bucket, { long: true })}: ${fmt(count)} operation${count === 1 ? '' : 's'}. Press Enter to open its activity.`}><span className={`hm-plot-heat dash-heat-${m.heatLevel(count, v.max)}`}>{count ? fmt(count) : <span className="hm-shell-sr">0</span>}</span></Button></TableCell>)}
      </TableRow>)}</TableBody>
    </Table></div>
    <ul className="hm-dashboard-heat-legend" aria-label="Intensity">{[0, 1, 2, 3, 4].map(level => <li key={level}><span className={`dash-heat-key dash-heat-${level}`} aria-hidden="true" />{level === 0 ? 'none' : level === 4 ? 'most' : ''}</li>)}</ul>
    {v.omitted ? <p>{fmt(v.omitted)} more space{v.omitted === 1 ? '' : 's'} not shown.</p> : null}
  </>;
}
function Change({ value, format }) {
  return Number.isFinite(value) && value !== 0 ? <span className="hm-dashboard-muted"> {M().fmtSigned(value, format)}</span> : null;
}
function Backlog({ data, filters }) {
  const m = M(), d = data.backlog, items = m.backlogItems(data, {});
  if (!d) return <Notice>This section could not be built (section_failed).</Notice>;
  if (!items) return <p>{missing}</p>;
  const ageAtRead = value => {
    const start = Date.parse(value), end = Date.parse(data.as_of);
    return Number.isFinite(start) && Number.isFinite(end) && end >= start ? m.fmtDuration((end - start) / 1000) : m.DASH;
  };
  return <><Metrics rows={items.filter(item => item.key !== 'short_pending').map(item => [item.label, <>{item.display}{item.note ? <span className="hm-dashboard-muted"> · {item.note}</span> : null}</>])} />
    <Metrics rows={[["SHORT snapshot bytes", exact(d.short_bytes?.value)], ["MID snapshot bytes", exact(d.mid_bytes?.value)]]} />
    <Metrics rows={[["Reported oldest pending timestamp age at read", ageAtRead(d.oldest_pending_at?.value)], ["Reported oldest archive timestamp age at read", ageAtRead(d.archive_oldest_at?.value)]]} />
    <p>Ages use the summary read time. The backlog may have changed since the samples were taken.</p>
    {filters.space ? <Link href={`#/spaces/${encodeURIComponent(filters.space)}/documents/jobs`}>Open LONG ingestion jobs of {filters.space}</Link> : <p>Select a space to open its LONG ingestion jobs and MID archive projections.</p>}
  </>;
}
function SizeDetails({ rows }) {
  const m = M();
  return <><p>Snapshots are taken hourly. Change is since the start of the period when both snapshots exist.</p>
    {rows?.length ? <DataTable caption="Sizes by space" heads={['Space', 'SHORT', 'MID', 'MID files']} rows={rows.filter(row => m.SPACE_ID_RE.test(row.space_id)).map(row => [<SpaceButton space={row.space_id} focusKey={`size:${row.space_id}`} />, <>{m.fmtBytes(row.short_bytes)} ({exact(row.short_bytes)} bytes)<Change value={row.short_bytes_change} format={m.fmtBytes} />{Number.isSafeInteger(row.short_bytes_change) ? ` (${m.fmtSigned(row.short_bytes_change)} bytes)` : ''}</>, <>{m.fmtBytes(row.mid_bytes)} ({exact(row.mid_bytes)} bytes)<Change value={row.mid_bytes_change} format={m.fmtBytes} />{Number.isSafeInteger(row.mid_bytes_change) ? ` (${m.fmtSigned(row.mid_bytes_change)} bytes)` : ''}</>, <>{fmt(row.mid_files)}<Change value={row.mid_files_change} format={m.fmtCount} /></>])} /> : null}
  </>;
}
function AnalyticsBars({ chart }) {
  const scoped = useContext(Scoped);
  const m = M(), numbers = chart.rows.flatMap(row => row.values.map(value => value.value)).filter(Number.isFinite);
  const max = Math.max(1, ...numbers);
  const display = value => value === null ? 'Unavailable' : chart.unit === 'bytes' ? m.fmtBytes(value) : chart.unit === 'seconds' ? `${m.fmtDecimal(value, 2)} s` : fmt(value);
  if (['operations', 'tokens'].includes(chart.id) && chart.rows.length) {
    const totals = chart.rows.map(row => { const sum = row.values.every(item => item.value !== null) ? row.values.reduce((total, item) => total + item.value, 0) : null; return Number.isSafeInteger(sum) ? sum : null; });
    const scale = Math.max(1, ...totals.filter(Number.isFinite));
    return <div aria-label={`${chart.title}, ${chart.unit}`}>
      <div className="hm-analytics-legend">{chart.rows[0].values.map((item, i) => <span key={i}><i className={`hm-analytics-color-${i}`} aria-hidden="true" />{item.label}</span>)}</div>
      <div className="hm-analytics-daily-scroll"><div className="hm-analytics-daily">{chart.rows.map((row, index) => {
        const total = totals[index], label = `${row.label}: ${row.values.map(item => `${item.label} ${display(item.value)}`).join(', ')}${row.coverage || ''}.`;
        const dayLabel = m.bucketLabel(`${row.label.slice(0, 10)}T00:00:00Z`, 'day', {});
        const content = <><strong className="hm-analytics-day-label">{total === null ? m.DASH : display(total)}</strong><span className="hm-analytics-daily-stack" aria-hidden="true">{row.values.map((item, i) => <i key={i} className={`hm-analytics-color-${i}`} style={{ height: `${item.value === null ? 0 : item.value / scale * 100}%` }} />)}</span><span className="hm-analytics-day-label">{dayLabel}</span>{row.coverageShort ? <small className="hm-analytics-day-coverage">{row.coverageShort}</small> : null}</>;
        return total === null || !scoped ? <div className="hm-analytics-day" key={row.label} aria-label={label}>{content}</div>
          : <Action key={row.label} action="dash-analytics-day" className="hm-dashboard-target hm-analytics-day" data-from={row.from} data-to={row.to} data-family={row.family} data-outcome={row.outcome} aria-label={`${label} Open activity of ${scoped}.`}>{content}</Action>;
      })}</div></div>
      {chart.note ? <p className="hm-dashboard-muted">{chart.note}</p> : null}
    </div>;
  }
  if (chart.id === 'results' && chart.rows.length) {
    const totals = chart.rows.map(row => { const sum = row.values.every(item => item.value !== null) ? row.values.reduce((total, item) => total + item.value, 0) : null; return Number.isSafeInteger(sum) ? sum : null; });
    const scale = Math.max(1, ...totals.filter(Number.isFinite));
    const legend = chart.rows[0].values.map((item, i) => <span key={i}><i className={`hm-analytics-color-${i}`} aria-hidden="true" />{item.label}</span>);
    return <div className="hm-analytics-stacked hm-analytics-results" aria-label={`${chart.title}, ${chart.unit}`}>
      <div className="hm-analytics-legend">{legend}</div>
      {chart.rows.map((row, index) => {
        const total = totals[index], label = `${row.label}: ${row.values.map(item => `${item.label} ${display(item.value)}`).join(', ')}.`;
        const action = row.from ? 'dash-analytics-day' : 'dash-analytics-drill';
        const content = <><span>{row.label}</span><span className="hm-analytics-stack" aria-hidden="true">{row.values.map((item, i) => <i key={i} className={`hm-analytics-color-${i}`} style={{ width: `${item.value === null ? 0 : item.value / scale * 100}%` }} />)}</span><strong>{display(total)}</strong></>;
        return total === null || !scoped ? <div className="hm-analytics-stack-row" key={row.label} aria-label={label}>{content}</div>
          : <Action key={row.label} action={action} className="hm-dashboard-target hm-analytics-stack-row" data-from={row.from} data-to={row.to} data-family={row.family} data-outcome={row.outcome} aria-label={`${label} Open activity of ${scoped}.`}>{content}</Action>;
      })}
      {chart.note ? <p className="hm-dashboard-muted">{chart.note}</p> : null}
    </div>;
  }
  return <div className="hm-analytics-bars" aria-label={`${chart.title}, ${chart.unit}`}>
    {chart.rows.map((row, index) => <div className="hm-analytics-row" key={`${row.label}:${index}`}>
      <span className="hm-analytics-row-label">{row.label}</span>
      <div className="hm-analytics-values">{row.values.map((item, i) => {
        const label = `${row.label}, ${item.label}: ${display(item.value)} ${chart.unit}`;
        const space = M().SPACE_ID_RE.test(row.space || '') ? row.space : scoped;
        const action = item.noDrill || !space ? null : row.from && row.to ? 'dash-analytics-day' : item.family || row.family || row.space ? 'dash-analytics-drill' : null;
        const content = <><span>{item.label}</span><span className="hm-analytics-track" aria-hidden="true"><span className={`hm-analytics-fill hm-analytics-color-${item.color ?? i % 4}`} style={{ width: `${item.value === null ? 0 : item.value / max * 100}%` }} /></span><strong>{display(item.value)}</strong></>;
        return action && item.value !== null ? <Action key={i} action={action} className="hm-dashboard-target hm-analytics-mark" data-from={row.from} data-to={row.to} data-family={item.family || row.family} data-outcome={item.outcome || row.outcome} data-space={row.space} aria-label={`${label}. Open activity of ${space}.`}>{content}</Action>
          : <div key={i} className="hm-analytics-mark" aria-label={label}>{content}</div>;
      })}</div>
    </div>)}
    {chart.unavailable ? <p>{chart.unavailable}</p> : null}
    {chart.note ? <p className="hm-dashboard-muted">{chart.note}</p> : null}
  </div>;
}

function AnalyticsDetails({ chart, data, view }) {
  const m = M(), s = view.snapshot, consolidation = data.families?.consolidation || {}, tokens = consolidation.tokens || {};
  const failed = <Notice title={`This section could not be built (${chart.error})`}>The other panels are unaffected.</Notice>;
  switch (chart.id) {
    case 'operations': return <div id="dashTimeline">{chart.error ? failed : <Timeline data={data} ui={s.ui} />}</div>;
    case 'results': return <div id="dashResults"><Results data={data} /><DataTable caption="All terminal and active states" heads={['Family', ...[...m.TERMINAL, ...m.ACTIVE].map(state => m.OUTCOME_LABELS[state])]} rows={m.OP_FAMILIES.filter(family => Object.hasOwn(data.families || {}, family)).map(family => [m.FAMILY_LABELS[family], ...m.TERMINAL.map(state => fmt(data.families[family]?.outcomes?.[state])), ...m.ACTIVE.map(state => fmt(data.families[family]?.active?.[state]))])} /></div>;
    case 'durations': return <div id="dashDurations">{chart.error ? failed : <><p>{chart.method}</p><Durations families={chart.timingFamilies} ui={s.ui} /></>}</div>;
    case 'ranking': return <><div id="dashRanking">{chart.error ? failed : <><Filter label="Rank by" name="rankBy" value={s.filters.rankBy} change={view.change} options={choices(m.RANK_BY, m.RANK_LABELS)} /><Ranking data={data} /></>}</div><div id="dashMatrix"><Matrix data={data} ui={s.ui} /></div></>;
    case 'notes': {
      const average = m.kpiTiles(data).find(tile => tile.key === 'notes_per_consolidation');
      return <><Results data={data} /><Metrics rows={[["Notes selected", <Measure value={consolidation.notes_total} />], ["Processed", <Measure value={consolidation.notes_processed} />], ["Discarded", <Measure value={consolidation.notes_discarded} />], ["Batches completed", <Measure value={consolidation.batches_completed} />], ["Batches total", <Measure value={consolidation.batches_total} />], ["Notes per consolidation", <>{average.display} {average.detail} {average.previous?.display ? `· previous ${average.previous.display}` : average.previous?.note || ''}</>]]} /></>;
    }
    case 'tokens': {
      const total = m.TERMINAL.every(state => Number.isSafeInteger(consolidation.outcomes?.[state])) ? m.TERMINAL.reduce((sum, state) => sum + consolidation.outcomes[state], 0) : null;
      return <Metrics rows={[["Prompt tokens", fmt(tokens.prompt)], ["Completion tokens", fmt(tokens.completion)], ["Reporting operations", total === null ? fmt(tokens.reported) : `${fmt(tokens.reported)} of ${fmt(total)} terminal operations`], ["Completion tokens per operation second", tokens.completion_per_second == null ? m.DASH : `${m.fmtDecimal(tokens.completion_per_second, 2)} tokens/s`]]} />;
    }
    case 'pending': return <div id="dashBacklog">{chart.error ? failed : <><p>{chart.method}</p><Backlog data={data} filters={s.filters} /></>}</div>;
    case 'sizes': return chart.error ? failed : <SizeDetails rows={data.backlog?.sizes} />;
    case 'compaction': return <div id="dashCompaction"><Compaction data={data} /></div>;
    case 'long': return <div id="dashLong"><LongMemory data={data} /></div>;
    default: return null;
  }
}

function AnalyticsPage({ view, root }) {
  const s = view.snapshot, summary = s.summary, data = summary.state === 'ready' ? summary.data : null, m = M();
  const [open, setOpen] = useState({});
  const charts = data ? m.analyticsCharts(data) : [];
  return <Scoped.Provider value={m.SPACE_ID_RE.test(s.filters.space || '') ? s.filters.space : ''}><div id="dashPage" ref={root} className="hm-dashboard hm-analytics" data-dashboard-presentation="design-system">
    <header className="hm-dashboard-heading"><div><p className="hm-dashboard-eyebrow">Workspace overview</p><h1>Analytics</h1><p className="hm-dashboard-muted">Activity across your shared memory.</p></div></header>
    <Filters snapshot={s} change={view.change} label="Analytics filters" disabled={s.refused} />
    <div id="dashScope" className="hm-dashboard-scope"><p>{s.filters.space ? `Space ${s.filters.space}` : data?.scope && Number.isSafeInteger(data.scope.spaces_count) ? `${fmt(data.scope.spaces_count)} space${data.scope.spaces_count === 1 ? '' : 's'}` : 'Authorized spaces'} · Last {m.WINDOW_LABELS[s.filters.window]}{s.filters.family ? ` · ${m.FAMILY_LABELS[s.filters.family]}` : ''}{s.filters.outcome ? ` · ${m.OUTCOME_LABELS[s.filters.outcome] || 'Active'} only` : ''}</p><span>{summary.at ? `Updated ${instant(summary.at)}` : 'Not updated yet'}</span>{summary.stale ? <Notice status="warning">Refresh failed: showing the last data</Notice> : null}</div>
    <p className="hm-dashboard-muted">{s.filters.outcome ? 'The result filter narrows operation series, rankings and duration samples.' : 'Operation series, rankings, matrix and duration samples include executed states only (succeeded, partial and failed).'} KPIs and measured totals retain all outcomes for the selected families.</p>
    <div id="opsNotices">{s.notices.map(item => <Notice key={item} status="warning">{item}</Notice>)}</div>
    {data ? <Coverage data={data} analytics /> : <div id="dashCoverage" />}
    <div id="dashNotice">{summary.state === 'loading' ? <Loading>Loading activity…</Loading> : !data ? <Notice title={summary.state === 'disabled' ? 'Disabled' : 'Not available'} action={summary.state === 'disabled' || s.refused ? null : <Action action="dash-retry" variant="secondary">Retry</Action>}>{summary.message || 'Activity analytics are unavailable.'}</Notice> : null}</div>
    {data ? <RegionBoundary reset={data}><Kpis data={data} /></RegionBoundary> : <div id="dashKpis" />}
    {data ? [['Activity and reliability', charts.slice(0, 4)], ['Consolidation and inference', charts.slice(4, 6)], ['Memory and backlog', charts.slice(6, 10)]].map(([heading, group]) => <section className="hm-analytics-section" key={heading}><h2>{heading}</h2><div className="hm-dashboard-grid">{group.map(chart => <RegionBoundary key={chart.id} reset={data}><Region id={`analytics-${chart.id}`} title={chart.title}>
      {chart.error ? <Notice title={`This section could not be built (${chart.error})`}>The other panels are unaffected.</Notice> : <AnalyticsBars chart={chart} />}<Disclosure title="Details" open={!!open[chart.id]} onOpenChange={value => setOpen(previous => ({ ...previous, [chart.id]: value }))}><div className="hm-analytics-detail"><AnalyticsDetails chart={chart} data={data} view={view} /></div></Disclosure>
    </Region></RegionBoundary>)}</div></section>) : null}
  </div></Scoped.Provider>;
}
export function DashboardView({ view, identity }) {
  const s = view.snapshot;
  const analytics = s.mode === 'analytics';
  const focused = useRef(false), root = useRef(null);
  useLayoutEffect(() => {
    if (focused.current && document.activeElement === document.body) document.getElementById('content')?.focus({ preventScroll: true });
    return () => { focused.current = !!root.current?.contains(document.activeElement); };
  }, [s]);
  if (analytics) return <AnalyticsPage view={view} root={root} />;
  return <HomeView view={view} root={root} identity={identity} />;
}
