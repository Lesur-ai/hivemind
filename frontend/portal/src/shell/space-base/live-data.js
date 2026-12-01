import { validSpaceId } from './contracts.js';
import { createShortReader, createShortStore } from './short.js';
import { midBankComposition } from './mid-composition.js';

// Only the TV display has its own route: the operator view is the Space Overview (#2157).
export function liveSpaceHash(spaceId) {
  if (!validSpaceId(spaceId)) throw new TypeError('Invalid Live View route');
  return `#/spaces/${encodeURIComponent(spaceId)}/live/tv`;
}

/**
 * Call budget of the live views (#2157). The WAF admits 120 `/api/*` calls per
 * minute and per address: one open Overview stays under 30 a minute with the
 * shell's health check (2/min), so two Overviews and a TV share an office.
 * One tick reads the space (queue, counts) and the feed; slower reads are paced
 * on automatic ticks only. Entry, a tab switch and an explicit refresh read all.
 */
export const LIVE_BUDGET = Object.freeze({
  overviewTickMs: 6000,
  // space_activity_summary is cached 15 s by the server. The one-hour window (minute buckets) is read at this
  // pace, and so is the 24-hour window on a server that has no one-hour window (#2158).
  activityMs: 30_000,
  // With the one-hour window the 24-hour read only feeds the token figures, which change when a consolidation ends.
  hourlyMs: 120_000,
  // Space conditions (pending captures, failed LONG jobs) on the Overview tab.
  alertsMs: 60_000,
  // The synthesis changes only when a consolidation finishes.
  synthesisMs: 30_000,
  tvTickMs: 5000,
  tvGraphMs: 30_000,
  // Three missed ticks pause the feed; ticks then back off up to this delay.
  failuresBeforePause: 3,
  maxBackoffMs: 30_000,
});

// Space conditions are read once a minute on the Overview's own ticks; other tabs keep every cycle.
export const alertsPacing = route => route.tab === 'overview' ? LIVE_BUDGET.alertsMs : 0;

function shortReader(tab) {
  const short = createShortReader(createShortStore());
  return { tab, read: context => short.read({ ...context, route: { tier: 'short' } }) };
}

// Read again on an automatic tick only when the last consolidation changed.
const consolidationVersion = sections => {
  const info = sections.metadata?.data;
  return info ? `${info.last_consolidation ?? ''}:${info.consolidation_count ?? ''}` : null;
};

function synthesisReader(tab) {
  return { tab, automaticIntervalMs: LIVE_BUDGET.synthesisMs, automaticVersion: consolidationVersion, async read(context) {
    const result = await context.call('space_summary', { synthesis_only: true });
    if (result?.status !== 'ok') return result;
    if (result.space_id !== context.identity.spaceId || result.synthesis_only !== true
        || result.synthesis !== null && typeof result.synthesis !== 'string') return { status: 'error' };
    return result;
  } };
}

const ACTIVITY = { families: 'short,consolidation', compare: false };
// A server without the one-hour window refuses it as an unknown value; nothing else counts as a refusal.
const windowRefused = result => result?.status === 'error' && result.code === 'invalid_argument';

/** Scoped reads of the live Overview tab. No agent roster here: that is LIVE-4. */
export function liveOverviewReaders() {
  // Per mount: 'unknown' until the one-hour window answers, then 'available' or, on an older server, 'refused'.
  let minutes = 'unknown';
  return {
    liveShort: shortReader('overview'),
    liveSynthesis: synthesisReader('overview'),
    // The controller scopes both activity reads to the mounted space (space_ids). Hourly buckets: the token
    // figures and the whole display of a server with no one-hour window. Slower once the minute read answers.
    liveActivity: { tab: 'overview', automaticIntervalMs: () => minutes === 'available' ? LIVE_BUDGET.hourlyMs : LIVE_BUDGET.activityMs,
      read: context => context.call('space_activity_summary', { window: '24h', ...ACTIVITY }) },
    // Sixty minutes of notes, notes per agent, consolidations and notes processed (#2158). After one refusal this
    // mount asks no more: the section answers "empty" without a call.
    liveMinutes: { tab: 'overview', automaticIntervalMs: LIVE_BUDGET.activityMs, async read(context) {
      if (minutes === 'refused') return { status: 'empty', reason: 'window_unsupported' };
      const result = await context.call('space_activity_summary', { window: '1h', ...ACTIVITY });
      if (windowRefused(result)) { minutes = 'refused'; return { status: 'empty', reason: 'window_unsupported' }; }
      if (['ok', 'partial'].includes(result?.status) && result.window?.name === '1h') minutes = 'available';
      return result;
    } },
  };
}

