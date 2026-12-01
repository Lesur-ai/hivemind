import { flushSync } from 'react-dom';
import { createDashboardLauncher } from './dashboard-launcher.js';
import { host, legacy, readOnlyViews, refreshLoop, router } from './legacy.js';
import { clockTime, healthPills, healthVersion } from './health.js';
import { createSpaceIntegration } from './space-base/integration.js';
import { liveSpaceComposition } from './space-base/live-data.js';
import { publicSettingsSection, publicSpaceComposition, publicSpaceHash, publicSpaceParams, publicSpaceRoute } from './space-base/public-route.js';
import { clearSessionDrafts, reconcileDraftOwner, holdDraftsForReauthentication } from './sessionDrafts.js';
import { takeDestination } from './portalDestination.js';
import { clearQuestionHistory, historyOwner } from './space-base/graph/questions.js';

// Session owner of the React document (#1196). It mirrors the old shell
// (admin-app.js) edge for edge on the same authority: the host's session
// generation, cookie-mutation lock, identity and caches, and the admin-api.js
// transport. React renders this store; it never owns a second session.

const HEALTH_TIMEOUT_MS = 10000;
const BROWSER_API = '/api/auth17/browser';
// The browser-session probe answers from memory (403 at once without a cookie); a
// stalled server must not hold the sign-in screen back.
const BROWSER_PROBE_TIMEOUT_MS = 8000;
// A revocation that does not answer is reported as unconfirmed; it must never hold the sign-out lock.
const BROWSER_LOGOUT_TIMEOUT_MS = 10000;
let expiryTimer = null;
// §5.0 sentinel statuses callTool() can return instead of a tool payload.
const SENTINELS = new Set(['read_only', 'rate_limited', 'truncated']);
const THEME_KEY = 'hivemind.portal.theme';

const NAV_PRIMARY = [
  { name: 'dashboard', label: 'Home', href: '#/dashboard' },
  { name: 'spaces', label: 'Spaces', href: '#/spaces' },
  { name: 'consolidation', label: 'Consolidation', href: '#/consolidation' },
  { name: 'audit', label: 'Audit', href: '#/audit' },
];
const NAV_MESH = { name: 'mesh', label: 'Mesh', href: '#/mesh' };
const NAV_ANALYTICS = { name: 'analytics', label: 'Analytics', href: '#/analytics' };
// Routed shell screens (#1682). Account is the signed-in person's own screen; Identity & Groups
// is the operator's (users, agents, groups, identity providers), Tenants is the operator's own item
// (#2189) and so is Memory Operations, where the operator also manages projects (#2195). Legacy token
// administration is removed (#1740). What each shows is decided by current rights.
const NAV_ACCOUNT = { name: 'account', label: 'Account', href: '#/account' };
const NAV_IDENTITY = { name: 'identity', label: 'Identity & Groups', href: '#/identity' };
const NAV_TENANTS = { name: 'tenants', label: 'Tenants', href: '#/operator/tenants' };
// #2195: the tenant's spaces with their operations, direct access and operational settings, never their content.
const NAV_MEMORY = { name: 'memory-operations', label: 'Memory Operations', href: '#/operator/memory' };
// #2118: Operations and Backups belong to a space (its Activity tab and Settings › Backups);
// the Operator tools keep the deployment-wide destinations only.
const NAV_OPERATOR = [
  { name: 'configuration', label: 'Configuration', href: '#/operator/configuration' },
  { name: 'maintenance', label: 'Maintenance', href: '#/operator/maintenance' },
];

function initialTheme() {
  try {
    const stored = localStorage.getItem(THEME_KEY);
    if (stored === 'light' || stored === 'dark') return stored;
  } catch (_) { /* storage unavailable: fall back to the system preference */ }
  return typeof matchMedia === 'function' && matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
}

const listeners = new Set();
let state = {
  sessionKey: 0,
  // The sign-in card reads the session again when this changes: when a session that existed ends
  // (sign-out, expiry, a refused request) and once more when a sign-out has been answered, since a
  // read made while the revocation is in flight would still see the old session. Never at startup,
  // where there is nothing to re-read.
  humanEpoch: 0,
  login: { visible: !legacy.deploymentIsLocal(), error: '', pending: false, label: 'Sign in' },
  // null: no identity rendered (before the first boot and after a wipe).
  identity: null,
  sidebarReady: false,
  meshVisible: false,
  route: { view: null, params: {} },
  health: { pills: null, checkedAt: '', checking: false },
  version: '',
  refresh: { busy: false, eligible: false, enabled: false, intervalSeconds: 15, freshness: '', disabled: true },
  theme: initialTheme(),
  // Space frame state published by Space Detail (#1197); shown only while the
  // current route is that space.
  spaceFrame: null, meshJoin: null, meshWorkspace: null, dashboardView: null, launcherView: null, routeFailure: null,
  // Spaces list and Space Detail regions published by their controllers (#1197 recovery).
  spacesView: null,
  spaceBase: null, breadcrumb: null,
  // Account, Identity & Groups and Tenants (#1682, #2189): the container the native client renders into.
  identityView: null,
  // Audit model published by its controller (#1482); dropped on navigation and session end.
  auditView: null,
  // Consolidation screen published by the Consolidation view (#1198).
  consolidationPage: null, configurationView: null, backupsView: null, maintenanceView: null,
};

function emit(patch, sync = false) {
  state = { ...state, ...patch };
  if (sync) flushSync(() => listeners.forEach(listener => listener()));
  else listeners.forEach(listener => listener());
}

