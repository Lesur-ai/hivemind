// Bounded observations, not an audit ledger. No transport or permission cache.
import { activityCriteria } from './activity-route.js';
import { spaceAccessRefused } from './contracts.js';
export const FAMILIES = Object.freeze({ consolidation: 'Consolidation', compaction: 'Compaction', indexing: 'Indexing', capture: 'Retained capture' });
export const activeStatus = status => ['running', 'queued'].includes(status);
export const isCompactionKind = kind => kind === 'manual_compaction' || kind === 'compaction';
const object = value => value && typeof value === 'object' && !Array.isArray(value);
export const text = value => typeof value === 'string' && value.trim() ? value : null;
export const date = value => text(value) && Number.isFinite(Date.parse(value)) ? value : null;
const count = value => Number.isSafeInteger(value) && value >= 0;
const jobs = value => Array.isArray(value) ? value.filter(object) : [];
const validLimit = limit => { if (!Number.isSafeInteger(limit) || limit < 1 || limit > 50) throw new RangeError('Activity limit must be 1–50'); };
const statuses = new Set(['running', 'queued', 'succeeded', 'failed', 'cancelled', 'skipped', 'changed_skipped', 'held', 'pending', 'paused', 'retry_wait', 'verification_pending']);
const indexingSteps = { queued: 'Waiting in queue', s3_upload: 'Storing source', text_extract: 'Extracting text',
  llm_extract: 'Extracting entities and relations', chunking: 'Preparing chunks', embedding: 'Creating embeddings',
  ontology_construction: 'Building ontology', graph_write: 'Writing graph', vector_store: 'Storing vectors',
  replace: 'Preparing replacement', promote: 'Activating replacement', purge_old: 'Cleaning previous version', done: 'Indexing complete' };

export function operation(family, job, scope = 'primary') {
  if (!object(job) || !text(job.job_id) || !FAMILIES[family]) return null;
  const status = statuses.has(job.status) ? job.status : 'unknown';
  const percent = family === 'indexing' && typeof job.progress_percent === 'number'
    && Number.isFinite(job.progress_percent) && job.progress_percent >= 0 && job.progress_percent <= 100
    ? job.progress_percent : null;
  const progress = object(job.progress) ? job.progress : {};
  const phase = text(progress.phase) || text(job.current_step);
  const notes = count(progress.notes_done) && count(progress.notes_total)
    ? `${progress.notes_done} of ${progress.notes_total} notes processed` : null;
  return Object.freeze({ key: `${family}:${scope}:${job.job_id}`, id: job.job_id, family, scope, status,
    title: FAMILIES[family], active: activeStatus(status), percent,
    detail: family === 'indexing' ? text(job.filename) || text(job.source_path) || job.job_id
      : family === 'compaction' ? 'MID files'
      : globalThis.PortalJobView?.scopeLabel(job) ?? (text(job.scope_label) || 'Notes selection unavailable'),
    step: notes || (family === 'indexing' ? Object.hasOwn(indexingSteps, phase) ? indexingSteps[phase]
      : phase === status ? null : phase : phase), actor: text(job.requested_by),
    at: date(job.finished_at) || date(job.updated_at) || date(job.started_at) || date(job.requested_at) || date(job.created_at),
    raw: Object.freeze(structuredClone(job)),
  });
}

export function laneOperations(lane, spaceId) {
  if (!object(lane) || lane.space_id !== spaceId) return [];
  const seen = new Set();
  // Active observations take precedence over older recent-history duplicates.
  return [lane.running_job, ...jobs(lane.queued_jobs).slice(0, 50), ...jobs(lane.latest_jobs).slice(0, 10), lane.manual_compaction]
    .filter(job => object(job) && job.space_id === spaceId)
    .map(job => operation(isCompactionKind(job.kind) ? 'compaction' : 'consolidation', job))
    .filter(row => row && !seen.has(row.key) && seen.add(row.key));
}

export function orderOperations(rows) {
  return [...rows].sort((a, b) => Number(b.active) - Number(a.active)
    || (Date.parse(b.at) || 0) - (Date.parse(a.at) || 0) || a.key.localeCompare(b.key, 'en'));
}