const HOURS = 24;
const counts = values => Array.isArray(values) && values.length === HOURS
  && values.every(n => n === null || Number.isSafeInteger(n) && n >= 0);
const sum = values => values.reduce((total, n) => total + (n ?? 0), 0);

/**
 * The last 24 hourly buckets of one space. A value that was not measured is
 * null and shown as "—", never as zero: an hour without a reported operation
 * stays a gap, and a zero total over incomplete coverage is unknown.
 */
export function liveActivity(value, spaceId) {
  if (!['ok', 'partial'].includes(value?.status) || value.window?.name !== '24h'
      || value.scope?.spaces_count !== 1 || value.scope?.denied_spaces?.length
      || value.filters?.space_ids && (value.filters.space_ids.length !== 1 || value.filters.space_ids[0] !== spaceId)) return null;
  const coverage = value.coverage;
  const complete = value.status === 'ok' && coverage?.complete === true && coverage.pending_records === 0 && coverage.dropped_records === 0;
  const family = name => complete && coverage?.families?.[name]?.complete !== false;
  // A series that may have lost records: its zero hours are unknown, its positive hours lower bounds.
  const series = (values, name) => counts(values) ? values.map(n => n === 0 && !family(name) ? null : n) : null;
  const notes = series(value.series?.short, 'short');
  const consolidations = series(value.series?.consolidation, 'consolidation');
  const buckets = value.consolidation_activity?.collected === true && Array.isArray(value.consolidation_activity.buckets)
    && value.consolidation_activity.buckets.length === HOURS ? value.consolidation_activity.buckets : null;
  const tokenSeries = buckets && buckets.map(b => b?.tokens_reported > 0 && Number.isSafeInteger(b.prompt_tokens) && Number.isSafeInteger(b.completion_tokens)
    ? b.prompt_tokens + b.completion_tokens : null);
  const processed = buckets && buckets.map(b => b?.notes_reported > 0 && Number.isSafeInteger(b.notes_processed) ? b.notes_processed : null);
  const usage = value.families?.consolidation?.collected === true ? value.families.consolidation.tokens : null;
  const measured = usage && Number.isSafeInteger(usage.prompt) && Number.isSafeInteger(usage.completion);
  // Nothing executed and nothing reported is a measured zero; otherwise unmeasured tokens are unknown.
  const idle = usage && usage.reported === 0 && value.families.consolidation.executed === 0 && family('consolidation');
  const total = (values, name) => !values || values.every(n => n === null) ? null
    : sum(values) === 0 && !family(name) ? null : sum(values);
  return {
    window: '24h', complete, notes, consolidations, processed, tokenSeries,
    notesTotal: total(notes, 'short'), consolidationsTotal: total(consolidations, 'consolidation'),
    processedTotal: processed && processed.some(n => n !== null) ? sum(processed) : null,
    tokens: measured ? usage.prompt + usage.completion : idle ? 0 : null,
  };
}

const MINUTES = 60, SLOTS = 12;
const perMinute = values => Array.isArray(values) && values.length === MINUTES
  && values.every(n => n === null || Number.isSafeInteger(n) && n >= 0);

/**
 * The last sixty minutes of one space, from the one-hour window (#2158). The server answers null for a minute that
 * was not measured and zero for one that was measured and stayed empty; neither becomes the other here. A zero is
 * withheld only where records were lost or a history could not be verified: an empty minute proves nothing there.
 * A minute with no finished consolidation is a measured zero of notes processed when consolidations were collected
 * that minute; a minute in which they finished without reporting notes stays unknown.
 */
