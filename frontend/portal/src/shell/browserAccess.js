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

// #3290: a refusal is worded from its error code first, on every path; the status is only the fallback. A
// capacity limit therefore never reads as an outage or a recovery, whichever screen made the request.
const CODE_MESSAGES = { __proto__: null,
  control_capacity: 'This view holds more than the Portal can display at once. Nothing is broken and no recovery is needed; ask an operator to reduce what it lists.' };
const PATH_CODE_MESSAGES = { __proto__: null, 'personal-space/content': { __proto__: null,
  control_capacity: 'A personal record exceeds the page capacity. Ask an operator to inspect its size; signing in again will not fix this limit.' } };
const PATH_STATUS_MESSAGES = { __proto__: null, 'personal-space/content': { __proto__: null,
  503: 'Personal memory is temporarily unavailable or requires recovery. Try refreshing after the operator resolves it.' } };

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
  // #3290: Core's response ceiling replaces an oversized JSON body by `{"_truncated": true}` and keeps the status.
  // That is a capacity refusal, never data: a screen must not read it as an empty result.
  const cut = response.headers?.get?.('x-response-truncated') === 'true';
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
    const code = cut || detail?._truncated === true ? 'control_capacity' : detail?.error;
    // Core's access-action refusals carry a JSON error code. A bare 403 can come from the edge.
    const edgeRefusal = path === 'access/actions' && response.status === 403
      && (typeof code !== 'string' || !code.trim());
    // #3124: a 429 is a rate limit (the edge's, or Core's before any write): the request was not run. A write is
    // therefore refused, never unconfirmed. A read stays an unavailable read: there, a refusal means "this session
    // may not read it".
    const rateLimited = response.status === 429;
    const wait = response.headers?.get?.('retry-after')?.trim();
    const route = path.split('?')[0];
    const error = new Error(edgeRefusal
      ? 'This request may have been blocked before reaching Hivemind. Ask your operator to check the proxy or web application firewall logs.'
      : rateLimited ? `Too many requests were sent in a short time, so this request was not run. ${/^\d{1,5}$/.test(wait || '')
        ? `Try again in ${Number(wait) || 1} second${Number(wait) > 1 ? 's' : ''}.` : 'Wait a moment, then try again.'}`
      : PATH_CODE_MESSAGES[route]?.[code] || CODE_MESSAGES[code] || PATH_STATUS_MESSAGES[route]?.[response.status]
        || messages[response.status] || 'The result could not be confirmed. Check the current state before retrying.');
    error.code = code;
    error.refused = response.status === 400 || response.status === 403 || (rateLimited && body !== undefined);
    error.rateLimited = rateLimited;
    error.sessionLost = response.status === 403 && !edgeRefusal;
    error.status = response.status;
    throw error;
  }
  const result = await response.json();
  if (cut || result?._truncated === true) {
    const error = new Error(CODE_MESSAGES.control_capacity);
    error.code = 'control_capacity'; error.refused = false; error.sessionLost = false; error.status = response.status;
    throw error;
  }
  return result;
}