export const store = {
  subscribe(listener) { listeners.add(listener); return () => listeners.delete(listener); },
  get: () => state,
};

// ─────────── theme ───────────

function applyTheme(theme) {
  document.documentElement.dataset.hmTheme = theme;
}
applyTheme(state.theme);

export function setTheme(theme) {
  if (theme !== 'light' && theme !== 'dark') return;
  applyTheme(theme);
  try { localStorage.setItem(THEME_KEY, theme); } catch (_) { /* per-viewer convenience only */ }
  emit({ theme });
}

// ─────────── navigation ───────────

function isAdmin(identity = host.session.identity()) {
  return !!(identity && identity.client_name && Array.isArray(identity.permissions)
    && identity.permissions.includes('admin'));
}

function canOperateMesh(identity = host.session.identity()) {
  return isAdmin(identity) || (identity?.auth_mode === 'browser' && identity.operator_scope === 'deployment_operator');
}

export function readOnly() {
  return legacy.portalSessionIsReadOnly();
}

// The one Google/OIDC browser session (#1592/#1593). Its Portal API tier is read:
// everything else a person may do is decided per request by the native owners.
export const isBrowserSession = identity => identity?.auth_mode === 'browser';

// The deployment-operator capability (#1618, #2118): a signed-in browser session's
// `operator_scope`, a token's `admin` permission. Manage, write or read on a space and
// a declared local caller are not operators. The legacy host owns the predicate.
const isOperator = identity => typeof legacy.identityIsOperator === 'function' && legacy.identityIsOperator(identity);

// Same visibility rules as buildSidebar(): until the identity settles only the
// entries every session keeps are listed, so no session shows operator
// navigation, even transiently (§17.8). Once settled, the Operator tools are
// listed for an operator session only (#2118); every other session has none.
export function navigation(current = state) {
  const settled = current.sidebarReady && !!(current.identity?.client_name || current.identity?.caller_kind === 'local_declared');
  if (!settled) return { primary: NAV_PRIMARY.filter(item => ['dashboard', 'spaces'].includes(item.name)), operator: [] };
  if (current.identity?.caller_kind === 'local_declared') return {
    primary: [...NAV_PRIMARY.filter(item => ['dashboard', 'spaces', 'consolidation'].includes(item.name)), NAV_ANALYTICS],
    operator: [],
  };
  const restricted = readOnly();
  // A signed-in operator session also lists the operator screens its capability opens (#1618).
  // Presentation only: each call is decided by the server on the current deployment grant.
  const browserOperator = isBrowserSession(current.identity) && current.identity.operator_scope === 'deployment_operator';
  const operatorScreens = browserOperator ? new Set(['audit', 'configuration']) : new Set();
  return {
    primary: restricted
      ? [...NAV_PRIMARY.filter(item => readOnlyViews.has(item.name) || operatorScreens.has(item.name)), ...(current.meshVisible && canOperateMesh(current.identity) ? [NAV_MESH] : []), NAV_ANALYTICS, ...(isBrowserSession(current.identity) ? [NAV_ACCOUNT] : [])]
      : [...NAV_PRIMARY, ...(current.meshVisible ? [NAV_MESH] : []), NAV_ANALYTICS],
    // The access entries sit with the operator tools, for a signed-in operator only (#1740, #2189, #2195).
    operator: !isOperator(current.identity) ? []
      : [...NAV_OPERATOR.filter(item => !restricted || operatorScreens.has(item.name)), ...(browserOperator ? [NAV_IDENTITY, NAV_TENANTS, NAV_MEMORY] : [])],
  };
}

export function activeNav(route = state.route) {
  const view = route.view;
  return view === 'space-detail' ? 'spaces'
    : (view === 'mesh-detail' || view === 'mesh-join') ? 'mesh'
      : view === 'operator' ? 'maintenance'
        : view;
}

function syncRoute() {
  const current = router.current();
  emit({ route: { view: current.view, params: { ...current.params } } });
  renderRefresh();
}

// #1740 R4-1: a pending tenant switch holds the route and the session reconciliation. Back and Forward
// have already moved the URL: the route is not dispatched (the open screen stays mounted) and its URL comes
// back. R5: a reconciliation may read the old session as revoked before the switch reply arrives and open
// sign-in; it waits, and runs once when the hold is released (a refusal; any other outcome reloads).
// R6: a reconciliation already reading when the switch starts applies nothing; an activity renewal already
// in flight may still set the old cookie, so the switch request waits for it (`sessionRequestsSettled`).
let switchHold = null;
let reconcileHeld = false;
export function holdSessionSwitch(onHeld) {
  switchHold = onHeld;
  return () => {
    if (switchHold !== onHeld) return;
    switchHold = null;
    if (reconcileHeld) { reconcileHeld = false; reconcileOnVisible(); }
  };
}

function dispatchRoute(event) {
  if (switchHold && event?.oldURL) { history.replaceState(history.state, '', event.oldURL); switchHold(); return; }
  // The host disposes a replaced mount. Same-space primary tabs retain it;
  // their controller cancels tab work and keeps the shared header readers.
  emit({ meshJoin: null, meshWorkspace: null, dashboardView: null, consolidationPage: null, spacesView: null, launcherView:null, routeFailure:null, identityView: null, auditView: null }, true);
  router._dispatch();
  syncRoute();
}

// ─────────── Space frame (#1197) ───────────
// Space Detail publishes the frame of its document, with the empty container
// it renders into (first in the Space body); the frame never reads. A reload of
// the same space keeps its last tabs and counts until the new state arrives.
let spaceFrameMounts = 0;
let spaceTabFocus = '';

