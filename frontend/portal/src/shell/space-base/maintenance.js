import { canManageSettings } from './settings-data.js';
import { permitted } from './recovery.js';
import { activeStatus, isCompactionKind } from './activity-data.js';

// Presentation only. Each call reaches the real purpose-scoped server handler.
export function maintenanceActions(session, gc) {
  const action = (run, allowed = canManageSettings) => ({ allowed: () => allowed(session()), async run(ctx, input = {}) {
    if (!allowed(session()) || !ctx.isCurrent()) return { status: 'refused', code: 'access_denied' };
    try { return await run(ctx, input); }
    catch { return { status: 'unknown', message: 'No result was received. Refresh before trying again.' }; }
  } });
  return {
    settingsCheckSize: action(ctx => ctx.call('bank_compact', { dry_run: true })),
    maintenanceCompact: action(async ctx => {
      const info = await ctx.call('space_info').catch(() => null);
      const spaceId = ctx.identity.spaceId;
      if (info?.status !== 'ok' || info.space_id !== spaceId) {
        return { status: 'refused', code: info?.code, message: 'Could not check for an active compaction. Check size again before retrying.' };
      }
      const lane = info.consolidation_queue;
      if (lane?.space_id === spaceId) {
        const queued = Array.isArray(lane.queued_jobs) ? lane.queued_jobs : [];
        const active = [lane.running_job, ...queued, lane.manual_compaction].find(job =>
          job?.space_id === spaceId && compactionJob(job, spaceId) && activeStatus(job.status));
        if (active) return { status: 'compaction_in_progress', job: active };
      }
      return ctx.call('bank_compact', { dry_run: false });
    }),
    maintenanceRepairScan: action(ctx => ctx.call('bank_repair', { dry_run: true })),
    maintenanceRepair: action(ctx => ctx.call('bank_repair', { dry_run: false })),
    maintenanceTrash: action(ctx => ctx.call('short_trash_list', { limit: 50 })),
    maintenanceRestore: action((ctx, input) => typeof input.entryId === 'string'
      ? ctx.call('short_trash_restore', { entry_ids: input.entryId }) : { status: 'refused' }),
    // The store owns the proof and the single mutation lane; it never throws.
    ...(gc ? {
      maintenanceGcScan: action(ctx => gc.scan(ctx), canCollectGarbage),
      maintenanceGcConsolidate: action(ctx => gc.consolidate(ctx), canCollectGarbage),
      maintenanceGcDelete: action((ctx, input) => gc.remove(ctx, input.confirmation), canCollectGarbage),
    } : {}),
  };
}

export function maintenanceMessage(result) {
  if (result?.code === 'access_denied') return 'You no longer have permission to maintain this space.';
  if (['auth17_session_unavailable', 'auth17_commit_unqualified'].includes(result?.code)) return 'Memory maintenance is unavailable on this deployment.';
  if (result?.transport_unconfirmed || ['unknown', 'stale'].includes(result?.status)) return 'The outcome is unknown. Refresh the space before trying again.';
  if (result?.failure_reason === 'compaction_preimage_capacity') return 'The snapshot exceeds the native authority capacity. No bank change was started. An operator must inspect retained ticket/history capacity and snapshot sizes before retrying.';
  return result?.message || 'The operation could not be confirmed. Refresh the space before trying again.';
}

// ─────────── Compaction and repair receipts ───────────

export function compactionJob(result, spaceId) {
  return isCompactionKind(result?.kind) && typeof result.job_id === 'string' && result.job_id.trim()
    && (result.space_id === undefined || result.space_id === spaceId)
    && !result.transport_unconfirmed && !result.code ? result : null;
}

/** Preserve the worker state and the safe report fields on terminal replies. */
export function compactionReport(result, job) {
  if (!job || !['succeeded', 'failed', 'dead_letter'].includes(job.status)) return result;
  const report = job.result;
  return { ...job, ...report, dry_run: false,
    status: job.status === 'succeeded' ? report?.status || 'ok' : job.status,
    failure_reason: report?.failure_reason || job.failure_reason || job.error };
}

