import { permitted, sameTarget, bindTarget } from './recovery.js';
import { localAllows, localCaller } from './local-caller.js';

export const canManageSettings = identity => permitted(identity, 'manage') && identity?.mode !== 'read_only';
/** Rules editor: the manage floor, or a local caller whose profile admits space_update_rules (#2915, local-caller.js). */
export const canEditRules = identity => localAllows(identity, 'space_update_rules') || canManageSettings(identity);
/** Automatic threshold: the manage floor, or for a local caller its profile (space_auto_consolidation, #2913/#2915). */
export const canManagePolicy = identity => localCaller(identity) ? localAllows(identity, 'space_auto_consolidation') : canManageSettings(identity);
export const canReadAccess = identity => permitted(identity, 'admin') && identity?.mode !== 'read_only';
const text = value => typeof value === 'string' ? value : '';
const accessRefused = r => ['access_denied', 'unauthorized', 'forbidden', 'not_found'].includes(r?.status) || ['access_denied', 'unauthorized', 'forbidden'].includes(r?.reason) || r?.status === 'error' && /^(Access denied to space\b|Authentication required\b)/i.test(r?.message || '');
const unconfirmed = result => !result || result.transport_unconfirmed === true;
export const rulesResult = result => result?.status === 'ok' && typeof result.rules === 'string';

export function accessRows(result, spaceId, now = Date.now()) {
  if (!['ok', 'partial'].includes(result?.status) || !Array.isArray(result.tokens)) return null;
  return result.tokens.filter(token => token && token.revoked !== true && token.name !== 'internal-long'
    && Array.isArray(token.permissions) && token.permissions.every(p => typeof p === 'string')
    && (token.permissions.includes('admin') || Array.isArray(token.space_ids) && token.space_ids.includes(spaceId))
    && (!token.expires_at || Number.isFinite(Date.parse(token.expires_at)) && Date.parse(token.expires_at) > now))
    .map(token => ({ name: text(token.name) || 'Unnamed client', permissions: token.permissions,
      expiresAt: text(token.expires_at), allSpaces: token.permissions.includes('admin') }));
}

// Independent sections keep a failed Vault read from borrowing documentary data. Used by the
// contextual Memory Vault and Documents views; Space Settings no longer reads an ontology (#2121).
export function ontologyReader(scope) {
  return { tab: 'settings', read: async ctx => {
    const r = await ctx.call('ontology_get', { scope });
    if (!['ok', 'partial'].includes(r?.status)) return r;
    if (r.scope !== undefined && r.scope !== scope || typeof r.content !== 'string') return { status: 'unauthorized' };
    return { status: r.status, scope, name: text(r.name), content: r.content, kind: text(r.kind), state: text(r.state), frozen: r.frozen,
      usage: ['empty', 'used'].includes(r.usage) ? r.usage : 'unknown', canChange: r.can_change === true,
      selectionEtag: /^[a-f0-9]{64}$/.test(r.selection_etag) ? r.selection_etag : '',
      selectionOrigin: ['saved', 'restored'].includes(r.selection_origin) ? r.selection_origin : 'unknown',
      warnings: Array.isArray(r.warnings) ? r.warnings.filter(value => typeof value === 'string') : [] };
  } };
}

export function ontologyActions(session) {
  const allowed = () => canManageSettings(session());
  return {
    ontologyModels: { allowed, run: async ctx => {
      const result = await ctx.call('ontology_list');
      return result?.status === 'ok' && Array.isArray(result.ontologies)
        ? { status: 'ok', models: result.ontologies.filter(model => typeof model?.name === 'string') }
        : { status: 'error', message: 'The model library could not be loaded.' };
    } },
    ontologyModel: { allowed, run: (ctx, { name }) => ctx.call('ontology_get', { name }) },
    chooseOntology: { allowed, run: async (ctx, { scope, ontology, expectedSelection }) => {
      if (!['document', 'mid_archive'].includes(scope) || typeof ontology !== 'string'
          || !/^[a-f0-9]{64}$/.test(expectedSelection)) return { status: 'error', message: 'Refresh the ontology before changing it.' };
      const result = await ctx.call('long_ontology_set', { scope, ontology, expected_selection: expectedSelection });
      if (result?.status === 'ok' && result.scope === scope && result.space_id === ctx.identity.spaceId) return { status: 'ok' };
      const message = { ontology_in_use: 'This corpus now contains content. Its ontology is read-only.',
        ontology_busy: 'An ingestion is in progress. Wait for it to finish, then refresh.',
        ontology_selection_changed: 'The ontology changed while this dialog was open. Refresh before choosing again.',
        ontology_usage_unavailable: 'The corpus could not be verified. Refresh before choosing again.' }[result?.code];
      return { status: 'error', message: message || 'The change could not be confirmed. Refresh before trying again.' };
    } },
  };
}

export function settingsReaders(session, readTokens) {
  return {
    settingsRules: { tab: 'settings', read: async ctx => {
      const r = await ctx.call('space_rules');
      if (r?.status === 'not_found') return { status: 'empty', rules: null };
      if (accessRefused(r)) return { status: 'unauthorized' };
      return rulesResult(r) ? { status: 'ok', rules: r.rules } : { status: r?.status === 'ok' ? 'error' : r?.status, reason: r?.reason };
    } },
    settingsAccess: { tab: 'settings', read: async ctx => {
      if (!canReadAccess(session())) return { status: 'ok', permitted: false };
      const result = await readTokens(ctx.signal);
      if (!ctx.isCurrent() || !canReadAccess(session())) return { status: 'unauthorized' };
      const rows = accessRows(result, ctx.identity.spaceId);
      return rows ? { status: result.status, permitted: true, rows } : { status: accessRefused(result) ? 'unauthorized' : 'error', reason: result?.reason };
    } },
  };
}

