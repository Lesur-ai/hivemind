// SV-RECOVERY (#1519): manual backups and the danger zone of one mounted Space.
// Consumers of the existing guarded services only: no engine, format,
// permission or recovery-protocol change. Presentation floors mirror the
// existing Backups page and legacy Space Detail; the server stays final.

import { localAllows, localCaller } from './local-caller.js';

const HIERARCHY = ['read', 'write', 'manage', 'admin'];
export const TERMINAL = Object.freeze(new Set(['complete', 'failed', 'recovery_required', 'restored', 'legacy', 'unverified']));
export const DOWNLOADABLE = Object.freeze(new Set(['complete', 'legacy']));
export const DELETABLE = Object.freeze(new Set(['complete', 'failed', 'restored', 'legacy']));
export const STATE_LABELS = Object.freeze({
  preparing: 'Preparing', draining: 'Waiting for accepted writes', capturing: 'Capturing all memories',
  verifying: 'Verifying the archive', resuming: 'Resuming writes', complete: 'Verified', failed: 'Failed',
  recovery_required: 'Operator recovery required', unverified: 'Status unverifiable',
  restore_preparing: 'Preparing restore', restoring: 'Restoring', restored: 'Restored', legacy: 'Not verified',
});
const SUCCESS = Object.freeze({
  create: new Set(['accepted', 'created']), restore: new Set(['ok']),
  delete: new Set(['deleted', 'ok']), space: new Set(['deleted', 'ok']),
});
const UNKNOWN = 'No answer was received. The operation may or may not have been applied. Refresh before trying again.';

export function permitted(identity, minimum) {
  const permissions = Array.isArray(identity?.permissions) ? identity.permissions : [];
  const required = HIERARCHY.indexOf(minimum);
  return required >= 0 && permissions.some(candidate => HIERARCHY.indexOf(candidate) >= required);
}
// The browser's operator capability selects only this native action. Its
// current per-space manage grant is checked by space_info and the handler.
// #2915: a local caller follows its profile (local-caller.js).
export const canDeleteSpace = identity => localCaller(identity) ? localAllows(identity, 'space_delete')
  : identity?.auth_mode === 'browser' ? identity.operator_scope === 'deployment_operator' : permitted(identity, 'manage');

// Download floor of the existing Backups page: write tier or a managed session.
export const canDownload = identity => permitted(identity, 'write') || identity?.mode === 'managed' || identity?.auth_mode === 'browser';
// A complete backup needs an admin token, or a deployment operator holding write on this
// space (#2118: the server's own `operator and 'write' in actions` rule, read from the
// space's current actions; the handler re-checks both).
export const canCreateBackup = (identity, personal = false) => personal
  ? identity?.auth_mode === 'browser' && permitted(identity, 'write')
  : permitted(identity, 'admin') || identity?.auth_mode === 'browser'
    && identity?.operator_scope === 'deployment_operator' && permitted(identity, 'write');
/** A historical point restores in place (#2118: from the danger zone); complete archives import into a new space. */
export const restorableInPlace = (row, browser) => row?.state === 'legacy' && (!browser || row.browser_actions?.restore === true);
export const canManageBackup = identity => permitted(identity, 'manage') || identity?.auth_mode === 'browser';

/** Rows of this space only, newest first. Rows without a state are legacy points. */
export function backupRows(data, spaceId) {
  const rows = Array.isArray(data?.backups) ? data.backups : [];
  return rows.filter(row => row && typeof row.backup_id === 'string' && row.backup_id.startsWith(`${spaceId}/`)
      && (row.space_id === undefined || row.space_id === spaceId))
    .map(row => Object.freeze(row.state ? { ...row } : { ...row, state: 'legacy', coverage: 'legacy_unverified' }))
    .sort((a, b) => String(b.timestamp || '').localeCompare(String(a.timestamp || '')));
}
export const completeArchive = row => row?.state !== 'legacy' && /\/full-[0-9a-f]{32}$/.test(String(row?.backup_id));

/**
 * Exact success statuses only. A parsed answer that is not a success is a
 * refusal; a lost or unparseable answer is unknown. Never "not error = ok".
 */
