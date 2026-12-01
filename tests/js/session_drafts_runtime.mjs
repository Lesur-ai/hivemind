// No equivalent account-scoped storage oracle in space_settings_runtime.mjs:
// that harness proves the rules editor/commit lifecycle, never reauthentication.
import assert from 'node:assert/strict';
import { clearSessionDrafts, holdDraftsForReauthentication, readDraft, reconcileDraftOwner, writeDraft } from '../../frontend/portal/src/shell/sessionDrafts.js';
const values = new Map();
globalThis.sessionStorage = { getItem: key => values.get(key) || null, setItem: (key, value) => values.set(key, value), removeItem: key => values.delete(key) };
const original = Date.now; let now = 100000;
Date.now = () => now;
try {
  for (const kind of ['description', 'rules']) {
    writeDraft('user-A', 'one', kind, 'private draft');
    assert.equal(readDraft('user-A', 'one', kind), 'private draft');
    assert.equal(readDraft('user-A', 'other', kind), null);
    assert.equal(readDraft('user-B', 'one', kind), null);
  }
  now += 31 * 86400000;
  holdDraftsForReauthentication('user-A');
  assert.equal(readDraft('user-A', 'one', 'rules'), 'private draft');
  reconcileDraftOwner('user-B');
  assert.equal(readDraft('user-A', 'one', 'rules'), null);
  writeDraft('user-A', 'one', 'password', 'must never be stored');
  // #2120: Settings no longer edits MID files, so their content is never kept as a draft.
  writeDraft('user-A', 'one', 'memory-file', JSON.stringify({ mode: 'new', filename: 'x.md', content: 'x' }));
  assert.equal(values.size, 0);
  writeDraft('user-A', 'one', 'rules', 'text'); clearSessionDrafts();
  assert.equal(readDraft('user-A', 'one', 'rules'), null);
  // A malformed optional cache must never prevent an authentication wipe.
  values.set('hivemind.portal.space-text-drafts.v1', JSON.stringify({ user: 'user-A', entries: { bad: null } }));
  holdDraftsForReauthentication('user-A');
  assert.equal(readDraft('user-A', 'one', 'rules'), null);
} finally { Date.now = original; }
console.log('Same-user draft scope, retention, explicit logout and malformed cache: PASS');
