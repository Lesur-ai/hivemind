import React, { useEffect, useLayoutEffect, useRef, useState } from 'react';
import {
  ArrowRightIcon, ArrowUpRightIcon, Avatar, Badge, Banner, Button, Card, CheckCircleIcon,
  Drawer, EmptyState, Icon, Link, Lozenge, Progress, Select, Spinner, Tooltip,
} from '@lesur-ai/hivemind-ui';
import { ConsolidationTiles, JobInspector } from '../ConsolidationView.jsx';
import { CreatedBy, SpacePerson, normalizeCreatedBy } from '../space-primitives.jsx';
import { bankFileSize } from './bank-guide.js';
import { knownCount } from './contracts.js';
import { LIVE_BUDGET, fiveMinuteBars, liveActivity, liveMinutes, liveQueue, liveRoster, liveSpaceHash, overviewActivity } from './live-data.js';
import { redactEndpoint } from './long/status-model.js';
import { synthesisBrief } from './overview-data.js';
import { CATEGORY_COLOR, consolidationRights, departedNotes, notePreview, readCovers, sortNotes } from './short.js';
import { ConsolidateDialog } from './ShortNotes.jsx';
import './live-view.css';

const unknown = '—';
const count = value => knownCount(value) === null ? unknown : value.toLocaleString();
const valueText = value => typeof value === 'string' && value.trim() ? value : unknown;
const stamp = value => value ? window.fmtTimestamp(value, { readable: true }).text || unknown : unknown;
const clock = new Intl.DateTimeFormat('en-GB', { timeStyle: 'medium' });
const asTime = value => Number.isFinite(value) ? clock.format(value) : unknown;
const day = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short' });
const localDay = value => Number.isFinite(value) ? day.format(value) : null;
const clip = (value, limit) => {
  const characters = Array.from(value);
  return characters.length > limit ? characters.slice(0, limit - 1).join('') + '…' : value;
};
const screenIcon = {
  light: <g fill="none" stroke="currentColor" strokeWidth="12" strokeLinecap="round" strokeLinejoin="round">
    <rect x="24" y="42" width="208" height="144" rx="16" /><path d="M128 186v28m-40 0h80" />
  </g>,
  selectedFill: <rect x="24" y="42" width="208" height="144" rx="16" />,
};
const reducedMotion = () => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches === true;

function IconAction({ icon, label, onClick, size = 'icon-md' }) {
  return <Tooltip content={label} trigger={<Button variant="ghost" size={size} aria-label={label}
    className="hm-live-hit" onClick={onClick}><Icon icon={icon} /></Button>} />;
}

// The operator view is the Space Overview (#2157); only the TV display has its own route.
export function SpaceLiveLinks({ spaceId }) {
  const open = () => {
    void document.documentElement.requestFullscreen?.().catch(() => {});
    location.hash = liveSpaceHash(spaceId);
  };
  return <span className="hm-live-shortcuts">
    <IconAction size="icon-sm" icon={screenIcon} label="Open TV mode" onClick={open} />
  </span>;
}