function mergeSpaceFrame(next) {
  const previous = state.spaceFrame;
  const mountKey = previous && previous.mount === next.mount ? previous.mountKey : ++spaceFrameMounts;
  if (next.state === 'loading' && previous && previous.spaceId === next.spaceId && previous.sections) {
    return { ...previous, state: 'loading', tab: next.tab, mount: next.mount, mountKey };
  }
  return { ...next, mountKey };
}

export function spaceFrameVisible(current = state) {
  const frame = current.spaceFrame;
  return !!frame && !!frame.mount && frame.mount.isConnected
    && current.route.view === 'space-detail' && current.route.params.spaceId === frame.spaceId;
}

// #1197 recovery: the presentations below are shown only while their route is
// current and their container is still in the document; a late publish from
// another route or space never paints.
export function spacesViewVisible(current = state) {
  return !!current.spacesView?.mount?.isConnected && current.route.view === 'spaces';
}

// One sanctioned AppShell.header breadcrumb owner. Both publication and
// cleanup are identity-bound so an old mount cannot clear a newer Space.
let spaceIntegration = null;
function sameSpaceIdentity(a, b) {
  return !!a && !!b && ['view', 'spaceId', 'epoch', 'sessionGeneration'].every(key => a[key] === b[key]);
}
function setSpaceBreadcrumb(next, endedIdentity) {
  if (!next) {
    if (sameSpaceIdentity(state.breadcrumb?.identity, endedIdentity)) emit({ breadcrumb: null }, true);
    return;
  }
  const current = router.current();
  if (!host.session.isCurrent(next.identity.sessionGeneration) || router.epoch !== next.identity.epoch
      || current.view !== next.identity.view || current.params.spaceId !== next.identity.spaceId) return;
  emit({ breadcrumb: next }, true);
}
export function spaceBaseVisible(current = state) {
  const view = current.spaceBase;
  return !current.login.visible && !!view?.mount?.isConnected && view.owner.isCurrent()
    && router.current().params.spaceId === view.snapshot.identity.spaceId;
}

export function identityViewVisible(current = state) {
  return !!current.identityView?.mount?.isConnected && ['account', 'identity', 'tenants', 'memory-operations'].includes(current.route.view);
}

export function auditViewVisible(current = state) {
  return !!current.auditView?.mount?.isConnected && current.route.view === 'audit';
}

export function selectSpaceTab(value) {
  const frame = state.spaceFrame;
  const section = frame && frame.sections && frame.sections.find(item => item.tab === value);
  if (!section || value === frame.tab) return;
  spaceTabFocus = value;
  router.go(section.href.slice(1));
}

// True once for the tab the user activated, when its section has loaded.
export function takeSpaceTabFocus(tab) {
  if (!tab || spaceTabFocus !== tab) return false;
  spaceTabFocus = '';
  return true;
}

function activeSpaceTabId() {
  const tab = document.querySelector('#portalSpaceFrame [role="tab"][aria-selected="true"]');
  return tab ? tab.id : '';
}

// ─────────── Consolidation screen (#1198) ───────────
// The global and scoped Consolidation routes and the Space consolidation
// section publish one screen; it is drawn only while that route is current.
export function consolidationPageVisible(current = state) {
  const page = current.consolidationPage;
  if (!page?.mount?.isConnected) return false;
  const { view, params } = current.route;
  return view === 'consolidation' ? (params.spaceId || '') === page.snapshot.scope
    : view === 'space-detail' && params.tab === 'consolidation' && params.spaceId === page.snapshot.scope && page.snapshot.embedded;
}

function setMeshVisible(visible) {
  if (state.meshVisible === visible) return;
  emit({ meshVisible: visible });
  document.dispatchEvent(new CustomEvent('admin:mesh-availability', { detail: { available: visible } }));
}

// Load-time-only capability probe (§5.0): once per authenticated boot.
async function refreshMeshNav(generation) {
  if (!canOperateMesh()) { setMeshVisible(false); return; }
  const status = await legacy.meshAdminAvailability();
  if (!host.session.isCurrent(generation)) return;
  setMeshVisible(!!status);
}

// ─────────── login overlay ───────────

function overlay() {
  return document.getElementById('loginOverlay');
}

// Legacy views read the overlay's `.hidden` class as the session signal, so
// it changes synchronously, before any continuation can observe the edge.
function setLoginVisible(visible, login) {
  const element = overlay();
  if (element) element.classList.toggle('hidden', !visible);
  legacy._syncInteractionSurfaces();
  emit({ login: { ...state.login, ...login, visible } });
}

function setLogin(patch) {
  emit({ login: { ...state.login, ...patch } });
}

// Logout / session-expiry content wipe (contract §3.1.4). The hash is kept.
export function wipeSession() {
  clearTimeout(expiryTimer);
  spaceIntegration?.dispose();
  if (refreshLoop) refreshLoop.endSession({ logout: false });
  healthFlight = null;
  healthTicket += 1;
  // This portal is mounted directly in #content. Unmount it before replacing
  // that container's children so React can release its own DOM safely.
  if (state.routeFailure) emit({ routeFailure: null }, true);
  const content = document.getElementById('content');
  if (content) content.innerHTML = legacy.stateLoading('');
  host.session.resetCaches();
  const modal = document.getElementById('adminModal');
  if (modal) modal.remove();
  legacy.disposeModal();
  host.endSession();
  const toasts = document.getElementById('toastStack');
  if (toasts) toasts.replaceChildren();
  setMeshVisible(false);
  // A new shell key closes the narrow drawer and drops every chrome state of
  // the ended session; committed synchronously so no route paints into a
  // container about to be replaced.
  emit({
    sessionKey: state.sessionKey + 1, identity: null, sidebarReady: false,
    health: { pills: null, checkedAt: '', checking: false }, spaceFrame: null, meshJoin: null, meshWorkspace: null, dashboardView: null, consolidationPage: null, spacesView: null, launcherView: null, routeFailure: null, identityView: null, auditView: null,
    spaceBase: null, breadcrumb: null,
  }, true);
  spaceTabFocus = '';
}

