import { STEP_UP_MESSAGE, announceStepUp, isStepUpRefusal } from './stepUp.js';

const API = '/api/auth17/browser';
export const spaceAccessLevels = [
  { value: 'read', label: 'Read' },
  { value: 'write', label: 'Read + write' },
  { value: 'manage', label: 'Read + write + manage' },
];
export const spaceAccessActions = role => role === 'manage' ? ['manage', 'read', 'write']
  : role === 'write' ? ['read', 'write'] : ['read'];

export function readAgentSpace(space, agent, limit, signal, offset = 0) {
  return request(`access/agent-space?${new URLSearchParams({ space, agent, limit, ...(offset ? { offset } : {}) })}`, undefined, signal);
}

export function csrf() {
  return document.cookie.split(';').map(value => value.trim())
    .find(value => value.startsWith('__Host-hivemind_csrf='))?.split('=').slice(1).join('=') || '';
}

// #1740 R8: every tab shares the session cookie, so a screen left open on one session could write through the
// session another tab switched to. A screen writes with the CSRF token of the session it read: once the cookie
// has rotated elsewhere, the server refuses that token instead of applying the change in another tenant.
// R9: this tab's own rotation (a confirmed local security step) unbinds it: nothing is written until the screen
// has read the new session again, never by sampling the cookie after a wait another tab could fill.
const UNBOUND = Symbol('unbound');
let sessionCsrf = null;
export function bindSessionCsrf(value) { sessionCsrf = value; }
export function unbindSessionCsrf() { sessionCsrf = UNBOUND; }
export const writeCsrf = () => sessionCsrf === UNBOUND ? '' : sessionCsrf ?? csrf();

export async function request(path, body, signal, onStepUp) {
  if (body !== undefined && sessionCsrf === UNBOUND) {
    const error = new Error('Your session was just renewed. This screen is reading it again; try again in a moment.');
    error.refused = true; error.sessionLost = false;
    throw error;
  }
  const response = await fetch(`${API}/${path}`, {
    credentials: 'same-origin', cache: 'no-store', signal,
    ...(body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Hivemind-CSRF': writeCsrf() }, body: JSON.stringify(body) }),
  });
  if (!response.ok) {
    const messages = { 400: 'Check the fields. This request was refused.', 403: 'Your current session does not authorize this action. Sign in again or contact an operator.',
      503: 'Identity administration is unavailable or requires recovery. Check with an operator before retrying.' };
    const detail = await response.json().catch(() => ({}));
    if (isStepUpRefusal(response.status, detail)) {
      // #1665: the session is fine; the action needs a fresh confirmation first.
      if (onStepUp) onStepUp();
      else announceStepUp(body?.route || body?.operation);
      const error = new Error(STEP_UP_MESSAGE);
      error.refused = true; error.sessionLost = false; error.stepUp = true;
      throw error;
    }
    const code = detail?.error;
    // Core's access-action refusals carry a JSON error code. A bare 403 can come from the edge.
    const edgeRefusal = path === 'access/actions' && response.status === 403
      && (typeof code !== 'string' || !code.trim());
    const contentError = path === 'personal-space/content' && code === 'control_capacity'
      ? 'A personal record exceeds the page capacity. Ask an operator to inspect its size; signing in again will not fix this limit.'
      : path === 'personal-space/content' && response.status === 503 ? 'Personal memory is temporarily unavailable or requires recovery. Try refreshing after the operator resolves it.' : null;
    const error = new Error(edgeRefusal
      ? 'This request may have been blocked before reaching Hivemind. Ask your operator to check the proxy or web application firewall logs.'
      : contentError || messages[response.status] || 'The result could not be confirmed. Check the current state before retrying.');
    error.code = code;
    error.refused = response.status === 400 || response.status === 403;
    error.sessionLost = response.status === 403 && !edgeRefusal;
    error.status = response.status;
    throw error;
  }
  return response.json();
}
