// Fresh identity confirmation before destructive and operator actions (#1665, docs/AUTH17_STEP_UP.md).
// Every transport that meets the server's `step_up_required` refusal announces it with one window event.
// Keep the originating document mounted; only operator agent creation supplies an automatic continuation.

export const STEP_UP_EVENT = 'hivemind:step-up-required';
export const STEP_UP_CODE = 'step_up_required';
export const STEP_UP_MESSAGE = 'Confirm your identity to continue. Nothing was changed.';
const PENDING_KEY = 'hivemind.portal.step-up';
const PENDING_MS = 5 * 60 * 1000; // The lifetime of the provider challenge.
const PROVIDER_WINDOW_KEY = 'hivemind.portal.step-up-window';
const channelName = flowId => `hivemind:step-up:${flowId}`;
const AGENT_DESTINATION = '#/identity/agents';
const uuid = value => typeof value === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(value);
let readyAgent = null;
const hasFields = (value, fields) => value && Object.keys(value).length === fields.length
  && fields.every(field => Object.hasOwn(value, field));

export const isStepUpRefusal = (status, body) => status === 403
  && (body?.error === STEP_UP_CODE || body?.code === STEP_UP_CODE);

export function announceStepUp(action, resumeAgent) {
  try { window.dispatchEvent(new CustomEvent(STEP_UP_EVENT, { detail: { action: String(action || ''), resumeAgent } })); }
  catch (_) { /* no window (tests): the refusal message still reaches the caller */ }
}

const cookieValue = name => document.cookie.split(';').map(value => value.trim())
  .find(value => value.startsWith(`${name}=`))?.slice(name.length + 1) || '';

async function post(path, body, csrf, signal = AbortSignal.timeout(15000)) {
  let response;
  try {
    response = await fetch(path, {
      method: 'POST', credentials: 'same-origin', cache: 'no-store', signal,
      headers: { 'Content-Type': 'application/json', 'X-Hivemind-CSRF': csrf }, body: JSON.stringify(body),
    });
  } catch (_) { return { ok: false, status: 0, data: {} }; }
  return { ok: response.ok, status: response.status, data: await response.json().catch(() => ({})) };
}

export async function confirmWithProvider(csrf, signal) {
  // Reserve the window during the click, before awaiting the server. A blocked
  // window must leave the current form intact and must not start a challenge.
  const popup = window.open('about:blank', '_blank', 'popup');
  if (!popup) return 'Allow pop-ups for Hivemind and try again. Your entries are still here.';
  let channel;
  let timer;
  let finish;
  const cancel = () => finish?.(false);
  signal.addEventListener('abort', cancel, { once: true });
  try {
    // The identity provider must not be able to navigate the original Portal.
    popup.opener = null;
    const result = await post('/api/auth17/browser/step-up', {}, csrf,
      AbortSignal.any([signal, AbortSignal.timeout(15000)]));
    if (signal.aborted) return '';
    const { redirect, flow_id: flowId } = result.data;
    if (!result.ok || typeof redirect !== 'string' || !uuid(flowId)) {
      return result.status === 0 ? 'Hivemind could not be reached. Try again.'
        : 'The confirmation could not start. Sign in again if your session ended.';
    }
    channel = new BroadcastChannel(channelName(flowId));
    const expires = Date.now() + PENDING_MS;
    const returned = new Promise(resolve => {
      finish = resolve;
      channel.onmessage = event => resolve(event.data === flowId && Date.now() < expires);
      timer = setTimeout(() => resolve(false), PENDING_MS);
    });
    // This marker carries only the callback correlation ID, never a form or a command.
    popup.sessionStorage.setItem(PROVIDER_WINDOW_KEY, flowId);
    popup.location.replace(redirect);
    if (await returned) return null;
    return 'The provider did not confirm this attempt. Try again to keep working here.';
  } catch (_) {
    return 'The confirmation window could not be opened. Try again with pop-ups allowed.';
  } finally {
    signal.removeEventListener('abort', cancel);
    clearTimeout(timer);
    channel?.close();
    // The browser may have severed the handle while the provider was open.
    try { popup.close(); } catch (_) { /* The provider window can be closed manually. */ }
  }
}

// A provider may isolate its window from the opener. Only the Portal's
// same-origin callback page participates in the flow-specific channel.
export function completeProviderWindow() {
  const flowId = new URLSearchParams(location.search).get('step_up_return');
  if (flowId === null) return false;
  try {
    const expected = sessionStorage.getItem(PROVIDER_WINDOW_KEY);
    if (!uuid(expected)) return false;
    sessionStorage.removeItem(PROVIDER_WINDOW_KEY);
    const channel = new BroadcastChannel(channelName(expected));
    channel.postMessage(flowId);
    channel.close();
    return true;
  } catch (_) { return false; }
}