export function showLogin(message = '') {
  // Invalidate synchronously, before any DOM work. Also the current-session
  // 401 path of admin-api.js.
  const hadSession = state.identity !== null;
  if (isBrowserSession(state.identity)) holdDraftsForReauthentication(state.identity.user_id);
  host.session.invalidate();
  wipeSession();
  if (hadSession) emit({ humanEpoch: state.humanEpoch + 1 });
  if (legacy.deploymentIsLocal()) {
    setLoginVisible(true, { error: message || 'Local service unavailable. Reload to try again.', pending: false });
    return;
  }
  const pending = host.session.cookieMutationPending();
  setLoginVisible(true, { error: message || '', pending, label: pending ? state.login.label : 'Sign in' });
  focusSignIn();
}

function hideLogin() {
  setLoginVisible(false, { error: '' });
}

// #3076: the sign-in card is usable before the startup probe ends in
// showLogin(). A person already on one of its controls (a typed email, a
// focused provider button) keeps that focus. Otherwise focus goes to the card
// itself (tabIndex -1), the one element of it that is never re-rendered: its
// sign-in methods are read again when the card opens, so a control focused now
// could be replaced a moment later and focus would fall out of the card (#3123:
// the card has no token input to hold it). Tab then reaches the first method.
// #3135: focus on the sign-in surface itself also stays. The host's Tab
// containment puts it there when no control is usable; like the card, the
// surface is never re-rendered, and startup ending (showLogin) must not move it.
export function focusSignIn() {
  const surface = overlay();
  const panel = surface?.querySelector('.hm-shell-login-panel');
  if (!panel || !state.login.visible) return;
  const active = document.activeElement;
  if (active === surface || (active && active.tabIndex >= 0 && surface.contains(active))) return;
  panel.focus();
}

// One sign-out for the whole Portal (#1593). The Google/OIDC session is revoked
// by its own route, which also expires the retired and legacy cookies; a token
// session keeps the legacy route.
async function browserLogout(allSessions = false) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), BROWSER_LOGOUT_TIMEOUT_MS);
  try {
    const response = await fetch(`${BROWSER_API}/${allSessions ? 'logout-all' : 'logout'}`, {
      method: 'POST', credentials: 'same-origin', cache: 'no-store', signal: controller.signal,
      headers: { 'Content-Type': 'application/json', ...legacy.sessionCsrfHeaders() }, body: '{}',
    });
    return response.ok;
  } catch (_) { return false; } finally { clearTimeout(timer); }
}

// `browserSession`: the caller has just read a live browser session (the sign-in card), whatever the shell holds.
export async function logout({ browserSession = false, allSessions = false } = {}) {
  if (!host.session.beginCookieMutation()) return;
  clearSessionDrafts();
  clearQuestionHistory();
  const browser = browserSession || isBrowserSession(host.session.identity());
  // A token-opened shell can coexist with a Google session cookie: one sign-out ends both.
  const browserCookie = browser || !!legacy.sessionCsrfHeaders()['X-Hivemind-CSRF'];
  // A token-opened shell (or none) also ends the legacy cookie; a browser-session shell has none to end.
  const legacyShell = !isBrowserSession(host.session.identity());
  if (refreshLoop) refreshLoop.endSession({ logout: true });
  // Invalidate and wipe BEFORE awaiting the network request.
  showLogin();
  setLogin({ pending: true, label: 'Signing out…' });
  try {
    if (legacyShell) await legacy.adminLogout();
    if (browserCookie && !await browserLogout(allSessions)) setLogin({ error: 'Sign-out could not be confirmed. Your session may still be active: sign out again.' });
  } finally {
    // Login stays disabled until the old cookie has been cleared.
    host.session.endCookieMutation();
    emit({ humanEpoch: state.humanEpoch + 1 });
    setLogin({ pending: false, label: 'Sign in' });
  }
}

// ─────────── identity ───────────

// Shell global kept on `window` for the existing oracles (admin_react_shell_1196).
export function renderIdentityBlock(identity) {
  emit({ identity: identity && typeof identity === 'object' ? identity : {} });
}

export function meshIsAvailable() {
  return state.meshVisible;
}

// ─────────── header health (§18.3) ───────────

let publicHealthFlight = null;
let healthTicket = 0;

// Bounded cache read; also used for the page-load version.
function readPublicHealth() {
  if (!publicHealthFlight) {
    publicHealthFlight = legacy.adminHealth({ timeoutMs: HEALTH_TIMEOUT_MS })
      .catch(() => ({}))
      .finally(() => { publicHealthFlight = null; });
  }
  return publicHealthFlight;
}

function paintVersion(health) {
  const version = healthVersion(health);
  if (version) emit({ version: 'v' + version });
}

