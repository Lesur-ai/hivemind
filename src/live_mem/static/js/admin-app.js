/**
 * Hivemind Admin Console — old default shell (legacy bootstrap)
 *
 * Owns: login/logout, sidebar build/active state, identity block, narrow
 * drawer, header health and the admin service check, refresh controls and the
 * boot sequence. The shared host it consumes (escaping contract, esc(), the
 * shell components, view registry, hash router, session generation, action
 * switchboard, modal and toasts) lives in js/admin/legacy-host.js, which must
 * load before this file (#1195, DESIGN/hivemind/ADMIN_LEGACY_HOST.md).
 */

// ═══════════════ LOGIN / LOGOUT / SESSION WIPE ═══════════════

function showLogin(msg = '') {
    // Invalidate synchronously, before any DOM work. This is also called by the
    // current-session 401 path in admin-api.js.
    _invalidateSessionGeneration();
    wipeSession();
    const overlay = document.getElementById('loginOverlay');
    const err = document.getElementById('loginError');
    overlay.classList.remove('hidden');
    _syncInteractionSurfaces();
    err.textContent = msg || '';
    if (deploymentIsLocal()) {
        err.textContent = msg || 'Local service unavailable. Reload to try again.';
        return;
    }
    document.getElementById('loginToken').focus();
    const btn = document.getElementById('loginBtn');
    if (btn) {
        // A 401 can show the overlay while a login response is still pending.
        // Do not permit another login until its Set-Cookie opportunity ends.
        btn.disabled = _sessionCookieMutationPending;
        if (!_sessionCookieMutationPending) btn.textContent = 'Sign in';
    }
}

function hideLogin() {
    document.getElementById('loginOverlay').classList.add('hidden');
    _syncInteractionSurfaces();
}

// Logout / session-expiry content-wipe rule (contract §3.1.4, exact 5-item
// list). Triggered from showLogin(), which runs on explicit logout AND on
// any current-generation 401 from /api/tool. The hash is deliberately NOT
// touched here; stale 401 responses reject only their original caller.
function wipeSession() {
    if (typeof window.clearAccessHandoff === 'function') window.clearAccessHandoff();
    if (typeof window.clearAccessSession === 'function') window.clearAccessSession();
    if (typeof PortalRefresh !== 'undefined') PortalRefresh.endSession({ logout: false });
    _headerHealthFlight = null;
    _headerHealthTicket += 1;
    const health = document.getElementById('portalHealth');
    if (health) health.textContent = 'Services not checked';
    _closeDrawer(false);
    _modalReturnFocus = null;
    const content = document.getElementById('content');
    if (content) content.innerHTML = stateLoading('');

    _resetCaches();
    _setMeshNavVisible(false);
    _setSidebarReady(false);

    const identityBlock = document.getElementById('identityBlock');
    if (identityBlock) identityBlock.replaceChildren();

    const modal = document.getElementById('adminModal');
    if (modal) modal.remove();
    // Every pending confirm of the removed dialog is stale, and the session's
    // route/fragment mounts release their listeners, timers and signals (#1195).
    disposeModal();
    HivemindLegacyHost.endSession();

    const toastStack = document.getElementById('toastStack');
    if (toastStack) toastStack.replaceChildren();
}

async function doLogin() {
    const input = document.getElementById('loginToken');
    const btn = document.getElementById('loginBtn');
    const err = document.getElementById('loginError');
    // The Enter-key handler calls doLogin() directly, so the disabled button
    // must also be enforced here while login/logout owns the session cookie.
    if (btn.disabled) return;
    const token = input.value.trim();
    if (!token) { err.textContent = 'Token required.'; return; }
    if (!_beginSessionCookieMutation()) return;
    // A login attempt is a new ownership generation even when the operator
    // authenticates as the same client_name. Object identity and display name
    // are not session boundaries.
    const sessionGeneration = _beginSessionGeneration();
    btn.disabled = true;
    btn.textContent = 'Signing in…';
    err.textContent = '';
    try {
        const r = await adminLogin(token);
        if (!sessionGenerationIsCurrent(sessionGeneration)) return;
        if (r.status !== 'ok') {
            err.textContent = r.message || 'Invalid token.';
            return;
        }
        hideLogin();
        input.value = '';
        await _bootAuthenticated();
    } catch {
        if (!sessionGenerationIsCurrent(sessionGeneration)) return;
        err.textContent = 'Server unreachable.';
    } finally {
        // The cookie-mutation lock prevents a newer login/logout request from
        // existing here, so releasing it is safe even if this generation was
        // superseded by a 401 while the login response was pending.
        _endSessionCookieMutation();
    }
}