// Local confirmation: current password, then the authenticator (or a recovery) code.
export const startLocalStepUp = (email, password) => post('/api/auth17/browser/local/start',
  { email, password, operation: 'stepup' }, cookieValue('__Host-hivemind_csrf'));
export const finishLocalStepUp = code => post('/api/auth17/browser/local/finish', { code }, cookieValue('__Host-hivemind_local_csrf'));

// Validate an operator-agent command saved by a Portal version that left the original tab.
function agentCommand(payload) {
  const request = payload?.request;
  if (!hasFields(payload, ['parent_request_id', 'route', 'request']) || payload.route !== 'agents' || !uuid(payload.parent_request_id)
      || !hasFields(request, ['display_name', 'association_kind', 'associated_principal_id', 'delegations'])
      || typeof request.display_name !== 'string' || request.display_name.length > 128
      || !Array.isArray(request.delegations) || request.delegations.length > 1) return null;
  const { display_name, association_kind, associated_principal_id } = request;
  if (!(association_kind === 'none' && associated_principal_id === null
      || association_kind === 'user' && uuid(associated_principal_id))) return null;
  const delegations = [];
  if (request.delegations.length) {
    const grant = request.delegations[0];
    if (!hasFields(grant, ['resource_kind', 'resource_id', 'actions']) || !['space', 'project'].includes(grant.resource_kind)
        || typeof grant.resource_id !== 'string' || !grant.resource_id || grant.resource_id.length > 128
        || !Array.isArray(grant.actions) || grant.actions.length > 3 || grant.actions.some(action => typeof action !== 'string')
        || !['read', 'read,write', 'manage,read,write'].includes([...grant.actions].sort().join(','))) return null;
    delegations.push({ resource_kind: grant.resource_kind, resource_id: grant.resource_id, actions: grant.actions });
  }
  return { parent_request_id: payload.parent_request_id, route: 'agents',
    request: { display_name, association_kind, associated_principal_id, delegations } };
}

const sameSession = (pending, identity) => !!pending.session_id && pending.session_id === identity.session_id
  && pending.user_id === identity.user_id && (pending.tenant_id ?? null) === (identity.tenant_id ?? null);
const currentProof = identity => identity.step_up?.method === 'oidc' && Date.parse(identity.step_up.confirmed_until_utc) > Date.now();
const recent = at => Number.isFinite(at) && Date.now() >= at && Date.now() - at < PENDING_MS;

export const confirmedProviderSession = (before, current) =>
  !!current && sameSession(before, current) && currentProof(current);

// Consume full-page returns already in flight when this Portal build is loaded.
export function takePending(identity) {
  const url = new URL(location.href);
  const flowId = url.searchParams.get('step_up_return');
  if (url.searchParams.has('step_up_return')) {
    url.searchParams.delete('step_up_return');
    history.replaceState(history.state, '', url);
  }
  let value;
  try {
    const stored = sessionStorage.getItem(PENDING_KEY);
    // Consume before interpreting it so reloads and failed parses cannot retry a write.
    sessionStorage.removeItem(PENDING_KEY);
    value = JSON.parse(stored || 'null');
  } catch (_) { return null; }
  if (!value || value.user_id !== identity.user_id || !recent(value.at)) return null;
  const confirmed = uuid(flowId) && flowId === value.flow_id && sameSession(value, identity) && currentProof(identity);
  const destination = typeof value.destination === 'string' && value.destination.startsWith('#/') ? value.destination : '';
  const agent = value.agent && agentCommand(value.agent);
  const resuming = !!agent && confirmed && destination === AGENT_DESTINATION;
  if (resuming) readyAgent = { ...value, agent };
  return { action: typeof value.action === 'string' ? value.action : '', destination, confirmed,
    resuming, agentFailed: !!value.agent && !resuming };
}

export function takeAgentContinuation(identity) {
  const pending = readyAgent;
  readyAgent = null;
  return pending && location.hash === AGENT_DESTINATION && recent(pending.at)
    && sameSession(pending, identity) && currentProof(identity) ? pending.agent : null;
}

export const confirmedUntil = value => {
  const at = Date.parse(value || '');
  return Number.isFinite(at) ? new Date(at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';
};
