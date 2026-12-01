// Pure model of the Space V2 LONG documents module (#1517, SV-LONG).
// No React, no requests, no DOM: every function maps server payloads to
// display data and never decides authority. The server stays authoritative for
// access, counts, offsets and provenance; this file only refuses to invent them.

export const PAGE_LIMIT = 100;
export const MAX_AUTO_REFRESH_PAGES = 5;
export const QUERY_MAX = 200;
export const CONTENT_DISPLAY_LIMIT = 200000;

/** Server-side filters of long_document_list. Everything else is loaded-subset only. */
export const SERVER_FIELDS = Object.freeze(['status', 'origin']);

// Document-facing names of the ingestion states (Space V2 mock, #1946). The wire values,
// filters and tones stay the server's; job outcomes keep their own names in Activity.
export const STATUS_LABELS = Object.freeze({
  succeeded: 'Indexed', running: 'Indexing', failed: 'Failed', deprecated: 'Replaced',
  cleanup_pending: 'Cleanup pending', unknown: 'Unknown',
});
export const STATUS_FILTERS = Object.freeze(['succeeded', 'running', 'failed', 'deprecated', 'cleanup_pending']);
export const ORIGIN_LABELS = Object.freeze({ document: 'Added directly', mid_archive: 'From the Memory Bank' });
export const TIER_OF_ORIGIN = Object.freeze({ document: 'LONG', mid_archive: 'MID' });
const STATUS_TONE = Object.freeze({ succeeded: 'success', running: 'warning', cleanup_pending: 'warning', failed: 'danger' });

/**
 * Default view: loaded documentary rows by ingestion date, newest first.
 * Documents fixes origin=document; MID captures belong to Memory Vault.
 */
export const DEFAULT_SORT = Object.freeze({ key: 'ingested', order: 'desc' });
export const isDefaultSort = sort => sort.key === DEFAULT_SORT.key && sort.order === DEFAULT_SORT.order;
export function nextSort(current, key) {
  if (current.key === key) return { key, order: current.order === 'asc' ? 'desc' : 'asc' };
  return { key, order: key === 'name' || key === 'status' ? 'asc' : 'desc' };
}

const own = (object, key) => Object.prototype.hasOwnProperty.call(object, key);
const isObject = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const text = value => (typeof value === 'string' ? value : typeof value === 'number' && Number.isFinite(value) ? String(value) : '');
const count = value => (Number.isSafeInteger(value) && value >= 0 ? value : null);

// Same refusal shapes as the Space controller and the existing facade.
const DENIED = new Set(['access_denied', 'unauthorized', 'forbidden', 'read_only']);
export function isRefusal(result) {
  return DENIED.has(result?.status) || DENIED.has(result?.reason) || DENIED.has(result?.code)
    || (result?.status === 'error' && typeof result.message === 'string'
      && /^(Access denied to space\b|Authentication required\b)/i.test(result.message));
}
export function isNotFound(result) {
  return result?.status === 'not_found'
    || (result?.status === 'error' && typeof result.message === 'string' && /^Document '.*' not found$/s.test(result.message));
}

/** Request arguments of one catalogue page. Empty criteria are never sent. */
export function pageRequest(criteria, offset, limit = PAGE_LIMIT, origin = 'document') {
  // The destination fixes the corpus; it is not a user filter.
  const args = { limit, offset, origin };
  const query = text(criteria?.query).trim().slice(0, QUERY_MAX);
  if (query) args.query = query;
  if (origin === 'mid_archive') args.status = 'succeeded';
  else if (criteria?.status) args.status = criteria.status;
  return args;
}

export function normalizeCriteria(criteria = {}) {
  return {
    query: text(criteria.query).trim().slice(0, QUERY_MAX),
    status: typeof criteria.status === 'string' ? criteria.status : '',
    origin: '',
  };
}
export const sameCriteria = (a, b) => a.query === b.query && a.status === b.status && a.origin === b.origin;
export const hasCriteria = criteria => !!(criteria.query || criteria.status || criteria.origin);

/**
 * Split FilterBar conditions. The first single-valued "is" condition on a server
 * field is sent to the server; every other condition is applied to loaded rows
 * only, and the coverage label says so.
 */