let healthFlight = null;
function refreshHealth() {
  if (healthFlight) return healthFlight;
  const generation = host.session.current();
  const ticket = ++healthTicket;
  emit({health:{...state.health,pills:state.health.result ? healthPills(state.health.result) : null,checking:true}});
  const identity = host.session.identity();
  // Existing backend admission: browser/local sessions and legacy write tiers
  // may read system_health. Legacy read-only tokens keep anonymous health.
  const details = identity.auth_mode === 'browser' || identity.caller_kind === 'local_declared' || !readOnly();
  const read = details ? legacy.callTool('system_health', {}, { signal: AbortSignal.timeout(HEALTH_TIMEOUT_MS) }) : readPublicHealth();
  const flight = Promise.resolve(read).catch(() => ({})).then(health => {
    if (!host.session.isCurrent(generation) || ticket !== healthTicket) return null;
    paintVersion(health);
    const checked = typeof health?.checked_at === 'string' ? new Date(health.checked_at) : null;
    emit({ health: { result: health, pills: healthPills(health), checkedAt: checked && Number.isFinite(checked.getTime()) ? clockTime(checked) : '', checking: false } });
    return health;
  }).finally(() => { if (healthFlight === flight) healthFlight = null; });
  healthFlight = flight;
  return flight;
}

// ─────────── refresh controls (PortalRefresh, the single loop) ───────────

function renderRefresh() {
  if (!refreshLoop) return;
  const current = refreshLoop.state();
  const joinCheck = document.getElementById('meshJoinCheckNow');
  const joinCode = document.getElementById('meshAccCode');
  const joinCanRefresh = !!(joinCheck && !joinCheck.disabled) || !!(joinCode && joinCode.value.trim());
  const updated = current.lastSuccess ? clockTime(new Date(current.lastSuccess)) : '';
  emit({
    refresh: {
      busy: current.busy,
      eligible: current.eligible,
      enabled: current.enabled,
      intervalSeconds: current.intervalSeconds,
      freshness: current.error ? `Refresh failed${updated ? ' · Updated ' + updated : ''}` : updated ? 'Updated ' + updated : '',
      disabled: current.busy || !host.session.identity().client_name
        || (router.current().view === 'mesh-join' && !joinCanRefresh),
    },
  });
}

export function refreshNow() {
  // Re-read the shared snapshot; this does not probe dependencies.
  void refreshHealth();
  if (router.current().view === 'mesh-join') {
    document.dispatchEvent(new CustomEvent('portal:mesh-join-refresh'));
    return;
  }
  if (refreshLoop && refreshLoop.state().available) refreshLoop.refresh().catch(() => {});
  else router.refresh();
}

export function configureRefresh(patch) {
  if (!refreshLoop) return;
  const current = refreshLoop.state();
  refreshLoop.configure({ enabled: current.enabled, intervalSeconds: current.intervalSeconds, ...patch });
}

// ─────────── boot ───────────

// A session read distinguishes a verified session, absence (null), and an
// unavailable or unusable response (undefined). Only startup may fall back to
// the independent legacy token session.
export async function readBrowserSession(signal) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), BROWSER_PROBE_TIMEOUT_MS);
  try {
    const response = await fetch(`${BROWSER_API}/session`, { credentials: 'same-origin', cache: 'no-store',
      signal: signal ? AbortSignal.any([signal, controller.signal]) : controller.signal });
    if (response.status === 403) {
      const refusal = await response.json();
      return refusal?.error === 'browser_auth_refused' ? null : undefined;
    }
    if (!response.ok) return undefined;
    const session = await response.json();
    return session && typeof session.user_id === 'string' && typeof session.email === 'string' && session.email ? session : undefined;
  } catch (_) { return undefined; } finally { clearTimeout(timer); }
}

// Identity of the shell for one browser session: presentation only. The Portal
// API tier is read; capabilities (operator) come from the session's current
// state, and every function still re-checks the person's rights per request.
function browserIdentity(session) {
  return {
    client_name: session.email, email: session.email, user_id: session.user_id, auth_mode: 'browser', auth_type: session.email_authority === 'local' ? 'local' : 'oidc',
    display_name: typeof session.display_name === 'string' ? session.display_name : null,
    permissions: Array.isArray(session.permissions) && session.permissions.length ? session.permissions : ['read'],
    // #1740: the selected tenant's name for the identity block; null in ledger mode.
    tenant_name: typeof session.tenant_name === 'string' && session.tenant_name ? session.tenant_name : null,
    // A store session view always names `tenant_id` (null until one is chosen); a ledger one never does.
    tenant_selected: Object.hasOwn(session, 'tenant_id') ? !!session.tenant_id : null,
    tenant_id: Object.hasOwn(session, 'tenant_id') ? session.tenant_id : undefined,
    tenant_admin: session.tenant_admin === true,
    operator_scope: session.operator_scope === 'deployment_operator' ? 'deployment_operator' : 'none',
    operator_sign_in_required: session.operator_sign_in_required === true,
    expires_at_utc: session.expires_at_utc, connection_id: session.connection_id,
    session_id: session.session_id, activity_interval_seconds: session.activity_interval_seconds,
    // #1665: the session's confirmation method and current deadline, for the step-up prompt only.
    step_up: session.step_up && typeof session.step_up === 'object' ? session.step_up : null,
  };
}