async function doLogout() {
    if (!_beginSessionCookieMutation()) return;
    if (typeof PortalRefresh !== 'undefined') PortalRefresh.endSession({ logout: true });
    // Invalidate and wipe BEFORE awaiting the network request. No continuation
    // can cross the logout boundary while POST /api/logout is in flight.
    showLogin();
    const btn = document.getElementById('loginBtn');
    if (btn) {
        btn.disabled = true;
        btn.textContent = 'Signing out…';
    }
    try {
        await adminLogout();
    } finally {
        // Keep login disabled until the old cookie has been cleared, preventing
        // a late logout response from racing a new login cookie into oblivion.
        _endSessionCookieMutation();
    }
}

// ═══════════════ SIDEBAR / IDENTITY ═══════════════

const NAV_PRIMARY = [
    { name: 'dashboard', label: 'Home', href: '#/dashboard' },
    { name: 'spaces', label: 'Spaces', href: '#/spaces' },
    { name: 'consolidation', label: 'Consolidation', href: '#/consolidation' },
    { name: 'audit', label: 'Audit', href: '#/audit' },
    { name: 'access', label: 'Access', href: '#/access' },
];

// Net-new P10-4 nav entry. Rendered ONLY when the session probes admin AND
// GET /api/admin/mesh/availability succeeds (see _refreshMeshNav) — per the design
// pack, Mesh navigation is absent, never a disabled item that would fire a
// request the session/instance cannot serve.
const NAV_MESH = { name: 'mesh', label: 'Mesh', href: '#/mesh' };
const NAV_ANALYTICS = { name: 'analytics', label: 'Analytics', href: '#/analytics' };

// #2118: Operations and Backups belong to a space; the Operator tools keep the
// deployment-wide destinations, for an operator session only.
const NAV_OPERATOR = [
    { name: 'configuration', label: 'Configuration', href: '#/operator/configuration' },
    { name: 'maintenance', label: 'Maintenance', href: '#/operator/maintenance' },
];

function _navItemHtml(item) {
    return `<li><a href="${esc(item.href)}" data-nav="${esc(item.name)}" class="nav-item" aria-label="${esc(item.label)}">${icon(item.name)}<span class="nav-label">${esc(item.label)}</span></a></li>`;
}

let _meshNavVisible = false;
// Until the session identity is settled only the entries every session keeps
// (Dashboard, Spaces) are painted, so a read-only session never shows
// operator navigation, even transiently (§17.8). Once settled, only an operator
// session lists the Operator tools (#2118).
let _sidebarReady = false;

function _replaceNavList(list, html) {
    if (!list || list.innerHTML === html) return;
    // Keep keyboard focus on the same destination across a rebuild.
    const active = document.activeElement;
    const focusedNav = active && list.contains(active) ? active.dataset.nav : '';
    list.innerHTML = html;
    if (focusedNav) {
        const again = list.querySelector(`a[data-nav="${focusedNav}"]`);
        if (again) again.focus();
    }
}