export function splitConditions(conditions) {
  const server = { status: '', origin: '' };
  const local = [];
  for (const condition of Array.isArray(conditions) ? conditions : []) {
    const field = condition?.field;
    const value = condition?.values?.[0];
    if (SERVER_FIELDS.includes(field) && condition.operator === 'is' && condition.values?.length === 1
        && typeof value === 'string' && value && !server[field]) server[field] = value;
    else if (field) local.push(condition);
  }
  return { server, local };
}

export function conditionsFor(criteria) {
  const conditions = [];
  if (criteria.status) conditions.push({ id: 'status', field: 'status', operator: 'is', values: [criteria.status] });
  if (criteria.origin) conditions.push({ id: 'origin', field: 'origin', operator: 'is', values: [criteria.origin] });
  return conditions;
}

export function originOf(value) {
  const known = typeof value === 'string' && own(ORIGIN_LABELS, value);
  return Object.freeze({
    known, value: known ? value : '',
    label: known ? ORIGIN_LABELS[value] : value == null || value === '' ? 'Origin not reported' : 'Unknown origin',
    raw: !known && value != null && value !== '' ? text(value) : '',
  });
}

export function statusOf(value) {
  const raw = text(value);
  return Object.freeze({
    value: raw || 'unknown', label: own(STATUS_LABELS, raw) ? STATUS_LABELS[raw] : raw || 'Status unavailable',
    tone: STATUS_TONE[raw] || 'neutral',
  });
}

/** File type from the file name only; it is a display facet, never a security decision. */
export function typeOf(row) {
  const name = text(row?.filename) || text(row?.source_path);
  const match = /\.([A-Za-z0-9]{1,8})$/.exec(name.split('/').pop());
  return match ? match[1].toLowerCase() : 'other';
}

function normalizeRow(raw, index) {
  const id = typeof raw.document_id === 'string' && raw.document_id.trim() ? raw.document_id : '';
  const source = text(raw.source_path) || text(raw.repo_path);
  return Object.freeze({
    key: id || `unidentified:${text(raw.sha256) || source || index}`,
    id, openable: !!id,
    filename: text(raw.filename) || 'Unnamed document',
    source, sha256: text(raw.sha256),
    origin: originOf(raw.origin),
    status: statusOf(raw.ingestion_status),
    type: typeOf(raw),
    ingestedAt: text(raw.ingested_at),
    capturedAt: text(raw.captured_at),
    sourceModifiedAt: text(raw.source_modified_at),
    sizeBytes: count(raw.size_bytes), chunkCount: count(raw.chunk_count), textLength: count(raw.text_length),
    contentType: text(raw.content_type), lastJob: text(raw.last_ingest_job_id),
  });
}

/**
 * Validate one long_document_list answer. Never turns a failure or a malformed
 * body into an empty catalogue. `offset` is the offset that was requested.
 */
export function normalizePage(result, { offset, limit = PAGE_LIMIT }) {
  if (isRefusal(result)) return { kind: 'denied' };
  if (result?.status === 'not_configured' && result?.code === 'long_not_bound') return { kind: 'waiting' };
  if (!isObject(result) || result.status !== 'ok' || !Array.isArray(result.documents)) return { kind: 'error' };
  // The page must be the one that was asked for and agree with itself: a shifted
  // offset, a different limit or counts that contradict each other are never shown.
  if (own(result, 'offset') && result.offset !== offset) return { kind: 'error' };
  if (own(result, 'limit') && result.limit !== limit) return { kind: 'error' };
  if (own(result, 'count') && result.count !== result.documents.length) return { kind: 'error' };
  if (result.documents.length > limit) return { kind: 'error' };
  if (own(result, 'total_count') && (count(result.total_count) === null
      || (result.documents.length > 0 && result.total_count < offset + result.documents.length))) return { kind: 'error' };
  const seen = new Set();
  const rows = [];
  result.documents.forEach((raw, index) => {
    if (!isObject(raw)) return;
    const row = normalizeRow(raw, offset + index);
    if (!seen.has(row.key)) { seen.add(row.key); rows.push(row); }
  });
  const returned = result.documents.length;
  const total = count(result.total_count);
  const partial = result.partial === true;
  const warnings = (Array.isArray(result.warnings) ? result.warnings : []).slice(0, 5)
    .map(item => (typeof item === 'string' ? item : text(item?.message)) || 'Some document data is unavailable.');
  const next = offset + returned;
  const more = returned > 0 && (total === null ? returned >= limit : next < total || (partial && returned >= limit));
  return { kind: 'ok', rows, total, partial, warnings, returned, next, more };
}

