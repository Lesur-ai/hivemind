// Where a person was in the Portal before signing in (#1572). Navigation state only,
// never authority and never a secret: a hash route matched against a strict grammar,
// kept per tab (sessionStorage), used once and discarded after a short window. A
// second tab has its own storage, so concurrent sign-ins cannot swap destinations.
const KEY = 'hivemind.portal.destination';
const MAX_AGE_MS = 10 * 60 * 1000;
const ROUTE = /^#\/[A-Za-z0-9._~%/-]{1,256}$/;

export const isRoute = value => typeof value === 'string' && ROUTE.test(value) && !value.includes('..') && !value.includes('//');

export function rememberDestination(hash, now = Date.now()) {
  try {
    if (isRoute(hash)) sessionStorage.setItem(KEY, JSON.stringify({ hash, at: now }));
    else sessionStorage.removeItem(KEY);
  } catch (_) { /* Storage can be unavailable: the person simply lands on the default view. */ }
}

// Returns the remembered route once, or null. A stale, malformed or foreign value is dropped.
export function takeDestination(now = Date.now()) {
  try {
    const raw = sessionStorage.getItem(KEY);
    sessionStorage.removeItem(KEY);
    if (!raw) return null;
    const { hash, at } = JSON.parse(raw);
    return isRoute(hash) && Number.isFinite(at) && now - at >= 0 && now - at <= MAX_AGE_MS ? hash : null;
  } catch (_) { return null; }
}