// The session has one absolute expiry, and another tab can end it or sign in as someone else. The
// shell therefore reads the session again when that expiry passes and when the tab becomes visible
// (one bounded read each, never a timer loop) and keeps only what still belongs to the same person:
//   - no session left: the protected views are cleared and sign-in is offered;
//   - another person: nothing of the previous owner stays; the shell boots again from the new session;
//   - the same person: their current capabilities and expiry replace the old ones. When the stated
//     expiry has passed, only a later expiry keeps the session.
// A trigger that arrives while a read is in flight is never dropped: that read may carry the previous
// owner, so one follow-up read runs afterwards, from the identity and generation current by then.
let sessionRead = null;
let nextSessionRead = null;
async function reconcileBrowserSession(identity, generation, due) {
  const current = await readBrowserSession();
  if (switchHold) { reconcileHeld = true; return; }
  if (!host.session.isCurrent(generation)) return;
  if (current === undefined) {
    emit({ identity: { ...state.identity, session_unconfirmed: true } });
    clearTimeout(expiryTimer);
    expiryTimer = setTimeout(reconcileOnVisible, 30000);
    return;
  }
  if (!current || (due && Date.parse(current.expires_at_utc) <= Date.now())) {
    showLogin('Your session has ended. Sign in again.');
    return;
  }
  // #1740 R8: the cookie can now belong to another person or tenant. Remount the
  // shell before publishing it and let the outgoing reader discard its result.
  if (current.user_id !== identity.user_id || (Object.hasOwn(current, 'tenant_id') && current.tenant_id !== identity.tenant_id)) {
    host.session.invalidate();
    wipeSession();
    emit({ humanEpoch: state.humanEpoch + 1 });
    host.session.begin();
    hideLogin();
    await bootBrowser(current);
    return;
  }
  const next = browserIdentity(current);
  host.session.setIdentity(next);
  emit({ identity: next });
  watchExpiry(next, generation);
  return current;
}

function watchExpiry(identity, generation) {
  clearTimeout(expiryTimer);
  const at = Date.parse(identity.expires_at_utc);
  if (!Number.isFinite(at)) return;
  expiryTimer = setTimeout(() => {
    if (host.session.isCurrent(generation)) void reconcileSessionNow({ due: true });
  }, Math.min(Math.max(at - Date.now(), 0) + 1000, 2 ** 31 - 1));
}

// Return a session to the current view only after the shell has accepted it.
export async function reconcileSessionNow({ due = false } = {}) {
  if (switchHold) { reconcileHeld = true; return; }
  const identity = host.session.identity();
  if (!isBrowserSession(identity)) return;
  if (sessionRead) {
    const followUp = () => {
      nextSessionRead = null;
      return reconcileSessionNow({ due });
    };
    nextSessionRead ??= sessionRead.then(followUp, followUp);
    return nextSessionRead;
  }
  sessionRead = reconcileBrowserSession(identity, host.session.current(), due)
    .finally(() => { sessionRead = null; });
  return sessionRead;
}

function reconcileOnVisible() {
  if (document.visibilityState === 'visible') void reconcileSessionNow();
}

// The legacy guard knows the old #sidebar drawer only. The DS narrow navigation
// is a modal dialog elsewhere in the body: while it is open it owns focus, and a
// settling sign-in must not pull focus behind it (#1630).
function activeFocusSurface() {
  return legacy._activeFocusSurface() || document.querySelector('[data-slot="drawer-popup"]');
}

async function bootBrowser(session) {
  const generation = host.session.current();
  const identity = browserIdentity(session);
  reconcileDraftOwner(identity.user_id);
  clearQuestionHistory(historyOwner(identity));
  host.session.setIdentity(identity);
  emit({ identity, sidebarReady: true });
  watchExpiry(identity, generation);
  if (refreshLoop) refreshLoop.beginSession();
  // The destination chosen before sign-in is restored once; otherwise Home opens.
  const destination = takeDestination();
  if (destination && !window.location.hash) window.location.hash = destination;
  // Optional data (health, Mesh availability, every screen's own reads) loads
  // after the shell is usable and never gates it.
  void refreshHealth();
  void refreshMeshNav(generation);
  dispatchRoute();
  const content = document.getElementById('content');
  if (content && !activeFocusSurface()) content.focus({ preventScroll: true });
}

// After TOTP the server has issued the cookie. A retry here reads that cookie;
// it does not submit either sign-in step again.
export async function resumeBrowserSession() {
  if (!state.login.visible || !host.session.beginCookieMutation()) return;
  const generation = host.session.begin();
  setLogin({ pending: true, label: 'Opening Portal…', error: '' });
  try {
    const session = await readBrowserSession();
    if (!host.session.isCurrent(generation)) return;
    if (!session) return session;
    hideLogin();
    await bootBrowser(session);
    return session;
  } catch {
    // A failed route boot may already have hidden sign-in and published a
    // partial shell. Discard it before offering another verification.
    if (host.session.isCurrent(generation)) showLogin();
    return undefined;
  } finally {
    host.session.endCookieMutation();
    setLogin({ pending: false, label: 'Sign in' });
  }
}

async function bootAuthenticated() {
  const generation = host.session.current();
  emit({ sidebarReady: false });
  let whoami = {};
  try {
    whoami = await legacy.callTool('system_whoami', {});
  } catch {
    whoami = {};
  }
  // Never restore identity or dispatch a route across a session edge.
  if (!host.session.isCurrent(generation)) return;
  if (whoami && SENTINELS.has(whoami.status)) {
    // Blocked state, no route dispatch: "No repeated probing" (§5.0).
    host.session.setIdentity({});
    emit({ identity: {}, sidebarReady: true });
    const content = document.getElementById('content');
    if (content) host.routeFailure.show(content, 'Access blocked', whoami.message || 'This data is not available.');
  } else {
    const identity = whoami && whoami.client_name ? whoami : {};
    clearQuestionHistory(historyOwner(identity));
    host.session.setIdentity(identity);
    emit({ identity, sidebarReady: true });
    if (identity.client_name && refreshLoop) refreshLoop.beginSession();
    if (identity.client_name || identity.caller_kind === 'local_declared') void refreshHealth();
    // Fire-and-forget: never blocks the first route dispatch.
    void refreshMeshNav(generation);
    dispatchRoute();
  }
  const content = document.getElementById('content');
  if (content && !activeFocusSurface()) content.focus({ preventScroll: true });
}

