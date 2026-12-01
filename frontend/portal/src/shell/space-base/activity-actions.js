import { activeStatus, laneOperations, validPending } from './activity-data.js';
import { archiveIndexHold } from './long/status-model.js';
import { localAllows, localCaller } from './local-caller.js';

export const activityPermission = (caller, level, tool) => localCaller(caller)
  ? localAllows(caller, tool)
  : Array.isArray(caller?.permissions) && caller.permissions.some(value => (level === 'manage' ? ['manage', 'admin'] : ['write', 'manage', 'admin']).includes(value));
const permission = activityPermission;

// The transport marks unreadable replies as unconfirmed. Generic internal
// errors can follow partial work; only explicit refusal shapes prove denial.
export const definiteRefusal = result => !result?.transport_unconfirmed && (
  ['read_only', 'access_denied', 'unauthorized', 'forbidden', 'not_found'].includes(result?.status)
  || ['access_denied', 'auth17_ticket_denied'].includes(result?.code)
  || result?.outcome === 'refused'
  || result?.status === 'error' && typeof result.message === 'string'
    && /^(Access denied to space\b|Authentication required\b)/i.test(result.message));

export function canAct(caller, row, kind, portalActions) {
  if (kind === 'captureRetry') return row?.family === 'capture' && ['primary', 'archive'].includes(row.scope)
    && !!(row.raw.error || row.raw.blocked || archiveIndexHold(row.raw.hold))
    && row.raw.pending_file_count > 0 && permission(caller, 'manage', 'mid_archive_retry');
  if (!row || row.scope !== 'primary') return false;
  if (kind === 'cancel') return row.family === 'indexing' && row.active
    && (portalActions?.long_ingest_cancel === true || permission(caller, 'write', 'long_ingest_cancel'));
  return row.family === 'consolidation' && row.status === 'failed'
    && typeof row.raw.agent === 'string' && permission(caller, 'write', 'mid_consolidate')
    && (row.raw.agent !== '' && row.raw.agent === caller.client_name || permission(caller, 'manage', 'mid_consolidate'));
}

/** All effects require an explicit gesture, an exact current receipt and live
 * job revalidation. No mutation is retried, including after unknown outcomes. */
export function createActivityActions({ identity, latest, captureRecovery = createCaptureRecovery() }) {
  const consumed = new Set();
  function action(kind) {
    return { allowed: caller => kind === 'cancel' && latest()?.graphObservation?.portal_actions?.long_ingest_cancel === true
      || permission(caller, 'write', kind === 'cancel' ? 'long_ingest_cancel' : 'mid_consolidate'), async run(context, input = {}) {
      const { row, receipt } = input;
      if (!context.isCurrent() || receipt !== latest() || !receipt?.rows.includes(row)) return { status: 'stale' };
      const key = `${kind}:${row.key}`;
      if (consumed.has(key)) return { status: 'blocked' };
      if (!canAct(identity(), row, kind, receipt.graphObservation?.portal_actions)) return { status: 'unavailable' };
      let fresh;
      try {
        if (kind === 'cancel') {
          const job = await context.call('long_ingest_status', { job_id: row.id });
          if (job?.job_id !== row.id || !activeStatus(job.status)) return { status: 'changed' };
          fresh = row;
        } else {
          const info = await context.call('space_info');
          if (info?.status !== 'ok' || info.space_id !== context.identity.spaceId) return { status: 'unavailable' };
          fresh = laneOperations(info.consolidation_queue, context.identity.spaceId).find(item => item.key === row.key);
          if (!fresh || fresh.status !== 'failed' || fresh.raw.agent !== row.raw.agent) return { status: 'changed' };
        }
      } catch { return { status: context.isCurrent() ? 'unavailable' : 'stale' }; }
      if (!context.isCurrent() || receipt !== latest()) return { status: 'stale' };
      if (!canAct(identity(), fresh, kind, receipt.graphObservation?.portal_actions)) return { status: 'unavailable' };
      // Consume before dispatch. Even a dropped response cannot cause replay.
      consumed.add(key);
      try {
        const result = await context.call(kind === 'cancel' ? 'long_ingest_cancel' : 'bank_consolidate',
          kind === 'cancel' ? { job_id: row.id } : { agent: fresh.raw.agent });
        if (!context.isCurrent()) return { status: 'stale' };
        const message = kind === 'cancel' && typeof result?.message === 'string' ? { message: result.message } : {};
        if (definiteRefusal(result)) return { status: 'refused', ...message };
        if (kind === 'cancel' && result?.job_id === row.id && ['cancelled', 'cancelling'].includes(result.status)) return result;
        if (kind === 'retry' && typeof result?.job_id === 'string' && result.space_id === context.identity.spaceId
            && ['queued', 'running'].includes(result.status)) return result;
        return { status: 'unknown', ...message };
      } catch { return { status: context.isCurrent() ? 'unknown' : 'stale' }; }
    } };
  }
  return { cancel: action('cancel'), retry: action('retry'), captureRetry: {
    allowed: caller => permission(caller, 'manage', 'mid_archive_retry'), async run(context, input = {}) {
      const { row, receipt } = input;
      const current = () => context.isCurrent() && receipt === latest() && receipt?.rows.includes(row);
      if (!current()) return { status: 'stale' };
      if (!canAct(identity(), row, 'captureRetry')) return { status: 'unavailable' };
      const result = await captureRecovery.run(context, { inventory: receipt.pending, captures: [row.raw], current,
        permitted: () => canAct(identity(), row, 'captureRetry') });
      if (!current()) return { status: 'stale' };
      const outcome = result.outcomes?.[0];
      return outcome ? { status: outcome.outcome === 'not_resent' ? 'blocked' : outcome.outcome, ...(outcome.reason ? { reason: outcome.reason } : {}) } : result;
    },
  } };
}


