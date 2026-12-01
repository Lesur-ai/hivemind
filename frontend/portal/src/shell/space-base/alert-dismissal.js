// Presentation-only storage. Persist only SHA-256 identities, never source
// messages, names, credentials, content, or raw condition metadata.
const ephemeral = new Map();
const digest = async value => {
  const encoded = JSON.stringify(value);
  if (!globalThis.crypto?.subtle) {
    if (!ephemeral.has(encoded)) ephemeral.set(encoded, [...crypto.getRandomValues(new Uint8Array(32))].map(n => n.toString(16).padStart(2, '0')).join(''));
    if (ephemeral.size > 256) ephemeral.delete(ephemeral.keys().next().value);
    return ephemeral.get(encoded);
  }
  return [...new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(encoded)))]
    .map(n => n.toString(16).padStart(2, '0')).join('');
};
const hash = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
export async function createDismissalStore({ instance, caller, spaceId, storage }) {
  // Display names are not unique (§system_whoami). An absent stable identity
  // deliberately limits dismissal to this mounted presentation.
  const viewer = caller?.user_id || caller?.token_hash;
  const key = globalThis.crypto?.subtle && typeof viewer === 'string' && viewer ? `hivemind.space-alerts.v1.${await digest([instance, caller?.auth_type, viewer, spaceId])}` : null;
  let dismissed = new Set(), persistent = !!key;
  try {
    const raw = key ? storage?.getItem(key) : null;
    if (raw) {
      if (raw.length > 20000) throw new Error('Oversized dismissal state');
      const value = JSON.parse(raw);
      if (!Array.isArray(value) || value.length > 128 || !value.every(hash)) throw new Error('Invalid dismissal state');
      dismissed = new Set(value);
    }
  } catch { persistent = false; }
  function save() {
    if (!persistent) return;
    try { storage?.setItem(key, JSON.stringify([...dismissed].slice(-128))); } catch { persistent = false; }
  }
  return { async identify(alerts) { return Promise.all(alerts.map(async alert => ({ ...alert, id: await digest([alert.kind, alert.occurrence]) }))); },
    hidden: id => dismissed.has(id),
    dismiss(id) { if (hash(id)) { dismissed.add(id); dismissed = new Set([...dismissed].slice(-128)); save(); } },
    restore() { dismissed.clear(); save(); },
    reconcile(ids) { dismissed = new Set([...dismissed].filter(id => ids.includes(id))); save(); },
  };
}