/** Append a page without duplicating a row the catalogue shifted onto a later page. */
export function mergePage(loaded, page) {
  const known = new Set(loaded.map(row => row.key));
  return [...loaded, ...page.rows.filter(row => !known.has(row.key))];
}

/** Rows shown: local conditions, then the loaded-subset sort (stable on the server's order for ties). */
export function visibleRows(rows, { local = [], sort = DEFAULT_SORT } = {}) {
  const valuesOf = row => field => (field === 'status' ? [row.status.value] : field === 'origin' ? [row.origin.value]
    : field === 'type' ? [row.type] : []);
  const matches = row => local.every(condition => {
    if (!condition.field) return true;
    const values = valuesOf(row)(condition.field);
    const wanted = Array.isArray(condition.values) ? condition.values : [];
    if (condition.operator === 'isEmpty') return values.length === 0 || values.every(value => !value);
    if (condition.operator === 'isNotEmpty') return values.some(Boolean);
    if (!wanted.length) return true;
    const hit = values.some(value => wanted.includes(value));
    return condition.operator === 'isNot' ? !hit : hit;
  });
  const shown = rows.filter(matches);
  const at = row => Date.parse(row.ingestedAt) || 0;
  const by = {
    name: (a, b) => a.filename.localeCompare(b.filename, 'en', { sensitivity: 'base', numeric: true }),
    size: (a, b) => (a.sizeBytes ?? -1) - (b.sizeBytes ?? -1),
    status: (a, b) => a.status.label.localeCompare(b.status.label, 'en', { sensitivity: 'base' }),
    ingested: (a, b) => at(a) - at(b),
  }[sort.key];
  if (!by) return shown;
  const sign = sort.order === 'asc' ? 1 : -1;
  return [...shown.keys()].sort((a, b) => sign * by(shown[a], shown[b]) || a - b).map(index => shown[index]);
}

export function typeOptions(rows) {
  return [...new Set(rows.map(row => row.type))].sort().map(value => ({ value, label: value === 'other' ? 'Other' : `.${value}` }));
}

/**
 * The toolbar count ("100 of 250 documents": loaded of the server's total) and, only when a
 * loaded-subset condition or sort could mislead about the rest, one short note.
 */
export function coverage({ loaded, total, partial, filtered, localActive }) {
  const complete = total !== null && loaded >= total && !partial;
  let text;
  if (total === 0 && loaded === 0 && !partial) text = filtered ? 'No matching documents' : 'No documents';
  else if (total === null) text = `${loaded} ${loaded === 1 ? 'document' : 'documents'}`;
  else text = `${loaded} of ${total} documents`;
  return { text, note: localActive && !complete ? 'type filters and sorting apply to the loaded documents only' : '', complete };
}

/** Relative age as in the Space V2 tables. */
export function formatAgo(value, now = Date.now()) {
  const at = typeof value === 'string' && value ? Date.parse(value) : NaN;
  if (Number.isNaN(at)) return '—';
  const minutes = Math.round((now - at) / 60000);
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  return hours < 48 ? `${hours} h ago` : `${Math.round(hours / 24)} days ago`;
}

/** Classify a long_document_get answer for the exact document that was requested. */
export function readerResult(result, id, scope) {
  if (isRefusal(result)) return { kind: 'denied' };
  if (isNotFound(result)) return { kind: 'not-found' };
  if (!isObject(result) || result.status !== 'ok' || !isObject(result.document)) return { kind: 'error' };
  // A different document is never shown under the requested identity.
  if (result.document.document_id !== id || (scope && (result.document.origin !== scope.origin
      || result.space_id !== scope.spaceId))) return { kind: 'mismatch' };
  const row = normalizeRow(result.document, 0);
  const warnings = (Array.isArray(result.warnings) ? result.warnings : []).slice(0, 5)
    .map(item => (typeof item === 'string' ? item : text(item?.message)) || 'Some document data is unavailable.');
  return { kind: 'ok', row, partial: result.partial === true, warnings, content: contentOf(result, row) };
}