// Legacy views lay out against their container on window resize, which the old
// shell matched: its rail followed the viewport synchronously. Here the island
// also changes width while the sidebar animates or when it is toggled, with no
// window resize, so once its width settles the change is announced the same
// way. Returns the cleanup for the island's mount.
const ISLAND_SETTLE_MS = 50;

export function watchIslandWidth(island) {
  if (!island || typeof ResizeObserver !== 'function') return undefined;
  let width = island.getBoundingClientRect().width;
  let timer = 0;
  const observer = new ResizeObserver(() => {
    clearTimeout(timer);
    timer = setTimeout(() => {
      const next = island.getBoundingClientRect().width;
      if (next === width) return;
      width = next;
      window.dispatchEvent(new Event('resize'));
    }, ISLAND_SETTLE_MS);
  });
  observer.observe(island);
  return () => { clearTimeout(timer); observer.disconnect(); };
}

// The AppShell skip link targets the <main> id as a URL fragment, but every
// fragment is a route here: following it would redirect to the fallback route
// and run the legacy hashchange cleanups. It moves focus to the route content
// instead and leaves the route untouched.
function skipToContent(event) {
  if (!(event.target instanceof Element) || !event.target.closest('a[data-slot="skip-link"]')) return;
  event.preventDefault();
  document.getElementById('content')?.focus();
}

let started = false;

// Display-only feedback sinks. Disposal belongs to the route/session owner.
// The React shell owns one feedback surface for the entire session.
let launcherToken = 0, dashboardToast = null;
export function attachDashboardToast(sink) { dashboardToast = sink; return () => { if(dashboardToast === sink)dashboardToast = null; }; }

// Wiring of the selected bootstrap, once per document, after the first commit.
export function start() {
  if (started) return;
  started = true;
  host.routeFailure.attach({ show: (mount, title, message, status) => emit({ routeFailure: { mount, title, message, status } }, true) });
  spaceIntegration = createSpaceIntegration({ host, refreshLoop,
    callTool: (...args) => legacy.callTool(...args), breadcrumb: setSpaceBreadcrumb,
    publish: spaceBase => {
      const current = router.current();
      emit({ spaceBase, route: { view: current.view, params: { ...current.params } } }, true);
    },
  });
  const recordSpaceSelection = spaceId => (route, navigation = {}) => {
    // dispatch() already owns a traversed URL, including historical aliases.
    // Only a component-originated change needs a new browser history entry.
    const current = router.current();
    const selected = current.view === 'space-detail' && current.params.spaceId === spaceId && publicSpaceRoute(current.params);
    if (JSON.stringify(selected) === JSON.stringify(route)) return;
    if (navigation.history === 'back') { history.back(); return; }
    router.record(publicSpaceHash(spaceId, route).slice(1), { replace: navigation.history === 'replace' });
    router._setCurrent({ view: 'space-detail', params: publicSpaceParams(spaceId, route), raw: location.hash.slice(1) });
  };
  host.spaceBase.attach({ render: spaceIntegration.render,
    renderPublic(container, params, ctx) {
      const live = params.tab === 'live' && liveSpaceComposition(params.liveMode);
      const route = live ? null : publicSpaceRoute(params);
      if (!live && !route) return false;
      if (!spaceIntegration.render(container, params, ctx,
        live || publicSpaceComposition(route, recordSpaceSelection(params.spaceId), publicSettingsSection(params), { access: !legacy.deploymentIsLocal() }))) {
        throw new Error('Space composition unavailable');
      }
      return true;
    },
    transition(matched) {
      const route = matched.view === 'space-detail' && publicSpaceRoute(matched.params);
      return !!route && spaceIntegration.transition(matched.params.spaceId, route, publicSettingsSection(matched.params));
    },
  });
  if (legacy.deploymentIsLocal()) hideLogin();
  window.addEventListener('hashchange', dispatchRoute);
  document.addEventListener('visibilitychange', reconcileOnVisible);
  for (const event of ['pointerdown', 'keydown', 'input']) document.addEventListener(event, renewOnActivity, { capture: true, passive: true });
  document.addEventListener('click', skipToContent, true);
  host.spaceFrame.attach({ update: frame => emit({ spaceFrame: mergeSpaceFrame(frame) }, true), activeTabId: activeSpaceTabId });
  host.meshJoin.attach({
    render: view => emit({ meshJoin: { ...view, summary: null } }, true),
    sync: summary => {
      if (state.meshJoin?.mount.isConnected && router.current().view === 'mesh-join') {
        emit({ meshJoin: { ...state.meshJoin, summary } }, true);
      }
    },
  });
  // A replacement launcher, route or session invalidates a launcher port.
  const launcher = visible => {
    if (!visible()) return null;
    const epoch = router.epoch, session = host.session.current();
    const token = ++launcherToken;
    return createDashboardLauncher({
      current: () => launcherToken === token && router.epoch === epoch && host.session.isCurrent(session) && visible(),
      publish: launcherView => emit({launcherView}, true),
    });
  };
  // The DS screens share the Dashboard's launcher and toasts (#1199, #1197);
  // the Consolidation screen keeps its own owner below (#1198).
  const onFeedback = () => !state.login.visible && !consolidationPageVisible();
  host.dashboardView.attach({
    update: dashboardView => emit({ dashboardView }, true),
    launcher: () => launcher(onFeedback),
    toast: (kind, text) => state.login.visible ? true : !!dashboardToast && dashboardToast(kind,text),
  });
  host.spacesView.attach({ update: spacesView => emit({ spacesView }, true) });
  // #1875: the Mesh workspace (views-mesh.js owns its reads, guards and secret).
  host.meshWorkspace.attach({ update: meshWorkspace => emit({ meshWorkspace }, true) });
  host.backupsView.attach({ update: backupsView => emit({ backupsView }, true) });
  host.maintenanceView.attach({ update: maintenanceView => emit({ maintenanceView }, true) });
  host.configurationView.attach({ update: configurationView => emit({ configurationView }, true) });
  host.identityView.attach({ update: identityView => emit({ identityView }, true) });
  host.auditView.attach({ update: auditView => emit({ auditView }, true) });
  const onConsolidation = () => consolidationPageVisible();
  host.consolidationView.attach({
    update: consolidationPage => emit({ consolidationPage }, true),
    launcher: () => launcher(onConsolidation),
    toast: (kind, text) => onConsolidation() && !!dashboardToast && dashboardToast(kind, text),
  });
  refreshLoop?.setHealthReader(refreshHealth);
  document.addEventListener('portal:refresh-change', renderRefresh);
  legacy._wireFocusContainment();
  legacy._syncInteractionSurfaces();
  // Page-load read for the login and footer version only.
  readPublicHealth().then(paintVersion);
  renderRefresh();
  const probe = host.session.current();
  // #3109: a local deployment serves no browser sign-in route; asking would only add a 404 and an audit line.
  (legacy.deploymentIsLocal() ? Promise.resolve(undefined) : readBrowserSession()).then(async session => {
    // A manual login can start while the probe is pending.
    if (!host.session.isCurrent(probe)) return;
    if (session) {
      host.session.begin();
      hideLogin();
      await bootBrowser(session);
      return;
    }
    // No browser session: the data probe opens a local deployment. Elsewhere it
    // answers 401, since an agent token cannot open a Portal session (#3123).
    const data = await legacy.checkSession();
    if (!host.session.isCurrent(probe)) return;
    if (data) {
      host.session.begin();
      hideLogin();
      await bootAuthenticated();
    } else {
      showLogin();
    }
  });
}