export function classify(kind, result) {
  if (!result || typeof result !== 'object' || result.transport_unconfirmed === true || result.status === 'truncated') {
    return Object.freeze({ outcome: 'unknown', message: UNKNOWN });
  }
  if (SUCCESS[kind]?.has(result.status)) return Object.freeze({ outcome: 'confirmed', result });
  if (kind === 'space' && ((result.status === 'partial' && result.recovery_required === true) || result.status === 'grants_cleaned')) {
    return Object.freeze({ outcome: 'partial', result, message: typeof result.message === 'string' ? result.message : '' });
  }
  const message = typeof result.message === 'string' && result.message.trim() ? result.message
    : typeof result.code === 'string' ? result.code : 'The server refused this operation.';
  return Object.freeze({ outcome: 'refused', result, message });
}

// Bound when the dialog opens; a different identity never receives the request.
export function bindTarget(identity, row = null) {
  return Object.freeze({ spaceId: identity.spaceId, view: identity.view, sessionGeneration: identity.sessionGeneration,
    epoch: identity.epoch, backupId: row ? row.backup_id : null });
}
export function sameTarget(target, identity) {
  return !!target && !!identity && target.spaceId === identity.spaceId && target.view === identity.view
    && target.sessionGeneration === identity.sessionGeneration && target.epoch === identity.epoch;
}
const blocked = message => Object.freeze({ outcome: 'blocked', message });

// Revalidate the bound target and the freshly listed row immediately before sending.
function admit(ctx, input, eligible) {
  const { target, row, confirmation } = input || {};
  if (!sameTarget(target, ctx.identity)) return blocked('This dialog belongs to another space or session. Nothing was sent.');
  if (target.backupId !== null && (typeof target.backupId !== 'string' || !target.backupId.startsWith(`${ctx.identity.spaceId}/`)
      || target.backupId.length <= ctx.identity.spaceId.length + 1)) return blocked('This backup belongs to another space. Nothing was sent.');
  if (target.backupId !== null && (!row || row.backup_id !== target.backupId)) {
    return blocked('This backup is no longer listed. Nothing was sent; refresh the list.');
  }
  if (eligible && !eligible(row)) return blocked('This backup is not in a state that allows this action. Nothing was sent.');
  if (confirmation !== undefined && confirmation !== ctx.identity.spaceId) return blocked('The typed space ID does not match. Nothing was sent.');
  return null;
}

// Destructive requests: the mount-owned action keeps the receipt, whatever
// happened to the Settings component. A tab change aborts the transport but
// not the mount, so a dispatched request's outcome is then unknown.
async function sendKept(ctx, kind, target, receipts, request) {
  const view = await send(ctx, kind, request);
  receipts?.record(target, kind, view.outcome === 'stale' && ctx.isMounted?.()
    ? Object.freeze({ outcome: 'unknown', message: UNKNOWN }) : view);
  return view;
}

async function send(ctx, kind, request) {
  let result;
  try { result = await request(); } catch { return ctx.isCurrent() ? Object.freeze({ outcome: 'unknown', message: UNKNOWN }) : Object.freeze({ outcome: 'stale' }); }
  return ctx.isCurrent() ? classify(kind, result) : Object.freeze({ outcome: 'stale' });
}