// A diagnostic of an unexpected type is still shown, as text: never hidden, never markup.
const shown = value => value === undefined || value === null || value === '' ? '' : Array.isArray(value) ? value.map(String).join(', ') : String(value);

// A size the server did not assert stays unknown; null is never shown as 0.
export const knownBytes = value => typeof value === 'number' && Number.isFinite(value) && value >= 0 ? `${value} B` : 'Unknown';

// The only target diagnostic shown: closed fields, a content-free fingerprint.
export function safeTargetDetail(failure) {
  if (!failure || typeof failure !== 'object' || failure.error !== 'ambiguous_or_missing_compaction_target') return '';
  const { operation_index: index, target_resolution: resolution, target_match_count: count, target_heading_sha256: sha256 } = failure;
  if (!Number.isSafeInteger(index) || index < 0 || (resolution !== 'missing' && resolution !== 'ambiguous')
      || !Number.isSafeInteger(count) || count < 0 || typeof sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(sha256)
      || (resolution === 'missing' && count !== 0) || (resolution === 'ambiguous' && count < 2)) return '';
  return `operation_index=${index}; target_resolution=${resolution}; target_match_count=${count}; target_heading_sha256=${sha256}`;
}

/** Per-file rows of a compaction scan or apply, from the server's own fields. */
export function compactionFiles(result) {
  const applied = result?.dry_run === false;
  return (Array.isArray(result?.files) ? result.files : []).filter(file => file && typeof file === 'object').map(file => {
    let outcome = file.over_limit === false ? 'Within the limit' : file.over_limit === true ? 'Over the limit' : 'Eligibility unknown';
    if (applied && file.over_limit !== false) outcome = typeof file.reduction_pct === 'number' ? `Reduced ${file.reduction_pct}%` : 'Result unavailable';
    if (typeof file.error === 'string' && file.error) outcome = file.error;
    return Object.freeze({ filename: shown(file.filename), size: knownBytes(file.size), limit: knownBytes(file.max_size),
      after: knownBytes(file.compacted_size), outcome, source: typeof file.source_sha256 === 'string' ? file.source_sha256 : '',
      result: typeof file.result_sha256 === 'string' ? file.result_sha256 : '', failure: shown(file.error) });
  });
}

/** Failure facts of a refused, partial or interrupted compaction. Nothing is inferred as success. */
export function compactionFailure(result) {
  const failures = Array.isArray(result?.failures) ? result.failures : [];
  const seen = new Set();
  const files = [...failures, ...(Array.isArray(result?.files) ? result.files : [])].filter(file => {
    if (!file || typeof file.filename !== 'string' || typeof file.error !== 'string') return false;
    const key = JSON.stringify([file.filename, file.error]);
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  }).map(file => Object.freeze({ filename: file.filename, error: file.error, target: safeTargetDetail(file) }));
  const conflict = result?.status === 'conflict';
  const recovery = result?.recovery_required === true || result?.apply_may_have_mutated === true;
  return Object.freeze({
    title: conflict ? 'Consolidation in progress' : recovery ? 'Compaction recovery required' : `Compaction refused or failed (${shown(result?.status) || 'error'})`,
    conflict, recovery, mutated: result?.apply_may_have_mutated === true,
    reason: shown(result?.failure_reason), phase: shown(result?.failed_phase), rollback: shown(result?.rollback_outcome),
    remediation: shown(result?.remediation),
    appliedBeforeFailure: Number.isSafeInteger(result?.files_applied_before_failure) ? result.files_applied_before_failure : null,
    finalSize: typeof result?.total_size_after === 'number' && Number.isFinite(result.total_size_after) && result.total_size_after >= 0
      ? knownBytes(result.total_size_after) : null,
    files,
  });
}

// ─────────── Orphan SHORT note collection (admin_gc_notes) ───────────

// Floor of the server exposure: an admin token (legacy journal GC) or a managed
// operator credential (native store GC). A signed-in browser session is refused by
// the server (exposure.managed_refusal), so it is told, never offered the controls.
export const gcUnavailableToSession = identity => identity?.auth_mode === 'browser';
export const canCollectGarbage = identity => !!identity && !gcUnavailableToSession(identity)
  && identity.caller_kind !== 'local_declared' && identity.mode !== 'read_only' && permitted(identity, 'admin');