// #1660: a trusted visible input event is the entire activity signal. Polls,
// visibility changes and server jobs never call this. Coalescing is also
// enforced by the native session owner across tabs. No mutations are replayed.
let activityFlight = false;
let activitySettled = Promise.resolve();
export const sessionRequestsSettled = () => activitySettled;
// #1740 R7: every tab of this origin shares the session cookie, and both a renewal and a tenant switch set it.
// One Web Lock orders them across tabs: a renewal runs only while no tab holds it (and holds it until its reply
// has arrived), and a switch takes it, after any renewal still being answered, until it settles or the page
// unloads. Without Web Locks (an insecure context) only this tab's renewal is awaited.
const COOKIE_LOCK = 'hivemind-session-cookie';
const cookieLocks = () => (typeof navigator !== 'undefined' && navigator.locks) || null;
const renewalUnderLock = send => cookieLocks()
  ? cookieLocks().request(COOKIE_LOCK, { ifAvailable: true }, lock => lock ? send() : null) : send();
export function lockSessionCookie() {
  const locks = cookieLocks();
  if (!locks) return Promise.resolve(() => {});
  return new Promise(granted => { void locks.request(COOKIE_LOCK, () => new Promise(release => granted(release))); });
}
let lastActivityRequest = -Infinity;
async function renewOnActivity(event) {
  const identity = host.session.identity(), generation = host.session.current();
  const interval = Math.max(30, Math.min(300, identity?.activity_interval_seconds || 300)) * 1000;
  const activityNow = performance.now();
  if (!event.isTrusted || document.visibilityState !== 'visible' || !isBrowserSession(identity)
      || !identity.session_id || activityFlight || host.session.cookieMutationPending()
      || activityNow - lastActivityRequest < interval) return;
  lastActivityRequest = activityNow;
  activityFlight = true;
  let settle;
  activitySettled = new Promise(resolve => { settle = resolve; });
  try {
    const response = await renewalUnderLock(() => fetch(`${BROWSER_API}/activity`, {
      method: 'POST', credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(8000),
      headers: { 'Content-Type': 'application/json', ...legacy.sessionCsrfHeaders() },
      body: JSON.stringify({ session_id: identity.session_id }),
    }));
    // Another tab is changing the session cookie: this renewal is skipped.
    if (!response || !host.session.isCurrent(generation)) return;
    if (response.status === 403) { await reconcileSessionNow(); return; }
    if (!response.ok) throw new Error('unconfirmed');
    const result = await response.json();
    if (!Number.isFinite(Date.parse(result.expires_at_utc))) throw new Error('unconfirmed');
    const next = { ...host.session.identity(), expires_at_utc: result.expires_at_utc, session_unconfirmed: false };
    if (typeof result.operator_sign_in_required === 'boolean') next.operator_sign_in_required = result.operator_sign_in_required;
    host.session.setIdentity(next);
    emit({ identity: next });
    watchExpiry(next, generation);
  } catch {
    if (host.session.isCurrent(generation)) emit({ identity: { ...state.identity, session_unconfirmed: true } });
  } finally { activityFlight = false; settle(); }
}
