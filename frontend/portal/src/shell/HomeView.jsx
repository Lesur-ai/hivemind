import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Banner, Button, Card, ClockIcon, Collapsible, Dialog, EmptyState, GraphIcon, Icon, LightningIcon, Link, Lozenge, Select, Spinner } from '@lesur-ai/hivemind-ui';
import { ConsolidationTiles } from './ConsolidationView.jsx';
import { createDismissalStore } from './space-base/alert-dismissal.js';
import { activityHash } from './space-base/activity-route.js';
import './home.css';

const model = () => window.PortalDashboardModel;
const count = value => Number.isSafeInteger(value) && value >= 0 ? model().fmtCount(value) : 'Unavailable';
const stamp = value => Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString('en-GB', { timeZone: 'UTC', year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) + ' UTC' : 'Unknown time';
const codes = ['observation', 'decision', 'todo', 'insight', 'question', 'progress', 'issue'];
const labels = ['Observation', 'Decision', 'To do', 'Insight', 'Question', 'Progress', 'Issue'];
const reason = value => ({ agent_overflow: 'The contributing-agent limit was exceeded; ranking and remainder are unavailable.',
  unknown_authors: 'Some notes have no identified contributor.', incomplete_history: 'Collection history is incomplete.',
  not_collected: 'Notes were not collected for this period.', history_unverified: 'Collection history could not be verified.',
  filtered_out: 'Note collection is outside this scope.' }[value] || value || 'Not collected for this period.');
const percent = ratio => ratio === 1 ? '100%' : ratio > 0 && ratio < 0.01 ? '<1%' : `${Math.min(99, Math.round(ratio * 100))}%`;
const partialBucket = coverage => coverage?.complete === false || coverage?.partial_window === true;
const bucketText = (value, coverage) => {
  if (value === null) return 'No data collected';
  if (!partialBucket(coverage)) return `${count(value)} notes`;
  const detail = Number.isFinite(coverage.ratio) && coverage.ratio < 1 ? `${percent(coverage.ratio)} time coverage` :
    coverage.partial_window ? 'interval still open' : 'partial collection';
  return `${count(value)} notes observed · ${detail}`;
};
const withheld = { source_unavailable: 'Source no longer available', provenance_expired: 'Source access expired', unverifiable: 'Source could not be checked' };
function State({ state, children }) {
  return <p className="hm-home-state" role="status">{state === 'loading' && <Spinner decorative size="sm" />}{children}</p>;
}
function QuietLine({ icon, title, description }) {
  return <div className="hm-home-state hm-home-quiet-line" role="status">
    <span className="hm-home-quiet-icon" aria-hidden="true"><Icon icon={icon} /></span>
    <div><h3>{title}</h3><p className="hm-home-muted">{description}</p></div>
  </div>;
}
function Panel({ id, title, children }) {
  return <section data-home-chart={id}><Card title={title} headingLevel={2}><div className="hm-home-chart-body">{children}</div></Card></section>;
}
function BarRows({ rows, label }) {
  const max = Math.max(1, ...rows.map(row => Number.isFinite(row.value) ? row.value : 0));
  return <ol className="hm-home-bars" aria-label={label}>{rows.map((row, i) => <li key={row.key || i}>
    <span className="hm-home-bar-label">{row.label}</span><span className="hm-home-track" aria-hidden="true"><i style={{ width: `${Number.isFinite(row.value) ? row.value / max * 100 : 0}%` }} /></span><strong>{count(row.value)}</strong>
  </li>)}</ol>;
}
function Histogram({ data, buckets, bucket, coverage }) {
  const max = Math.max(1, ...data.filter(Number.isFinite));
  return <div className="hm-home-histogram" role="img" aria-label={`Received notes per ${bucket}, UTC. ${data.map((n, i) => `${buckets[i]}: ${bucketText(n, coverage[i])}`).join('; ')}`}>
    {data.map((n, i) => {
      const partial = n !== null && partialBucket(coverage[i]);
      const showValue = data.length <= 7 || i % Math.ceil(data.length / 6) === 0;
      return <div key={i} data-partial={partial || undefined} title={`${stamp(buckets[i])}: ${bucketText(n, coverage[i])}`}>
        <span>{n === null ? '?' : showValue ? `${n}${partial ? '*' : ''}` : partial ? '*' : ''}</span><i style={{ height: `${n === null ? 0 : n / max * 100}%` }} /><small>{i % Math.ceil(data.length / 7) === 0 ? model().bucketLabel(buckets[i], bucket, {}) : ''}</small>
      </div>;
    })}
  </div>;
}
function Heatmap({ data, buckets, bucket, coverage }) {
  const rows = data.spaces.map((space, i) => ({ label: space, values: data.cells[i] }));
  if (data.others?.spaces) rows.push({ label: `${data.others.spaces} other spaces`, values: data.others.counts });
  const max = Math.max(1, ...rows.flatMap(row => row.values).filter(Number.isFinite));
  return rows.length ? <div className="hm-home-heat-scroll"><table className="hm-home-heat" aria-label="Notes received by space and time, UTC">
    <thead><tr><th scope="col">Space</th>{buckets.map((at, i) => <th scope="col" key={i}>{model().bucketLabel(at, bucket, {})}</th>)}</tr></thead>
    <tbody>{rows.map(row => <tr key={row.label}><th scope="row">{row.label}</th>{row.values.map((n, i) => <td key={i} title={`${row.label}, ${stamp(buckets[i])}: ${bucketText(n, coverage[i])}`} aria-label={bucketText(n, coverage[i])}
      style={{ background: n === null ? undefined : `color-mix(in srgb, var(--hm-color-chart-categorical-1) ${Math.round(8 + n / max * 55)}%, var(--hm-elevation-surface-raised-default))` }}>{n === null ? '?' : `${n}${partialBucket(coverage[i]) ? '*' : ''}`}</td>)}</tr>)}</tbody>
  </table></div> : <p>No spaces have recorded notes in this period.</p>;
}
// #3107: local notes carry a declared name, never an authenticated agent identity, so no ranking can appear.
const LOCAL_RANKING = 'Agent ranking is not available in local mode.';
function Charts({ summary, noSpaces, local }) {
  const data = summary.data, home = data?.home_activity, buckets = data?.window?.buckets || [];
  const unavailable = !home || !['ok', 'partial'].includes(home.status);
  const warming = home?.reason === 'not_collected';
  const message = summary.state === 'loading' ? 'Loading activity…' : summary.message || reason(home?.reason || data?.errors?.find(item => item.section === 'home_activity')?.code);
  const fallback = <State state={summary.state}>{message}</State>;
  if (unavailable || home.totals?.notes_received === 0 || noSpaces) {
    const copy = summary.state === 'loading' ? null : noSpaces ? ['Your spaces start here', 'Once you have access to a space, its activity will appear here.'] :
      warming ? ['Activity will build here', 'Notes sent while collection is on will appear in this view.'] :
      !unavailable ? ['A quiet stretch', 'No notes arrived in this period. New notes will show up here as they come in.'] :
      summary.state === 'disabled' ? ['Activity collection is off', 'Charts will appear once collection is enabled and notes arrive.'] : ['Activity is taking a moment', message];
    return <Panel id="histogram" title="Note activity">{copy ? <EmptyState headingLevel={3} icon={<Icon icon={GraphIcon} />} title={copy[0]} description={copy[1]} /> : fallback}</Panel>;
  }
  const coverage = home.coverage?.buckets || [];
  const legend = coverage.some(partialBucket) ? ' · * partial or still open' : '';
  return <div className="hm-home-charts" aria-label="Four activity charts">
    <Panel id="histogram" title={`Notes per ${data.window.bucket}`}>{!Array.isArray(home.histogram) ? fallback : <><Histogram data={home.histogram} buckets={buckets} bucket={data.window.bucket} coverage={coverage} /><p className="hm-home-muted">Notes received · UTC{legend} · ? no data</p></>}</Panel>
    <Panel id="agents" title="Notes by agent · Top 5">{local ? <p>{LOCAL_RANKING}</p> : !home.agents?.available ? <p>{reason(home.agents?.reason)}</p> : <>
      {home.agents.rows?.length ? <BarRows label="Top five agents by note contribution" rows={home.agents.rows.map(row => ({ key: row.agent_id, label: row.display_name || row.agent_id, value: row.notes }))} /> : <p>Agent names will appear once notes can be linked to their authors.</p>}
      <p className="hm-home-muted">{home.agents.complete ? 'Note contribution.' : 'Identified contributors only.'}{home.agents.others?.agents > 0 ? ` ${count(home.agents.others.agents)} other agents · ${count(home.agents.others.notes)} notes.` : ''}{home.agents.unknown_notes ? ` ${count(home.agents.unknown_notes)} ${home.agents.unknown_notes === 1 ? 'note' : 'notes'} without an identified author.` : ''}</p>
    </>}</Panel>
    <Panel id="spaces" title="Notes by space">{!home.heatmap ? fallback : <><Heatmap data={home.heatmap} buckets={buckets} bucket={data.window.bucket} coverage={coverage} /><p className="hm-home-muted">{home.heatmap.omitted ? `${home.heatmap.omitted} spaces grouped into the remainder` : 'All observed active spaces'}{legend} · ? no data</p></>}</Panel>
    <Panel id="categories" title="Note categories">{!Array.isArray(home.categories) ? fallback : <><BarRows label="Seven canonical note categories" rows={codes.map((code, i) => ({ key: code, label: labels[i], value: home.categories.find(row => row.category === code)?.notes }))} />{home.unknown_category_notes > 0 && <p>{count(home.unknown_category_notes)} notes with an unknown category.</p>}</>}</Panel>
  </div>;
}
function Coverage({ summary }) {
  const home = summary.data?.home_activity, c = home?.coverage;
  if (!c || home.status === 'unavailable') return null;
  return <div className="hm-home-coverage">
    <span>{c.complete ? 'Complete collection' : 'Partial collection'}{Number.isFinite(c.ratio) && !c.complete ? ` · ${percent(c.ratio)} time coverage` : ''}</span>
    {!c.complete && <Collapsible title="Coverage details"><p>Counts reflect the notes we could observe. Collection started {stamp(c.collection_started_at)}. History retained from {stamp(c.retained_from)}.</p>
      <p>{count(c.gap_count)} gaps · {count(c.pending_records)} pending records · {count(c.dropped_records)} dropped · {count(c.history_unverified_count)} unverified histories.</p></Collapsible>}
  </div>;
}
function ConsolidationLanes({ snapshot }) {
  const { spaces, filters, inventorySuccess, inventoryError, homeLaneAccessChanged, canConsolidate, readOnly, refused } = snapshot;
  const scoped = spaces.filter(space => !filters.space || space.space_id === filters.space);
  const running = scoped.filter(({ consolidation: lane }) => lane?.running_job?.status === 'running');
  const queued = scoped.filter(({ consolidation: lane }) => lane?.running_job?.status !== 'running' && Number.isSafeInteger(lane?.queued_count) && lane.queued_count > 0);
  const ordered = [...running, ...queued];
  const missing = scoped.some(({ consolidation: lane }) => !lane || !['idle', 'running', 'queued', 'failed'].includes(lane.lane_state)
    || !Number.isSafeInteger(lane.queued_count) || lane.queued_count < 0);
  const unavailable = refused || inventoryError || homeLaneAccessChanged;
  const title = unavailable ? 'Lane status is taking a moment' : missing ? 'Lane status is still coming in' : 'All quiet in the lanes';
  const description = refused ? snapshot.summary.message : unavailable || missing ? 'Refresh to check your consolidation lanes.' : 'Running and queued consolidations will show up here.';
  return <Card className="hm-home-lanes" title="Consolidation lanes" headingLevel={2}
      description="Running and queued memory work across your spaces."
      action={canConsolidate && !refused && <Link href="#/consolidation">Open Consolidation</Link>}>
      {!inventorySuccess && !unavailable ? <State state="loading">Checking the lanes…</State> : unavailable || !ordered.length ?
        <QuietLine icon={LightningIcon} title={title} description={description} /> : <>
          <ul className="hm-home-lane-list" role="list">{ordered.slice(0, 6).map(({ space_id: space, display_name: name, consolidation: lane }) => {
            const job = lane.running_job?.status === 'running' ? lane.running_job : null;
            const tiles = job && !job.redacted && job.kind !== 'gc' ? window.PortalJobView.tilesView({ ...job, space_id: space }) : null;
            const queued = Number.isSafeInteger(lane.queued_count) && lane.queued_count > 0 ? lane.queued_count : 0;
            const href = readOnly ? `#/spaces/${encodeURIComponent(space)}` : activityHash(space, {
              family: job?.kind === 'manual_compaction' ? 'compaction' : 'consolidation', job: job?.kind === 'gc' ? '' : job?.job_id,
            });
            const work = job?.kind === 'gc' ? 'Cleanup' : job?.kind === 'manual_compaction' ? 'Compaction' : '';
            return <li key={space}>
              <div className="hm-home-lane-top"><Link href={href}>{name || space}</Link>
                <Lozenge status={job ? 'information' : 'neutral'}>{job ? 'Running' : 'Queued'}</Lozenge></div>
              {work && <p className="hm-home-muted">{work}</p>}
              <ConsolidationTiles view={tiles} />
              {queued > 0 && <p className="hm-home-muted">{count(queued)} queued</p>}
            </li>;
          })}</ul>
          <p className="hm-home-muted hm-home-lane-note">Checked {stamp(inventorySuccess)}{ordered.length > 6 ? ` · ${ordered.length - 6} more active lanes` : ''}{missing ? ' · Some lanes could not be checked' : ''}.</p>
        </>}
    </Card>;
}
function Activity({ feed, action, refused }) {
  const failed = feed.entries.filter(row => row.status === 'failed').length;
  // #3099: the local-mode refusal is permanent, so it is never worded as a wait.
  const empty = feed.state === 'local_unavailable' ? ['Hourly summaries are not available in local mode', 'This mode does not produce hourly recaps.'] :
    feed.state === 'disabled' ? ['Hourly summaries are off', 'Once enabled, summaries will appear after active hours.'] :
    refused || feed.message ? ['Hourly summaries are taking a moment', refused || feed.message] :
    feed.state === 'partial' ? ['Still piecing together the hour', 'Some summaries may appear after the next refresh.'] :
    ['Nothing to recap yet', 'Summaries will show up here after active hours.'];
  return <section className="hm-home-activity" aria-labelledby="homeActivityTitle">
    <div className="hm-home-section-heading"><div><h2 id="homeActivityTitle">Hourly summaries</h2>{feed.entries.length > 0 && <p className="hm-home-muted">Up to 10 summaries from the last 7 days · completed UTC hours.</p>}</div>
      {feed.pending && <Button variant="secondary" onClick={() => action('apply')}>Show new activity</Button>}
    </div>
    {!feed.entries.length ? feed.state === 'loading' ? <State state="loading">Loading hourly summaries…</State> :
      <QuietLine icon={ClockIcon} title={empty[0]} description={empty[1]} /> : <>
      {(feed.state === 'partial' || failed > 0) && <p role="status" className="hm-home-muted">{failed ? `${failed} failed completed-hour summaries. ` : ''}{feed.state === 'partial' ? 'Some hourly activity is missing.' : ''}</p>}
      <ol className="hm-home-feed">{feed.entries.map(row => {
        const open = feed.open === row.ref, id = `hour-${row.ref}`;
        const status = withheld[row.status];
        const title = row.status === 'ok' ? row.title : row.status === 'failed' ? `Summary failed: ${model().codeLabel(row.failure?.code || row.failure) || 'Unavailable'}` : row.status === 'pending' ? 'Summary in the works' : 'Nothing to recap this hour';
        return <li key={row.ref} data-hourly-row={row.ref}>
          <div className="hm-home-feed-row">
            <time dateTime={row.interval.from} title={`${stamp(row.interval.from)} – ${stamp(row.interval.to)}`}>{new Date(row.interval.from).toLocaleString('en-GB', { timeZone: 'UTC', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })} UTC</time>
            <span className="hm-home-space-cell"><Link href={`#/spaces/${encodeURIComponent(row.space_id)}`}>{row.space_id}</Link></span>
            {status ? <span className="hm-home-feed-note"><Lozenge status="neutral">{status}</Lozenge></span> :
              <Button variant="ghost" className="hm-home-feed-trigger" aria-expanded={open} aria-controls={id} onClick={() => action('open', row.ref)}><span className="hm-home-title">{title}</span><span aria-hidden="true">{open ? '−' : '+'}</span></Button>}
          </div>
          {open && !status && <div id={id} className="hm-home-hour-detail" role="region" aria-label={`Hourly detail for ${row.space_id}`}>
            {row.status === 'ok' && <><ul>{row.sentences.map((sentence, i) => <li key={i}><span className="hm-home-muted">{sentence.state}: </span>{sentence.text}</li>)}</ul><p>Contributors: {row.contributors.join(', ') || 'Unavailable'}</p></>}
            <p className="hm-home-muted">{row.generated_at ? `Generated ${stamp(row.generated_at)} · ` : ''}Revision {row.revision}.{row.coverage?.late_unsummarized > 0 ? ' Late notes are outside this recap.' : ''}</p>
            <div className="hm-home-source-buttons" aria-label="Source references">{row.sources?.map(source => <Button variant="secondary" key={source.index} onClick={() => action('source', row.ref, source.index)}>Source {source.index + 1} · {source.availability}</Button>)}</div>
            {feed.source && <div className="hm-home-source" role="status">{feed.source.state === 'loading' ? 'Checking current source access…' : feed.source.state === 'unavailable' ? feed.source.message : <>
              <strong>Source {feed.source.index + 1} · {feed.source.row.availability}</strong>
              {typeof feed.source.row.text === 'string' ? <pre>{feed.source.row.text}</pre> : <p>Source text is {feed.source.row.availability}. No retained text is available.</p>}{feed.source.row.truncated && <p>Source text was shortened to the supported limit.</p>}
            </>}</div>}
          </div>}
        </li>;
      })}</ol>
    </>}
  </section>;
}
function useFailureDismissals(identity, operations) {
  const { user_id, auth_type, token_hash, tenant_id } = identity || {};
  const caller = useMemo(() => ({ user_id, auth_type, token_hash, tenant_id }), [user_id, auth_type, token_hash, tenant_id]);
  const [dismissal, setDismissal] = useState(null), [identified, setIdentified] = useState(null), [, redraw] = useState(0);
  const store = dismissal?.caller === caller ? dismissal.store : null;
  const keys = JSON.stringify(operations.filter(row => row.state === 'failed' && row.op).map(row => row.key));
  useEffect(() => {
    let current = true, storage;
    try { storage = window.localStorage; } catch { /* Dismissal can remain in memory. */ }
    // A non-string scope separates Home preferences from every space's Overview.
    void createDismissalStore({ instance: location.origin, caller, spaceId: [null, caller.tenant_id], storage })
      .then(value => { if (current) setDismissal({ caller, store: value }); });
    return () => { current = false; };
  }, [caller]);
  useEffect(() => {
    let current = true;
    if (store) void store.identify(JSON.parse(keys).map(key => ({ key, kind: 'failed-operation', occurrence: [key] })))
      .then(rows => { if (current) setIdentified({ store, ids: new Map(rows.map(row => [row.key, row.id])) }); });
    return () => { current = false; };
  }, [store, keys]);
  const ids = identified?.store === store ? identified.ids : null;
  return {
    id: row => row.state === 'failed' ? ids?.get(row.key) : undefined,
    hidden: row => row.state === 'failed' && !!store?.hidden(ids?.get(row.key)),
    dismiss: rows => {
      for (const row of rows) store.dismiss(ids.get(row.key));
      redraw(value => value + 1);
    },
  };
}
export function HomeView({ view, root, identity }) {
  const s = view.snapshot, data = s.summary.data, home = data?.home_activity, action = view.homeAction;
  const [identityDialog, setIdentityDialog] = useState(false);
  const heading = useRef(null);
  const unavailable = s.refused ? s.summary.message : null;
  const noSpaces = s.inventorySuccess && !s.inventoryError && !s.homeLaneAccessChanged && !s.spaces.length;
  const local = !!window.deploymentIsLocal?.();
  // #3107: in local mode the contributing-agent total says why it has no value instead of "Unavailable".
  const localTotal = key => local && key === 'contributing_agents';
  const href = `#/analytics${model().analyticsPath(s.filters).split('?')[1] ? `?${model().analyticsPath(s.filters).split('?')[1]}` : ''}`;
  const failedHours = s.feed.entries.filter(row => row.status === 'failed');
  const operations = (s.homeAttention?.rows || []).map(model().operationRow);
  const dismissals = useFailureDismissals(identity, operations);
  const visible = operations.filter(row => !dismissals.hidden(row));
  const shown = visible.slice(0, 3), dismissible = shown.filter(dismissals.id);
  const successRate = data?.kpis?.success_rate, failures = successRate?.failures;
  // The KPI can include failures outside the bounded operation sample. Only
  // offset known dismissed failures that can contribute to this aggregate.
  const dismissedFailures = operations.filter(row => dismissals.hidden(row)
    && (!Array.isArray(successRate?.families) || successRate.families.includes(row.family))).length;
  const operationAttention = visible.length > 0 || failures > dismissedFailures || s.homeAttention?.more;
  // Incomplete collection is described by Coverage; only observed failures need an alert.
  const attention = operationAttention || failedHours.length > 0;
  // #2118: operations are inspected in their space's Activity; without a known space no link is offered.
  const inspect = model().activityHandoff({ ...s.filters, outcome: 'failed' }, {});
  const oldest = visible.map(row => row.finishedAt || row.startedAt || row.queuedAt).filter(at => Number.isFinite(Date.parse(at))).sort()[0];
  return <div id="dashPage" ref={root} className="hm-dashboard hm-home" data-dashboard-presentation="design-system">
    <header className="hm-dashboard-heading hm-home-heading"><div><p className="hm-dashboard-eyebrow">Your memory workspace</p><h1 ref={heading} tabIndex={-1}>Home</h1><p className="hm-home-intro">See what’s arriving, what’s consolidating, and what your spaces remember.</p></div>
      <div className="hm-home-scope"><Select aria-label="Home space" disabled={s.refused} options={[{ value: '', label: 'All authorized spaces' }, ...s.spaces.map(row => ({ value: row.space_id, label: row.space_id }))]} value={s.filters.space} onValueChange={value => view.change('space', value)} />
        <Select aria-label="Home period" disabled={s.refused} options={[{ value: '24h', label: 'Last 24 hours' }, { value: '7d', label: 'Last 7 days' }, { value: '30d', label: 'Last 30 days' }]} value={s.filters.window} onValueChange={value => view.change('window', value)} /></div>
    </header>
    <div className="hm-home-actions">{s.canIdentity && !s.refused && <><Button variant="secondary" onClick={() => setIdentityDialog(true)}>Add user</Button><Button variant="secondary" onClick={() => { window.location.hash = '#/identity/agents'; }}>Add agent</Button></>}
      <span className="hm-hit"><Link href={href}>Open Analytics</Link></span>
    </div>
    {s.notices.length > 0 && <div id="opsNotices">{s.notices.map(item => <p key={item} role="status">{item}</p>)}</div>}
    {!operationAttention && s.homeAttention?.message && <p className="hm-home-muted" role="status">{s.homeAttention.message}</p>}
    {data?.errors?.length > 0 && <p className="hm-home-muted" role="status">{data.errors.length} aggregate section(s) unavailable: {data.errors.map(item => model().codeLabel(item.code)).join(', ')}.</p>}
    {attention ? <Banner status="warning" title="Activity needs attention" dismissLabel="Dismiss shown failures"
      onDismiss={dismissible.length ? () => { dismissals.dismiss(dismissible); heading.current?.focus({ preventScroll: true }); } : undefined}
      actions={<>{inspect && <span className="hm-hit"><Link href={`#${inspect}`}>Open activity of {s.filters.space}</Link></span>}{s.admin && <span className="hm-hit"><Link href="#/operator/configuration">Configuration</Link></span>}</>}>
      {operationAttention && <div data-home-operation-attention>
        <p>{visible.length ? `${visible.length} failed or blocked operations shown${s.homeAttention.more ? ' · more in each space’s Activity' : ''}. ` : ''}
          {!visible.length && s.homeAttention?.more ? 'More failed or blocked operations are available in each space’s Activity. ' : ''}
          {Number.isSafeInteger(failures) ? `${count(failures)} recorded failures in this period. ` : ''}
          {oldest ? `Oldest of those shown: ${stamp(oldest)} (${model().fmtDuration(Math.max(0, (Date.parse(s.homeAttention.at) - Date.parse(oldest)) / 1000))} ago). ` : ''}{s.homeAttention?.message}</p>
        {shown.map(row => { const target = model().activityHandoff(s.filters, { space: row.space, family: row.family });
          const title = `${row.stateLabel} ${row.familyLabel.toLowerCase()} · ${row.space}${row.state === 'blocked' ? ' · view active operations' : ''}`;
          return <p key={row.key}>
          {target ? <span className="hm-hit"><Link href={`#${target}`}>{title}</Link></span> : title}
          {' · '}{model().codeLabel(row.error || row.reason) || 'Cause not recorded'} · {stamp(row.when)}
        </p>; })}
        {visible.length > 3 && <p>{visible.length - 3} more affected operations in this sample. Open the space’s Activity for details and supported recovery.</p>}
      </div>}
      {failedHours.length ? `${failedHours.length} completed-hour summaries unavailable; oldest ${stamp(failedHours.at(-1).interval.from)}; cause ${[...new Set(failedHours.map(row => model().codeLabel(row.failure?.code || row.failure)))].slice(0, 3).join(', ')}. Expand the affected activity for sources.` : ''}
    </Banner> : null}
    <ConsolidationLanes snapshot={s} />
    <section className="hm-home-overview" aria-labelledby="homeOverviewTitle">
      <div className="hm-home-section-heading"><div><h2 id="homeOverviewTitle">Notes in motion</h2>
        <p className="hm-home-muted">{data ? `${stamp(data.window.from)} – ${stamp(data.window.to)}` : `Last ${model().WINDOW_LABELS[s.filters.window]}`}{s.summary.at ? ` · Updated ${stamp(s.summary.at)}` : ''}</p></div>
        {!noSpaces && <Coverage summary={s.summary} />}
      </div>
      {!noSpaces && home?.totals && home.status !== 'unavailable' && <dl className="hm-home-totals">{[['Received notes', 'notes_received'], ['Contributing agents', 'contributing_agents'], ['Active spaces', 'active_spaces']].map(([label, key]) => <div key={key}><dt>{label}</dt><dd data-unavailable={Number.isSafeInteger(home.totals[key]) && home.totals[key] >= 0 && !localTotal(key) ? undefined : ''}>{localTotal(key) ? 'Not in local mode' : count(home.totals[key])}</dd></div>)}</dl>}
      <Charts summary={s.summary} noSpaces={noSpaces} local={local} />
    </section>
    <Activity feed={s.feed} action={action} refused={unavailable} />
    <Dialog open={identityDialog} onOpenChange={setIdentityDialog} title="Add user" description="Identity admission and access grants are separate actions.">
      <p>People sign in with a configured identity provider, with a local password and authenticator, or both. Creating a local user and its one-use setup access is done in Users; this shortcut sends no invitation.</p>
      <Button variant="secondary" onClick={() => { setIdentityDialog(false); window.location.hash = '#/identity/users'; }}>Open users and sign-in methods</Button>
      <p>For a user who already exists, grant access to an authorized space or project.</p>
      {/* #2195: an operator grants space and project access in Memory Operations. */}
      <Button variant="primary" onClick={() => { setIdentityDialog(false); window.location.hash = '#/operator/memory'; }}>Open access grants</Button>
    </Dialog>
  </div>;
}