// The native proof binds its mode: a check for consolidation never authorizes a deletion.
export const GC_MODES = Object.freeze(['consolidate', 'delete']);

// A whole number of days, never a coerced empty field or a fraction.
export function gcAge(raw) {
  const text = String(raw ?? '').trim();
  if (!/^\d+$/.test(text)) return null;
  const value = Number(text);
  return Number.isSafeInteger(value) ? value : null;
}

export const gcChallenge = proof => `delete ${proof.count} notes`;

const NOT_SENT = 'Nothing was sent.';
const blocked = message => Object.freeze({ kind: 'blocked', title: 'Not sent', summary: `${message} ${NOT_SENT}` });
const count = value => Number.isSafeInteger(value) && value >= 0 ? String(value) : '—';

/**
 * Typed result of a GC mutation, for both server paths: the legacy journal GC
 * (deleted / ok / partial counters) and the native store GC (a queued durable job,
 * or an ok / partial answer listing deleted_note_keys). Queued, partial, conflict
 * and lost answers are never success.
 */
export function gcReceipt(action, data) {
  const text = value => typeof value === 'string' && value ? value : '';
  const remove = action === 'delete';
  if (!data || typeof data !== 'object' || data.transport_unconfirmed === true) {
    return Object.freeze({ action, kind: 'unknown', title: remove ? 'Deletion outcome unknown' : 'Consolidation outcome unknown',
      summary: `No answer was received. The ${remove ? 'deletion' : 'consolidation'} may or may not have been applied. It is not resent automatically. Run a new check to see the notes that remain before any other action.`,
      reason: '', failureReason: '', message: '', details: [] });
  }
  const status = text(data.status) || 'error', reason = text(data.reason);
  let kind = 'refused';
  let title = remove ? 'Deletion refused or failed' : 'Consolidation refused or failed';
  let summary = remove ? 'No old notes were reported as deleted.' : 'No old notes were reported as consolidated.';
  const removed = Array.isArray(data.deleted_note_keys) ? data.deleted_note_keys.length : null;
  if (typeof data.job_id === 'string' && data.job_id && data.kind === 'gc' && !['failed', 'dead_letter'].includes(status)) {
    [kind, title, summary] = ['queued', remove ? 'Deletion queued' : 'Consolidation queued',
      `The server accepted job ${data.job_id} (${status}). It runs in the background; follow its result in Activity. Nothing is resent automatically.`];
  } else if (typeof data.job_id === 'string' && data.job_id && data.kind === 'gc') {
    [kind, title, summary] = ['refused', remove ? 'Deletion job failed' : 'Consolidation job failed', `Job ${data.job_id} failed${text(data.error) ? ` (${text(data.error)})` : ''}. Nothing was retried.`];
  } else if (status === 'waiting' && reason === 'lane_busy') {
    [kind, title, summary] = ['conflict', 'Another maintenance job is running', 'Nothing was queued. Check again when the space is idle.'];
  } else if (removed !== null && status === 'ok' && (data.mode === 'delete_only') === remove) {
    [kind, title, summary] = ['success', remove ? 'Deletion complete' : 'Consolidation complete',
      `${removed} old notes ${remove ? 'deleted without consolidation' : 'consolidated'}.`];
  } else if (removed !== null && status === 'partial') {
    [kind, title, summary] = ['partial', remove ? 'Deletion partial' : 'Consolidation partial',
      `${removed} old notes were ${remove ? 'deleted' : 'consolidated'} before the cleanup stopped. Nothing was retried.`];
  } else if (removed !== null) {
    // A native answer whose mode does not match the confirmed action is never read as legacy counters.
  } else if (remove && status === 'deleted') {
    [kind, title, summary] = ['success', 'Deletion complete', `${count(data.deleted)} old notes deleted without consolidation.`];
  } else if (remove && status === 'partial' && reason === 'partial_delete') {
    [kind, title, summary] = ['partial', 'Deletion partial', `${count(data.deleted)} of ${count(data.delete_requested)} old notes deleted; ${count(data.delete_failed)} not deleted. Nothing was retried.`];
  } else if (!remove && status === 'ok') {
    [kind, title, summary] = ['success', 'Consolidation complete', `${count(data.consolidated)} old notes consolidated.`];
  } else if (!remove && status === 'partial' && reason === 'partial_consolidation') {
    [kind, title, summary] = ['partial', 'Consolidation partial', `${count(data.consolidated)} of ${count(data.consolidation_requested)} old notes consolidated; ${count(data.consolidation_failed)} not consolidated. Nothing was retried.`];
  } else if (status === 'conflict') {
    kind = 'conflict';
    title = ['eligible_set_changed', 'gc_reviewed_set_changed'].includes(reason) ? 'The old notes changed' : reason === 'consolidation_in_progress' ? 'Consolidation in progress' : 'Operation conflicted';
    summary = 'Nothing was retried. Run a new check before another attempt.';
  } else if (status === 'error' && ['eligible_set_token_required', 'eligible_set_confirmation_required', 'eligible_set_proposal_required'].includes(reason)) title = 'A fresh check is required';
  const details = [];
  const byspace = !remove && data.consolidation_details && typeof data.consolidation_details === 'object' ? data.consolidation_details : {};
  for (const space of Object.keys(byspace).sort()) {
    const agents = byspace[space] && typeof byspace[space] === 'object' ? byspace[space] : {};
    for (const agent of Object.keys(agents).sort()) {
      const item = agents[agent] || {};
      details.push(Object.freeze({ space, agent, status: text(item.status) || 'unknown',
        processed: `${count(item.notes_processed)}/${count(item.notes_requested)}`, reason: text(item.reason), message: text(item.message) }));
    }
  }
  return Object.freeze({ action, kind, title, summary, reason, failureReason: text(data.failure_reason), message: text(data.message), details });
}