/** Pure shared selector; limit is an explicit layout choice, never a read loop. */
export function selectRecentActivity(snapshot, limit) {
  validLimit(limit);
  const rows = orderOperations(snapshot?.rows || []);
  return Object.freeze({ operations: rows.slice(0, limit), requestedLimit: limit, available: rows.length,
    coverage: snapshot?.coverage || [], errors: snapshot?.errors || [],
    partial: !snapshot || snapshot.status === 'partial' || rows.length > limit || !!snapshot.coverage?.some(c => c.partial),
  });
}

// #3156: Graph jobs carry no requester; the operations ledger records it
// (#3098) as `<destination>:<job id>`. A job id seen under two destinations
// stays unknown. One page, no cursor; a slow ledger is dropped after 4 s.
async function requesters(context) {
  let timer;
  const page = await Promise.race([context.call('space_activity_operations', { window: '30d', families: 'long_document', limit: 100 }).catch(() => null),
    new Promise(resolve => { timer = setTimeout(resolve, 4000); })]);
  clearTimeout(timer);
  if (!['ok', 'partial'].includes(page?.status) || !Array.isArray(page.rows)) return null;
  const found = new Map();
  for (const row of page.rows) {
    const id = object(row) && row.family === 'long_document' && row.space_id === context.identity.spaceId && /^[0-9a-f]{32}:(.+)$/.exec(row.op_id)?.[1];
    if (id) found.set(id, found.has(id) ? null : text(row.requested_by));
  }
  return found;
}

/** Fixed budget: one space_info + explicit graph status + <= six LONG pages
 * + <= one operations ledger page when Documents are read (#3156).
 * Automatic refreshes reuse only graph eligibility, never poll graph_status.
 * Each page is bounded by requestedLimit, with no pagination-to-fill loop.
 */
