import { knownCount } from './contracts.js';
import { date, laneOperations, text, validPending } from './activity-data.js';

const object = value => value && typeof value === 'object' && !Array.isArray(value);
const ok = value => value?.status === 'ok';
export const permitted = (caller, level) => Array.isArray(caller?.permissions)
  && caller.permissions.some(p => (level === 'manage' ? ['manage', 'admin'] : ['write', 'manage', 'admin']).includes(p));
export const blockedCaptures = value => validCaptures(value) ? value.captures.filter(c => c.blocked > 0 || text(c.error)) : [];
export const directLocal = info => info?.hive_status_label === 'local_only';
export const validCaptures = (value, spaceId = null) => validPending(value, 0, spaceId);
export function validJobs(value) {
  return ok(value) && Array.isArray(value.jobs) && value.jobs.length <= 25 && value.jobs.every(job => object(job) && job.status === 'failed' && text(job.job_id))
    && value.partial !== true && value.offset === 0 && value.count === value.jobs.length && knownCount(value.total) !== null && value.total >= value.count;
}
export async function readAlertSources(context, graphObservation = null, previous = null) {
  const read = async (tool, args) => { try { return await context.call(tool, args); } catch { return null; } };
  // The header graph picks its memory from this one answer: publish it as soon as it arrives, so unrelated
  // slow reads of the same pass (pending captures, failed jobs) never delay the graph.
  const readDocumentary = () => read('graph_status', { include_graph: false }).then(answer => {
    context.publish?.('documentary', ok(answer) ? answer : null);
    return answer;
  });
  const [info, graph, captures] = await Promise.all([
    read('space_info'), context.automatic ? graphObservation : readDocumentary(),
    read('long_pending_list', { limit: 25, offset: 0 }),
  ]);
  const documentReadable = ok(graph) && graph.connected === true && graph.reachable !== false;
  const failed = documentReadable ? await read('long_ingest_list', { status: 'failed', limit: 25, offset: 0 }) : null;
  if (!context.isCurrent()) throw new Error('Stale overview read');
  const errors = [];
  const validInfo = ok(info) && info.space_id === context.identity.spaceId;
  if (!validInfo) errors.push('Space condition read unavailable');
  if (!ok(graph)) errors.push('LONG condition read unavailable');
  if (!validCaptures(captures, context.identity.spaceId)) errors.push('MID capture inventory unavailable');
  if (documentReadable && !validJobs(failed)) errors.push('Failed document history unavailable');
  const historicalFailed = !documentReadable && validInfo && ok(graph) && graph.connected === true && graph.reachable === false ? previous?.failed : null;
  return { status: errors.length || captures?.partial || failed?.partial ? 'partial' : 'ok', info: validInfo ? info : null,
    graph: ok(graph) ? graph : null, graphAutomatic: context.automatic === true,
    captures: validCaptures(captures, context.identity.spaceId) ? captures : null, failed: validJobs(failed) ? failed : historicalFailed || null, failedStale: !!historicalFailed,
    documentHistory: documentReadable ? 'read' : ok(graph) && graph.connected === false ? 'not_configured' : 'unavailable', errors };
}

const SEVERITY = Object.freeze({ danger: 0, warning: 1, information: 2 });
const instants = values => values.map(value => date(value)).filter(Boolean).sort((a, b) => Date.parse(a) - Date.parse(b));
const earliest = values => instants(values)[0] ?? null;
const latest = values => instants(values).at(-1) ?? null;
// Which memory tiers each condition concerns. These are the `tier` values the accepted Space V2 mock gives its
// conditions (SpaceV2.jsx `issuesOf`), so "relevant to this tab" is a design fact, not a new judgment.
const ALERT_TIERS = Object.freeze({
  'consolidation-failed': ['short', 'mid'], 'consolidation-partial': ['short', 'mid'], 'automatic-paused': ['short', 'mid'],
  'compaction-failed': ['mid'], 'captures-blocked': ['mid', 'long'], 'transfer-off': ['mid', 'long'],
  'documents-failed': ['long'], 'long-unreachable': ['long'], 'mesh-unsafe': ['short', 'mid', 'long'],
});
const WHEN = new Intl.DateTimeFormat('en-GB', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'UTC' });