/** Per-space rows of a legacy dry run, from the server's own counters. */
export function gcScanRows(data) {
  const spaces = data?.spaces && typeof data.spaces === 'object' ? data.spaces : {};
  return Object.keys(spaces).map(id => {
    const row = spaces[id] && typeof spaces[id] === 'object' ? spaces[id] : {};
    const agents = row.by_agent && typeof row.by_agent === 'object' ? Object.entries(row.by_agent).map(([agent, value]) => [String(agent), count(value)]) : [];
    return Object.freeze({ id: String(id), old: count(row.old_notes), total: count(row.total_notes), size: knownBytes(row.old_notes_size),
      oldest: typeof row.oldest === 'string' ? row.oldest : '', keys: count(row.keys_count), agents });
  });
}

/** Native proposal: its selected sources, attributed or not, without content. */
export function gcSelectedSources(data) {
  const rows = Array.isArray(data?.selected_sources) ? data.selected_sources.filter(row => row && typeof row.key === 'string') : [];
  return Object.freeze({ total: rows.length, unattributed: rows.filter(row => row.kind !== 'note').length,
    keys: Object.freeze(rows.slice(0, 20).map(row => row.key)) });
}

/**
 * One store per mounted Settings composition. The dry-run proof is bound to the
 * exact space, mount epoch, session, age and server count, and carries the opaque
 * eligible-set token unread. Any age edit, new scan or mutation start revokes it;
 * one mutation runs at a time. A lost answer is unknown, never retry-safe.
 */