export const recoveryActions = ({ transfer, receipts, notify, navigate, session }) => Object.freeze({
  recoveryCreate: { allowed: caller => canCreateBackup(caller) || canCreateBackup(caller, true), run: async (ctx, input) => {
    const refusal = admit(ctx, input);
    if (refusal) return refusal;
    const personal = input.personal === true;
    if (session && !canCreateBackup(session(), personal)) return blocked('This session cannot create this backup.');
    if (personal) {
      const current = await ctx.call('space_info');
      if (current?.kind !== 'personal' || current.status !== 'ok' || !current.session_actions?.includes('write')) {
        return blocked('Personal backup access could not be verified. Refresh the space and try again.');
      }
    }
    const description = typeof input.description === 'string' ? input.description.trim().slice(0, personal ? 500 : 1000) : '';
    return send(ctx, 'create', () => ctx.call('backup_create', { description, complete: !personal }));
  } },
  recoveryRestore: { allowed: canManageBackup, run: (ctx, input) => {
    // Only a historical point restores in place; complete archives import elsewhere.
    const refusal = admit(ctx, input, row => row.state === 'legacy');
    if (refusal) return refusal;
    if (input.confirmation === undefined) return blocked('Type the space ID to confirm. Nothing was sent.');
    return sendKept(ctx, 'restore', input.target, receipts, () => ctx.callResource('backup_restore', 'backup_id', input.row.backup_id, { confirm: true }));
  } },
  recoveryDelete: { allowed: canManageBackup, run: (ctx, input) => {
    const refusal = admit(ctx, input, row => DELETABLE.has(row.state));
    if (refusal) return refusal;
    if (input.confirmation === undefined) return blocked('Type the space ID to confirm. Nothing was sent.');
    return sendKept(ctx, 'delete', input.target, receipts, () => ctx.callResource('backup_delete', 'backup_id', input.row.backup_id, { confirm: true }));
  } },
  recoverySpaceDelete: { allowed: canDeleteSpace, run: async (ctx, input) => {
    const refusal = admit(ctx, input);
    if (refusal) return refusal;
    if (input.confirmation === undefined) return blocked('Type the space ID to confirm. Nothing was sent.');
    const view = await sendKept(ctx, 'space', input.target, receipts, () => ctx.call('space_delete', { confirm: true }));
    // Leave only after a positively confirmed deletion, and only from this mount.
    if (view.outcome === 'confirmed' && ctx.isCurrent()) {
      const r = view.result;
      const known = value => Number.isSafeInteger(value) && value >= 0 ? String(value) : 'unknown';
      notify?.('ok', `Space ${ctx.identity.spaceId} deleted (${known(r.files_deleted)} files, ${known(r.access_grants_removed)} access grants removed).`);
      navigate?.('#/spaces');
    }
    return view;
  } },
  // Read-only transfer through the existing binary funnel; no retry.
  recoveryDownload: { allowed: canDownload, run: async (ctx, input) => {
    const refusal = admit(ctx, input, row => DOWNLOADABLE.has(row.state));
    if (refusal) return refusal;
    let blob;
    try { blob = await transfer(input.row.backup_id); } catch (error) {
      return ctx.isCurrent() ? Object.freeze({ outcome: 'failed', message: `${error?.message || 'Download failed.'} Nothing was saved.` }) : Object.freeze({ outcome: 'stale' });
    }
    if (!ctx.isCurrent()) return Object.freeze({ outcome: 'stale' });
    if (blob?.downloadStarted) return Object.freeze({ outcome:'confirmed', downloadStarted:true });
    if (!(blob instanceof Blob)) return Object.freeze({ outcome: 'failed', message: 'The archive response was not a file. Nothing was saved.' });
    return Object.freeze({ outcome: 'confirmed', blob, filename: `${input.row.backup_id.replace(/[^A-Za-z0-9_-]+/g, '_')}.tar.gz` });
  } },
});

/**
 * Mount-bound receipt of a destructive request whose effect is partial or
 * unknown. A space deletion can remove the space metadata and an access
 * change can refuse it, either of which hides the Settings slot; the receipt
 * is rendered from the alerts slot so it survives refreshes and tab changes.
 * One store per module instance (per mount).
 */
export const RECEIPT_OUTCOMES = Object.freeze(new Set(['partial', 'unknown']));
const RECEIPT_KINDS = new Set(['restore', 'delete', 'space']);
export function createReceiptStore() {
  let receipt = null;
  const listeners = new Set();
  const emit = () => { for (const listener of listeners) listener(); };
  return Object.freeze({
    get: () => receipt,
    record(target, kind, view) {
      if (!RECEIPT_KINDS.has(kind) || !RECEIPT_OUTCOMES.has(view?.outcome) || !target) return false;
      receipt = Object.freeze({ target, kind, view });
      emit();
      return true;
    },
    clear() { if (receipt) { receipt = null; emit(); } },
    subscribe(listener) { listeners.add(listener); return () => listeners.delete(listener); },
  });
}

export const recoveryReaders = Object.freeze({
  recoveryBackups: Object.freeze({ tab: 'settings', read: ctx => ctx.call('backup_list') }),
});