function buildSidebar() {
    const readOnly = portalSessionIsReadOnly();
    const settled = _sidebarReady && !!(_currentIdentity?.client_name || _currentIdentity?.caller_kind === 'local_declared');
    let primary = !settled ? NAV_PRIMARY.filter(item => ['dashboard', 'spaces'].includes(item.name)) : readOnly
        ? NAV_PRIMARY.filter(item => READ_ONLY_VIEWS.has(item.name)).concat(
            _meshNavVisible && _currentIdentity.auth_mode === 'browser' && _currentIdentity.operator_scope === 'deployment_operator' ? [NAV_MESH] : [])
        : NAV_PRIMARY.concat(_meshNavVisible ? [NAV_MESH] : []);
    if (deploymentIsLocal()) primary = primary.filter(item => ['dashboard', 'spaces', 'consolidation'].includes(item.name));
    if (settled) primary.push(NAV_ANALYTICS);
    _replaceNavList(document.getElementById('sidebarNav'), primary.map(_navItemHtml).join(''));
    const operator = !settled || deploymentIsLocal() || !identityIsOperator() ? []
        : readOnly ? NAV_OPERATOR.filter(item => BROWSER_OPERATOR_VIEWS.has(item.name)) : NAV_OPERATOR;
    _replaceNavList(document.getElementById('sidebarNavOperator'), operator.map(_navItemHtml).join(''));
    const operatorGroup = document.getElementById('sidebarOperatorGroup');
    if (operatorGroup) operatorGroup.hidden = !operator.length;
    const badge = document.getElementById('portalReadOnlyBadge');
    if (badge) badge.hidden = !readOnly;

}

function _portalIsAdmin(identity = _currentIdentity) {
    return !!(identity && identity.client_name && Array.isArray(identity.permissions)
        && identity.permissions.includes('admin'));
}

function _setSidebarReady(ready) {
    _sidebarReady = ready;
    buildSidebar();
    _setActiveNav(AdminRouter.current().view);
}

// Exposed for view modules (e.g. views-space-detail.js's Mesh link) that
// need to know, synchronously at render time, whether this boot's Mesh
// capability probe succeeded — never re-derived or cached per-view.
function meshIsAvailable() {
    return _meshNavVisible;
}

// Rebuilds the whole primary nav list from NAV_PRIMARY (+ NAV_MESH when
// visible) rather than mutating the DOM incrementally — same rebuild-from-
// source-of-truth idiom as buildSidebar() itself, and avoids the forbidden
// insertAdjacentHTML sink (contract R6).
function _setMeshNavVisible(visible) {
    if (_meshNavVisible === visible) return;
    _meshNavVisible = visible;
    buildSidebar();
    _setActiveNav(AdminRouter.current().view);
    document.dispatchEvent(new CustomEvent('admin:mesh-availability', {
        detail: { available: visible },
    }));
}

// Load-time-only capability probe (contract §5.0 no-automatic-polling rule:
// load / manual / after-action). Re-runs every _bootAuthenticated() call,
// i.e. once per login, never on a timer.
async function _refreshMeshNav(sessionGeneration) {
    const isAdmin = (_currentIdentity.permissions || []).includes('admin')
        || (_currentIdentity.auth_mode === 'browser' && _currentIdentity.operator_scope === 'deployment_operator');
    if (!isAdmin) {
        _setMeshNavVisible(false);
        return;
    }
    const status = await meshAdminAvailability();
    if (!sessionGenerationIsCurrent(sessionGeneration)) return;
    _setMeshNavVisible(!!status);
}