export async function readActivity(context, { limit, graphObservation = null, monitor = false } = {}) {
  validLimit(limit);
  const coverage = [], errors = [], rows = [], history = [];
  const criteria = activityCriteria(context.route?.activity);
  let ledger = null;
  async function read(tool, args = {}) {
    try { return await context.call(tool, args); } catch { return null; }
  }
  const [info, graph] = await Promise.all([read('space_info'),
    context.automatic ? graphObservation : read('graph_status', { include_graph: false })]);
  if (!context.isCurrent()) throw new Error('Stale activity read');
  if (spaceAccessRefused(info)) return info;
  if (info?.status === 'ok' && info.space_id === context.identity.spaceId && object(info.consolidation_queue)) {
    rows.push(...laneOperations(info.consolidation_queue, context.identity.spaceId));
    coverage.push({ source: 'consolidation', partial: true, description: 'Consolidation queue read: up to 10 recent jobs, 50 queued observations and the latest manual compaction. Each receipt shows its reported guarantee.' });
  } else { errors.push('Consolidation history unavailable'); coverage.push({ source: 'consolidation', partial: true }); }
  if (graph?.status !== 'ok') {
    errors.push('LONG status unavailable'); coverage.push({ source: 'indexing', partial: true });
  } else {
    const scopes = [];
    if ((!monitor || criteria.source !== 'vault') && graph.connected === true && graph.reachable !== false) scopes.push('primary');
    if ((!monitor || criteria.source !== 'documents') && object(graph.mid_archive_projection) && graph.reachable !== false) scopes.push('archive');
    if (!scopes.length) coverage.push({ source: 'indexing', partial: true, description: 'No readable LONG destination reported. Indexing history is unavailable.' });
    if (scopes.includes('primary') && (!monitor || ['all', 'indexing', 'pending'].includes(criteria.family))) ledger = requesters(context);
    await Promise.all((!monitor || ['all', 'indexing'].includes(criteria.family) ? scopes : []).map(async scope => {
      // Read active pages separately so recent terminal work cannot hide them.
      const historyRequest = { limit, offset: criteria.offset,
        ...(criteria.status ? { status: criteria.status } : {}),
        ...(criteria.batch_id ? { batch_id: criteria.batch_id } : {}) };
      const requests = monitor ? [...(criteria.status ? [] : ['running', 'queued'].map(status => ({ ...historyRequest, offset: 0, status }))), historyRequest]
        : ['running', 'queued', null].map(status => ({ limit, offset: 0, ...(status ? { status } : {}) }));
      const pages = await Promise.all(requests.map(args => read('long_ingest_list', { ...args, ...(scope === 'archive' ? { archive: true } : {}) })));
      const seen = new Set();
      for (const [index, page] of pages.entries()) {
        if (scope === 'archive' && page?.reason === 'archive_not_configured') {
          coverage.push({ source: scope, partial: true, description: 'MID capture destination is not configured.' }); continue;
        }
        if (page?.status !== 'ok' || !Array.isArray(page.jobs) || !page.jobs.every(object)
            || page.jobs.length > limit || page.offset !== requests[index].offset || !count(page.total)
            || page.count !== page.jobs.length || page.total < page.count) {
          errors.push(`${scope === 'archive' ? 'MID capture' : 'Document'} indexing history unavailable`);
          coverage.push({ source: scope, partial: true }); continue;
        }
        coverage.push({ source: scope, partial: !!page.partial || page.total > page.count,
          available: page.count, total: page.total, description: `${scope === 'archive' ? 'MID capture' : 'Document'} indexing: bounded process-local history; not a durable inventory.` });
        if (page.partial === true || page.count === 0 && page.offset < page.total) {
          errors.push(`${scope === 'archive' ? 'MID capture' : 'Document'} indexing history incomplete`);
        }
        if (monitor && index === requests.length - 1) history.push({ scope, offset: page.offset, count: page.count, total: page.total, limit, partial: !!page.partial,
          next: page.count > 0 && page.offset + page.count < page.total, warnings: Array.isArray(page.warnings) ? page.warnings.filter(text) : [] });
        for (const job of page.jobs) {
          const row = operation('indexing', job, scope);
          if (row && !seen.has(row.key)) { seen.add(row.key); rows.push(row); }
        }
      }
    }));
  }
  let pendingDocuments = null;
  if (monitor && criteria.family === 'pending' && criteria.source !== 'vault') {
    const page = await read('long_ingest_list', { limit: 50, offset: 0 });
    if (page?.status === 'ok' && Array.isArray(page.jobs) && page.jobs.length <= 50 && page.jobs.every(object)
        && page.count === page.jobs.length && page.offset === 0 && count(page.total) && page.total >= page.count) {
      const seen = new Set();
      for (const job of page.jobs) {
        if (String(job.source_path || '').startsWith('.hivemind/mid-archive/')) continue;
        const key = text(job.source_path) && /^[a-f0-9]{64}$/.test(job.sha256 || '') ? `${job.source_path}\0${job.sha256}` : job.job_id;
        if (!key || seen.has(key)) continue;
        seen.add(key);
        if (['succeeded', 'skipped', 'changed_skipped'].includes(job.status)) continue;
        const row = operation('indexing', job);
        if (row) rows.push(Object.freeze({ ...row, pendingDocument: true }));
      }
      pendingDocuments = { status: 'ok', count: rows.filter(row => row.pendingDocument).length, limit: 50 };
    } else { pendingDocuments = { status: 'unknown', limit: 50 }; errors.push('Pending document versions unavailable'); }
    coverage.push({ source: 'pending_documents', partial: true, description: 'Pending document versions: newest 50 document jobs, latest observation per path and SHA-256. Settled versions and MID capture jobs are excluded; missing history stays unknown.' });
  }
  let pending = null;
  if (monitor && ['all', 'capture', 'pending'].includes(criteria.family)) {
    const result = await read('long_pending_list', { limit: 25, offset: criteria.pending_offset });
    if (validPending(result, criteria.pending_offset, context.identity.spaceId)) {
      pending = Object.freeze(structuredClone(result));
      rows.push(...pending.captures.map(captureOperation));
      coverage.push({ source: 'captures', partial: pending.partial || pending.has_more,
        description: 'Retained MID capture inventory: 25 files per page, at most 100 capture records. Partial totals are unknown.' });
    } else { errors.push('Retained capture inventory unavailable; current totals are unknown'); coverage.push({ source: 'captures', partial: true }); }
  }
  if (ledger) {
    const found = await ledger;
    rows.forEach((row, index) => {
      const actor = row.family === 'indexing' && row.scope === 'primary' && !row.actor && found?.get(row.id);
      if (actor) rows[index] = Object.freeze({ ...row, actor });
    });
    coverage.push({ source: 'requesters', partial: false, description: `Document indexing requesters: ${found ? 'operations ledger, newest 100 of the last 30 days' : 'unavailable'}.` });
  }
  const selected = monitor ? await selectedActivity(context, rows, criteria) : null;
  if (!context.isCurrent()) throw new Error('Stale activity response');
  return Object.freeze({ status: errors.length ? 'partial' : 'ok', rows: orderOperations(rows), coverage, errors: [...new Set(errors)],
    observedAt: new Date().toISOString(), graphObservation: graph?.status === 'ok' ? graph : null,
    ...(monitor ? { criteria, history, pending, pendingDocuments, selected,
      info: info?.status === 'ok' && info.space_id === context.identity.spaceId ? info : null,
      queue: info?.status === 'ok' && info.space_id === context.identity.spaceId ? info.consolidation_queue || null : null } : {}) });
}