const captureEvidence = value => JSON.stringify((function canonical(item) {
  if (Array.isArray(item)) return item.map(canonical);
  if (item && typeof item === 'object') return Object.fromEntries(Object.keys(item).sort().map(key => [key, canonical(item[key])]));
  return item;
})(value));

/** One existing recovery engine for a single capture or the alert's bounded
 * bulk gesture. The ledger lives only in the current Space/session mount. */
export function createCaptureRecovery() {
  const consumed = new Set(), uncertain = new Set();
  return { async run(context, { inventory, captures, current, permitted }) {
    if (!current()) return { status: 'stale' };
    if (!permitted() || !validPending(inventory, inventory?.offset, context.identity.spaceId)
        || inventory.automation?.archive_enabled !== true || !captures?.length) return { status: 'unavailable' };
    const evidence = capture => `${capture.preimage_id}:${captureEvidence(capture)}`;
    if (!captures.every(capture => inventory.captures.some(item => evidence(item) === evidence(capture)))) return { status: 'changed' };
    // A known admitted or ambiguous attempt is contained before another read.
    if (captures.every(capture => consumed.has(evidence(capture)) || uncertain.has(capture.preimage_id))) {
      return { status: 'partial', outcomes: captures.map(capture => ({ id: capture.preimage_id, outcome: 'not_resent' })) };
    }
    let fresh;
    try { fresh = await context.call('long_pending_list', { limit: 25, offset: inventory.offset }); }
    catch { return { status: current() ? 'unavailable' : 'stale' }; }
    if (!current()) return { status: 'stale' };
    if (!permitted() || !validPending(fresh, inventory.offset, context.identity.spaceId) || fresh.automation?.archive_enabled !== true) return { status: 'unavailable' };
    const outcomes = [];
    for (const [index, capture] of captures.entries()) {
      if (!current() || !permitted()) {
        outcomes.push(...captures.slice(index).map(item => ({ id: item.preimage_id, outcome: 'not_resent' })));
        break;
      }
      const key = evidence(capture), match = fresh.captures.find(item => evidence(item) === key);
      if (archiveIndexHold(match?.hold)) {
        outcomes.push({ id: capture.preimage_id, outcome: 'refused', reason: 'archive_reindex_required' }); continue;
      }
      if (!match || consumed.has(key) || uncertain.has(capture.preimage_id)) {
        outcomes.push({ id: capture.preimage_id, outcome: match ? 'not_resent' : 'changed' }); continue;
      }
      consumed.add(key); // Before dispatch, including a lost or stale response.
      let reply;
      try { reply = await context.call('mid_archive_retry', { preimage_id: capture.preimage_id }); } catch { reply = null; }
      const accepted = !reply?.transport_unconfirmed && reply?.status === 'ok' && ['accepted', 'pending', 'already_running'].includes(reply.outcome)
        && reply.resumed === (reply.outcome === 'accepted');
      const refused = definiteRefusal(reply) && reply?.resumed !== true
        && (reply?.outcome !== 'refused' || reply?.status === 'error' && reply?.resumed === false);
      if (refused) consumed.delete(key); // Known denial permits a later explicit gesture.
      if (!accepted && !refused) uncertain.add(capture.preimage_id);
      outcomes.push({ id: capture.preimage_id, outcome: accepted ? reply.outcome : refused ? 'refused' : 'unknown', ...(refused && reply.failure_reason ? { reason: reply.failure_reason } : {}) });
      // Record the response of an admitted call, then contain unsent work.
    }
    return { status: outcomes.every(item => ['accepted', 'pending', 'already_running'].includes(item.outcome)) ? 'acknowledged' : 'partial', outcomes };
  } };
}