export function liveMinutes(value, spaceId) {
  if (!['ok', 'partial'].includes(value?.status) || value.window?.name !== '1h'
      || value.scope?.spaces_count !== 1 || value.scope?.denied_spaces?.length
      || value.filters?.space_ids && (value.filters.space_ids.length !== 1 || value.filters.space_ids[0] !== spaceId)) return null;
  const coverage = value.coverage;
  const complete = value.status === 'ok' && coverage?.complete === true && coverage.pending_records === 0 && coverage.dropped_records === 0;
  const trusted = coverage?.dropped_records === 0 && coverage.history_unverified_count === 0;
  const series = values => perMinute(values) ? values.map(n => n === 0 && !trusted ? null : n) : null;
  const notes = series(value.series?.short);
  const consolidations = series(value.series?.consolidation);
  const buckets = value.consolidation_activity?.collected === true && Array.isArray(value.consolidation_activity.buckets)
    && value.consolidation_activity.buckets.length === MINUTES ? value.consolidation_activity.buckets : null;
  const processed = buckets && buckets.map((b, i) => b?.notes_reported > 0 && Number.isSafeInteger(b.notes_processed) ? b.notes_processed
    : consolidations?.[i] === 0 ? 0 : null);
  const section = value.agent_activity;
  const agents = section?.collected === true && section.bucket === 'minute' && Array.isArray(section.agents)
    && section.agents.every(agent => typeof agent?.agent_id === 'string' && perMinute(agent.notes)) ? section.agents.map(agent => ({
      id: agent.agent_id.toLowerCase(), name: typeof agent.display_name === 'string' ? agent.display_name : null,
      notes: agent.notes.map(n => n === 0 && !trusted ? null : n) })) : null;
  const total = values => values?.some(n => n !== null) ? sum(values) : null;
  // Model tokens and MID files written by the space's own work (#2170). The server already answers null for a
  // minute it cannot vouch for (not collected, records lost, a job still running past its last report); the
  // sums below cover the known minutes only and say so. Absent on a server that does not measure it.
  const usage = value.work_usage;
  const work = usage?.collected === true && usage.bucket === 'minute' && perMinute(usage.tokens) && perMinute(usage.mid_files_written)
    ? { tokenSeries: usage.tokens, tokens: total(usage.tokens), tokensComplete: usage.tokens.every(n => n !== null),
        mid: usage.mid_files_written, midTotal: total(usage.mid_files_written),
        midComplete: usage.mid_files_written.every(n => n !== null) } : null;
  // Agent reads of SHORT, MID and LONG (#2171), same rule: the server answers null for a minute it cannot vouch
  // for, and Portal views are never counted. Absent on a server that does not count reads.
  const memory = value.memory_reads;
  const reads = memory?.collected === true && memory.bucket === 'minute' && perMinute(memory.reads)
    ? { series: memory.reads, total: total(memory.reads), complete: memory.reads.every(n => n !== null) } : null;
  return { window: '1h', complete, notes, consolidations, processed, agents, work, reads,
    notesTotal: total(notes), consolidationsTotal: total(consolidations), processedTotal: total(processed) };
}

/** Twelve five-minute bars from sixty minutes, oldest first; a bar whose five minutes were all unmeasured is null. */
export function fiveMinuteBars(minutes) {
  return Array.from({ length: SLOTS }, (_, i) => {
    const slot = minutes.slice(i * 5, i * 5 + 5);
    return slot.every(n => n === null) ? null : sum(slot);
  });
}

/**
 * What the Overview draws. With the one-hour window, Notes, Consolidations and Notes processed are the last hour by
 * minute. Tokens and MID files written are the last hour too when the server measures the space's work (#2170);
 * a server that does not keeps the 24-hour consolidation tokens of the hourly read. Without the one-hour window,
 * the whole display is the 24-hour one. Until the minute read has answered, its figures are unknown, not guessed.
 */
export function overviewActivity(day, minute, minuteAnswered) {
  const work = minute?.work;
  const tokens = work
    ? { tokensWindow: '1h', tokens: work.tokens, tokenSeries: work.tokenSeries, tokensComplete: work.tokensComplete,
        mid: work.mid, midTotal: work.midTotal, midComplete: work.midComplete }
    : { tokensWindow: '24h', tokens: day?.tokens ?? null, tokenSeries: day?.tokenSeries ?? null, tokensComplete: day?.complete ?? false };
  if (minute) return { ...minute, ...tokens };
  if (minuteAnswered && day) return { ...day, ...tokens };
  return day ? tokens : null;
}