export async function readActivityMonitor(context, options) {
  const result = await readActivity(context, { ...options, monitor: true });
  const previous = options?.previous;
  // Keep the last inventory visibly stale through the controller's existing
  // failed-read path. Never carry it across Space, page or source changes.
  if (result.status === 'partial' && result.criteria.family === 'pending' && !result.pending
      && previous?.pending && previous.info?.space_id === context.identity.spaceId
      && pageCriteria(previous.criteria) === pageCriteria(result.criteria)) {
    throw new Error('Retained capture inventory unavailable');
  }
  return result;
}

const pageCriteria = input => {
  const { job, capture, focus, ...page } = activityCriteria(input);
  return JSON.stringify(page);
};
async function selectedActivity(context, rows, criteria, refresh = false) {
  if (!criteria.job && !criteria.capture) return null;
  const candidates = rows.filter(row => (criteria.capture ? row.family === 'capture' && row.id === criteria.capture : row.id === criteria.job)
    && (!criteria.focus || row.key === criteria.focus)
    && (criteria.source === 'all' || row.scope === (criteria.source === 'vault' ? 'archive' : 'primary'))
    && (['all', 'pending'].includes(criteria.family) || row.family === criteria.family));
  if (!refresh && candidates.length === 1) return { status: 'ok', row: candidates[0] };
  if (criteria.capture) return candidates.length === 1 ? { status: 'ok', row: candidates[0] } : { status: 'unknown' };
  const family = candidates[0]?.family || (criteria.family === 'all' ? criteria.focus.split(':')[0] : criteria.family);
  const scope = candidates[0]?.scope || (criteria.source === 'vault' ? 'archive' : 'primary');
  let job;
  try {
    if (family === 'indexing' && (criteria.source !== 'all' || criteria.focus === `indexing:${scope}:${criteria.job}`)) {
      job = await context.call('long_ingest_status', { job_id: criteria.job, ...(scope === 'archive' ? { archive: true } : {}) });
    } else if (['consolidation', 'compaction'].includes(family) && context.readConsolidation) job = await context.readConsolidation(criteria.job);
  } catch { job = null; }
  let row = job?.job_id === criteria.job && statuses.has(job.status)
    && (family === 'indexing' || job.space_id === context.identity.spaceId)
    ? operation(family === 'indexing' ? family : isCompactionKind(job.kind) ? 'compaction' : 'consolidation', job, scope) : null;
  if (row) {
    const index = rows.findIndex(item => item.key === row.key);
    // #3156: a refreshed Graph job keeps the requester the ledger gave it.
    if (!row.actor && rows[index]?.actor) row = Object.freeze({ ...row, actor: rows[index].actor });
    if (index < 0) rows.push(row); else rows[index] = row;
  }
  return row ? { status: 'ok', row } : { status: 'unknown' };
}