function renderIdentityBlock(identity) {
    const el = document.getElementById('identityBlock');
    if (!el) return;
    if (identity?.caller_kind === 'local_declared') {
        el.innerHTML = `<span class="identity-name">${esc(identity.declared_agent)}</span><p>Declared attribution · Common local access</p>`;
        return;
    }
    if (!identity || !identity.client_name) {
        el.innerHTML = `<div class="identity-unavailable">${stateUnavailable('Identity unavailable.')}<button type="button" class="icon-btn" id="logoutBtn" aria-label="Sign out">${icon('logout')}</button></div>`;
        _wireLogoutButton();
        return;
    }
    const perms = (identity.permissions || []).map(p => `<span class="chip">${esc(String(p))}</span>`).join('');
    const spaces = identity.allowed_spaces;
    const scope = (identity.permissions || []).includes('admin') || (Array.isArray(spaces) && spaces.includes('*'))
        ? 'All spaces' : Array.isArray(spaces) ? `${spaces.length} ${spaces.length === 1 ? 'space' : 'spaces'}` : 'Scope unavailable';
    const authType = esc(identity.auth_type || 'unknown');
    const expiry = identity.expires_at ? fmtTimestamp(identity.expires_at) : null;
    const expiresChip = expiry
        ? `<span class="chip chip-expiry" title="${esc(expiry.title)}">expires ${esc([expiry.text, expiry.zone].filter(Boolean).join(' '))}</span>`
        : '';
    el.innerHTML = `
        <div class="identity-row">
            <span class="identity-name" title="${esc(identity.client_name)}">${esc(identity.client_name)}</span>
            <button type="button" class="icon-btn" id="logoutBtn" aria-label="Sign out">${icon('logout')}</button>
        </div>
        <div class="identity-chips">
            <span class="chip chip-auth">${authType}</span>
            ${perms}
            <span class="chip chip-scope">${esc(scope)}</span>
            ${expiresChip}
        </div>`;
    _wireLogoutButton();
}

function _wireLogoutButton() {
    const btn = document.getElementById('logoutBtn');
    if (btn) btn.addEventListener('click', doLogout);
}

// ═══════════════ NARROW DRAWER (contract §2.6) ═══════════════

function _closeDrawer(restoreFocus = true) {
    const toggle = document.getElementById('sidebarMenuToggle');
    const sidebar = document.getElementById('sidebar');
    const scrim = document.getElementById('sidebarScrim');
    if (!toggle || !sidebar || !scrim) return false;
    const wasOpen = sidebar.classList.contains('sidebar--drawer-open');
    sidebar.classList.remove('sidebar--drawer-open');
    scrim.classList.remove('visible');
    toggle.setAttribute('aria-expanded', 'false');
    _syncInteractionSurfaces();
    if (wasOpen && restoreFocus && _visibleFocusTarget(toggle)) toggle.focus();
    return wasOpen;
}

function _wireDrawer() {
    const toggle = document.getElementById('sidebarMenuToggle');
    const sidebar = document.getElementById('sidebar');
    const scrim = document.getElementById('sidebarScrim');
    if (!toggle || !sidebar || !scrim) return;
    const narrow = window.matchMedia('(max-width: 1023px)');

    toggle.addEventListener('click', () => {
        if (sidebar.classList.contains('sidebar--drawer-open')) { _closeDrawer(); return; }
        if (!narrow.matches || _activeFocusSurface()) return;
        sidebar.classList.add('sidebar--drawer-open');
        scrim.classList.add('visible');
        toggle.setAttribute('aria-expanded', 'true');
        _syncInteractionSurfaces();
        const firstLink = sidebar.querySelector('a.nav-item');
        if (firstLink) firstLink.focus();
    });
    scrim.addEventListener('click', () => _closeDrawer());
    document.addEventListener('keydown', event => {
        if (event.key === 'Escape' && _activeFocusSurface() === sidebar) _closeDrawer();
    });
    window.addEventListener('hashchange', () => {
        if (_closeDrawer(false) && !_activeFocusSurface()) document.getElementById('content').focus();
    });
    narrow.addEventListener('change', () => {
        if (!narrow.matches && _closeDrawer(false) && !_activeFocusSurface()) {
            const current = sidebar.querySelector('a[aria-current="page"]');
            if (current) current.focus();
        }
    });
}

// ═══════════════ BOOT SEQUENCE ═══════════════

// §5.0 global sentinel statuses callTool() can return instead of a real
// tool payload — the shell must show their specific, mandated copy rather
// than falling through to the generic "Identity unavailable" state.
const CALLTOOL_SENTINEL_STATUSES = new Set(['read_only', 'rate_limited', 'truncated']);