/** The tiers a tab is about, or null when it is about the whole Space. */
export function routeTiers(route) {
  if (route?.tab === 'documents') return ['long'];
  if (route?.tab === 'memory' && ['short', 'mid', 'long'].includes(route.tier)) return [route.tier];
  return null;
}
/** "SHORT · MID": what the condition concerns, or null for a condition this module does not know. */
export const alertScope = alert => ALERT_TIERS[alert?.kind]?.map(tier => tier.toUpperCase()).join(' · ') ?? null;
export const severityCounts = alerts => alerts.reduce((counts, alert) => {
  if (Object.hasOwn(counts, alert.severity)) counts[alert.severity] += 1;
  return counts;
}, { danger: 0, warning: 0, information: 0 });
/** "Failed 31 Oct 2026, 08:05 UTC" from a source timestamp, or null when the source carried none. */
export function alertWhen(alert) {
  const time = alert?.observed?.at ? Date.parse(alert.observed.at) : NaN;
  return Number.isFinite(time) ? `${alert.observed.label} ${WHEN.format(time)} UTC` : null;
}
/**
 * Splits already-ordered, not-dismissed conditions into those shown in place and those grouped. Nothing is dropped:
 * `visible` and `grouped` always partition the input. A condition is shown when it concerns the current tab, up to
 * `limit` of them (the most severe first, because the catalogue is severity-ordered). An unknown kind is never
 * treated as off-topic, and a non-numeric limit means no limit.
 */
export function arrangeAlerts(alerts, route, limit = Infinity) {
  const tiers = routeTiers(route), room = Number.isFinite(limit) ? Math.max(0, Math.trunc(limit)) : Infinity;
  const visible = [], grouped = [];
  for (const alert of alerts) {
    const concerns = ALERT_TIERS[alert.kind];
    const relevant = !tiers || !concerns || concerns.some(tier => tiers.includes(tier));
    (relevant && visible.length < room ? visible : grouped).push(alert);
  }
  return { visible, grouped };
}

/** Pure condition catalogue. Only source facts establish conditions; pages
 * never stand in for global failed/pending totals. Identity excludes copy. */
export function alertCatalogue(data, spaceId) {
  if (!data) return [];
  const { info, graph, captures, failed } = data, result = [];
  // `observed` is display-only: the dismissal identity is `[kind, occurrence]`, so a date can never revive or hide an alert.
  const add = (kind, severity, title, detail, occurrence, action, observed = null) => result.push({ kind, severity, title, detail, occurrence, action,
    ...(observed?.at ? { observed } : {}) });
  const rows = laneOperations(info?.consolidation_queue, spaceId);
  const failedJob = rows.find(row => row.family === 'consolidation' && row.status === 'failed');
  const partialJob = rows.find(row => row.family === 'consolidation' && row.raw.result?.status === 'partial');
  if (failedJob) add('consolidation-failed', 'danger', 'Consolidation failed', 'Inspect the failed operation before requesting a new attempt.', [failedJob.id], 'retry', { label: 'Failed', at: failedJob.at });
  if (partialJob) add('consolidation-partial', 'warning', 'Consolidation partially completed', 'Some work was not completed. Review Activity for the reported outcome.', [partialJob.id], 'activity', { label: 'Completed', at: partialJob.at });
  const policy = info?.automatic_consolidation;
  if (policy?.state === 'blocked') add('automatic-paused', 'warning', policy.reason === 'automatic_run_needs_attention' ? 'Automatic consolidation paused' : 'Automatic consolidation needs attention',
    'The automatic state is paused or could not be verified. Inspect Activity before further maintenance.', [policy.pending_job, policy.space_created_at, policy.reason], 'activity');
  const compact = rows.find(row => row.family === 'compaction' && (row.status === 'failed' || ['error', 'partial', 'cancelled'].includes(row.raw.result?.status) || row.raw.result?.recovery_required)
    || row.raw.result?.auto_compaction && (['failed', 'error', 'partial', 'cancelled'].includes(row.raw.result.auto_compaction.status) || row.raw.result.auto_compaction.recovery_required));
  if (compact) add('compaction-failed', 'danger', 'Compaction needs attention', compact.raw.result?.recovery_required || compact.raw.result?.auto_compaction?.recovery_required
    ? 'Recovery is required. Inspect Activity; no repair is performed here.' : 'The latest compaction failed. Inspect Activity before further maintenance.', [compact.id], 'activity',
    { label: 'Last attempt', at: compact.at });
  const blocked = blockedCaptures(captures), projection = graph?.mid_archive_projection;
  const totalBlocked = projection?.readable === true ? knownCount(projection.blocked) : null;
  if (blocked.length || totalBlocked > 0) add('captures-blocked', 'danger', 'MID captures blocked',
    `${totalBlocked !== null ? totalBlocked : `At least ${blocked.length}`} blocked captures. ${captures?.has_more || captures?.partial ? 'Only captures in this bounded page can be retried.' : 'Retry requests do not establish successful indexing.'}`,
    [totalBlocked, projection?.pending, projection?.failures, projection?.diagnostic?.preimage_id, ...blocked.map(c => [c.preimage_id, c.failures])], 'captures',
    { label: 'Oldest capture', at: earliest(blocked.map(c => c.created_at)) });
  const jobs = failed?.jobs.filter(job => job.status === 'failed' && text(job.job_id)) || [];
  if (jobs.length) add('documents-failed', 'danger', 'LONG document indexing failed',
    `${data.failedStale ? `At least ${jobs.length} previously observed` : failed.total} failed jobs in recent process-local history${!data.failedStale && failed.total > failed.count ? `; ${failed.count} shown` : ''}. ${data.failedStale ? 'Current status could not be refreshed. ' : ''}This is not a global document inventory.`,
    jobs.map(job => [job.job_id, job.updated_at || job.finished_at]), 'documents',
    { label: 'Latest failure', at: latest(jobs.map(job => job.finished_at || job.updated_at)) });
  // The first page proves unfinished files even when the inventory is partial. Graph status counts records
  // and is cached during automatic refresh, so it alone cannot establish that a capture still needs indexing.
  if (validCaptures(captures, spaceId) && captures.captures.length > 0) {
    const policy = typeof captures.automation?.archive_enabled === 'boolean' ? captures.automation : graph?.mid_automation;
    if (policy?.archive_enabled === false) {
      const eligibility = policy.archive_eligibility;
      let reason = 'Automatic transfer is disabled.';
      if (eligibility === 'global_pause') reason = 'Automatic transfer is paused for this instance.';
      if (eligibility === 'space_disabled') reason = 'Automatic transfer is turned off for this space.';
      if (eligibility === 'not_allowlisted') reason = 'This space is outside the configured automatic transfer scope.';
      add('transfer-off', 'information', 'MID transfer to LONG is off', `MID captures are waiting to be indexed. ${reason}`,
        [eligibility ?? null, info?.created_at], 'inspect-captures');
    }
  }
  if (!graph || graph.reachable === false) add('long-unreachable', 'danger', 'LONG unavailable',
    'Status could not be verified. Refresh before concluding that the space is healthy.', [graph?.error, graph?.connected, graph?.reachable], 'refresh');
  if (['unsafe', 'resync_required', 'hivemind_blocked'].includes(info?.hive_status_label)) add('mesh-unsafe', 'danger', 'Space synchronization needs attention',
    `${info.hive_status_label}. Inspect Project Mesh before changing shared memory.`, [info.hive_status_label, info.created_at], 'mesh');
  // Stable severity ordering, preserving catalogue order within a severity.
  return result.sort((a, b) => SEVERITY[a.severity] - SEVERITY[b.severity]);
}