const MARKDOWN_TYPES = new Set(['md', 'markdown', 'text/markdown']);
/** What the reader can show: text, Markdown, or an explanation for unsupported previews. */
export function contentOf(result, row) {
  const inner = isObject(result?.document) ? result.document : {};
  const body = typeof result.content === 'string' ? result.content : typeof inner.content === 'string' ? inner.content : null;
  const raw = result.content_format === 'raw' || inner.content_format === 'raw'
    || result.content_base64 != null || inner.content_base64 != null;
  const note = text(result.content_note) || text(inner.content_note);
  if (raw) return { kind: 'binary', text: '', note, type: row.contentType };
  if (body === null) return { kind: 'none', text: '', note, type: row.contentType };
  const markdown = MARKDOWN_TYPES.has(row.contentType.toLowerCase()) || row.type === 'md' || row.type === 'markdown';
  const truncated = body.length > CONTENT_DISPLAY_LIMIT;
  return { kind: markdown ? 'markdown' : 'text', text: truncated ? body.slice(0, CONTENT_DISPLAY_LIMIT) : body, length: body.length, truncated, note, type: row.contentType };
}

/**
 * Entities learned from one document, only from explicit source links in the
 * bounded graph view. The view gives no link by file name or position: a graph
 * node counts as this document only when it carries this exact document_id.
 * Absence from a bounded view is never reported as "nothing learned".
 */
export function learnedEntities(result, id) {
  if (isRefusal(result)) return { kind: 'denied' };
  const view = result?.graph_view;
  if (!isObject(result) || result.status !== 'ok' || !isObject(view) || view.status !== 'ok'
      || !Array.isArray(view.nodes) || !Array.isArray(view.edges)) return { kind: 'unavailable' };
  const bounded = view.truncated === true || count(view.total_node_count) > view.nodes.length
    || count(view.total_edge_count) > view.edges.length;
  const seen = { nodes: count(view.node_count) ?? view.nodes.length, total: count(view.total_node_count) };
  const documentNodes = view.nodes.filter(node => isObject(node) && node.node_type === 'document' && node.document_id === id);
  if (!documentNodes.length) return { kind: 'unlinked', bounded, ...seen };
  const documents = new Set(documentNodes.map(node => node.id));
  const entities = new Map(view.nodes.filter(node => isObject(node) && node.node_type !== 'document').map(node => [node.id, node]));
  const found = new Map();
  for (const edge of view.edges) {
    if (!isObject(edge)) continue;
    const other = documents.has(edge.from) ? edge.to : documents.has(edge.to) ? edge.from : null;
    const entity = other && entities.get(other);
    if (entity && !found.has(entity.id)) {
      found.set(entity.id, { id: entity.id, label: text(entity.label) || 'Untitled', type: text(entity.type) || 'Entity', mentions: count(entity.mentions) ?? 0 });
    }
  }
  const list = [...found.values()].sort((a, b) => b.mentions - a.mentions || a.label.localeCompare(b.label, 'en', { numeric: true })).slice(0, 50);
  // `total` is the view's node total (from `seen`); `linked` counts every linked entity, listed or not.
  return { kind: 'linked', entities: list, linked: found.size, bounded, documentId: id, ...seen };
}

// One compaction captures the whole bank at once and re-ingests it: its files share one capture folder
// (…/mid-archive/<space>/<capture>/bank/…) and one capture time. The list groups them per compaction, newest
// first, in the server's order (Guillaume, 2026-11-17).
const captureOf = row => row.source.match(/mid-archive\/[^/]+\/([^/]+)\//)?.[1] || row.capturedAt || 'unknown';
export function byCompaction(rows) {
  const groups = new Map();
  for (const row of rows) {
    const key = captureOf(row);
    if (!groups.has(key)) groups.set(key, { key, capturedAt: row.capturedAt, rows: [] });
    groups.get(key).rows.push(row);
  }
  return [...groups.values()];
}

export const formatBytes = value => {
  if (value === null) return '—';
  if (value < 1024) return `${value} B`;
  if (value < 1048576) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / 1048576).toFixed(1)} MB`;
};

export function formatDate(value) {
  const date = typeof value === 'string' && value ? new Date(value) : null;
  return date && Number.isFinite(date.getTime())
    ? date.toLocaleDateString('en-GB', { year: 'numeric', month: 'short', day: 'numeric', timeZone: 'UTC' }) : '—';
}
