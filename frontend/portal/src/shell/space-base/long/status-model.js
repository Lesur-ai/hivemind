// Documentary (LONG) and Memory Vault status as the Space composition observes it (#1871).
// The Overview already reads `graph_status` on every tab (`overviewAlerts`), so nothing here
// reads anything: these are pure derivations of that one answer, carried from the retired
// status pages. Display only. Unknown, missing or malformed values stay unknown: they are
// never shown as healthy or zero, and nothing here decides memory, audit, recovery or
// permission questions.
import { knownCount } from '../contracts.js';
import { documentaryGraph } from '../documentary.js';

const record = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const present = value => value !== null && value !== undefined && value !== '';
const validDate = value => typeof value === 'string' && value.trim() !== '' && Number.isFinite(Date.parse(value));

export const archiveIndexHold = value => value?.code === 'archive_reindex_required';
export const archiveIndexReason = value => value?.reason === 'static_profile_mismatch'
  ? 'The embedding profile changed.'
  : 'The current embedding index cannot be used.';
export const vaultHref = spaceId => `#/spaces/${encodeURIComponent(spaceId)}/memory/long`;

/** A non-negative integer, else the honest word: an unknown count is never 0. */
export const countText = value => (knownCount(value) === null ? 'Unavailable' : value.toLocaleString('en-GB'));