// ═══════════════ HEADER HEALTH (contract §18.3, #699) ═══════════════
// Shared cached health uses existing backend admission for safe details.
// The shell reads it when an authenticated session starts and on
// each shared scheduler tick or Refresh, bounded by HEALTH_TIMEOUT_MS.

const HEALTH_TIMEOUT_MS = 10000;
const HEALTH_OVERALL = {
    healthy: ['ok', 'Storage · Inference healthy'],
    degraded: ['warn', 'Services degraded'],
    unhealthy: ['error', 'Services unhealthy'],
};
const HEALTH_SERVICES = [['s3', 'Storage'], ['llmaas', 'Inference']];
const HEALTH_SERVICE_STATES = { ok: ['ok', 'OK'], warning: ['warn', 'Warning'], error: ['error', 'Error'] };
const HEALTH_VERSION_RE = /^[0-9A-Za-z][0-9A-Za-z.+_-]{0,63}$/;
let _publicHealthFlight = null;
let _headerHealthTicket = 0;
let _headerHealthFlight = null;

// One shared request: a session start or Refresh that arrives while a read
// is in flight (e.g. the page-load version read) reuses it.
function _readPublicHealth() {
    if (!_publicHealthFlight) {
        _publicHealthFlight = adminHealth({ timeoutMs: HEALTH_TIMEOUT_MS })
            .catch(() => ({}))
            .finally(() => { _publicHealthFlight = null; });
    }
    return _publicHealthFlight;
}

function _paintVersion(health) {
    const version = health && typeof health.version === 'string' && HEALTH_VERSION_RE.test(health.version)
        ? health.version : '';
    if (!version) return;
    for (const id of ['headerVersion', 'loginVersion']) {
        const el = document.getElementById(id);
        if (el) el.textContent = 'v' + version;
    }
}

function _healthPill(severity, label) {
    return `<span class="portal-health-pill portal-health-pill--${esc(severity)}">${statusDot(severity, label)}</span>`;
}

// Every read replaces the banner: an unknown shape or a failed read is
// "Health unavailable", never the previous healthy state.
function _healthBanner(health, checkedAt) {
    const checked = typeof health?.checked_at === 'string' ? new Date(health.checked_at) : null;
    const time = `<span class="portal-health-time">${checked && Number.isFinite(checked.getTime()) ? 'Checked ' + esc(checked.toLocaleTimeString([], {hour:'2-digit', minute:'2-digit'})) : 'Waiting for first check'}</span>`;
    if (health?.freshness !== 'fresh' || !(Date.parse(health.expires_at) > Date.now())) return _healthPill('warn', health?.freshness === 'stale' || health?.freshness === 'fresh' ? 'Health stale' : 'Health unavailable') + time;
    const status = health && typeof health.status === 'string' ? health.status : '';
    if (!Object.hasOwn(HEALTH_OVERALL, status)) return _healthPill('warn', 'Health unavailable') + time;
    const [severity, label] = HEALTH_OVERALL[status];
    if (status === 'healthy') return _healthPill(severity, label) + time;
    const services = health.services && typeof health.services === 'object' ? health.services : {};
    const chips = HEALTH_SERVICES.map(([key, name]) => {
        const value = services[key] && typeof services[key].status === 'string' ? services[key].status : '';
        const [serviceSeverity, word] = Object.hasOwn(HEALTH_SERVICE_STATES, value)
            ? HEALTH_SERVICE_STATES[value] : ['neutral', 'Unknown'];
        return _healthPill(serviceSeverity, `${name} ${word}`);
    }).join('');
    return _healthPill(severity, label) + chips + time;
}