function buckets(notes, property) {
  const counts = new Map();
  for (const note of notes) {
    const key = note[property] || 'Unknown';
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  return [...counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
}

function Unavailable({ section, empty = 'Nothing reported' }) {
  if (['idle', 'loading'].includes(section?.status)) return <p className="hm-live-muted">Loading…</p>;
  return <p className="hm-live-muted">{section?.status === 'empty' ? empty : 'Unavailable'}</p>;
}

// ── TV display: unchanged from the delivered Live View. ──

function Facts({ rows }) {
  return <dl className="hm-live-facts">{rows.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>;
}

function TvDashboard({ info, short, graph }) {
  const notes = short.data?.notes || [];
  const agents = buckets(notes, 'agent'), categories = buckets(notes, 'category');
  const long = graph.data;
  return <Card title="Space dashboard" className="hm-live-dashboard">
    <section className="hm-live-dashboard-section">
      <h3>Statistics</h3>
      <dl className="hm-live-metrics">
        <div><dt>SHORT notes</dt><dd>{count(info.live?.notes_count)}</dd><dd>{bankFileSize(info.live?.total_size)}</dd></div>
        <div><dt>MID files</dt><dd>{count(info.bank?.files_count)}</dd><dd>{bankFileSize(info.bank?.total_size)}</dd></div>
      </dl>
    </section>
    <section className="hm-live-dashboard-section">
      <h3>Consolidation</h3>
      <Facts rows={[['Last consolidation', stamp(info.last_consolidation)], ['Consolidations', count(info.consolidation_count)],
        ['Notes processed', count(info.total_notes_processed)]]} />
    </section>
    <section className="hm-live-dashboard-section">
      <h3>Agents <Badge color="gray">{short.data ? agents.length : unknown}</Badge></h3>
      {!short.data ? <Unavailable section={short} /> : !agents.length ? <p className="hm-live-muted">No notes</p>
        : <ul className="hm-live-agents">{agents.slice(0, 3).map(([agent, total]) => <li key={agent}>
          <Avatar name={agent} size="sm" decorative /><span title={agent}>{clip(agent, 24)}</span><Badge color="gray">{total}</Badge>
        </li>)}</ul>}
      {agents.length > 3 && <p className="hm-live-muted">+{agents.length - 3} agents in the recent sample</p>}
    </section>
    <section className="hm-live-dashboard-section">
      <h3>Categories</h3>
      {!short.data ? <Unavailable section={short} /> : !categories.length ? <p className="hm-live-muted">No notes</p>
        : <ul className="hm-live-categories">{categories.slice(0, 8).map(([category, total]) => <li key={category}>
          <Badge color={CATEGORY_COLOR[category] || 'gray'}>{clip(category, 16)}</Badge>
          <span>{total} <span className="hm-live-muted">({Math.round(100 * total / notes.length)}%)</span></span>
        </li>)}</ul>}
      {categories.length > 8 && <p className="hm-live-muted">+{categories.length - 8} categories</p>}
      {short.data?.hasMore && <p className="hm-live-muted">Agent and category counts cover {notes.length} recent notes.</p>}
    </section>
    <section className="hm-live-dashboard-section">
      <h3>Long memory <Badge color="teal">LONG</Badge></h3>
      {long ? <Facts rows={[
        ['Connection', long.connected === false ? 'Not connected' : long.reachable === true ? 'Reachable' : long.reachable === false ? 'Unreachable' : unknown],
        ['Graph URL', long.config?.url ? clip(redactEndpoint(long.config.url).split(/[?#]/)[0], 55) : unknown],
        ['Memory ID', clip(valueText(long.config?.memory_id), 45)],
        ['Ontology', clip(valueText(long.config?.ontology), 45)],
        ['Last push', stamp(long.last_push)], ['Pushes', count(long.push_count)],
      ]} /> : <Unavailable section={graph} />}
    </section>
    <section className="hm-live-dashboard-section">
      <h3>Space</h3>
      <p className="hm-live-description">{clip(valueText(info.description), 135)}</p>
      <Facts rows={[[ 'ID', info.space_id ],
        ...(info.kind === 'personal' && typeof info.owner === 'string' && info.owner.trim()
          ? [['Owner', <SpacePerson name={clip(info.owner, 42)} />]] : []),
        ...(normalizeCreatedBy(info.created_by)
          ? [['Created by', <CreatedBy value={info.created_by} clip={name => clip(name, 42)} />]] : []),
        ['Created', stamp(info.created_at)]]} />
    </section>
  </Card>;
}

function TvFeed({ short }) {
  const notes = short.data?.notes || [];
  const matching = sortNotes(notes, {key:'time',order:'desc'});
  const shown = matching.slice(0, 7);
  return <Card title="Live feed" className="hm-live-feed" action={<Badge color="blue">SHORT</Badge>}>
    {!short.data ? <Unavailable section={short} /> : !shown.length ? <EmptyState headingLevel={3} title="No live notes" /> : <>
      <p className="hm-live-muted">Latest {shown.length} of {matching.length}{short.data.hasMore ? ' loaded notes' : ' notes'}</p>
      <ol className="hm-live-notes">{shown.map(note => <li key={note.key}>
        <div><time dateTime={note.timestamp} title={stamp(note.timestamp)}>{asTime(Date.parse(note.timestamp))}</time>
          {localDay(Date.parse(note.timestamp)) !== localDay(Date.now()) &&
            <span className="hm-live-note-day">{localDay(Date.parse(note.timestamp))}</span>}</div>
        <div className="hm-live-note">
          <div className="hm-live-note-meta"><Avatar name={note.agent || 'Unknown'} size="sm" decorative />
            <strong>{clip(note.agent || 'Unknown', 44)}</strong>
            {note.category && <Badge color={CATEGORY_COLOR[note.category] || 'gray'}>{clip(note.category, 22)}</Badge>}
          </div>
          <p>{clip(notePreview(note.content), 235)}</p>
        </div>
      </li>)}</ol>
    </>}
  </Card>;
}

function JobRow({ job, model, tile, requester = job.requested_by }) {
  const scope = job.kind === 'manual_compaction' ? 'MID compaction' : model.scopeLabel(job);
  return <article className="consol-job-row">
    <div className="consol-job-heading"><strong className="hm-consolidation-space">{clip(scope, 64)}</strong>
      <Lozenge status={job.status === 'running' ? 'information' : 'neutral'}>{job.status === 'running' ? 'Running' : 'Queued'}</Lozenge>
    </div>
    <p className="consol-job-meta">
      {knownCount(job.queue_position) !== null && <span>Position {job.queue_position}</span>}
      <span>{stamp(job.started_at || job.queued_at || job.requested_at)}</span>
      {requester && <span>Requested by {clip(String(requester), 30)}</span>}
    </p>
    {tile && <ConsolidationTiles view={tile} />}
  </article>;
}

function tvTiles(tile) {
  if (tile?.type !== 'tiles' || tile.total <= 72) return tile;
  let remaining = 72;
  const runs = [];
  for (const [state, count] of tile.runs) {
    if (!remaining) break;
    const shown = Math.min(remaining, count);
    runs.push([state, shown]);
    remaining -= shown;
  }
  return { ...tile, runs, summary: tile.summary + '. First 72 notes shown', sources: 'First 72 notes shown.' };
}

function TvActiveJobs({ queue, model }) {
  const running = queue?.running || [];
  const visible = running.slice(0, 4);
  return <Card title="In progress" className="hm-live-active" action={<Badge>{queue ? running.length : unknown}</Badge>}>
    {!queue || queue.incomplete && !running.length ? <p className="hm-live-muted">Running jobs unavailable</p>
      : !running.length ? <p className="hm-live-muted">No consolidation in progress</p>
        : running.length === 1 ? <JobRow job={running[0]} model={model} tile={tvTiles(model.tilesView(running[0]))} />
          : <ul className="hm-live-active-list">{visible.map(job => {
            const tile = model.tilesView(job);
            const progress = tile?.type === 'tiles' && tile.total > 0 ? 100 * tile.done / tile.total
              : tile?.type === 'bar' ? tile.pct : null;
            const label = tile?.type === 'tiles' ? `${tile.done}/${tile.total} notes` : tile?.label || 'Progress unavailable';
            return <li key={job.job_id}><div className="hm-live-active-row">
              <strong>{clip(model.scopeLabel(job), 42)}</strong><span>{label}</span>
            </div>
            {running.length === 2 && Number.isFinite(progress) && <Progress label={model.scopeLabel(job)} value={progress} showValue={false} />}</li>;
          })}</ul>}
    {running.length > visible.length && <p className="hm-live-muted">+{running.length - visible.length} more in progress</p>}
  </Card>;
}

function TvLatestConsolidation({ info, queue, synthesis }) {
  const latest = queue?.latest, prior = queue?.prior;
  const brief = synthesisBrief(synthesis.data?.synthesis);
  const result = latest?.result;
  const finished = latest?.finished_at;
  const recorded = info.last_consolidation;
  const isLatestReceipt = latest && (!recorded || Number.isFinite(Date.parse(finished)) && Date.parse(finished) >= Date.parse(recorded));
  const receipt = isLatestReceipt ? latest : null;
  return <Card title="Latest consolidation" className="hm-live-receipt" description={stamp(recorded || receipt?.finished_at)}
    action={<div className="hm-live-receipt-actions">
      {receipt && <Lozenge status={result?.status === 'partial' || result?.partial ? 'warning' : 'success'}>
        {result?.status === 'partial' || result?.partial ? 'Partial' : 'Completed'}</Lozenge>}
    </div>}>
    <div className="hm-live-summary">
      <div className="hm-live-flow"><Badge color="blue">SHORT</Badge><span aria-hidden="true">→</span><Badge color="purple">MID</Badge>
        {brief.date && <span className="hm-live-muted">Synthesis · {stamp(brief.date)}</span>}</div>
      {brief.available && brief.excerpt ? <p>{brief.excerpt}</p>
        : <p className="hm-live-muted">{synthesis.data ? 'No synthesis recorded' : 'Synthesis unavailable'}</p>}
      {receipt ? <dl className="hm-live-receipt-metrics">
        <div><dt>Notes processed</dt><dd>{count(result?.notes_processed)}</dd></div>
        <div><dt>Notes declared useless</dt><dd>{count(result?.notes_discarded_count)}</dd></div>
        <div><dt>Bank files updated</dt><dd>{count(result?.bank_files_updated)}</dd></div>
      </dl> : <p className="hm-live-muted">A matching job receipt is unavailable.</p>}
      {prior && <p className="hm-live-muted hm-live-history">Previous · {stamp(prior.finished_at)} · {count(prior.result?.notes_processed)} notes</p>}
    </div>
  </Card>;
}

function TvConsolidations({ info, spaceId, synthesis }) {
  const model = window.PortalJobView;
  const queue = liveQueue(info, spaceId, model);
  const shown = queue?.queued.slice(0, 2) || [];
  const countQueued = knownCount(queue?.queuedCount);
  return <section className="hm-consolidation hm-live-consolidations" aria-label="Live consolidations">
    <TvActiveJobs queue={queue} model={model} />
    <Card title="Consolidation queue" action={<Badge>{countQueued ?? (queue && !queue.incomplete ? queue.queued.length : unknown)}</Badge>}>
      {shown.length ? shown.map(job => <JobRow key={job.job_id} job={job} model={model} />)
        : <p className="hm-live-muted">{queue && !queue.incomplete && (countQueued ?? 0) === 0 ? 'No jobs queued' : 'Queue details unavailable'}</p>}
      {countQueued !== null && countQueued > shown.length && <p className="hm-live-muted">+{countQueued - shown.length} queued</p>}
    </Card>
    <TvLatestConsolidation info={info} queue={queue} synthesis={synthesis} />
  </section>;
}

function useLivePolling(snapshot, ms) {
  useEffect(() => {
    if (!ms) return;
    let timer, stopped = false, polling = false;
    const arm = () => {
      clearTimeout(timer);
      if (!stopped && !polling && document.visibilityState === 'visible') timer = setTimeout(poll, ms);
    };
    async function poll() {
      if (stopped || document.visibilityState !== 'visible') return;
      polling = true;
      try { await snapshot.refresh({ automatic: true }); } catch { /* Sections report their own status. */ }
      finally { polling = false; arm(); }
    }
    document.addEventListener('visibilitychange', arm);
    arm();
    return () => { stopped = true; clearTimeout(timer); document.removeEventListener('visibilitychange', arm); };
  }, [snapshot.refresh, ms]);
}

function useDisplayMode(host) {
  const [scale, setScale] = useState(1);
  const [full, setFull] = useState(() => !!document.fullscreenElement);
  useLayoutEffect(() => {
    if (!host.current) return;
    const update = () => setScale(Math.min(host.current.clientWidth / 1920, host.current.clientHeight / 1080));
    const observer = new ResizeObserver(update);
    update();
    observer.observe(host.current);
    return () => observer.disconnect();
  }, [host]);
  useEffect(() => {
    const sync = () => setFull(!!document.fullscreenElement);
    document.addEventListener('fullscreenchange', sync);
    return () => {
      document.removeEventListener('fullscreenchange', sync);
      if (document.fullscreenElement === document.documentElement) void document.exitFullscreen().catch(() => {});
    };
  }, []);
  return { scale, full };
}

const healthTone = { ok: 'success', warn: 'warning', error: 'danger', neutral: 'neutral' };

/** The full-screen TV display of one space: no navigation, fixed 16:9 stage. */
export function SpaceLiveView({ view, health }) {
  const { snapshot, liveMode } = view;
  const { identity: { spaceId }, sections } = snapshot;
  const [fullscreenFailed, setFullscreenFailed] = useState(false);
  const host = useRef(null), heading = useRef(null);
  const { scale, full } = useDisplayMode(host);
  const info = sections.metadata.data;
  const unavailable = sections.metadata.status === 'unauthorized';
  const stale = Object.values(sections).some(section => ['error', 'unauthorized', 'stale'].includes(section.status));
  const updatedAt = sections.metadata.updatedAt;
  useLivePolling(snapshot, unavailable ? 0 : LIVE_BUDGET.tvTickMs);
  useLayoutEffect(() => { heading.current?.focus(); }, []);
  const toggleFullscreen = async () => {
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else await document.documentElement.requestFullscreen();
      setFullscreenFailed(false);
    } catch { if (host.current?.isConnected) setFullscreenFailed(true); }
  };
  const status = unavailable ? 'Access unavailable' : stale ? 'Incomplete' : !updatedAt ? 'Loading' : 'Live';
  return <div ref={host} className="hm-space-live hm-space-live-tv"
    role="region" aria-label="TV mode" data-hm-theme="dark" data-live-mode={liveMode}>
    <div className="hm-live-stage" style={{ '--hm-live-scale': scale }}>
      <header className="hm-live-bar">
        <div className="hm-live-title">
          <img src="/static/img/hivemind-mark-32-dark.svg" alt="" width="40" height="40" />
          <div><p className="hm-live-muted">TV mode</p><h1 ref={heading} tabIndex={-1}>{clip(valueText(info?.display_name || spaceId), 65)}</h1></div>
        </div>
        <div className="hm-live-tools">
          <Lozenge status={stale ? 'warning' : status === 'Live' ? 'success' : 'neutral'}>{status}</Lozenge>
          <span className="hm-live-clock" aria-label="Last space refresh">{asTime(updatedAt)}</span>
          {!full && <IconAction icon={ArrowUpRightIcon} label="Enter fullscreen" onClick={toggleFullscreen} />}
        </div>
      </header>
      {fullscreenFailed && <Banner status="information" title="Browser fullscreen is unavailable" />}
      {view.slots?.alerts ? view.slots.alerts(snapshot) : unavailable || !info && sections.metadata.status === 'error' ? <Banner status="warning" title="Space unavailable"
        actions={<Button size="sm" variant="secondary" onClick={() => { location.hash = '#/spaces'; }}>Back to Spaces</Button>}>
        Check that this session can read the requested space.
      </Banner> : !info ? <Spinner label="Loading Live View" /> : <div className="hm-live-grid">
        <TvDashboard info={info} short={sections.short} graph={sections.graph} />
        <div className="hm-live-center">
          <TvFeed short={sections.short} />
        </div>
        <TvConsolidations info={info} spaceId={spaceId} synthesis={sections.synthesis} />
      </div>}
      <footer className="hm-live-footer">
        <div aria-label="System health">{health?.pills?.map(pill => <Lozenge key={pill.label} status={healthTone[pill.severity] || 'neutral'}>{pill.label}</Lozenge>)}
          {health?.checkedAt && <span>Services checked {health.checkedAt}</span>}</div>
        <span>{stale ? 'Some observations are unavailable or may be stale.' : 'Live View'}</span>
      </footer>
    </div>
  </div>;
}

// ── Live Overview (#2157): the Space Overview tab, from the approved prototype. ──

const compact = new Intl.NumberFormat('en-GB', { notation: 'compact', maximumSignificantDigits: 3 });
const brief = value => knownCount(value) === null ? unknown : compact.format(value);
const MINUTE = 60_000, HOUR = 60 * MINUTE;
const hhmm = value => { const at = Date.parse(value); return Number.isFinite(at) ? new Date(at).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' }) : unknown; };

// One shared second tick for the live cues (relative times, the running time of a job).
function useNow(ms = 1000) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => { const timer = setInterval(() => setNow(Date.now()), ms); return () => clearInterval(timer); }, [ms]);
  return now;
}
function ago(at, now) {
  if (!Number.isFinite(at)) return unknown;
  const seconds = Math.max(0, Math.round((now - at) / 1000));
  if (seconds < 5) return 'now';
  if (seconds < 60) return `${seconds} s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min`;
  return asTime(at);
}

const DIGITS = '0123456789';
// An odometer: each digit is a 0–9 strip that rolls to its new place when the figure changes. Columns are keyed
// from the right, so units stay put when the figure gains a digit; other characters (k, +, —, " KB") stay still, a space
// kept as a non-breaking one so "9.0 KB" never reads "9.0KB".
function Rolling({ value }) {
  const chars = [...String(value)];
  return <span className="hm-live-roll" aria-label={String(value)} role="img">{chars.map((char, index) => {
    const place = chars.length - 1 - index;
    return DIGITS.includes(char)
      ? <span key={`d${place}`} className="hm-live-roll-col" aria-hidden="true">
        <span className="hm-live-roll-strip" style={{ transform: `translateY(${-Number(char) * 10}%)`, transitionDelay: `${place * 60}ms` }}>
          {[...DIGITS].map(digit => <span key={digit}>{digit}</span>)}</span></span>
      : <span key={`c${place}${char}`} aria-hidden="true">{char === ' ' ? '\u00a0' : char}</span>;
  })}</span>;
}

// A curve over the last hour by minute, or the last 24 hours by hour. A bucket that was not measured is a gap, never a zero.
function Spark({ values, label, tone }) {
  if (!values?.some(n => n !== null)) return null;
  const max = Math.max(1, ...values.filter(n => n !== null));
  const points = values.map((n, i) => n === null ? null : [i * 100 / (values.length - 1), 22 - n / max * 20]);
  const d = points.map((point, i) => point && `${i && points[i - 1] ? 'L' : 'M'}${point[0].toFixed(2)},${point[1].toFixed(2)}`)
    .filter(Boolean).join(' ');
  const last = points[points.length - 1];
  return <span className={tone ? `hm-live-spark is-${tone}` : 'hm-live-spark'} role="img" aria-label={label}>
    <svg viewBox="0 0 100 24" preserveAspectRatio="none" aria-hidden="true">
      <path d={d} style={{ d: `path("${d}")` }} vectorEffect="non-scaling-stroke" /></svg>
    {last && <span className="hm-live-spark-now" aria-hidden="true" style={{ top: `${last[1] / 24 * 100}%` }} />}
  </span>;
}

function Pulse({ label, value, detail, spark }) {
  return <div className="hm-live-pulse-item"><dt>{label}</dt>
    <dd className="hm-live-pulse-value"><Rolling value={value} /></dd>
    {spark && <dd className="hm-live-pulse-spark">{spark}</dd>}
    <dd className="hm-live-muted">{detail}</dd></div>;
}

/**
 * Indicators from the scoped activity summary. Notes cover the last hour minute by minute when the server has that
 * window (#2158), else the last 24 hours by hour. Tokens and MID files written cover the last hour when the server
 * measures the space's own work (#2170): consolidation, compaction, hourly summaries and document answers; document
 * indexing is not counted and the tile says so. An older server keeps the 24-hour consolidation tokens. MID shows the
 * total size of the bank's files as its figure, with their number and, when measured, the files written in the hour
 * (#2245). Reads cover the agents' reads of SHORT, MID and LONG in the last hour when the server counts them (#2171);
 * Portal views are not counted, and an older server keeps "Not recorded by this server". An unknown value is "—".
 */
function LivePulse({ info, data }) {
  const minutes = data?.window !== '24h';
  const work = data?.tokensWindow === '1h';
  const partial = data?.complete === false ? ' · partial' : '';
  const tokenPartial = data?.tokensComplete === false ? ' · partial' : '';
  const midPartial = data?.midComplete === false ? ' · partial' : '';
  return <dl className="hm-live-pulse" aria-label="Live indicators">
    <Pulse label={minutes ? 'Notes · 1 h' : 'Notes · 24 h'} value={brief(data?.notesTotal)}
      spark={<Spark tone="notes" values={data?.notes} label={minutes ? 'Notes received per minute, last hour' : 'Notes received per hour, last 24 hours'} />}
      detail={`${brief(info.live?.notes_count)} waiting consolidation${partial}`} />
    <Pulse label={MID_TILE.label} value={bankFileSize(info.bank?.total_size)}
      spark={<Spark tone="mid" values={data?.mid} label="MID files written per minute, last hour" />}
      detail={MID_TILE.detail(info.bank?.files_count, data?.mid ? `${brief(data.midTotal)} written in 1 h${midPartial}` : null)} />
    <Pulse label={work ? 'Tokens · 1 h' : 'Tokens · 24 h'} value={brief(data?.tokens)}
      spark={<Spark tone="tokens" values={data?.tokenSeries} label={work ? 'Model tokens per minute, last hour' : 'Consolidation tokens per hour, last 24 hours'} />}
      detail={work ? `Indexing not counted${tokenPartial}`
        : knownCount(data?.tokens) === null ? 'Token usage unavailable' : `Consolidations only${tokenPartial}`} />
    {data?.reads
      ? <Pulse label="Reads · 1 h" value={brief(data.reads.total)}
        spark={<Spark tone="reads" values={data.reads.series} label="Memory reads per minute, last hour" />}
        detail={`SHORT, MID and LONG${data.reads.complete ? '' : ' · partial'}`} />
      : <Pulse label="Reads · 24 h" value={unknown} detail="Not recorded by this server" />}
  </dl>;
}

// The consolidation column opens like the dashboard one: two indicators, same band, same curves.
function ConsolidationPulse({ info, data }) {
  const minutes = data?.window !== '24h';
  const partial = data?.complete === false ? ' · partial' : '';
  const span = minutes ? '1 h' : '24 h';
  return <dl className="hm-live-pulse hm-live-consolidation-pulse" aria-label="Consolidation indicators">
    <Pulse label="Consolidations" value={brief(info.consolidation_count)}
      spark={<Spark tone="consolidations" values={data?.consolidations} label={minutes ? 'Consolidations finished per minute, last hour' : 'Consolidations per hour, last 24 hours'} />}
      detail={knownCount(data?.consolidationsTotal) !== null ? `${brief(data.consolidationsTotal)} in ${span}${partial}` : 'All time'} />
    <Pulse label="Notes processed" value={brief(info.total_notes_processed)}
      spark={<Spark tone="processed" values={data?.processed} label={minutes ? 'Notes processed per minute, last hour' : 'Notes processed per hour, last 24 hours'} />}
      detail={knownCount(data?.processedTotal) !== null ? `${brief(data.processedTotal)} in ${span}${partial}` : 'All time'} />
  </dl>;
}

// The mix of categories as one bar that reflows as notes arrive, and a legend that filters the Live feed.
function CategoriesBoard({ notes, selected, onSelect }) {
  const categories = buckets(notes, 'category'), total = notes.length || 1;
  return <section className={`hm-live-dashboard-section hm-live-board${selected !== 'all' ? ' has-selection' : ''}`}>
    <h3>Categories <span className="hm-live-muted">{categories.length}</span></h3>
    <div className="hm-live-category-bar" aria-hidden="true">{categories.map(([category, n]) =>
      <span key={category} data-color={CATEGORY_COLOR[category] || 'gray'} style={{ flexGrow: n }}
        className={selected !== 'all' && selected !== 'value:' + category ? 'is-dim' : undefined} />)}</div>
    <ul className="hm-live-category-list">{categories.slice(0, 8).map(([category, n]) => {
      const value = 'value:' + category, active = selected === value;
      return <li key={category} className={active ? 'is-selected' : undefined}>
        <button type="button" aria-pressed={active} aria-label={`Show ${category} notes`} onClick={() => onSelect(active ? 'all' : value)}>
          <span className="hm-live-category-dot" data-color={CATEGORY_COLOR[category] || 'gray'} />
          <span className="hm-live-category-name">{clip(category, 20)}</span>
          <span className="hm-live-category-count"><strong>{n}</strong> <span className="hm-live-muted">{Math.round(100 * n / total)}%</span></span>
        </button></li>;
    })}</ul>
    {categories.length > 8 && <p className="hm-live-muted">+{categories.length - 8} categories</p>}
  </section>;
}

const SLOT = 5 * MINUTE, SLOTS = 12;

// Agents that just moved from asleep to active: their row plays the wake-up once as it enters the active list.
const WAKE_MS = 2600;
function useWakes(awake, known) {
  const seen = useRef(null), now = Date.now();
  if (!seen.current) seen.current = { awake: new Set(awake), known: new Set(known), woke: new Map() };
  const state = seen.current;
  for (const key of awake) if (!state.awake.has(key) && state.known.has(key)) state.woke.set(key, now);
  state.awake = new Set(awake); state.known = new Set(known);
  return key => now - (state.woke.get(key) ?? -Infinity) < WAKE_MS;
}

// A loaded note belongs to a roster agent by the identity it carries, by its label only when it carries none.
const rosterKey = note => note.agentId ? 'id:' + note.agentId : note.localActorId ? 'local:' + note.localActorId : 'label:' + (note.agent || 'Unknown');

// Every agent of the space, most recent first: the person behind it when the server may show it, when it last
// wrote, and its last hour in five-minute bars. Agents that wrote in the last hour lead; the others are asleep,
// listed below in a quieter, compact form. Without the server's roster (an older server), the board lists the
// authors of the loaded notes. Choosing one filters the Live feed.
// The bars come from the server's minute series (`hour`, #2158) when it names the agent, by its stable id or else
// by its observed name; a bar of unmeasured minutes is empty. Otherwise they count the loaded notes.
function AgentsBoard({ notes, roster, hour, now, selected, onSelect }) {
  const byAgent = new Map();
  const entry = (key, name) => byAgent.get(key) || { key, name, ids: new Set(), person: null, total: 0, counted: false, last: -Infinity, slots: Array(SLOTS).fill(0) };
  for (const known of roster?.agents || []) {
    // A total the server could not establish stays unknown: the loaded notes would only be a lower bound.
    const agent = { ...entry(known.key, known.name), person: known.person, last: known.last, total: known.total, counted: true };
    if (known.agentId) agent.ids.add(known.agentId.toLowerCase());
    byAgent.set(known.key, agent);
  }
  for (const note of notes) {
    const key = roster ? rosterKey(note) : note.agent || 'Unknown';
    const agent = entry(key, note.agent || 'Unknown'), at = Date.parse(note.timestamp);
    if (note.agentId) agent.ids.add(String(note.agentId).toLowerCase());
    if (!agent.counted) agent.total++;
    if (at > agent.last) agent.last = at;
    const slot = SLOTS - 1 - Math.floor((now - at) / SLOT);
    if (slot >= 0 && slot < SLOTS) agent.slots[slot]++;
    byAgent.set(key, agent);
  }
  if (hour) for (const agent of byAgent.values()) {
    const series = [...agent.ids].map(id => hour.find(item => item.id === id)).find(Boolean) || hour.find(item => item.name === agent.name);
    if (series) agent.slots = fiveMinuteBars(series.notes);
  }
  const agents = [...byAgent.values()].sort((a, b) => b.last - a.last || a.name.localeCompare(b.name));
  const total = Math.max(roster?.total ?? 0, agents.length);
  const peak = Math.max(1, ...agents.flatMap(agent => agent.slots.filter(n => n !== null)));
  const since = at => !Number.isFinite(at) ? (roster ? 'No notes yet' : unknown) : now - at < MINUTE ? 'Writing now' : now - at < HOUR ? `${ago(at, now)} ago`
    : now - at < 24 * HOUR ? `${Math.round((now - at) / HOUR)} h ago` : `Idle ${Math.round((now - at) / (24 * HOUR))} d`;
  const active = agents.filter(agent => now - agent.last < HOUR);
  // An older server has no roster: its board keeps one list of the loaded authors, without an asleep group.
  const awake = roster ? active : agents, asleep = roster ? agents.filter(agent => !(now - agent.last < HOUR)) : [];
  const waking = useWakes(active.map(agent => agent.key), agents.map(agent => agent.key));
  const notesOf = n => n === null ? `${unknown} notes` : `${n} note${n === 1 ? '' : 's'}`;
  const row = (agent, quiet) => {
    const value = 'value:' + agent.name, chosen = selected === value;
    const status = `${agent.person ? `${clip(agent.person, 24)} · ` : ''}${since(agent.last)}`;
    const content = quiet ? <>
      <span className="hm-live-agent-avatar"><Avatar name={agent.name} size="sm" color="gray" secondaryColor="gray" decorative /></span>
      <span className="hm-live-agent-name"><strong title={agent.name}>{clip(agent.name, 22)}</strong><span className="hm-live-muted">{status}</span></span>
      <span className="hm-live-agent-total">{brief(agent.total)}<span className="hm-live-muted"> note{agent.total === 1 ? '' : 's'}</span></span>
    </> : <>
      <span className="hm-live-agent-avatar"><Avatar name={agent.name} size="sm" decorative />{now - agent.last < HOUR && <span className="hm-live-agent-live" />}</span>
      <span className="hm-live-agent-name"><strong title={agent.name}>{clip(agent.name, 22)}</strong>
        <span className="hm-live-muted">{status} · {notesOf(agent.total)}</span></span>
      <span className="hm-live-agent-bars" aria-hidden="true">{agent.slots.map((n, i) =>
        <span key={i} className={n ? undefined : 'is-empty'} style={{ height: n ? `${20 + 80 * n / peak}%` : undefined }} />)}</span>
    </>;
    const className = [chosen && 'is-selected', roster && !quiet && waking(agent.key) && 'is-waking'].filter(Boolean).join(' ') || undefined;
    return <li key={agent.key} className={className}>
      <button type="button" aria-pressed={chosen} aria-label={`Show notes by ${agent.name}`} onClick={() => onSelect(chosen ? 'all' : value)}>{content}</button></li>;
  };
  return <section className={`hm-live-dashboard-section hm-live-board${selected !== 'all' ? ' has-selection' : ''}`}>
    {/* One heading: the whole roster, who is active in the last hour, and the people behind the agents. */}
    <h3>Agents <span className="hm-live-agent-stats">
      <span><strong><Rolling value={total} /></strong> total</span>
      <span className="is-awake" title="Wrote in the last hour"><span className="hm-live-agent-presence" aria-hidden="true" /><strong><Rolling value={active.length} /></strong> active</span>
      {roster && <span><strong><Rolling value={roster.users ?? unknown} /></strong> user{roster.users === 1 ? '' : 's'}</span>}
    </span></h3>
    {awake.length ? <ul className="hm-live-agent-list">{awake.map(agent => row(agent, false))}</ul>
      : <p className="hm-live-muted hm-live-agent-none">{agents.length ? 'No agent wrote in the last hour.'
        : roster?.from != null ? `No agent has written in this space since ${localDay(roster.from)}.` : 'No agent activity known yet.'}</p>}
    {asleep.length > 0 && <>
      <h4 className="hm-live-agent-group is-asleep"><span className="hm-live-agent-presence is-asleep" aria-hidden="true" /><Rolling value={asleep.length} /> asleep</h4>
      <ul className="hm-live-agent-list is-asleep">{asleep.map(agent => row(agent, true))}</ul>
    </>}
  </section>;
}

function OverviewDashboard({ info, roster, short, data, filter, onFilter }) {
  const notes = short.data?.notes || [];
  const now = useNow();
  const agents = <AgentsBoard notes={notes} roster={roster} hour={data?.agents} now={now} selected={filter.agent} onSelect={agent => onFilter(prev => ({ ...prev, agent }))} />;
  // The server's roster lists the agents even when no note is loaded, and says so when it lists none (#2243):
  // the Agents block never depends on notes being in SHORT. Without it, agents come from the loaded notes.
  const listed = !!roster;
  return <Card className="hm-live-dashboard">
    <LivePulse info={info} data={data} />
    {!short.data ? <section className="hm-live-dashboard-section"><h3>{listed ? 'Categories' : 'Categories and agents'}</h3><Unavailable section={short} /></section>
      : !notes.length ? <section className="hm-live-dashboard-section"><h3>{listed ? 'Categories' : 'Categories and agents'}</h3><p className="hm-live-muted">No notes</p></section>
      : <CategoriesBoard notes={notes} selected={filter.category} onSelect={category => onFilter(prev => ({ ...prev, category }))} />}
    {/* One place in the tree whether SHORT holds notes or not: the first note after an empty SHORT keeps the
        board (and its wake-up memory) instead of mounting a new one (#2243). */}
    {(listed || notes.length > 0) && agents}
    {short.data?.hasMore && notes.length > 0 && <p className="hm-live-muted hm-live-board-note">From the {notes.length} latest notes.</p>}
  </Card>;
}

// When each note was first seen. Notes of the first read are not new; a later arrival keeps its entry state for
// the whole animation, so the per-second tick never cuts it short. A note the previous read could not cover (older
// than its oldest note while more existed) is no arrival: it only comes into reach, for example once a consolidation
// has taken newer notes away, and it takes its place without the cue (#2176).
const ARRIVAL_MS = 2600;
function useArrivals(read) {
  const seen = useRef(null), last = useRef(null), now = Date.now();
  const notes = read?.notes || [];
  // The first loaded page is the baseline, not arrivals: an empty first render (still loading) does not count.
  if (!seen.current && notes.length) seen.current = new Map(notes.map(note => [note.key, 0]));
  else if (seen.current && read !== last.current) {
    for (const note of notes) if (!seen.current.has(note.key)) seen.current.set(note.key, readCovers(last.current, note) ? now : 0);
  }
  if (seen.current) last.current = read;
  return key => !!seen.current && now - (seen.current.get(key) ?? 0) < ARRIVAL_MS;
}

// Only a consolidation takes SHORT notes. Manual compaction works on MID files and garbage collection selects its
// own notes by age: neither enters the feed animation nor hides a note. A job without a kind is a consolidation.
const consolidates = job => !!job && (!job.kind || job.kind === 'consolidation');
const OTHER_KINDS = { manual_compaction: 'MID compaction', gc: 'Garbage collection' };
const kindLabel = job => OTHER_KINDS[job.kind] || 'Maintenance';
// Whose notes a consolidation takes, as the server keys it: the agent's id on a native space, the local actor's id
// in local mode, or the agent label on an older space. Null for every agent of the space.
function scopeAgent(job) {
  if (!consolidates(job) || job.scope === 'all_agents') return null;
  if (typeof job.agent === 'string' && job.agent.trim()) return job.agent;
  const agent = /^(?:Agent|Local actor):\s+(.+)$/.exec(typeof job.scope_label === 'string' ? job.scope_label : '');
  return agent ? agent[1] : null;
}
// A note written by that scope: matched on the identity the note carries, on its label only when it carries none.
const authoredBy = key => note => note.agentId ? note.agentId === key : note.localActorId ? note.localActorId === key : note.agent === key;
// The name shown for an agent scope: the server's selected agent, else the name on one of its loaded notes. A durable
// or local job keys the scope by an id, which is never shown; an older job keys it by the agent label itself.
function scopeName(job, notes) {
  const key = scopeAgent(job);
  if (!key) return null;
  const selected = typeof job.selected_agent?.display_name === 'string' && job.selected_agent.display_name.trim();
  if (selected) return selected;
  const note = notes.find(authoredBy(key));
  if (note?.agent) return note.agent;
  return job.guarantee === 'durable' || job.submission ? 'Unknown agent' : key;
}
// "Agent codex-billing" → "codex-billing's notes"; "All agents" → "all agents' notes".
function whose(job, model, notes) {
  if (!consolidates(job)) return kindLabel(job);
  const agent = scopeName(job, notes);
  const label = String(model.scopeLabel(job) || '');
  return agent ? `${agent}'s notes` : label === 'All agents' ? "all agents' notes" : label || 'notes';
}
function Scope({ job, model, names, notes, large = false }) {
  if (!consolidates(job)) return <span className="hm-live-scope">{kindLabel(job)}</span>;
  const agent = scopeName(job, notes);
  const size = large ? 'is-large' : '';
  if (agent) return <span className={`hm-live-scope ${size}`}><Avatar name={agent} size="sm" decorative /><span className="hm-live-scope-name">{clip(agent, 32)}</span></span>;
  return <span className={`hm-live-scope ${size}`}>
    {names.length > 0 && <span className="hm-live-scope-stack" aria-hidden="true">{names.map(name => <Avatar key={name} name={name} size="sm" decorative />)}</span>}
    <span className="hm-live-scope-name">All agents</span></span>;
}
// A note a run takes: its agent's notes (every note for an all-agents run) written before it started. It only
// decides how a note that is gone from SHORT leaves the feed; it never hides a note (#2176).
const takes = run => note => !!run && (!run.agent || authoredBy(run.agent)(note)) && Date.parse(note.timestamp) <= run.startedAt;

// Who asked for a job, as a name, never a technical identifier (#2178). A durable job keys its requester by id:
// it is named when the space's roster or the job's selected agent knows that id. A name the server sent (an older
// job) is shown as is. Anything else is not shown at all.
const TECHNICAL_ID = /^(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{24,})$/i;
function requesterName(job, roster) {
  const value = typeof job?.requested_by === 'string' ? job.requested_by.trim() : '';
  if (!value) return null;
  const id = value.toLowerCase();
  const agent = roster?.agents.find(item => item.agentId?.toLowerCase() === id);
  if (agent) return agent.name;
  const selected = typeof job.selected_agent?.display_name === 'string' && job.selected_agent.display_name.trim();
  if (selected && typeof job.agent === 'string' && job.agent.toLowerCase() === id) return selected;
  return TECHNICAL_ID.test(value) ? null : value;
}

// The wording of the last run's outcome in the idle block. "Last run failed HH:MM" is the pilot's proposal for #2178,
// pending Ombeline's confirmation on the PR: change it here.
const LAST_RUN = {
  failed: at => `Last run failed ${hhmm(at)}`,
  never: 'Nothing has run yet',
  failedState: 'Failed',
};

// #3133: a running job held by a write whose confirmation was lost. The worker settles a lost PUT
// itself within about a minute; one that stays held (an unknown DELETE) needs an operator.
const held = job => job?.status === 'running' && job.diagnostic?.cause === 'effect_unsettled';
const HELD = {
  state: 'Needs attention',
  title: 'Intervention required: unsettled write',
  body: 'This consolidation cannot close until one of its storage writes is settled, so the next jobs of this space wait. '
    + 'The worker settles a write it can verify on its own within about a minute. If this stays, follow the operator '
    + 'procedure “A consolidation stays running and later jobs of its space wait” in Troubleshooting.',
};

// The wordings of #2245, to be confirmed by Ombeline on the PR: change them here.
// The MID tile's detail line: "6 files · 8 written in 1 h" (an older server: "6 files").
const MID_TILE = {
  label: 'MID file size',
  detail: (files, written) => [`${brief(files)} ${files === 1 ? 'file' : 'files'}`, written].filter(Boolean).join(' · '),
};
// The top block when no consolidation runs: the last one, else how to get the first one.
const IDLE = {
  last: 'Last consolidation',
  ended: at => `ended ${hhmm(at)}`,
  gone: 'Details of this run are no longer available',
  waiting: n => `${count(n)} ${n === 1 ? 'note is' : 'notes are'} waiting in SHORT`,
  consolidate: 'Consolidate now',
  connect: 'Connect an agent and start filling the memory',
  agents: 'Open Agents in Account',
};
// An empty queue, in the spirit of the Home's quiet states.
const QUEUE_EMPTY = { title: 'All caught up', description: 'Consolidations line up here while they wait their turn.' };

// ── Consolidation launch: the hero only (#2176) ──
// When a run starts, nothing moves in the Live feed: the run's notes stay listed while they are still in SHORT.
// The hero arms for a beat, then its bar fills from zero and its squares pop in; it then follows the run's progress.
const LAUNCH_STEPS = { launch: 250, settled: 1850 };
function useLaunch(consolidating) {
  const [hero, setHero] = useState(null);
  const previous = useRef(undefined);
  const id = consolidating?.jobId ?? null;
  // Before paint, so a run seen for the first time never shows a full frame before it arms.
  useLayoutEffect(() => {
    const before = previous.current;
    previous.current = id;
    // The run found on entry, or a reduced-motion session, shows its progress at once without moving.
    if (before === undefined || id === null || id === before || reducedMotion()) return undefined;
    setHero('arming');
    const timers = [
      setTimeout(() => setHero('launch'), LAUNCH_STEPS.launch),
      setTimeout(() => setHero(null), LAUNCH_STEPS.settled),
    ];
    return () => { timers.forEach(clearTimeout); setHero(null); };
  }, [id]); // eslint-disable-line react-hooks/exhaustive-deps
  return hero;
}

// The space's note count describes the current SHORT read only while its own refresh succeeds (#2178). After a failed
// refresh the kept count may be stale; the controller keeps it marked unconfirmed through the retries still loading,
// across tab changes, until a refresh is answered. Until then the feed's footer counts what the read itself holds.
const answered = section => !['stale', 'error'].includes(section.status) && section.unconfirmed !== true;

// ── Departures, batch by batch, in the Live feed (#2176) ──
// The feed lists what SHORT holds: a note leaves it only when a later read proves it is gone. A consolidation deletes
// its notes from SHORT as each batch is written; a note on screen that a running (or just finished) run took then
// slides out by the right edge while its square turns done. A note gone for another reason (maintenance, a job that
// is not a consolidation, a note the run did not take) just stops being listed. A failed run deletes nothing more,
// so nothing more leaves. Two reads after a run ends, its departures are over.
const LEAVE_MS = 900; // .is-leaving: a .6 s slide, then a .3 s close of the row
const RUN_AFTER_READS = 2;
function useDepartures({ read, run, visible }) {
  const memory = useRef(null);
  if (!memory.current) memory.current = { read: null, run: null, after: 0, leaving: new Map() };
  const state = memory.current, now = Date.now();
  if (run) { state.run = run; state.after = 0; }
  if (read?.notes && read !== state.read) {
    if (!run && state.run) state.after += 1;
    const recent = state.run && state.after <= RUN_AFTER_READS ? state.run : null;
    if (state.read && recent && !reducedMotion()) {
      for (const note of departedNotes(state.read, read)) {
        if (visible.has(note.key) && takes(recent)(note)) state.leaving.set(note.key, { note, until: now + LEAVE_MS });
      }
    }
    if (!recent) state.run = null;
    state.read = read;
  }
  const present = new Set(read?.notes?.map(note => note.key) || []);
  for (const [key, entry] of state.leaving) if (entry.until <= now || present.has(key)) state.leaving.delete(key);
  return state.leaving;
}

function useOverviewPolling(snapshot, enabled) {
  const [missed, setMissed] = useState(0);
  const refresh = snapshot.refresh;
  useEffect(() => {
    if (!enabled) return undefined;
    let timer, stopped = false, polling = false, failures = 0, lastStart = performance.now();
    // Three missed ticks pause the feed; ticks then back off up to LIVE_BUDGET.maxBackoffMs.
    const interval = () => failures < LIVE_BUDGET.failuresBeforePause ? LIVE_BUDGET.overviewTickMs
      : Math.min(LIVE_BUDGET.maxBackoffMs, LIVE_BUDGET.overviewTickMs * 2 ** (failures - LIVE_BUDGET.failuresBeforePause + 1));
    const arm = () => {
      clearTimeout(timer);
      if (stopped || polling || document.visibilityState !== 'visible') return;
      // Back from a hidden tab, a tick that fell due while hidden runs at once; never sooner than the cadence.
      timer = setTimeout(poll, Math.max(0, interval() - (performance.now() - lastStart)));
    };
    async function poll() {
      if (stopped || document.visibilityState !== 'visible') return;
      polling = true;
      lastStart = performance.now();
      let failed = false;
      try { await refresh({ automatic: true }); } catch (error) {
        // Only the space and the feed decide the pause: another section's failure shows in its own place.
        failed = !Array.isArray(error?.failed) || error.failed.some(key => key === 'metadata' || key === 'liveShort');
      } finally {
        polling = false;
        if (!stopped) { failures = failed ? failures + 1 : 0; setMissed(failures); arm(); }
      }
    }
    document.addEventListener('visibilitychange', arm);
    arm();
    return () => { stopped = true; clearTimeout(timer); document.removeEventListener('visibilitychange', arm); };
  }, [refresh, enabled]);
  return missed >= LIVE_BUDGET.failuresBeforePause;
}

const selectOptions = (label, names) => [{ value: 'all', label }, ...names.map(name => ({ value: 'value:' + name, label: name }))];
const FEED_LIMIT = 20;

function OverviewFeed({ short, notes, remaining, filter, onFilter, onNote, onAll, updatedAt, paused, run, fresh }) {
  const setAgent = value => onFilter(prev => ({ ...prev, agent: value })), setCategory = value => onFilter(prev => ({ ...prev, category: value }));
  const { agent, category } = filter;
  const all = short.data?.notes || [];
  // An agent chosen on the board may have no loaded note (#2159): it stays a named choice.
  const authors = buckets(all, 'agent').map(([key]) => key), chosen = agent.startsWith('value:') ? agent.slice(6) : null;
  const agents = selectOptions('All agents', chosen && !authors.includes(chosen) ? [...authors, chosen] : authors);
  const categories = selectOptions('All categories', buckets(all, 'category').map(([key]) => key));
  const filtered = agent !== 'all' || category !== 'all';
  const matches = note => (agent === 'all' || agent === 'value:' + (note.agent || 'Unknown'))
    && (category === 'all' || category === 'value:' + (note.category || 'Unknown'));
  const visible = useRef(new Set());
  const leaving = useDepartures({ read: short.data, run, visible: visible.current });
  const matching = sortNotes(notes, {key:'time',order:'desc'}).filter(matches);
  // The notes still in SHORT, newest first; a note leaving the feed keeps its place until it has slid out.
  const departing = [...leaving.values()].map(entry => entry.note).filter(matches);
  const shown = [];
  let listed = 0;
  for (const note of sortNotes([...matching, ...departing], {key:'time',order:'desc'})) {
    if (leaving.has(note.key)) shown.push(note);
    else if (listed < FEED_LIMIT) { shown.push(note); listed++; }
  }
  visible.current = new Set(shown.map(note => note.key));
  const now = useNow();
  // The true number of notes left in SHORT: the server's count when the read was cut and no filter applies.
  const waiting = knownCount(remaining);
  const counted = !filtered && short.data?.hasMore && waiting !== null;
  const total = counted ? Math.max(waiting, matching.length) : matching.length;
  // A green dot leads the title while refreshes land; three missed refreshes say "Paused" and since when.
  // Both stay out of the accessible name, which remains "Live feed".
  return <Card title={<span className="hm-live-feed-title">
    <span className={paused ? 'hm-live-dot is-paused' : 'hm-live-dot'} aria-hidden="true" title={`Refreshes every ${LIVE_BUDGET.overviewTickMs / 1000} s`} />
    Live feed{paused && <span className="hm-live-status" role="status">Paused · {ago(updatedAt, now)}</span>}</span>}
    className="hm-live-feed" action={<span className="hm-live-feed-action"><span className="hm-live-filters">
      <Select aria-label="Agent" size="sm" options={agents} value={agent} onValueChange={value => setAgent(value || 'all')} />
      <Select aria-label="Category" size="sm" options={categories} value={category} onValueChange={value => setCategory(value || 'all')} />
    </span></span>}>
    {/* "No matching notes" only when a filter really matches nothing; a running consolidation never empties the feed. */}
    {!short.data ? <Unavailable section={short} /> : !shown.length ? <EmptyState headingLevel={3}
      title={filtered && all.length ? 'No matching notes' : 'No live notes'} /> : <>
      <ol className="hm-live-notes">
        {shown.map(note => {
          const agentName = note.agent || 'Unknown', at = Date.parse(note.timestamp);
          const state = leaving.has(note.key) ? 'is-leaving' : fresh(note.key) ? 'is-new' : undefined;
          // The whole row opens the note: one target per note. The shell lets a new row open its height smoothly.
          return <li key={note.key} data-key={note.key} className={state}>
            <div className="hm-live-note-shell"><button type="button" className="hm-live-note-row"
              aria-label={`Read note by ${agentName}, ${stamp(note.timestamp)}`} onClick={event => onNote(note.key, event.currentTarget)}>
              <span className="hm-live-note-when"><time dateTime={note.timestamp} title={stamp(note.timestamp)}>{ago(at, now)}</time>
                {localDay(at) !== localDay(Date.now()) && <span className="hm-live-note-day">{localDay(at)}</span>}</span>
              <span className="hm-live-note">
                <span className="hm-live-note-meta"><Avatar name={agentName} size="sm" decorative />
                  <strong>{clip(agentName, 44)}</strong>
                  {note.category && <Badge color={CATEGORY_COLOR[note.category] || 'gray'}>{clip(note.category, 22)}</Badge>}
                </span>
                <span className="hm-live-note-text">{clip(notePreview(note.content), 235)}</span>
              </span>
            </button></div></li>;
        })}</ol>
      {/* The count closes the list, beside the way to the rest of it. */}
      <div className="hm-live-feed-foot">
        <p className="hm-live-muted">Latest {Math.min(FEED_LIMIT, matching.length)} of {total}{short.data.hasMore && !counted ? ' loaded notes' : ' notes'}</p>
        {(total > FEED_LIMIT || short.data.hasMore) && <Button variant="ghost" size="sm" onClick={onAll}>See all notes in Short</Button>}
      </div>
    </>}
  </Card>;
}

function elapsed(from, now) {
  const at = Date.parse(from);
  if (!Number.isFinite(at)) return null;
  const seconds = Math.max(0, Math.round((now - at) / 1000));
  return seconds < 60 ? `${seconds} s` : `${Math.floor(seconds / 60)} min ${String(seconds % 60).padStart(2, '0')} s`;
}

// One square per note of the run, drawn from the shared model exactly as the Home's lanes draw it. A run the model
// cannot draw as squares (too many notes, or no note-level progress) keeps the bar alone, like the Home. The box sizes
// itself to its squares: a run's note count is frozen by the model, so the block changes height when a run starts or
// ends and never while it runs. The idle box keeps the frame's minimum height.
// A run is drawn from the moment the model knows its notes: before that (the job is selecting them), the box keeps the
// idle height; that first plan is the run's visual start. Once drawn, a snapshot without usable progress for the same
// job keeps the last squares, so the block never changes height while the run goes on (#2178).
function HeroSquares({ tile, jobId }) {
  const kept = useRef(null);
  let states = tile?.type === 'tiles' && Array.isArray(tile.runs) ? tile.runs.flatMap(([state, n]) => Array(n).fill(state)) : null;
  if (states) kept.current = { jobId, states };
  else states = kept.current && kept.current.jobId === jobId ? kept.current.states : [];
  // --n lets the CSS cap the whole square-in animation, whatever the number of squares.
  return <div className="hm-live-hero-squares consol-tile-grid" aria-hidden="true" style={{ '--n': Math.max(1, states.length) }}>
    {states.map((state, i) => <span key={i} className={`consol-tile consol-tile-${state}`} style={{ '--i': i }} />)}</div>;
}

// No consolidation running (#2245): the block shows the last one, what it read, what it updated and the space summary
// it left. A space that never consolidated says how to get there: its waiting notes and "Consolidate now" for someone
// allowed to consolidate, or, without any note, connecting an agent. A failure newer than the last success stays
// visible above either and opens its details (#2178): nothing hides it.
function IdleHero({ latest, failed, ranAt, ran, waiting, queued, summary, model, names, notes, onDetails, onFailure, consolidate }) {
  const result = latest?.result, ended = latest?.finished_at || ranAt;
  const failure = failed ? <p className="hm-live-hero-meta"><button type="button" className="hm-live-hero-failed"
    onClick={event => onFailure(event.currentTarget)}>{LAST_RUN.failed(failed.finished_at)}</button></p> : null;
  if (ran) return <div className="hm-live-hero is-idle hm-live-last">
    <p className="hm-live-hero-kicker"><span className="hm-live-hero-dot" aria-hidden="true" />{IDLE.last}
      {ended ? <span className="hm-live-muted"> · {IDLE.ended(ended)}</span> : null}</p>
    {failure}
    {!latest ? <p className="hm-live-muted">{IDLE.gone}</p>
      : <button type="button" className="hm-live-flow-line" aria-label="Inspect the last consolidation" onClick={event => onDetails(latest.job_id, event.currentTarget)}>
        <span className="hm-live-last-body">
          <strong className="hm-live-last-scope"><Scope job={latest} model={model} names={names} notes={notes} /></strong>
          <span className="hm-live-last-flow">
            <span className="hm-live-last-stat"><span className="hm-live-last-figure"><strong><Rolling value={count(result?.notes_processed)} /></strong><Badge color="blue">SHORT</Badge></span><span>notes read</span></span>
            <span className="hm-live-last-arrow" aria-hidden="true"><Icon icon={ArrowRightIcon} /></span>
            <span className="hm-live-last-stat"><span className="hm-live-last-figure"><strong><Rolling value={count(result?.bank_files_updated)} /></strong><Badge color="purple">MID</Badge></span><span>files updated</span></span>
            {knownCount(result?.notes_discarded_count) ? <span className="hm-live-last-stat is-dropped"><strong><Rolling value={result.notes_discarded_count} /></strong><span>dropped</span></span> : null}
          </span>
        </span>
      </button>}
    {summary.available && summary.excerpt ? <figure className="hm-live-last-quote">
      <figcaption>Space summary now</figcaption><blockquote>{summary.excerpt}</blockquote></figure> : null}
  </div>;
  // A first run already queued, or a note count this page cannot vouch for, offers nothing more.
  const start = queued || waiting === null ? null : waiting > 0
    ? <div className="hm-live-hero-first">
      <p className="hm-live-hero-subject">{IDLE.waiting(waiting)}</p>
      {consolidate && <div><Button variant="primary" size="sm" disabled={!consolidate.enabled}
        onClick={event => consolidate.open(event.currentTarget)}>{IDLE.consolidate}</Button></div>}
    </div>
    : <div className="hm-live-hero-first">
      <p className="hm-live-hero-subject">{IDLE.connect}</p>
      <p><Link href="#/account/agents">{IDLE.agents}</Link></p>
    </div>;
  return <div className="hm-live-hero is-idle">
    <p className="hm-live-hero-kicker"><span className="hm-live-hero-dot" aria-hidden="true" />{LAST_RUN.never}</p>
    {failure}
    {start}
  </div>;
}

// The running consolidation, large: whose notes, how far, which batch, for how long.
function RunningHero({ job, model, onOpen, now, names, notes, phase, requester }) {
  const p = job.progress || {}, tile = model.tilesView(job);
  const total = knownCount(p.notes_total) ?? (tile?.type === 'tiles' ? tile.total : null);
  const done = knownCount(p.notes_done) ?? (tile?.type === 'tiles' ? tile.done : null);
  const pct = total ? Math.min(100, 100 * (done ?? 0) / total) : tile?.type === 'bar' && Number.isFinite(tile.pct) ? tile.pct : null;
  const batch = knownCount(p.batches_total) ? `Batch ${Math.min(p.current_batch ?? 1, p.batches_total)} of ${p.batches_total}` : null;
  const subject = whose(job, model, notes);
  return <div className="hm-live-hero is-running" data-phase={phase || undefined}>
    {held(job) && <>
      {/* The DS Banner's body text is muted on the warning ground (3.5:1 in light): the title stays in the Banner, the
          explanation is the card's ordinary muted text. */}
      <Banner status="warning" title={HELD.title} />
      <p className="hm-live-muted hm-live-held-help">{HELD.body}</p>
    </>}
    <p className="hm-live-hero-kicker"><span className="hm-live-hero-dot" aria-hidden="true" />{consolidates(job) ? 'Consolidating notes now' : `${kindLabel(job)} running`}{requester ? <span className="hm-live-muted"> · requested by {clip(requester, 24)}</span> : null}</p>
    <button type="button" className="hm-live-hero-main" disabled={!onOpen} aria-label={consolidates(job) ? `Inspect the running consolidation of ${subject}` : `Inspect the running ${subject}`}
      onClick={event => onOpen?.(event.currentTarget)}>
      <span className="hm-live-hero-subject"><Scope job={job} model={model} names={names} notes={notes} large /></span>
      {pct !== null && <span className="hm-live-hero-pct"><Rolling value={Math.round(pct)} />%</span>}
    </button>
    <div className="hm-live-hero-bar" role="progressbar" aria-label={consolidates(job) ? `Consolidating ${subject}` : `${subject} progress`} aria-valuemin={0} aria-valuemax={100}
      aria-valuenow={pct === null ? undefined : Math.round(pct)}><span style={{ width: `${pct ?? 0}%` }} /></div>
    <HeroSquares tile={tile} jobId={job.job_id} />
    <p className="hm-live-hero-meta">
      {total !== null && <span><strong>{done ?? 0}</strong> / {total} notes</span>}
      {batch && <span>{batch}</span>}
      {elapsed(job.started_at, now) && <span>{elapsed(job.started_at, now)}</span>}
    </p>
  </div>;
}

const QUEUE_SHOWN = 5;

// The consolidation column (#2245): its two indicators on top, then what runs now (or the last run), then the queue.
function ConsolidationFlow({ info, queue, roster, synthesis, data, onDetails, short, phase, consolidate }) {
  const now = useNow();
  const model = window.PortalJobView;
  const running = queue?.running || [];
  const job = running[0];
  const queued = queue?.queued || [];
  const waiting = knownCount(queue?.queuedCount) ?? queued.length;
  const latest = queue?.latest;
  // The most recent finished consolidation failed (newer than the last success): the block says so (#2178).
  const lastRun = (queue?.finished || []).find(consolidates);
  const failed = lastRun?.status === 'failed' && lastRun !== latest
    && (!latest || Date.parse(lastRun.finished_at) >= Date.parse(latest.finished_at)) ? lastRun : null;
  // The space has consolidated before even when the lane no longer holds that run's receipt (#2178).
  const ranAt = Number.isFinite(Date.parse(info.last_consolidation)) ? info.last_consolidation : null;
  const ran = !!latest || !!ranAt || (knownCount(info.consolidation_count) ?? 0) > 0;
  const state = !queue ? null : held(job) ? HELD.state : running.length ? 'Running' : waiting ? 'Queued' : queue.incomplete ? null : failed ? LAST_RUN.failedState : 'Idle';
  const summary = synthesisBrief(synthesis.data?.synthesis);
  const open = id => id ? trigger => onDetails(id, trigger) : null;
  // The authors of the loaded notes, most recent first, stand for "All agents".
  const notes = short.data?.notes || [];
  // Notes in the space: the server's SHORT count, else the loaded notes once read; unknown otherwise.
  const shortNotes = knownCount(info.live?.notes_count) ?? (short.data ? notes.length : null);
  const names = buckets([...notes].sort((a, b) => Date.parse(b.timestamp) - Date.parse(a.timestamp)).slice(0, 50), 'agent')
    .map(([name]) => name).slice(0, 3);
  // A queued job's notes are not known before it runs: the server counts the SHORT notes waiting in its scope now,
  // exactly, or says it cannot (unknown, shown as such). An older server does not: count them among the loaded notes,
  // a lower bound when more notes wait. Jobs ahead in the queue may still take some of them.
  const runAgent = consolidates(job) ? scopeAgent(job) : null, runStart = consolidates(job) ? Date.parse(job.started_at) : NaN;
  const free = notes.filter(note => !(consolidates(job) && (!runAgent || authoredBy(runAgent)(note)) && Date.parse(note.timestamp) <= runStart));
  const waitingNotes = item => !consolidates(item) ? null : roster ? roster.queue.get(item.job_id) ?? null
    : !short.data ? null : free.filter(note => !scopeAgent(item) || authoredBy(scopeAgent(item))(note)).length;
  const lowerBound = () => !roster && !!short.data?.hasMore;
  return <section className="hm-consolidation hm-live-consolidations hm-live-flow" aria-label="Live consolidations">
    <ConsolidationPulse info={info} data={data} />
    <Card title="Consolidation" className="hm-live-consolidation"
      action={state && <Lozenge status={state === 'Running' ? 'information' : state === HELD.state ? 'warning' : state === LAST_RUN.failedState ? 'danger' : 'neutral'}>{state}</Lozenge>}>
      <div className="hm-live-flow-block hm-live-flow-now">
        {!queue ? <p className="hm-live-muted">Consolidation state unavailable</p>
          : job ? <RunningHero job={job} model={model} onOpen={open(job.job_id)} requester={requesterName(job, roster)} now={now} names={names} notes={notes} phase={phase} />
            : <IdleHero latest={latest} failed={failed} ranAt={ranAt} ran={ran} waiting={shortNotes} queued={waiting > 0} summary={summary}
              model={model} names={names} notes={notes} onDetails={onDetails} onFailure={failed && open(failed.job_id)} consolidate={consolidate} />}
        {running.length > 1 && <p className="hm-live-muted">+{running.length - 1} more running</p>}
      </div>
      {/* Five rows at most, in a box of five rows: the column never moves as jobs come and go. */}
      <section className="hm-live-flow-block hm-live-board hm-live-flow-queue" aria-label="Queue">
        <h3>Queue <span className="hm-live-muted">{waiting || 0}</span>
          {waiting > QUEUE_SHOWN && <button type="button" className="hm-live-queue-more"
            onClick={event => onDetails(null, event.currentTarget)}>+{waiting - QUEUE_SHOWN} more</button>}</h3>
        <div className="hm-live-queue-slots">
          {!queued.length ? queue && !waiting
            ? <EmptyState className="hm-live-queue-empty" headingLevel={4} icon={<Icon icon={CheckCircleIcon} />} title={QUEUE_EMPTY.title} description={QUEUE_EMPTY.description} />
            : <p className="hm-live-muted hm-live-agent-none">Queue details unavailable</p>
            : <ol className="hm-live-agent-list">{queued.slice(0, QUEUE_SHOWN).map(item => {
              const agent = scopeName(item, notes), n = waitingNotes(item), more = lowerBound(item), requester = requesterName(item, roster);
              const content = <>
                <span className="hm-live-agent-avatar">{agent ? <Avatar name={agent} size="sm" decorative />
                  : consolidates(item) ? <span className="hm-live-scope-stack">{names.map(name => <Avatar key={name} name={name} size="sm" decorative />)}</span> : null}</span>
                <span className="hm-live-agent-name"><strong title={whose(item, model, notes)}>{agent ? clip(agent, 22) : consolidates(item) ? 'All agents' : kindLabel(item)}</strong>
                  <span className="hm-live-muted">{requester ? `Requested by ${clip(requester, 20)} · ` : ''}queued {hhmm(item.queued_at || item.requested_at)}</span></span>
                <span className="hm-live-agent-total">{n === null ? unknown : <>{compact.format(n)}{more ? '+' : ''}<span className="hm-live-muted"> {n === 1 && !more ? 'note' : 'notes'}</span></>}</span>
              </>;
              return <li key={item.job_id}>{item.job_id
                ? <button type="button" aria-label={consolidates(item) ? `Inspect the queued consolidation of ${whose(item, model, notes)}` : `Inspect the queued ${whose(item, model, notes)}`} onClick={event => onDetails(item.job_id, event.currentTarget)}>{content}</button>
                : <div>{content}</div>}</li>;
            })}</ol>}
        </div>
      </section>
    </Card>
  </section>;
}

function OverviewDrawer({ dialog, close, queue, short, roster }) {
  const model = window.PortalJobView;
  if (dialog.kind === 'job') {
    // The Space Activity inspector uses this same already authorized receipt.
    // A new status request is unnecessary and can be refused to read-only sessions.
    const job = queue && [...queue.running, ...queue.queued, ...queue.finished].find(item => item?.job_id === dialog.id);
    return <Drawer open title="Consolidation details" onOpenChange={open => { if (!open) close(); }}>
      {job ? <div className="hm-consolidation-detail"><JobInspector designSystem view={model.jobView(job)} /></div>
        : <Banner status="warning" title="Job details unavailable" />}
    </Drawer>;
  }
  if (dialog.kind === 'queue') return <Drawer open title="Consolidation queue" onOpenChange={open => { if (!open) close(); }}>
    <div className="hm-consolidation hm-live-queue-drawer">
      {queue?.queued.length ? queue.queued.map(job => <JobRow key={job.job_id} job={job} model={model} requester={requesterName(job, roster)} />)
        : <p className="hm-live-muted">{queue && !queue.incomplete ? 'No jobs queued' : 'Queue details unavailable'}</p>}
    </div>
  </Drawer>;
  const note = short.data?.notes.find(item => item.key === dialog.id);
  return <Drawer open title="Live note" onOpenChange={open => { if (!open) close(); }}>
    {note?.content ? <div className="hm-markdown" data-document-content=""
      dangerouslySetInnerHTML={{ __html: window.renderMarkdown(note.content) }} />
      : <p className="hm-live-muted">This note is no longer in the live feed.</p>}
  </Drawer>;
}

// The Live feed rail's side rules run to the bottom of the window even when the page is shorter than it.
// Single-column layouts keep their natural height. Runs after every render and on window resizes.
function useRailToWindowBottom(rail) {
  const fitRail = () => {
    const element = rail.current, grid = element?.parentElement;
    if (!element) return;
    element.style.minHeight = '';
    if (!grid || getComputedStyle(grid).gridTemplateColumns.trim().split(/\s+/).length < 2) return;
    // The rail's negative bottom margin swallows the page's bottom padding, so its bottom edge is the page's.
    const top = element.getBoundingClientRect().top + window.scrollY;
    element.style.minHeight = `${Math.max(0, Math.floor(window.innerHeight - top))}px`;
  };
  useLayoutEffect(fitRail);
  useEffect(() => {
    window.addEventListener('resize', fitRail);
    return () => window.removeEventListener('resize', fitRail);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
}

const idle = Object.freeze({ status: 'idle', data: null });

/**
 * The Space Overview tab (#2157): indicators, categories and agents; the Live feed; the consolidation column.
 * It reads only this space's scoped sections at the cadence of LIVE_BUDGET, and only while the browser tab is
 * visible. The Space header owns the identity, the inventory counts and the TV shortcut. `identity` is the space session:
 * with the Short tab's consolidation action, it offers "Consolidate now" to a space that never consolidated (#2245).
 */
export function SpaceOverviewLive({ snapshot, identity }) {
  const { identity: { spaceId }, sections } = snapshot;
  const root = useRef(null), rail = useRef(null), trigger = useRef(null);
  const [dialog, setDialog] = useState(null);
  const [filter, setFilter] = useState({ agent: 'all', category: 'all' });
  const info = sections.metadata.data;
  const unavailable = sections.metadata.status === 'unauthorized';
  const short = sections.liveShort || idle, synthesis = sections.liveSynthesis || idle, activity = sections.liveActivity || idle;
  const paused = useOverviewPolling(snapshot, !unavailable);
  useRailToWindowBottom(rail);
  useEffect(() => { if (unavailable) setDialog(null); }, [unavailable]);
  const model = window.PortalJobView;
  const queue = info && model ? liveQueue(info, spaceId, model) : null;
  const roster = liveRoster(info);
  const runningJob = queue?.running?.[0];
  const notes = short.data?.notes || [];
  const consolidating = consolidates(runningJob) && Number.isFinite(Date.parse(runningJob.started_at))
    ? { jobId: runningJob.job_id, agent: scopeAgent(runningJob), name: scopeName(runningJob, notes), startedAt: Date.parse(runningJob.started_at) } : null;
  const hero = useLaunch(consolidating);
  const fresh = useArrivals(short.data);
  const metadataCurrent = answered(sections.metadata);
  if (!info || unavailable) return null;
  // One-hour minute data when the server has it, else the 24-hour display; the minute read's own status says which.
  const minuteStatus = (sections.liveMinutes || idle).status;
  const minute = sections.liveMinutes?.data ? liveMinutes(sections.liveMinutes.data, spaceId) : null;
  const day = activity.data ? liveActivity(activity.data, spaceId) : null;
  const data = overviewActivity(day, minute, ['ready', 'partial', 'empty', 'error', 'stale', 'unauthorized'].includes(minuteStatus));
  const open = (kind, id, element) => { trigger.current = element; setDialog({ kind, id }); };
  const close = () => {
    setDialog(null);
    requestAnimationFrame(() => (trigger.current?.isConnected ? trigger.current : root.current)?.focus());
  };
  // The Short tab's action and confirmation, offered only to a session allowed to consolidate this space.
  const waitingNotes = knownCount(info.live?.notes_count);
  const consolidate = identity && snapshot.actions.consolidate && consolidationRights(identity()).write
    ? { enabled: snapshot.actions.consolidate.enabled, open: element => open('consolidate', null, element) } : null;
  return <section ref={root} tabIndex={-1} className="hm-overview-live" aria-label="Space overview">
    <div className="hm-live-grid">
      <OverviewDashboard info={info} roster={roster} short={short} data={data} filter={filter} onFilter={setFilter} />
      <div className="hm-live-center" ref={rail}>
        <OverviewFeed short={short} notes={notes} remaining={metadataCurrent ? info.live?.notes_count : null} filter={filter} onFilter={setFilter} run={consolidating}
          fresh={fresh} paused={paused} updatedAt={sections.metadata.updatedAt}
          onNote={(id, element) => open('note', id, element)}
          onAll={() => { void snapshot.select('memory', 'short').catch(() => {}); }} />
      </div>
      <ConsolidationFlow info={info} queue={queue} roster={roster} synthesis={synthesis} data={data} short={short} phase={hero}
        onDetails={(id, element) => open(id ? 'job' : 'queue', id, element)} consolidate={consolidate} />
    </div>
    {dialog?.kind === 'consolidate' ? <ConsolidateDialog snapshot={snapshot} identity={identity} waiting={waitingNotes} onClose={close} />
      : dialog && <OverviewDrawer key={dialog.kind} dialog={dialog} close={close} queue={queue} short={short} roster={roster} />}
  </section>;
}