// Same mount and observation; selection is not a new Space read. Criteria/page
// transitions reuse only last-read eligibility, never an authorization answer.
export async function selectActivityMonitor(context, previous, { refresh = false } = {}) {
  const criteria = activityCriteria(context.route?.activity);
  if (!previous || pageCriteria(previous.criteria) !== pageCriteria(criteria) || refresh && !criteria.job) {
    return readActivityMonitor({ ...context, automatic: true }, { limit: 50, graphObservation: previous?.graphObservation, previous });
  }
  if (refresh) {
    let info;
    try { info = await context.call('space_info'); } catch { info = null; }
    if (!context.isCurrent()) throw new Error('Stale activity refresh');
    if (info?.status !== 'ok') return info || { status: 'error' };
    if (info.space_id !== context.identity.spaceId) return { status: 'error' };
  }
  const rows = [...previous.rows];
  const selected = await selectedActivity(context, rows, criteria, refresh);
  if (!context.isCurrent()) throw new Error('Stale activity selection');
  return Object.freeze({ ...previous, rows: orderOperations(rows), criteria, selected });
}

export function validPending(result, offset, spaceId = null) {
  return result?.status === 'ok' && typeof result.partial === 'boolean' && typeof result.has_more === 'boolean'
    && date(result.read_at) && result.offset === offset && result.limit === 25
    && count(result.count) && result.count <= 25 && Array.isArray(result.captures) && result.captures.length <= 25
    && result.captures.every(c => object(c) && text(c.preimage_id) && (!spaceId || c.preimage_id.startsWith(`${spaceId}/`)) && Array.isArray(c.files)
      && c.files.length > 0 && c.files.length <= 25 && count(c.failures) && count(c.blocked)
      && (c.error == null || typeof c.error === 'string') && c.files.every(file => object(file) && typeof file.bank_path === 'string'
        && (file.sha256 == null || typeof file.sha256 === 'string') && (file.state == null || typeof file.state === 'string')
        && (file.job_history == null || typeof file.job_history === 'string')
        && (file.progress_percent == null || typeof file.progress_percent === 'number' && Number.isFinite(file.progress_percent) && file.progress_percent >= 0 && file.progress_percent <= 100))
      && count(c.pending_file_count) && c.pending_file_count >= c.files.length)
    && result.count === result.captures.reduce((n, c) => n + c.files.length, 0)
    && (result.partial || count(result.capture_count) && result.capture_count >= result.captures.length && count(result.file_count) && result.file_count >= result.count);
}

export function captureOperation(capture) {
  const status = capture.hold?.code === 'archive_reindex_required' ? 'held'
    : capture.error || capture.blocked ? 'failed' : 'pending';
  const scope = capture.archive === false ? 'primary' : capture.archive === true ? 'archive' : 'unknown';
  return Object.freeze({ key: `capture:${scope}:${capture.preimage_id}`, id: capture.preimage_id, family: 'capture', scope,
    status, title: FAMILIES.capture, active: false, percent: null,
    detail: `${capture.pending_file_count} retained files awaiting indexing`, step: null, actor: null,
    at: date(capture.created_at), raw: Object.freeze(structuredClone(capture)) });
}

export function journalWindow(row) {
  const from = date(row.raw.started_at), to = date(row.raw.finished_at);
  return row.family === 'consolidation' && from && to && Date.parse(from) <= Date.parse(to) ? { from, to } : null;
}

export function validJournal(result, limit) {
  const string = value => typeof value === 'string';
  return result?.status === 'ok' && typeof result.partial === 'boolean' && typeof result.has_more === 'boolean'
    && Array.isArray(result.entries) && result.entries.length <= limit && result.entries.every(entry => object(entry)
      && text(entry.consolidation_id) && date(entry.recorded_at) && string(entry.application_status)
      && Array.isArray(entry.notes) && entry.notes.every(note => object(note) && text(note.id)
        && string(note.content) && string(note.agent) && string(note.category) && string(note.status)
        && (note.reason === undefined || string(note.reason)))
      && Array.isArray(entry.edits) && entry.edits.every(edit => object(edit) && string(edit.file)
        && string(edit.section) && string(edit.operation) && string(edit.verification)
        && Array.isArray(edit.notes) && edit.notes.every(string)));
}