/** Credentials and query values never reach the page. */
export function redactEndpoint(value) {
  if (typeof value !== 'string') return String(value ?? '');
  try {
    const endpoint = new URL(value);
    endpoint.username = '';
    endpoint.password = '';
    for (const key of [...endpoint.searchParams.keys()]) endpoint.searchParams.set(key, '[redacted]');
    return endpoint.href;
  } catch {
    return value.replace(/(\/\/)[^/@\s]+@/, '$1[redacted]@').replace(/\?[^#]*/, '?[redacted]');
  }
}

/**
 * What the documentary status read says right now, with its freshness.
 * kind: 'ready' | 'loading' | 'unauthorized' | 'error'. A stale answer keeps its last
 * data, flagged, instead of being dropped or presented as current.
 */
export function documentaryRead(snapshot) {
  const sections = snapshot?.sections || {};
  const source = sections.overviewAlerts || (snapshot?.graphArchive ? null : sections.graph);
  if (!source) return { kind: 'loading' };
  if (sections.metadata?.status === 'unauthorized' || source.status === 'unauthorized') return { kind: 'unauthorized' };
  let graph = documentaryGraph(snapshot), stale = false;
  if (!graph && source.status === 'stale') {
    const held = sections.overviewAlerts ? source.data?.graph : source.data;
    if (record(held) && held.archive !== true) { graph = held; stale = true; }
  }
  if (graph) {
    if (graph.status !== undefined && graph.status !== 'ok') return { kind: 'error' };
    return { kind: 'ready', graph, stale, partial: source.status === 'partial' || graph.status === 'partial' };
  }
  return { kind: !source.status || ['idle', 'loading'].includes(source.status) ? 'loading' : 'error' };
}

const FAIL = (title, copy) => ({ status: 'danger', title, copy });

function connectionOf(graph, unbound) {
  if (unbound) {
    return { label: 'Unbound', tone: 'neutral', banner: { status: 'warning', title: 'Waiting for the first ingestion',
      copy: 'The first MID archive or documentary ingestion connects this space automatically.' }, message: '' };
  }
  if (graph.connected === false) {
    return { label: 'Not connected', tone: 'danger', banner: FAIL('Long runtime unavailable',
      'The required embedded long runtime is not configured for this space.'), message: present(graph.message) ? String(graph.message) : '' };
  }
  if (graph.connected !== true) return { label: 'Connection status unknown', tone: 'neutral', banner: null, message: '' };
  if (graph.reachable === false) {
    const copy = graph.binding === 'embedded'
      ? ['Embedded long runtime unreachable', 'Embedded long runtime unreachable — this deployment is out of contract (ADR-0019).']
      : graph.binding === 'explicit'
        ? ['Explicit long runtime unreachable', 'The explicitly configured Graph Memory runtime cannot be reached. Check its URL and credentials.']
        : ['Long runtime unreachable — binding unknown', 'The bound runtime is unreachable and its binding classification is unknown. Treat this state as unsafe until verified.'];
    return { label: 'Unreachable', tone: 'danger', banner: FAIL(...copy), message: present(graph.error) ? String(graph.error) : '' };
  }
  if (graph.reachable === true) {
    return ['embedded', 'explicit'].includes(graph.binding)
      ? { label: 'Connected and reachable', tone: 'success', banner: null, message: '' }
      : { label: 'Unknown binding', tone: 'danger', banner: FAIL('Unknown long binding — fail-closed',
        'The bound runtime did not report a recognized binding classification.'), message: '' };
  }
  return { label: 'Connected · reachability unknown', tone: 'neutral', banner: null, message: '' };
}

/** The documentary (LONG) status for the Documents tab: compact facts first, diagnostics for on-demand reading. */
export function documentsStatus(snapshot) {
  const read = documentaryRead(snapshot);
  if (read.kind !== 'ready') return { kind: read.kind };
  const { graph } = read;
  const unbound = graph.connected === false && graph.embedded === true && graph.bound === false;
  const config = record(graph.config) ? graph.config : null;
  const stats = graph.status === 'ok' && graph.connected === true && graph.reachable === true && record(graph.graph_stats) ? graph.graph_stats : null;
  const types = stats && record(stats.entity_types) ? Object.entries(stats.entity_types).map(([name, value]) => [String(name), countText(value)]) : null;
  const watermark = record(graph.watermark) ? graph.watermark : null;
  const rowText = value => (present(value) ? String(value) : null);
  return {
    kind: 'ready', stale: read.stale, partial: read.partial,
    vaultHold: archiveIndexHold(graph.mid_archive_projection?.hold) ? graph.mid_archive_projection.hold : null,
    connection: connectionOf(graph, unbound),
    binding: unbound ? 'Unbound' : graph.connected === false ? 'Not configured'
      : graph.binding === 'embedded' ? 'Embedded long runtime' : graph.binding === 'explicit' ? 'Explicit Graph Memory runtime' : 'Unknown',
    explicit: graph.binding === 'explicit' && config
      ? [['URL', config.url], ['Memory ID', config.memory_id]].filter(([, value]) => present(value))
        .map(([label, value]) => [label, label === 'URL' ? redactEndpoint(value) : String(value)]) : [],
    ontology: config && typeof config.ontology === 'string' && config.ontology ? config.ontology : null,
    counts: stats ? { documents: knownCount(stats.document_count), entities: knownCount(stats.entity_count), relations: knownCount(stats.relation_count) } : null,
    types,
    watermark: watermark ? { flagged: watermark.flagged === true, rows: [
      ['Bank version', rowText(watermark.bank_version)], ['Commit ID', rowText(watermark.commit_id)], ['Term', rowText(watermark.term)],
      ['Provenance', rowText(watermark.provenance)], ['Recorded', rowText(watermark.recorded_at), true], ['Flagged', watermark.flagged === true ? 'yes' : 'no'],
    ] } : null,
    push: graph.status === 'ok' ? [['Last push', rowText(graph.last_push), true], ['Push count', rowText(graph.push_count)], ['Files pushed', rowText(graph.files_pushed)]] : [],
  };
}

const backlogKnown = backlog => Number.isSafeInteger(backlog.pending) && backlog.pending >= 0 && backlog.readable !== false
  && (backlog.readable === true || backlog.error !== 'projection_unavailable' || backlog.pending > 0);

const STAGES = { destination: 'LONG destination', preparation: 'Ontology preparation', extraction: 'Document extraction', embedding: 'Document embedding', indexing: 'Document indexing',
  submission: 'Ingestion submission', source_verification: 'Captured source verification' };
const CATEGORIES = {
  invalid_response: 'The model returned a response that could not be used.', auth: 'The inference service rejected its credentials.',
  quota_exhausted: 'The inference quota is exhausted.', rate_limited: 'The inference service is limiting requests.',
  timeout: 'The inference request timed out.', unavailable: 'The inference service is unavailable.',
  invalid_request: 'The inference service refused this request.', unsupported: 'The inference service does not support this request.',
  content_rejected: 'The inference service refused the content.',
};
const LEGACY_CATEGORIES = { inference_timeout: 'timeout', inference_rate_limited: 'rate_limited', inference_unavailable: 'unavailable' };
const REASONS = {
  reasoning_only: 'The model returned no usable answer.', invalid_json: 'The model response could not be decoded.', malformed_json: 'The generated JSON is invalid.',
  schema_failure: 'The generated data does not match the expected structure.', evidence_failure: 'The generated data could not be verified against its sources.',
  catalogue_validation: 'The generated ontology could not be validated.', unresolved_relation_endpoints: 'Hivemind couldn’t finish indexing these files because some of the items it tried to link were missing. Your saved files are unchanged.',
};
const CODES = ['projection_unavailable', 'invalid_record', 'identity_changed', 'route_refused', 'archive_unverified', 'document_unverified', 'invalid_output',
  'inference_timeout', 'inference_rate_limited', 'inference_unavailable'];

/** Why capture indexing needs attention, or null. Every field is bounded and validated before display. */
export function indexingIssue(backlog, policy = {}, now = Date.now()) {
  const pending = (Number.isSafeInteger(backlog.pending) && backlog.pending > 0)
    || (Number.isSafeInteger(backlog.pending_file_count) && backlog.pending_file_count > 0);
  if (!backlog.error && backlog.readable !== false && !pending) return null;
  const candidate = record(backlog.diagnostic) ? backlog.diagnostic : null;
  const detail = candidate && typeof candidate.phase === 'string' && Object.hasOwn(STAGES, candidate.phase) ? candidate : null;
  const category = detail && typeof detail.category === 'string' && Object.hasOwn(CATEGORIES, detail.category) ? detail.category
    : Object.hasOwn(LEGACY_CATEGORIES, backlog.error) ? LEGACY_CATEGORIES[backlog.error] : null;
  const reason = detail && typeof detail.reason === 'string' && Object.hasOwn(REASONS, detail.reason) ? detail.reason : null;
  const code = category ? `inference_${category}` : CODES.includes(backlog.error) ? backlog.error : 'unknown';
  const readable = backlog.readable !== false;
  const count = Number.isSafeInteger(backlog.pending) && backlog.pending > 0 ? backlog.pending : null;
  const cause = reason ? REASONS[reason] : category ? CATEGORIES[category] : 'The last indexing failure has no detailed diagnosis.';
  const message = !readable ? 'We couldn’t check the saved memories waiting for search. Their current status is unknown.'
    : !backlog.error ? count ? `${count} saved memor${count === 1 ? 'y is' : 'ies are'} waiting for search preparation. Your saved files are unchanged.`
      : 'This saved memory is still waiting for search preparation to finish. Your saved files are unchanged.'
    : category ? 'We couldn’t finish preparing this saved memory for search. Your saved files are unchanged.' : cause;
  const file = detail && typeof detail.bank_path === 'string' && detail.bank_path.length <= 1024 && !/[\x00-\x1f\x7f]/.test(detail.bank_path) ? detail.bank_path : '';
  const scope = detail ? `${STAGES[detail.phase]}${file ? ` · ${file}` : ''}` : '';
  const correlation = detail && typeof detail.correlation_id === 'string' && /^[A-Za-z0-9._-]{1,128}$/.test(detail.correlation_id) ? detail.correlation_id : null;
  const captureId = detail?.preimage_id || backlog.preimage_id;
  const capture = typeof captureId === 'string'
    && /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}\/\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-[a-f0-9]{32}$/.test(captureId) ? captureId : null;
  const jobId = detail && typeof detail.job_id === 'string' && /^[A-Za-z0-9_-]{1,128}$/.test(detail.job_id) ? detail.job_id : '';
  const nextDate = Number.isFinite(backlog.next_attempt_at) ? new Date(backlog.next_attempt_at * 1000) : null;
  const nextAttempt = nextDate && Number.isFinite(nextDate.getTime()) && nextDate.getTime() > now ? nextDate.toISOString() : null;
  // Summary dates are minima across captures. Only a single retained capture
  // or this exact Activity group can associate a schedule with this diagnosis.
  const sameCapture = !!capture && (backlog.preimage_id === capture || backlog.pending === 1);
  const matched = sameCapture && backlog.preimage_id === capture && Array.isArray(backlog.files)
    ? backlog.files.filter(file => file?.job_history === 'matched' && file.state === file.job_status) : [];
  const verifying = sameCapture && backlog.preimage_id === capture && Array.isArray(backlog.files)
    && backlog.files.some(file => file && file.job_history === 'matched' && file.state === 'verification_pending'
      && ['succeeded', 'skipped', 'changed_skipped'].includes(file.job_status));
  const failedAttempts = readable && sameCapture && Number.isSafeInteger(backlog.failures) && backlog.failures >= 0 ? backlog.failures : null;
  let recovery = 'unknown';
  if (readable) {
    if (matched.some(file => file.state === 'running')) recovery = 'running';
    else if (matched.some(file => file.state === 'queued')) recovery = 'queued';
    else if (policy.archive_enabled === false) recovery = 'disabled';
    else if (sameCapture && backlog.blocked > 0) recovery = 'blocked';
    else if (sameCapture && verifying && policy.archive_enabled === true) recovery = 'verifying';
    else if (sameCapture && backlog.error && nextAttempt && policy.archive_enabled === true) recovery = 'scheduled';
    else if (!backlog.error && pending && policy.archive_enabled === true) recovery = 'waiting';
  }
  const states = {
    running: backlog.error ? 'Hivemind is trying again now. You don’t need to do anything.'
      : 'Hivemind is preparing this saved memory for search. You don’t need to do anything.',
    queued: backlog.error ? 'Hivemind is waiting to try again. You don’t need to do anything.'
      : 'This saved memory is queued for search preparation. You don’t need to do anything.',
    scheduled: 'Hivemind will retry periodically. You don’t need to do anything.',
    verifying: 'Waiting to verify that this saved memory is searchable. You don’t need to do anything.',
    waiting: 'Waiting for Hivemind to finish search preparation. Refresh here to follow progress.',
    disabled: policy.archive_eligibility === 'space_disabled'
      ? 'Automatic processing is off for this space. Ask a space manager to turn it on.'
      : 'Automatic processing is off. Ask an administrator to check the settings.',
    blocked: 'Automatic processing is paused. Ask a space manager to check the details and request another try.',
    unknown: backlog.error ? 'We can’t confirm whether another try is planned. Refresh here; if it stays unknown, ask a space manager to check the details.'
      : 'Automatic processing status is unknown. Refresh here to check progress.',
  };
  const state = states[recovery];
  return {
    title: !readable ? 'Capture backlog unavailable' : backlog.error ? 'Saved memory search is incomplete' : 'Saved memory search is pending',
    tone: readable && !backlog.error && !['disabled', 'blocked'].includes(recovery) ? 'information' : 'warning',
    message, scope, state, capture, recovery, failedAttempts,
    nextAttempt: recovery === 'scheduled' ? nextAttempt : null,
    details: backlog.error || detail ? [
      ['Code', code, false], ['Correlation', correlation, false], [backlog.error ? 'Cause' : 'Last recorded cause', cause, false], ...(scope ? [['Step', scope, false]] : []),
      ...(jobId ? [['Job', jobId, false]] : []), ...(capture ? [['Capture', capture, false]] : []),
      ...(detail && validDate(detail.observed_at) ? [['Failure observed', detail.observed_at, true]] : []),
      ...(recovery === 'scheduled' ? [['Next indexing retry', nextAttempt, true]] : []),
    ] : [],
  };
}

const modeText = value => (value === true ? 'Enabled' : value === false ? 'Disabled by configuration' : 'Unknown');

/**
 * MID → LONG capture summary for the Memory Vault: automation modes, the capture backlog and why indexing
 * is stuck. It comes from the documentary status the Overview already reads. `null` when that status carries no
 * automation policy, so nothing is invented.
 */
export function captureStatus(snapshot) {
  const read = documentaryRead(snapshot);
  if (read.kind !== 'ready' || !record(read.graph.mid_automation)) return null;
  const policy = read.graph.mid_automation, backlog = record(read.graph.mid_archive_projection) ? read.graph.mid_archive_projection : {};
  return {
    stale: read.stale,
    compaction: modeText(policy.compaction_enabled),
    threshold: Number.isSafeInteger(policy.file_threshold_bytes) && policy.file_threshold_bytes > 0
      ? policy.file_threshold_bytes : null,
    transfer: policy.archive_eligibility === 'space_disabled' ? 'Off for this space' : modeText(policy.archive_enabled),
    pending: backlogKnown(backlog) ? backlog.pending : null, oldest: validDate(backlog.oldest_at) ? backlog.oldest_at : null,
    issue: archiveIndexHold(backlog.hold) ? null : indexingIssue(backlog, read.stale ? {} : policy),
  };
}