function refreshHeaderHealth() {
    if (_headerHealthFlight) return _headerHealthFlight;
    const generation = currentSessionGeneration();
    const ticket = ++_headerHealthTicket;
    const banner = document.getElementById('portalHealth');
    if (banner) banner.textContent = 'Checking services…';
    const details = _currentIdentity.auth_mode === 'browser' || _currentIdentity.caller_kind === 'local_declared' || !portalSessionIsReadOnly();
    const read = details ? callTool('system_health', {}, { signal: AbortSignal.timeout(HEALTH_TIMEOUT_MS) }).catch(() => ({})) : _readPublicHealth();
    const flight = read.then(health => {
        _paintVersion(health);
        if (!sessionGenerationIsCurrent(generation) || ticket !== _headerHealthTicket) return null;
        const el = document.getElementById('portalHealth');
        if (el) el.innerHTML = _healthBanner(health, new Date());
        return health;
    }).finally(() => { if (_headerHealthFlight === flight) _headerHealthFlight = null; });
    _headerHealthFlight = flight;
    return flight;
}

function _renderPortalRefresh() {
    if (typeof PortalRefresh === 'undefined') return;
    const state = PortalRefresh.state();
    const button = document.getElementById('portalRefresh');
    if (!button) return;
    const joinCheck = document.getElementById('meshJoinCheckNow');
    const joinCode = document.getElementById('meshAccCode');
    const joinCanRefresh = !!(joinCheck && !joinCheck.disabled)
        || !!(joinCode && joinCode.value.trim());
    button.disabled = state.busy || !_currentIdentity.client_name
        || (AdminRouter.current().view === 'mesh-join' && !joinCanRefresh);
    button.textContent = state.busy ? 'Refreshing…' : 'Refresh';
    document.getElementById('portalAutoControl').hidden = !state.eligible;
    document.getElementById('portalIntervalControl').hidden = !state.eligible;
    document.getElementById('portalAutoEnabled').checked = state.enabled;
    document.getElementById('portalInterval').value = String(state.intervalSeconds);
    const updated = state.lastSuccess ? new Date(state.lastSuccess).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';
    document.getElementById('portalFreshness').textContent = state.error ? `Refresh failed${updated ? ' · Updated ' + updated : ''}` : updated ? 'Updated ' + updated : '';
}

function _wirePortalControls() {
    const origin = document.getElementById('portalOrigin');
    if (!origin) return;
    origin.textContent = location.origin;
    document.getElementById('portalRefresh').addEventListener('click', () => {
        // Reads the shared heartbeat; it never probes dependencies.
        void refreshHeaderHealth();
        if (AdminRouter.current().view === 'mesh-join') {
            document.dispatchEvent(new CustomEvent('portal:mesh-join-refresh'));
            return;
        }
        if (typeof PortalRefresh !== 'undefined' && PortalRefresh.state().available) {
            PortalRefresh.refresh().catch(() => {}); // callback renders its local read error
        } else AdminRouter.refresh(); // legacy views keep their explicit full read until integration
    });
    document.getElementById('portalAutoEnabled').addEventListener('change', event => PortalRefresh.configure({ enabled: event.target.checked, intervalSeconds: PortalRefresh.state().intervalSeconds }));
    document.getElementById('portalInterval').addEventListener('change', event => PortalRefresh.configure({ enabled: PortalRefresh.state().enabled, intervalSeconds: Number(event.target.value) }));
    PortalRefresh.setHealthReader(refreshHeaderHealth);
    document.addEventListener('portal:refresh-change', _renderPortalRefresh);
    _renderPortalRefresh();
}

