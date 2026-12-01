import { createCaptureRecovery, definiteRefusal } from './activity-actions.js';
import { blockedCaptures, permitted } from './overview-data.js';

/** Existing tool/action contracts, current caller and exact read receipts.
 * Every effect is a confirmed gesture; unknown outcomes are never replayed. */
export function createOverviewActions({ identity, latest, captureRecovery = createCaptureRecovery() }) {
  const consumed = new Set();
  const live = (context, receipt) => context.isCurrent() && receipt && receipt === latest();
  const write = caller => permitted(caller, 'write');
  const manage = caller => permitted(caller, 'manage');
  const sendPermitted = caller => latest()?.graph?.portal_actions?.long_push === true || write(caller);
  function effect(kind, level, run) {
    return { allowed: caller => level(caller) && (kind !== 'send' || !consumed.has('send')), async run(context, input = {}) {
      const receipt = input.receipt;
      if (!live(context, receipt)) return { status: 'stale' };
      if (!level(identity())) return { status: 'unavailable' };
      return run(context, input, () => live(context, receipt) && level(identity()));
    } };
  }
  return {
    overviewCaptures: effect('captures', manage, async (context, { receipt }, current) => {
      const selected = blockedCaptures(receipt.captures);
      if (!selected.length) return { status: 'unavailable' };
      return captureRecovery.run(context, { inventory: receipt.captures, captures: selected, current,
        permitted: () => manage(identity()) });
    }),
    overviewSend: effect('send', sendPermitted, async (context, { receipt }, current) => {
      if (consumed.has('send')) return { status: 'blocked' };
      const [info, graph] = await Promise.all([context.call('space_info'), context.call('graph_status', { include_graph: false })]);
      if (!current()) return { status: 'stale' };
      if (info?.status !== 'ok' || info.space_id !== context.identity.spaceId || graph?.status !== 'ok'
          || graph.reachable === false || ['unsafe', 'resync_required', 'hivemind_blocked'].includes(info.hive_status_label)) return { status: 'unavailable' };
      consumed.add('send');
      try {
        const result = await context.call('long_push', { include_volatile: false });
        if (result?.transport_unconfirmed || result?.space_id !== undefined && result.space_id !== context.identity.spaceId) return { status: 'unknown' };
        if (definiteRefusal(result)) return { status: 'refused' };
        if (['ok', 'queued'].includes(result?.status)) {
          if (result.errors !== undefined && (!Number.isSafeInteger(result.errors) || result.errors < 0)
              || result.error_details !== undefined && !Array.isArray(result.error_details)) return { status: 'unknown' };
          if (Number.isSafeInteger(result.errors) && result.errors > 0 || Array.isArray(result.error_details) && result.error_details.length) return { status: 'partial', errors: result.errors ?? result.error_details.length };
          return { status: result.status === 'queued' ? 'queued' : 'acknowledged' };
        }
        return { status: 'unknown' };
      } catch { return { status: 'unknown' }; }
    }),
  };
}
