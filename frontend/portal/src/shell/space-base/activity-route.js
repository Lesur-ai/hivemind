// URL state is observation/selection only. It never authorizes an action.
const sources = ['all', 'documents', 'vault'];
const families = ['all', 'indexing', 'capture', 'pending', 'consolidation', 'compaction'];
export const INGEST_STATUSES = Object.freeze(['queued', 'running', 'succeeded', 'failed', 'cancelled', 'skipped', 'changed_skipped', 'held']);
const bounded = (value, size) => typeof value === 'string' ? value.trim().slice(0, size) : '';
const offset = value => /^\d{1,7}$/.test(String(value ?? '')) && Number(value) % 25 === 0 ? Number(value) : 0;
export function activityCriteria(input = {}) {
  const get = key => input instanceof URLSearchParams ? input.get(key) : input[key];
  return Object.freeze({ source: sources.includes(get('source')) ? get('source') : 'all',
    family: families.includes(get('family')) ? get('family') : 'all',
    status: INGEST_STATUSES.includes(get('status')) ? get('status') : '',
    batch_id: bounded(get('batch_id'), 256), source_path: bounded(get('source_path'), 1024),
    offset: offset(get('offset')), pending_offset: offset(get('pending_offset')),
    job: bounded(get('job'), 256), capture: bounded(get('capture'), 256), focus: bounded(get('focus'), 768) });
}
export function activityQuery(input) {
  const criteria = activityCriteria(input), query = new URLSearchParams();
  for (const [key, value] of Object.entries(criteria)) {
    if (value !== '' && value !== 0 && value !== 'all') query.set(key, value);
  }
  return query.toString();
}
export function activityHash(spaceId, input = {}) {
  const query = activityQuery(input);
  return `#/spaces/${encodeURIComponent(spaceId)}/activity${query ? `?${query}` : ''}`;
}

// Analytics identities are namespaced observations, not always Graph job ids.
// Submission-only analytics records have no inspectable job.
export function operationActivity(row) {
  if (row.family === 'consolidation') return { family: 'consolidation', job: row.op || '' };
  if (row.family === 'long_archive') return { family: 'capture', capture: row.op || '' };
  if (row.family !== 'long_document') return null;
  const id = typeof row.op === 'string' ? row.op.slice(row.op.lastIndexOf(':') + 1) : '';
  return { source: 'documents', family: 'indexing', job: /^[A-Za-z0-9_-]{1,90}$/.test(id) && !id.startsWith('submission_') ? id : '' };
}