function reportedDate(value) {
  const day = typeof value === 'string' && /^(\d{4}-\d{2}-\d{2})(?:T|$)/.exec(value)?.[1];
  if (!day || !Number.isFinite(Date.parse(value))) return null;
  return new Date(day).toISOString().startsWith(day + 'T') ? day : null;
}

/** Read only the writer's date field; the rest of the envelope is technical metadata. */
export function synthesisBrief(value) {
  const lines = (typeof value === 'string' ? value : '').replace(/^\uFEFF/, '').replace(/\r\n?/g, '\n').split('\n');
  let date = null;
  if (lines[0] === '---') {
    const closing = lines.indexOf('---', 1);
    if (closing < 0) return { available: false, date, excerpt: '', lead: [], sections: [] };
    const stamps = lines.slice(1, closing).filter(line => /^consolidated_at\s*:/.test(line));
    if (stamps.length === 1) date = reportedDate(/^consolidated_at\s*:\s*(["']?)([^\s"']+)\1\s*$/.exec(stamps[0])?.[2]);
    lines.splice(0, closing + 1);
  }
  const lead = [], sections = [];
  let target = lead, paragraph = [], list = [];
  const flush = () => {
    if (paragraph.length) target.push({ type: 'paragraph', text: paragraph.join(' ') });
    if (list.length) target.push({ type: 'list', items: list });
    paragraph = []; list = [];
  };
  for (const raw of lines) {
    const line = raw.trim(), heading = /^(#{1,6})\s+(.+)$/.exec(line), bullet = /^([-*+]|\d+[.)])\s+(.+)$/.exec(line);
    if (heading) {
      flush();
      if (heading[1].length > 1) { const section = { title: heading[2], blocks: [] }; sections.push(section); target = section.blocks; }
    } else if (!line) flush();
    // The mock keeps numbered/+ prefixes as text, one item per line.
    else if (bullet) { if (paragraph.length) flush(); list.push(['-', '*'].includes(bullet[1]) ? bullet[2] : line); }
    else { if (list.length) flush(); paragraph.push(line); }
  }
  flush();
  const first = lead[0] ?? sections.find(part => part.blocks.length)?.blocks[0];
  const text = first?.text ?? first?.items[0] ?? sections[0]?.title ?? '';
  const prefix = Array.from(text).slice(0, 180).join('');
  const boundary = prefix.lastIndexOf(' ');
  const excerpt = prefix.length === text.length ? text : `${boundary > 120 ? prefix.slice(0, boundary) : prefix}…`;
  return { available: true, date, excerpt, lead, sections };
}
