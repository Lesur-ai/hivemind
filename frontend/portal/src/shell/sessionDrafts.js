// Explicit opt-in for non-secret space text only. One bounded, tab-scoped
// record; never passwords, TOTP/setup/recovery data, files or pending mutations.
const KEY = 'hivemind.portal.space-text-drafts.v1';
const MAX_AGE = 60 * 60 * 1000;
function record(user) {
  try {
    const raw = sessionStorage.getItem(KEY);
    if (!raw || raw.length > 2200000) return { user, entries: {} };
    const data = JSON.parse(raw);
    if (data.user === user && data.entries && typeof data.entries === 'object' && !Array.isArray(data.entries)
        && Object.keys(data.entries).length <= 8 && Object.values(data.entries).every(entry => entry
          && typeof entry.text === 'string' && entry.text.length <= 1100000 && Number.isFinite(entry.at))) return data;
  } catch { /* Private browsing may disable storage. */ }
  return { user, entries: {} };
}
export function clearSessionDrafts() { try { sessionStorage.removeItem(KEY); } catch { /* optional */ } }
export function reconcileDraftOwner(user) {
  if (!user) { clearSessionDrafts(); return; }
  try {
    const held = JSON.parse(sessionStorage.getItem(KEY) || 'null');
    if (held && held.user !== user) clearSessionDrafts();
  } catch { clearSessionDrafts(); }
}
export function readDraft(user, space, kind) {
  if (!user) return null;
  const entry = record(user).entries[JSON.stringify([space, kind])];
  if (!entry || typeof entry.text !== 'string' || entry.text.length > 1100000
      || !Number.isFinite(entry.at) || Date.now() < entry.at || Date.now() - entry.at > MAX_AGE) return null;
  return entry.text;
}
export function writeDraft(user, space, kind, text) {
  if (!user || !['description', 'rules'].includes(kind)) return;
  const data = record(user), key = JSON.stringify([space, kind]);
  delete data.entries[key];
  if (typeof text === 'string' && text.length <= 1100000) data.entries[key] = { at: Date.now(), text };
  data.entries = Object.fromEntries(Object.entries(data.entries).slice(-8));
  while (JSON.stringify(data).length > 2200000) delete data.entries[Object.keys(data.entries)[0]];
  try { sessionStorage.setItem(KEY, JSON.stringify(data)); } catch { /* optional */ }
}

// Keep the existing text through a bounded authentication round trip even if
// an idle tab has outlived the normal draft age. This never renews a session.
export function holdDraftsForReauthentication(user) {
  if (!user) return;
  const data = record(user);
  for (const entry of Object.values(data.entries)) entry.at = Date.now();
  try { sessionStorage.setItem(KEY, JSON.stringify(data)); } catch { /* optional */ }
}