export function createGcStore() {
  let state = Object.freeze({ age: '7', mode: 'consolidate', scan: null, proof: null, busy: null, receipt: null });
  let scans = 0, mutation = null;
  const listeners = new Set();
  const set = patch => { state = Object.freeze({ ...state, ...patch }); listeners.forEach(listener => listener()); };
  const same = (proof, identity) => !!identity && ['spaceId', 'view', 'sessionGeneration', 'epoch'].every(key => proof[key] === identity[key]);
  function proofFor(identity) {
    const proof = state.proof;
    if (!proof || mutation || !same(proof, identity) || proof.maxAgeDays !== gcAge(state.age) || proof.mode !== state.mode) return null;
    return Number.isSafeInteger(proof.count) && proof.count >= 0 && typeof proof.token === 'string' && proof.token ? proof : null;
  }
  async function mutate(ctx, action, args) {
    if (mutation) return blocked('Another cleanup is still running.');
    if (!ctx.isCurrent()) return blocked('This space or session changed.');
    // A mutation consumes every proof and cancels any pending check before sending.
    const owner = mutation = Object.freeze({ action });
    scans += 1;
    set({ proof: null, scan: null, busy: action, receipt: null });
    let data;
    try { data = await ctx.call('admin_gc_notes', args); } catch { data = undefined; }
    if (mutation === owner) mutation = null;
    const receipt = gcReceipt(action, data);
    // The receipt belongs to this mount, whatever tab is open when it arrives.
    if (ctx.isMounted?.() ?? ctx.isCurrent()) set({ busy: null, receipt });
    return receipt;
  }
  return Object.freeze({
    get: () => state,
    subscribe(listener) { listeners.add(listener); return () => listeners.delete(listener); },
    proofFor,
    setAge(age) {
      if (age === state.age) return;
      scans += 1;
      set({ age: String(age), proof: null, scan: null });
    },
    setMode(mode) {
      if (mode === state.mode || !GC_MODES.includes(mode)) return;
      scans += 1;
      set({ mode, proof: null, scan: null });
    },
    clearReceipt() { if (state.receipt) set({ receipt: null }); },
    async scan(ctx) {
      // Starting any check revokes the prior proof before validation or I/O.
      set({ proof: null });
      if (mutation) return blocked('Another cleanup is still running.');
      const maxAgeDays = gcAge(state.age);
      if (maxAgeDays === null) { set({ scan: Object.freeze({ status: 'invalid' }) }); return { status: 'invalid' }; }
      const seq = ++scans, identity = ctx.identity, mode = state.mode;
      set({ scan: Object.freeze({ status: 'loading', maxAgeDays, mode }), receipt: null });
      let data;
      try { data = await ctx.call('admin_gc_notes', { max_age_days: maxAgeDays, confirm: false, delete_only: mode === 'delete' }); } catch { data = undefined; }
      // A newer check, an age edit, a mutation or another view drops this answer.
      if (seq !== scans || mutation || !ctx.isCurrent()) {
        if (seq === scans && !mutation) set({ scan: null });
        return { status: 'stale' };
      }
      if (data === undefined) { set({ scan: Object.freeze({ status: 'failed', maxAgeDays, mode }) }); return { status: 'unknown' }; }
      const total = data?.total_old_notes, token = data?.eligible_set_token;
      // The legacy journal echoes the age; the native proposal binds it inside its token.
      const proof = data?.status === 'ok' && Number.isSafeInteger(total) && total >= 0
        && (data.max_age_days === undefined || data.max_age_days === maxAgeDays)
        && typeof token === 'string' && token.length > 0
        ? Object.freeze({ spaceId: identity.spaceId, view: identity.view, sessionGeneration: identity.sessionGeneration,
          epoch: identity.epoch, maxAgeDays, mode, count: total, token }) : null;
      set({ scan: Object.freeze({ status: data?.status === 'ok' ? 'ok' : 'refused', maxAgeDays, mode, data }), proof });
      return { status: data?.status === 'ok' ? 'ok' : 'refused' };
    },
    consolidate(ctx) {
      const proof = state.mode === 'consolidate' ? proofFor(ctx.identity) : null;
      if (!proof) { set({ proof: null }); return Promise.resolve(blocked('Run a new consolidation check for this exact age first.')); }
      return mutate(ctx, 'consolidate', { max_age_days: proof.maxAgeDays, confirm: true, delete_only: false,
        expected_eligible_set_token: proof.token });
    },
    remove(ctx, confirmation) {
      const proof = state.mode === 'delete' ? proofFor(ctx.identity) : null;
      if (!proof) { set({ proof: null }); return Promise.resolve(blocked('Run a new deletion check for this exact age before deleting.')); }
      if (confirmation !== gcChallenge(proof)) return Promise.resolve(blocked('The typed confirmation does not match.'));
      return mutate(ctx, 'delete', { max_age_days: proof.maxAgeDays, confirm: true, delete_only: true,
        expected_eligible_set_token: proof.token });
    },
  });
}