/** One draft per mounted composition; never persisted in a browser store. */
export function createRulesStore() {
  let state = null;
  const listeners = new Set();
  const emit = patch => { state = state ? { ...state, ...patch } : patch; listeners.forEach(fn => fn()); };
  const store = {
    get: () => state, subscribe: fn => { listeners.add(fn); return () => listeners.delete(fn); },
    open(base, identity) { if (!state?.saving) emit({ base, draft: base, target: bindTarget(identity), mode: 'edit', backup: true, backupId: '', saving: false, notice: '', error: '' }); },
    close() { if (!state?.saving) { state = null; listeners.forEach(fn => fn()); } },
    change(patch) { if (state && !state.saving) emit(patch); },
    async save(ctx, session) {
      if (!state || state.saving || !canEditRules(session()) || !sameTarget(state.target, ctx.identity) || !ctx.isCurrent()) return { status: 'unavailable' };
      if (state.mode === 'edit') { emit({ mode: 'changes' }); return { status: 'review' }; }
      const editor = state, draft = editor.draft;
      const live = () => state?.target === editor.target && ctx.isCurrent() && canEditRules(session());
      const receipt = () => state.backupId ? `Backup ${state.backupId} was created. ` : '';
      const fail = error => { if (state?.target === editor.target) emit({ error: receipt() + error }); return { status: 'error' }; };
      if (!draft.trim() || draft.length > 50000 || draft === editor.base) return fail(!draft.trim() ? 'Rules cannot be empty.' : draft.length > 50000 ? 'Rules exceed the 50,000-character limit.' : 'No changes to save.');
      emit({ saving: true, notice: '', error: '' });
      const read = async () => {
        let current;
        try { current = await ctx.call('space_rules'); } catch { current = null; }
        if (!live()) return false;
        if (!rulesResult(current)) { fail('Could not re-read the current rules. The rules were not saved.'); return false; }
        if (current.rules !== state.base) {
          emit({ base: current.rules, mode: 'changes', notice: receipt() + 'The stored rules changed. Review the updated changes, then save again.' });
          return false;
        }
        return true;
      };
      try {
        if (!await read()) return { status: 'review' };
        if (editor.backup) {
          let backup;
          try { backup = await ctx.call('backup_create', { description: 'Before rules update' }); } catch { backup = null; }
          if (!live()) return fail('The backup outcome is unknown. Check Backups before saving again. The rules were not saved.');
          if (unconfirmed(backup)) return fail('Backup not confirmed. A backup may exist in Backups. The rules were not saved.');
          if (backup.status !== 'created' || typeof backup.backup_id !== 'string' || !backup.backup_id.startsWith(`${ctx.identity.spaceId}/`)) return fail('Backup failed or is not complete. The rules were not saved.');
          emit({ backupId: backup.backup_id });
          if (!await read()) return { status: 'review' };
        }
        if (!live()) return fail('The session or route changed. The rules were not saved.');
        let result;
        try { result = await ctx.call('space_update_rules', { rules: draft }); } catch { result = null; }
        if (!live()) return fail('Save outcome unknown. Check the stored rules before trying again.');
        if (!unconfirmed(result) && result.status === 'ok') {
          emit({ base: draft, notice: receipt() + 'Rules updated.', error: '', saved: true });
          return { status: 'ok' };
        }
        let stored;
        try { stored = await ctx.call('space_rules'); } catch { stored = null; }
        if (!live() || !rulesResult(stored)) return fail('Save outcome unknown. The save was not confirmed and the stored rules could not be re-read.');
        if (stored.rules === draft) {
          emit({ base: draft, notice: receipt() + 'The save was not confirmed, but the stored rules now match your draft. Nothing more to save.' });
        } else if (stored.rules === state.base) return fail('The rules were not saved. The stored rules are unchanged.');
        else {
          emit({ base: stored.rules, mode: 'changes' });
          return fail('The stored rules changed, but not to your draft. Review the updated changes.');
        }
        return { status: 'reconciled' };
      } finally { if (state?.target === editor.target) emit({ saving: false }); }
    },
  };
  return Object.freeze(store);
}

// #1874: historical per-space administration routes focus one Settings section. The ontology
// routes open their contextual views instead (#2121).
export const SETTINGS_SECTIONS = Object.freeze(['access', 'backups', 'maintenance']);

/** One pending focus request, bound to the space it was made for; consumed once. */
export function createSectionFocus() {
  let request = null, seq = 0;
  const listeners = new Set();
  const emit = () => listeners.forEach(listener => listener());
  return Object.freeze({
    get: () => request,
    subscribe(listener) { listeners.add(listener); return () => listeners.delete(listener); },
    request(section, spaceId) {
      request = SETTINGS_SECTIONS.includes(section) ? Object.freeze({ section, spaceId, seq: ++seq }) : null;
      emit();
    },
    done(handled) { if (request && request === handled) { request = null; emit(); } },
  });
}