export function liveSpaceComposition(mode) {
  if (mode !== 'tv') return null;
  return {
    liveMode: mode,
    publicRoute: true,
    readers: {
      short: shortReader('*'),
      graph: { tab: '*', backgroundIntervalMs: LIVE_BUDGET.tvGraphMs, read: context => context.call('graph_status', { include_graph: false }) },
      synthesis: synthesisReader('*'),
    },
    actions: midBankComposition().actions,
  };
}

export function liveQueue(info, spaceId, jobView) {
  const lane = info?.consolidation_queue;
  if (!lane || lane.space_id !== spaceId || !jobView) return null;
  // Reject an explicitly foreign job before the shared collector adds the
  // enclosing lane identity. Older receipts may omit space_id.
  const scoped = job => job && typeof job === 'object' && (job.space_id === undefined || job.space_id === spaceId);
  const list = items => Array.isArray(items) ? items.filter(scoped) : [];
  const { active, history, unreported } = jobView.collectJobs([{
    ...lane,
    running_job: scoped(lane.running_job) ? lane.running_job : null,
    manual_compaction: scoped(lane.manual_compaction) ? lane.manual_compaction : null,
    queued_jobs: list(lane.queued_jobs),
    latest_jobs: list(lane.latest_jobs),
  }]);
  const running = active.filter(job => job.status === 'running');
  const queued = active.filter(job => job.status === 'queued');
  const completed = history.filter(job => job.status === 'succeeded' && (!job.kind || job.kind === 'consolidation'));
  return { running, queued, latest: completed[0], prior: completed[1], queuedCount: lane.queued_count,
    // Every terminal job the lane still reports: a run that left the running slot is found here, failed or not.
    finished: history,
    incomplete: unreported.length > 0 || !['idle', 'running', 'queued', 'failed'].includes(lane.lane_state)
      || lane.lane_state === 'running' && !running.length
      || lane.lane_state === 'queued' && !queued.length };
}

const text = value => typeof value === 'string' && value.trim() ? value : null;
const whole = value => Number.isSafeInteger(value) && value >= 0 ? value : null;

/**
 * The agents of the space from space_info.agents (#2159). Null when the server reports no roster: the Overview
 * then lists the authors of the loaded notes, as before. The person behind an agent is present only when the
 * server may show it to this viewer: "You" for the viewer's own agents, else the owner's name.
 */
export function liveRoster(info) {
  const value = info?.agents;
  if (!value || typeof value !== 'object' || !['ok', 'partial'].includes(value.status) || !Array.isArray(value.agents)) return null;
  const agents = [];
  for (const item of value.agents) {
    const name = text(item?.name);
    if (!name) continue;
    const agentId = text(item.agent_id), localActorId = text(item.local_actor_id), last = Date.parse(item.last_note_at);
    agents.push({
      key: agentId ? 'id:' + agentId : localActorId ? 'local:' + localActorId : 'label:' + name,
      name, agentId, localActorId, last: Number.isFinite(last) ? last : -Infinity, total: whole(item.notes_total),
      person: item.owned_by_viewer === true ? 'You' : text(item.owner_display_name),
    });
  }
  // The exact number of SHORT notes each queued consolidation would take now, by job; null when the server
  // cannot know it exactly (it is then shown as unknown, never estimated from the loaded notes).
  const queue = new Map();
  for (const item of Array.isArray(value.queue) ? value.queue : []) {
    if (text(item?.job_id)) queue.set(item.job_id, whole(item.notes_waiting));
  }
  // Where the server's history starts, when that history is complete: only then can an empty roster say that no
  // agent wrote since (#2243). A partial history may miss writers.
  const from = value.status === 'ok' ? Date.parse(value.history_from) : NaN;
  return { agents, total: whole(value.total) ?? agents.length, users: whole(value.users_count), queue, from: Number.isFinite(from) ? from : null };
}