async function _bootAuthenticated() {
    const sessionGeneration = currentSessionGeneration();
    _setSidebarReady(false);
    let whoami = {};
    try {
        whoami = await callTool('system_whoami', {});
    } catch {
        whoami = {};
    }

    // system_whoami may resolve after logout, a current-session 401, or a new
    // login. Never restore identity/DOM or dispatch a route across that edge.
    if (!sessionGenerationIsCurrent(sessionGeneration)) return;

    if (whoami && CALLTOOL_SENTINEL_STATUSES.has(whoami.status)) {
        // A token that cannot read its identity (§7.1.4, no `read`), or a
        // rate-limited/truncated boot response: render the blocked state and
        // do not dispatch a route — "No repeated probing" (§5.0).
        _currentIdentity = {};
        renderIdentityBlock(_currentIdentity);
        _setSidebarReady(true);
        const contentEl = document.getElementById('content');
        if (contentEl) {
            contentEl.innerHTML = `<div class="page">${pageHeader('Access blocked')}${panel(stateUnavailable(whoami.message))}</div>`;
        }
    } else {
        _currentIdentity = whoami && whoami.client_name ? whoami : {};
        renderIdentityBlock(_currentIdentity);
        _setSidebarReady(true);
        if (_currentIdentity.client_name && typeof PortalRefresh !== 'undefined') PortalRefresh.beginSession();
        if (_currentIdentity.client_name) void refreshHeaderHealth();
        // Fire-and-forget: the nav item appears as soon as the probe resolves,
        // never blocking the first route dispatch.
        _refreshMeshNav(sessionGeneration);
        AdminRouter._dispatch();
    }

    // Complete both manual and cookie-restored sign-in, including the blocked
    // state that does not dispatch a route. A login, modal or drawer opened
    // during initialization still owns focus and keeps the background inert.
    const contentEl = document.getElementById('content');
    if (contentEl && !_activeFocusSurface()) contentEl.focus({ preventScroll: true });
}

// One bootstrap per page (#1195): this old default shell wires nothing unless
// the host selects it, so it never runs beside the React shell.
const _legacyShellSelected = HivemindLegacyHost.selectBootstrap('legacy-shell');

if (_legacyShellSelected) window.addEventListener('hashchange', () => AdminRouter._dispatch());

document.addEventListener('DOMContentLoaded', () => {
    if (!_legacyShellSelected) return;
    document.getElementById('loginBtn')?.addEventListener('click', doLogin);
    document.getElementById('loginToken')?.addEventListener('keydown', e => {
        if (e.key === 'Enter') doLogin();
    });
    _wireDrawer();
    _wirePortalControls();
    _wireFocusContainment();
    _syncInteractionSurfaces();
    if (deploymentIsLocal()) {
        hideLogin();
        document.querySelector('[data-action="local-reload"]')?.addEventListener('click', () => location.reload());
        const notice = document.createElement('aside');
        notice.className = 'local-mode-notice';
        notice.innerHTML = `<strong>Local mode — no authentication</strong>
          <p>All local programs and OS users share common-space access. No user or agent confidentiality.
          IAM, personal spaces and personal publication are unavailable.</p>
          <details><summary>Connect Claude Code or Codex</summary>
          <p>MCP URL: <code>${esc(location.origin + '/mcp')}</code>. No login, token, OAuth, bootstrap or credential helper.</p>
          <p>Optional: <code>X-Hivemind-Agent: claude-code</code> or <code>X-Hivemind-Agent: codex</code>.
          Without a header, attribution is the shared name <strong>local</strong>. Declarations grant nothing.</p>
          <p>Mode changes require offline inventory, explicit exposure, configuration and controlled restart.</p></details>`;
        document.getElementById('portalTopbar').prepend(notice);
        const unavailable = document.createElement('p');
        unavailable.setAttribute('role', 'status');
        const updateUnavailable = () => { unavailable.textContent = localUnavailableMessage(); };
        updateUnavailable();
        notice.append(unavailable);
        document.addEventListener('portal:local-unavailable', updateUnavailable);
    }

    // Page-load read for the login and footer version only; a session that
    // starts while it is in flight shares it.
    _readPublicHealth().then(_paintVersion);

    const menuToggle = document.getElementById('sidebarMenuToggle');
    if (menuToggle) {
        const slot = menuToggle.querySelector('.menu-icon-slot');
        if (slot) slot.innerHTML = icon('menu');
    }

    const probeSessionGeneration = currentSessionGeneration();
    checkSession().then(async data => {
        // A manual login can start while the initial cookie probe is pending.
        // The stale probe must not hide or re-show the overlay afterward.
        if (!sessionGenerationIsCurrent(probeSessionGeneration)) return;
        if (data) {
            _beginSessionGeneration();
            hideLogin();
            await _bootAuthenticated();
        } else {
            showLogin();
        }
    });
});
