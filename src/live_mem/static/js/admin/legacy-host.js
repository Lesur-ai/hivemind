/**
 * Hivemind Admin Console — legacy compatibility host (#1195)
 *
 * Single owner of the shared legacy block: hash router (AdminRouter), view
 * registry (AdminViews), browser-session generation, the single delegated
 * [data-action] click switchboard, esc(), the single #adminModal, toasts and
 * every shared shell component helper listed in contract §2.3.4
 * (DESIGN/hivemind/ADMIN_CONSOLE_DESIGN.md), plus the route/fragment mount
 * lifecycle (DESIGN/hivemind/ADMIN_LEGACY_HOST.md). Loads after admin-api.js
 * and before the bootstrap that selects it (admin-app.js today).
 *
 * Escaping contract (binding on every renderer in this file, in admin-app.js
 * and in every js/admin/views-*.js module):
 *   R1 — every dynamic value interpolated into an innerHTML/template-literal
 *        HTML string passes through esc() at the interpolation site (coerce
 *        non-strings via esc(String(v))). Constant literals are exempt.
 *   R2 — attribute values are esc()'d and the attribute is quoted; data-args
 *        JSON payloads are JSON.stringify(...) then esc(...).
 *   R3 — values read back from element.dataset are ALREADY DECODED: if
 *        reused in HTML they must be re-escaped at the read site.
 *   R4 — server messages render only via serverMessage(), verbatim, never
 *        parsed as HTML/markdown. User-authored Rules and Mid content may use
 *        renderMarkdown(), which requires the vendored Marked + DOMPurify pair.
 *   R5 — prefer textContent for single-value sinks (labels, counters).
 *   R6 — forbidden sinks: document.write, insertAdjacentHTML with
 *        unescaped input, and script-executing URL schemes in
 *        href/src attributes.
 * showModal's bodyHTML parameter is caller-owned HTML (callers must
 * pre-escape any dynamic fragment they embed in it); its title is always
 * escaped by the shell (see showModal below — this is the XSS fix).
 */

// Pinned one-liner (ADM-01) — kept byte-identical, do not rename/split.
const esc = s => (s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#x27;');

// Trusted rendering boundary for user-authored Markdown only. If either local
// dependency is unavailable, fail closed to escaped plain text instead of
// emitting partially sanitized HTML. Server messages never use this helper.
function renderMarkdown(value) {
    const text = String(value ?? '');
    if (typeof marked === 'undefined' || typeof DOMPurify === 'undefined') {
        return `<pre class="mono-block">${esc(text)}</pre>`;
    }
    try {
        const raw = marked.parse(text, { breaks: true, gfm: true });
        return DOMPurify.sanitize(raw, {
            ALLOWED_TAGS: ['a', 'blockquote', 'br', 'code', 'del', 'em', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr', 'li', 'ol', 'p', 'pre', 'strong', 'table', 'tbody', 'td', 'th', 'thead', 'tr', 'ul'],
            ALLOWED_ATTR: ['href', 'title'],
            ALLOW_DATA_ATTR: false,
        });
    } catch {
        return `<pre class="mono-block">${esc(text)}</pre>`;
    }
}

// ═══════════════ SHARED FORMATTERS ═══════════════

function fmtSize(bytes) {
    if (bytes === null || bytes === undefined || Number.isNaN(bytes)) return '';
    const n = Number(bytes);
    if (!n) return '0 B';
    if (n < 1024) return n + ' B';
    if (n < 1048576) return (n / 1024).toFixed(1) + ' KB';
    return (n / 1048576).toFixed(1) + ' MB';
}

function _pad2(n) { return String(n).padStart(2, '0'); }

function _parseServerTimestamp(value) {
    const raw = String(value);
    let normalized = raw;
    // Historical server values use UTC compact forms for backups and GC notes.
    let match = raw.match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2})-(\d{2})-(\d{2})(?:-[0-9a-f]{32})?$/);
    if (match) {
        normalized = `${match[1]}-${match[2]}-${match[3]}T${match[4]}:${match[5]}:${match[6]}Z`;
    } else {
        match = raw.match(/^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})$/);
        if (match) {
            normalized = `${match[1]}-${match[2]}-${match[3]}T${match[4]}:${match[5]}:${match[6]}Z`;
        } else if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/.test(raw)) {
            // Legacy naïve server timestamps were UTC; do not reinterpret them
            // as local browser time before conversion.
            normalized += 'Z';
        }
    }
    return new Date(normalized);
}

function _localOffsetLabel(date) {
    const minutes = -date.getTimezoneOffset();
    const sign = minutes >= 0 ? '+' : '-';
    const absolute = Math.abs(minutes);
    return `UTC${sign}${_pad2(Math.floor(absolute / 60))}:${_pad2(absolute % 60)}`;
}

function _browserTimeZone() {
    try {
        return Intl.DateTimeFormat().resolvedOptions().timeZone || 'browser local time';
    } catch {
        return 'browser local time';
    }
}

// Mono browser-local "YYYY-MM-DD HH:mm" + visible offset and an exact source
// tooltip. On parse failure, shows the raw server string — never blank.
const receiptDateFormat = new Intl.DateTimeFormat('en-GB', { dateStyle: 'medium', timeStyle: 'short' });

function fmtTimestamp(iso, { readable = false } = {}) {
    if (!iso) return { text: '', title: '', zone: '' };
    if (/^\d{4}-\d{2}-\d{2}$/.test(String(iso))) {
        return { text: String(iso), title: String(iso), zone: '' };
    }
    const d = _parseServerTimestamp(iso);
    if (Number.isNaN(d.getTime())) return { text: String(iso), title: String(iso), zone: '' };
    const text = readable ? receiptDateFormat.format(d)
        : `${d.getFullYear()}-${_pad2(d.getMonth() + 1)}-${_pad2(d.getDate())} ${_pad2(d.getHours())}:${_pad2(d.getMinutes())}`;
    const zone = _localOffsetLabel(d);
    return { text, title: `${String(iso)} · ${_browserTimeZone()} (${zone})`, zone };
}

// Renders fmtTimestamp() with the browser's current UTC offset. Callers needing
// the raw parts (rare) can call fmtTimestamp() directly instead.
function renderTimestamp(iso) {
    const t = fmtTimestamp(iso);
    if (!t.text) return '<span class="text-faint">—</span>';
    const zone = t.zone ? ` <span class="unit-timezone">${esc(t.zone)}</span>` : '';
    return `<span class="mono-data" title="${esc(t.title)}">${esc(t.text)}${zone}</span>`;
}

function truncateMiddle(str, head = 10, tail = 6) {
    const s = String(str || '');
    if (s.length <= head + tail + 1) return s;
    return s.slice(0, head) + '…' + s.slice(s.length - tail);
}

// ═══════════════ ICONOGRAPHY (contract §2.5 — 25 glyphs, static strings) ═══════════════
// Every value below is a constant SVG string: no interpolation of dynamic
// data into markup, so this map is innerHTML-safe by construction.

const ICONS = {
    dashboard: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="7" cy="7" r="1.6"/><circle cx="17" cy="7" r="1.6"/><circle cx="7" cy="17" r="1.6"/><circle cx="17" cy="17" r="1.6"/><path d="M8.6 7h6.8M8.6 17h6.8M7 8.6v6.8M17 8.6v6.8"/></svg>',
    spaces: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3.5" y="4.5" width="17" height="15" rx="2.5"/><circle cx="12" cy="9.5" r="1.4"/><circle cx="8" cy="14.5" r="1.4"/><circle cx="16" cy="14.5" r="1.4"/><path d="M12 10.9 8 13.4M12 10.9l4 2.5"/></svg>',
    consolidation: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="1.8"/><path d="M4 5.5 10.3 10.8M20 5.5 13.7 10.8M4 18.5 10.3 13.2M20 18.5 13.7 13.2"/></svg>',
    audit: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 5h9M6 9.5h9M6 14h6"/><circle cx="17.5" cy="16.5" r="3"/><path d="m16 16.6 1.1 1.1 2-2.1"/></svg>',
    access: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="8.5" cy="8.5" r="4"/><path d="M11.2 11.2 19 19M15.5 15.5l1.8-1.8M17.8 17.8l1.8-1.8"/></svg>',
    backups: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="4" y="4" width="16" height="4.5" rx="1.2"/><path d="M5 8.5v9.5a1.5 1.5 0 0 0 1.5 1.5h11A1.5 1.5 0 0 0 19 18V8.5"/><path d="M12 12v4.2M9.8 14.3 12 16.5l2.2-2.2"/></svg>',
    operations: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7h16M4 12h16M4 17h10"/><circle cx="18.5" cy="17" r="1.5"/></svg>',
    analytics: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 20h16M6 17v-5M12 17V5M18 17V9"/></svg>',
    maintenance: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="8" cy="16" r="1.6"/><path d="M9.2 14.8 16 8a2.2 2.2 0 0 0 0-3.1 2.2 2.2 0 0 0-3.1 0l-6.8 6.8"/><path d="m13.8 6.6 3.6 3.6"/></svg>',
    live: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="5" cy="12" r="1.6"/><circle cx="19" cy="12" r="1.6"/><path d="M6.6 12h3l1.6-4.5 2.8 9 1.6-4.5h3"/></svg>',
    logout: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10 4.5H6.5A1.5 1.5 0 0 0 5 6v12a1.5 1.5 0 0 0 1.5 1.5H10"/><path d="M15 8l4 4-4 4M19 12H10"/></svg>',
    menu: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 7h14M5 12h14M5 17h14"/></svg>',
    chevron: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m9 6 6 6-6 6"/></svg>',
    close: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="7" cy="7" r="1.3"/><circle cx="17" cy="17" r="1.3"/><path d="m8.4 8.4 7.2 7.2M15.6 8.4l-7.2 7.2"/></svg>',
    refresh: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="1.5"/><path d="M18.4 9a6.5 6.5 0 0 0-11-3.2L5 8.2M5.6 15a6.5 6.5 0 0 0 11 3.2l2.4-2.4"/><path d="M5 5v3.4h3.4M19 19v-3.4h-3.4"/></svg>',
    plus: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>',
    play: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 4.5v15l13-7.5z"/></svg>',
    trash: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 7h14M9.5 7V5.2A1.2 1.2 0 0 1 10.7 4h2.6a1.2 1.2 0 0 1 1.2 1.2V7"/><path d="M7 7l1 12.2A1.5 1.5 0 0 0 9.5 20.5h5a1.5 1.5 0 0 0 1.5-1.3L17 7"/></svg>',
    restore: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="1.5"/><path d="M6 9.6A6.5 6.5 0 0 1 17.6 7.2l1.4 1.4"/><path d="M19 5v3.6h-3.6"/></svg>',
    copy: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="4.5" y="7.5" width="10" height="12" rx="1.6"/><path d="M8.5 7.5V6a1.5 1.5 0 0 1 1.5-1.5h8A1.5 1.5 0 0 1 19 6v9.5a1.5 1.5 0 0 1-1.5 1.5H16"/></svg>',
    upload: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 15V5M8.2 8.8 12 5l3.8 3.8"/><path d="M5 15.5V18a1.5 1.5 0 0 0 1.5 1.5h11A1.5 1.5 0 0 0 19 18v-2.5"/></svg>',
    push: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="16.5" r="1.4"/><circle cx="6.5" cy="18.5" r="1.4"/><circle cx="17.5" cy="18.5" r="1.4"/><path d="M12 15.1V6M8.5 9 12 5.5 15.5 9"/><path d="M10.6 15.7 7.6 17.3M13.4 15.7l3 1.6"/></svg>',
    unlink: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9.5 14.5 7 17a3 3 0 0 1-4.2-4.2l2.5-2.5"/><path d="M14.5 9.5 17 7a3 3 0 0 0-4.2-4.2l-2.5 2.5"/><path d="m4 4 16 16"/></svg>',
    alert: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 4 3.5 19.5h17z"/><path d="M12 10.5v4M12 17.3v.1"/></svg>',
    check: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m5 12.5 4.5 4.5L19 7"/></svg>',
    shield: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3.5 19 6.5v5.4c0 4.2-2.9 7.3-7 8.6-4.1-1.3-7-4.4-7-8.6V6.5z"/><circle cx="12" cy="11" r="1.4"/></svg>',
    mesh: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="5" r="1.7"/><circle cx="5" cy="18.5" r="1.7"/><circle cx="19" cy="18.5" r="1.7"/><path d="M12 6.7 6.3 16.9M12 6.7l5.7 10.2M6.7 18.5h10.6"/></svg>',
};

function icon(name) {
    return Object.prototype.hasOwnProperty.call(ICONS, name) ? ICONS[name] : '';
}

// ═══════════════ DATA CACHE / SHARED CONTEXT ═══════════════

const cache = { spaces: [], tokens: [], backups: [], bankFiles: {}, agents: {} };
let _currentIdentity = {};
let _epoch = 0;
// Monotonic browser-session ownership token. It is deliberately independent
// from the route epoch: logout / 401 preserves the hash, while every login
// attempt, restored cookie session, logout initiation, and current-session 401
// must still invalidate all continuations and view-local authority caches from
// the previous cookie owner.
let _sessionGeneration = 0;
// Login and logout both mutate the shared HttpOnly cookie. Keep exactly one
// such request in flight: generation guards can discard stale JavaScript
// continuations, but they cannot undo a late HTTP Set-Cookie header.
let _sessionCookieMutationPending = false;

/**
 * Registry-derived UI hint for whether the current permission profile can
 * render an affordance. This never authorizes or suppresses callTool(): the
 * server handler remains authoritative for scopes and conditional guards.
 */
function toolCapabilityHint(toolName, identity = _currentIdentity) {
    const metadata = HIVEMIND_TOOL_CAPABILITIES[toolName];
    if (!metadata) return { known: false, available: false };
    if (identity && identity.caller_kind === 'local_declared') {
        // Presentation mirrors profile L; the server's independent gate owns
        // classification. This never manufactures permissions for the caller.
        const name = metadata.canonical;
        // #1666: journal_query, long_pending_list and the two analytics reads are profile L;
        // admin_configuration (via `admin_`) is not applicable. #2913 made space_auto_consolidation
        // profile L on a common space (AUTH_LOCAL_NONE_V170, capability matrix).
        const refused = /^(admin_|token_|space_invite_token$|long_connect$|long_disconnect$|inference_self_test$|space_personal$|publication_)/.test(name)
            || ['space_hourly_summaries', 'space_hourly_sources'].includes(name);
        return { ...metadata, known: true, available: !refused };
    }
    const rank = { public: 0, read: 1, write: 2, manage: 3, admin: 4 };
    const permissions = identity && Array.isArray(identity.permissions)
        ? identity.permissions : [];
    const effective = permissions.reduce((highest, permission) => {
        const candidate = Object.prototype.hasOwnProperty.call(rank, permission)
            ? rank[permission] : -1;
        return Math.max(highest, candidate);
    }, -1);
    return {
        ...metadata,
        known: true,
        available: effective >= rank[metadata.minimum_permission],
    };
}

/**
 * Read-only Portal session (#598, contract §17.8): a resolved identity without
 * write, manage or admin. Presentation only — /api/tool enforces the server
 * allowlist (§7.1.4) whatever the client renders.
 */
function portalSessionIsReadOnly(identity = _currentIdentity) {
    if (!identity || !identity.client_name) return false;
    if (identity.caller_kind === 'local_declared') return false;
    const permissions = Array.isArray(identity.permissions) ? identity.permissions : [];
    return !permissions.some(permission => ['write', 'manage', 'admin'].includes(permission));
}

/**
 * Whether the identity holds the deployment-operator capability (#1618). A
 * legacy token carries it as the `admin` permission; a signed-in browser session
 * as `operator_scope`, which the server re-reads on every call. Presentation
 * only: /api/tool answers `access_denied` whatever the client renders.
 */
function identityIsOperator(identity = _currentIdentity) {
    if (!identity || typeof identity !== 'object') return false;
    if (identity.auth_mode === 'browser') return identity.operator_scope === 'deployment_operator';
    return Array.isArray(identity.permissions) && identity.permissions.includes('admin');
}

// Global views a read-only session may open, and the Space tabs it keeps.
// #2118: Operations and Backups now live in each space (Activity, Settings › Backups);
// a read-only session keeps no Platform Ops destination.
const READ_ONLY_VIEWS = new Set(['dashboard', 'spaces', 'space-detail', 'analytics']);
// Platform Ops (#2118): deployment-wide destinations opened by an operator session only.
const OPERATOR_VIEWS = new Set(['configuration', 'operator']);
// Operator screens a signed-in browser session opens once it is a deployment
// operator (#1618). Their handlers answer on the session's live capability.
const BROWSER_OPERATOR_VIEWS = new Set(['audit', 'configuration']);
const READ_ONLY_SPACE_TABS = new Set(['memory', 'long', 'documents', 'rules']);
let _localUnavailableMessage = '';
let _localUnavailableRoute = '';
function localUnavailableMessage() { return _localUnavailableMessage; }
// #3106: the notice speaks of "the requested screen": it lasts while the router stays on the redirect target.
function _expireLocalUnavailable(hash) {
    if (!_localUnavailableMessage || hash === _localUnavailableRoute) return;
    _localUnavailableMessage = '';
    document.dispatchEvent(new CustomEvent('portal:local-unavailable'));
}

// A resolved identity, as the navigation counts it: before the boot answer (or after a
// wipe) the route is not judged on an empty identity; dispatch runs again once it settles.
function _identitySettled() {
    return !!(_currentIdentity.client_name || _currentIdentity.caller_kind === 'local_declared');
}

function _readOnlyRedirect(matched) {
    if (matched.view === 'analytics' && !_currentIdentity.client_name && _currentIdentity.caller_kind !== 'local_declared') return '#/dashboard';
    if (typeof deploymentIsLocal === 'function' && deploymentIsLocal()
        && (['account', 'identity', 'tenants', 'memory-operations', 'audit', 'configuration', 'mesh', 'mesh-detail', 'mesh-join'].includes(matched.view)
            || matched.view === 'space-detail' && matched.params.tab === 'access'
            || matched.view === 'operator' && matched.params.tab === 'maintenance')) {
        _localUnavailableMessage = 'The requested screen is not applicable in local mode. Use common spaces and the offline operator procedure.';
        _localUnavailableRoute = '#/spaces';
        document.dispatchEvent(new CustomEvent('portal:local-unavailable'));
        return _localUnavailableRoute;
    }
    // #2118: a Platform Ops destination opens for an operator session only. A
    // settled session without the capability (manage, write and read included) lands
    // on Home before any view reads; the server still decides every call.
    if (OPERATOR_VIEWS.has(matched.view) && _identitySettled() && !identityIsOperator()) return '#/dashboard';
    // #1682: Account is the signed-in person's own screen; Users & Groups is the
    // operator's, and so are Tenants (#2189) and Memory Operations (#2195). Presentation only: the server decides each call.
    // Legacy token administration is removed (#1740): a token session has none of them.
    const browserSession = _currentIdentity.auth_mode === 'browser';
    if (matched.view === 'account') return browserSession ? null : '#/dashboard';
    if (matched.view === 'tenants' || matched.view === 'memory-operations') {
        if (!browserSession) return '#/dashboard';
        // Same answer as the former `#/identity/tenants`: a signed-in person who is not an operator lands on Account.
        return identityIsOperator() ? null : '#/account';
    }
    if (matched.view === 'identity') {
        if (!browserSession) return '#/dashboard';
        // #2195: the operator's former "Projects and rights" tab opens Memory Operations, where projects are managed now;
        // a delegated manager keeps the tab under Account. The address is replaced, so Back never returns to it.
        if (matched.params.tab === 'projects') return identityIsOperator() ? '#/operator/memory' : '#/account/projects';
        return identityIsOperator() ? null : ACCOUNT_TABS.includes(matched.params.tab) ? '#/account/' + matched.params.tab : '#/account';
    }
    if (!portalSessionIsReadOnly() || !matched.view) return null;
    if (['mesh', 'mesh-detail', 'mesh-join'].includes(matched.view)
        && _currentIdentity.auth_mode === 'browser' && _currentIdentity.operator_scope === 'deployment_operator') return null;
    if (_currentIdentity.auth_mode === 'browser') {
        if (BROWSER_OPERATOR_VIEWS.has(matched.view) && identityIsOperator()) return null;
    }
    if (!READ_ONLY_VIEWS.has(matched.view)) return '#/dashboard';
    if (matched.view === 'space-detail' && matched.params.tab && !READ_ONLY_SPACE_TABS.has(matched.params.tab)
        // #1874: the administration aliases open Settings, which hides what the session may not run.
        && !(HivemindLegacyHost.bootstrapOwner() === 'react-shell' && ['overview', 'activity', 'settings', 'access', 'backups', 'maintenance', 'live'].includes(matched.params.tab))) {
        return '#/spaces/' + encodeURIComponent(matched.params.spaceId) + '/memory/short';
    }
    return null;
}

function currentSessionGeneration() {
    return _sessionGeneration;
}

function sessionGenerationIsCurrent(generation) {
    return generation === _sessionGeneration;
}

// Whoami is shell-owned (ADMIN_CONSOLE_DESIGN section 5.2): no view calls
// system_whoami itself. A view that must re-confirm the caller right before a
// mutation (#1460) asks here; the shell re-reads the identity once and drops the
// answer across a session edge. The shared identity cache stays with the shell's
// own boot and refresh paths.
async function confirmSessionIdentity() {
    const generation = currentSessionGeneration();
    const identity = await callTool('system_whoami', {});
    return sessionGenerationIsCurrent(generation) ? identity : null;
}

function _beginSessionGeneration() {
    _sessionGeneration += 1;
    document.dispatchEvent(new CustomEvent('portal:session-generation-change', {
        detail: { generation: _sessionGeneration },
    }));
    return _sessionGeneration;
}

function _invalidateSessionGeneration() {
    const generation = _beginSessionGeneration();
    // Existing views already guard post-await effects with the route epoch.
    // Bumping it here extends that protection to every view on logout/401,
    // including modules that do not yet consume ctx.sessionGeneration.
    _epoch += 1;
    return generation;
}

function _beginSessionCookieMutation() {
    if (_sessionCookieMutationPending) return false;
    _sessionCookieMutationPending = true;
    return true;
}

function _endSessionCookieMutation() {
    _sessionCookieMutationPending = false;
    // The React shell renders its own login button label (#1196); a foreign
    // textContent write would detach the text node React keeps updating.
    if (HivemindLegacyHost.bootstrapOwner() === 'react-shell') return;
    const btn = document.getElementById('loginBtn');
    if (btn) {
        btn.disabled = false;
        btn.textContent = 'Sign in';
    }
}

function _resetCaches() {
    cache.spaces = [];
    cache.tokens = [];
    cache.backups = [];
    cache.bankFiles = {};
    cache.agents = {};
    _currentIdentity = {};
}

function _ctx() {
    return {
        epoch: _epoch,
        sessionGeneration: _sessionGeneration,
        identity: _currentIdentity,
        caches: cache,
    };
}

// ═══════════════ VIEW REGISTRY (contract §3.3.1 — names frozen) ═══════════════

const AdminViews = (() => {
    const registry = Object.create(null);
    return {
        // First registration wins (#1195): loading a module twice is a no-op
        // and no module can replace a view another module owns.
        register(name, renderFn) {
            if (Object.prototype.hasOwnProperty.call(registry, name)) return registry[name] === renderFn;
            registry[name] = renderFn;
            return true;
        },
        get(name) {
            return Object.prototype.hasOwnProperty.call(registry, name) ? registry[name] : null;
        },
    };
})();

// ═══════════════ HASH ROUTER (contract §3.1.1/§3.3.1 — names frozen) ═══════════════

const SPACE_ID_RE = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/;
const TIERS = new Set(['short', 'mid', 'long']);
const SPACE_TABS = new Set(['activity', 'consolidation', 'rules', 'access', 'backups', 'maintenance']);
// #1693: the LONG tab reads the long-memory graph (Memory Vault); the Documents tab owns the
// catalogue, ingestion jobs and the documentary graph. The former long/documents and long/jobs
// panels are still accepted, only to be redirected to the Documents tab.
const LONG_PANELS = new Set(['overview', 'ontology', 'graph', 'pending']);
const DOCUMENT_PANELS = new Set(['documents', 'jobs', 'graph', 'overview', 'ontology']);
const MOVED_LONG_PANELS = Object.freeze({ documents: '', jobs: '/jobs' });
// #1682: sub-routes of the two native identity screens. `tokens` (Legacy tokens) is
// routed to the Access view and never reaches the native Identity screen.
const ACCOUNT_TABS = ['personal', 'agents', 'security', 'groups', 'projects'];
// #2189: Users & Groups. Tenants left this list: they are their own Platform Ops screen, and the
// former `#/identity/tenants` address opens it. `projects` is only a former address now (#2195): it is
// matched so that it opens Memory Operations for an operator and Account's own tab for anyone else.
const IDENTITY_TABS = ['users', 'agents', 'groups', 'providers', 'claude-auto-connect', 'projects'];

function _matchRoute(hash) {
    // hash includes the leading '#'. Strip it; require a leading '/'.
    let raw = hash.startsWith('#') ? hash.slice(1) : hash;
    if (!raw.startsWith('/')) return { view: null, params: {}, raw };

    // #1872: compatibility entries focus the single Space monitor without a
    // replace/redirect chain. Browser Back retains the exact originating URL.
    if (HivemindLegacyHost.bootstrapOwner() === 'react-shell') {
        const shortAgent = raw.match(/^\/spaces\/([^/]+)\/memory\/short\?agent=([0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})$/);
        if (shortAgent) {
            const route = _matchSpaceDetail(shortAgent[1], null, raw);
            if (route.view) Object.assign(route.params, { tab: 'memory', tier: 'short', shortAgent: shortAgent[2] });
            return route;
        }
        const activity = raw.match(/^\/spaces\/([^/]+)\/(activity|documents\/jobs|long\/jobs|long\/pending|consolidation)(?:\?(.*))?$/);
        const scopedQueue = raw.match(/^\/consolidation\/([^/?]+)(?:\?(.*))?$/);
        if (activity || scopedQueue) {
            const route = _matchSpaceDetail((activity || scopedQueue)[1], null, raw);
            if (!route.view) return route;
            const query = new URLSearchParams(activity ? activity[3] || '' : scopedQueue[2] || '');
            const path = activity?.[2] || 'consolidation';
            if (path === 'documents/jobs' || path === 'long/jobs') {
                if (!query.has('source')) query.set('source', 'documents');
                if (!query.has('family')) query.set('family', 'indexing');
            } else if (path === 'long/pending') {
                query.set('family', 'pending');
            } else if (path === 'consolidation') query.set('family', 'consolidation');
            Object.assign(route.params, { tab: 'activity', query: query.toString() });
            return route;
        }
    }

    // Split before decoding (§3.1.2 step 2) so a malformed percent-sequence
    // in one segment cannot corrupt sibling segments.
    const segments = raw.slice(1).split('/');

    // Analytics and Operations carry their scope in the fragment query; every
    // other path keeps its previous matching, `?` included.
    const queryAt = raw.indexOf('?');
    if ((queryAt < 0 ? raw : raw.slice(0, queryAt)) === '/analytics') {
        return { view: 'analytics', params: { query: queryAt < 0 ? '' : raw.slice(queryAt + 1) }, raw };
    }
    if ((queryAt < 0 ? raw : raw.slice(0, queryAt)) === '/operator/operations') {
        return { view: null, params: {}, raw, normalize: _movedOperationsTarget(queryAt < 0 ? '' : raw.slice(queryAt + 1)) };
    }

    if (raw === '/dashboard') return { view: 'dashboard', params: {}, raw };
    if (raw === '/spaces') return { view: 'spaces', params: {}, raw };
    if (raw === '/consolidation') return { view: 'consolidation', params: {}, raw };
    if (segments.length === 2 && segments[0] === 'consolidation' && segments[1] !== '') {
        try {
            return { view: 'consolidation', params: { spaceId: decodeURIComponent(segments[1]) }, raw };
        } catch {
            return { view: null, params: {}, raw };
        }
    }
    if (raw === '/audit') return { view: 'audit', params: {}, raw };
    // #1682: Account and Users & Groups are routed screens of the shell. #1740
    // removed the legacy token screen: `#/access` and `#/identity/tokens` are unknown.
    if (raw === '/account/claude-auto-connect') {
        return { view: null, params: {}, raw, normalize: '#/identity/claude-auto-connect' };
    }
    if (raw === '/account') return { view: 'account', params: { tab: ACCOUNT_TABS[0] }, raw };
    if (raw === '/identity') return { view: 'identity', params: { tab: IDENTITY_TABS[0] }, raw };
    if (segments.length === 2 && segments[0] === 'account') {
        return ACCOUNT_TABS.includes(segments[1]) ? { view: 'account', params: { tab: segments[1] }, raw } : { view: null, params: {}, raw };
    }
    // #2189: the former Tenants tab opens its own screen. The address is replaced, not pushed, so
    // browser Back never returns to a route that only redirects. Access is judged on the new address.
    if (raw === '/identity/tenants') return { view: null, params: {}, raw, normalize: '#/operator/tenants' };
    if (raw === '/operator/tenants') return { view: 'tenants', params: {}, raw };
    // #2195: Memory Operations, the operator's view of every space of the tenant, never their content.
    if (raw === '/operator/memory') return { view: 'memory-operations', params: {}, raw };
    if (segments.length === 2 && segments[0] === 'identity') {
        return IDENTITY_TABS.includes(segments[1]) ? { view: 'identity', params: { tab: segments[1] }, raw } : { view: null, params: {}, raw };
    }
    // #2118: backups are listed by each space (Settings › Backups); the former global page
    // opens the Spaces list, where the space is chosen. It never shows a global inventory.
    if (raw === '/operator/backups') return { view: null, params: {}, raw, normalize: '#/spaces' };
    if (raw === '/operator/maintenance') return { view: 'operator', params: { tab: 'maintenance' }, raw };
    if (raw === '/operator/configuration') return { view: 'configuration', params: {}, raw };
    if (raw === '/operator') return { view: '__normalize-operator', params: {}, raw };

    if (segments[0] === 'spaces' && segments[1]) {
        const route = _matchSpaceDetail(segments[1], null, raw);
        if (!route.view) return route;
        const modern = HivemindLegacyHost.bootstrapOwner() === 'react-shell';
        if (modern && segments.length === 2) return route;
        if (modern && segments.length === 4 && segments[2] === 'live' && segments[3] === 'tv') {
            Object.assign(route.params, { tab: 'live', liveMode: 'tv' });
            return route;
        }
        // #2157: the former Supervisor mode is the Space Overview; its address opens it.
        if (modern && segments.length === 3 && segments[2] === 'live') {
            route.normalize = '#/spaces/' + encodeURIComponent(route.params.spaceId);
            return route;
        }
        if (modern && segments.length === 3 && ['overview', 'settings'].includes(segments[2])) {
            route.params.tab = segments[2];
            return route;
        }
        if (modern && segments.length === 3 && segments[2] === 'memory') {
            Object.assign(route.params, { tab: 'memory', tier: 'short' });
            return route;
        }
        // #1871: the React shell has no status page for LONG or for the Documents tab; the Memory Vault
        // and the catalogue each carry their own status. The old addresses open that content.
        if (modern && segments.length === 4 && segments[2] === 'long' && segments[3] === 'overview') {
            route.normalize = '#/spaces/' + encodeURIComponent(route.params.spaceId) + '/memory/long';
            return route;
        }
        if (modern && segments.length === 4 && segments[2] === 'documents' && segments[3] === 'overview') {
            route.normalize = '#/spaces/' + encodeURIComponent(route.params.spaceId) + '/documents';
            return route;
        }
        if (segments.length === 2 || (segments.length === 3 && TIERS.has(segments[2]))) {
            const tier = segments[2] || 'short';
            const suffix = tier === 'long' ? (modern ? 'memory/long' : 'long/overview') : 'memory/' + tier;
            route.normalize = '#/spaces/' + encodeURIComponent(route.params.spaceId) + '/' + suffix;
            return route;
        }
        if (segments.length === 3 && SPACE_TABS.has(segments[2])) {
            route.params.tab = segments[2];
            return route;
        }
        if (segments.length === 4 && segments[2] === 'memory' && (['short', 'mid'].includes(segments[3]) || modern && segments[3] === 'long')) {
            Object.assign(route.params, { tab: 'memory', tier: segments[3] });
            return route;
        }
        if (segments.length === 4 && segments[2] === 'long' && Object.hasOwn(MOVED_LONG_PANELS, segments[3])) {
            route.normalize = '#/spaces/' + encodeURIComponent(route.params.spaceId) + '/documents' + MOVED_LONG_PANELS[segments[3]];
            return route;
        }
        if (segments.length === 4 && segments[2] === 'long' && LONG_PANELS.has(segments[3])) {
            Object.assign(route.params, { tab: 'long', tier: 'long', panel: segments[3] });
            return route;
        }
        if (segments.length === 3 && segments[2] === 'documents') {
            Object.assign(route.params, { tab: 'documents', tier: 'long', panel: 'documents' });
            return route;
        }
        if (segments.length === 4 && segments[2] === 'documents' && DOCUMENT_PANELS.has(segments[3]) && segments[3] !== 'documents') {
            Object.assign(route.params, { tab: 'documents', tier: 'long', panel: segments[3] });
            return route;
        }
    }
    if (raw === '/mesh') return { view: 'mesh', params: {}, raw };
    if ((segments.length === 3 || segments.length === 4) && segments[0] === 'mesh'
        && segments[1] === 'join' && segments[2] === 'invitation') {
        const returnToSpaceId = segments[3];
        if (segments.length === 4 && !/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/.test(returnToSpaceId)) {
            return { view: null, params: {}, raw };
        }
        return {
            view: 'mesh-join',
            params: returnToSpaceId ? { returnToSpaceId } : {},
            raw,
        };
    }
    if (segments.length === 2 && segments[0] === 'mesh' && segments[1] !== '') {
        return _matchMeshDetail(segments[1], raw);
    }

    return { view: null, params: {}, raw };
}

// #2118: the former Operations page is the Activity tab of one space. A historical link
// keeps its space (one valid `space` value) and the operation family Activity knows; any
// other link opens the Spaces list. Nothing falls back to an instance-wide operations view,
// and the Space owns its own access decision and fail-closed states.
const MOVED_OPERATION_FAMILIES = Object.freeze({
    consolidation: 'family=consolidation', compaction: 'family=compaction',
    long_document: 'source=documents&family=indexing', long_archive: 'family=capture',
});
function _movedOperationsTarget(query) {
    const values = key => {
        const found = [];
        for (const part of query.split('&')) {
            const at = part.indexOf('=');
            try {
                if (decodeURIComponent(at < 0 ? part : part.slice(0, at)) === key) found.push(at < 0 ? '' : decodeURIComponent(part.slice(at + 1)));
            } catch { return null; }
        }
        return found;
    };
    const spaces = query.length <= 1024 ? values('space') : null;
    if (!spaces || spaces.length !== 1 || !SPACE_ID_RE.test(spaces[0])) return '#/spaces';
    const families = values('family');
    const family = families && families.length === 1 && Object.hasOwn(MOVED_OPERATION_FAMILIES, families[0])
        ? MOVED_OPERATION_FAMILIES[families[0]] : '';
    return '#/spaces/' + encodeURIComponent(spaces[0]) + '/activity' + (family ? '?' + family : '');
}

function _matchMeshDetail(encodedId, raw) {
    let spaceId;
    try {
        spaceId = decodeURIComponent(encodedId);
    } catch {
        // Same rule as _matchSpaceDetail: only a malformed percent-escape
        // makes the whole route unknown; SPACE_ID_RE validation happens in
        // the Mesh view module, not here.
        return { view: null, params: {}, raw };
    }
    return { view: 'mesh-detail', params: { spaceId }, raw };
}

function _matchSpaceDetail(encodedId, tierSegment, raw) {
    let spaceId;
    try {
        spaceId = decodeURIComponent(encodedId);
    } catch {
        // Only a malformed percent-escape makes the whole route unknown
        // (§3.1.2 step 2) — a decodable-but-invalid id still reaches the
        // space-detail view below, per step 3.
        return { view: null, params: {}, raw };
    }

    // §3.1.2 step 3: SPACE_ID_RE validation happens in the Space Detail
    // module, not here — the router's job is routing, not rejecting.
    // A regex-invalid (but decodable) id still dispatches to
    // 'space-detail' with the raw decoded value in params.spaceId; the
    // view renders its own "invalid space id" state and never calls a
    // tool with it. SPACE_ID_RE/TIERS are exposed at script scope for the
    // view module to reuse.
    if (tierSegment === null) {
        return { view: 'space-detail', params: { spaceId }, raw };
    }
    if (!TIERS.has(tierSegment)) return { view: null, params: {}, raw };
    return { view: 'space-detail', params: { spaceId, tier: tierSegment }, raw };
}

const AdminRouter = (() => {
    let current = { view: null, params: {}, raw: '' };

    function dispatch() {
        const hash = location.hash || '#/dashboard';
        _expireLocalUnavailable(hash);
        let matched = _matchRoute(hash);

        if (matched.normalize) {
            location.replace(matched.normalize);
            return;
        }
        if (matched.view === '__normalize-operator') {
            location.replace(identityIsOperator() ? '#/operator/configuration' : '#/dashboard');
            return;
        }
        const readOnlyTarget = _readOnlyRedirect(matched);
        if (readOnlyTarget) {
            location.replace(readOnlyTarget);
            return;
        }
        if (!matched.view) {
            if (hash === '#/dashboard' || hash === '' || hash === '#') {
                matched = { view: 'dashboard', params: {}, raw: '/dashboard' };
            } else {
                location.replace('#/dashboard');
                return;
            }
        }

        // #2118: a Platform Ops view never mounts on an unresolved identity, while the
        // boot answer is pending or after it failed. Its renderer and reads stay idle; the
        // dispatch that follows a settled identity mounts it or sends the session Home.
        if (OPERATOR_VIEWS.has(matched.view) && !_identitySettled()) {
            current = matched;
            HivemindLegacyHost.beginRoute({ releaseDialog: false });
            const heldEl = document.getElementById('content');
            if (heldEl && !HivemindLegacyHost.routeFailure.show(heldEl, 'Checking access', 'Platform Ops open once your access is confirmed.')) {
                heldEl.innerHTML = stateUnavailable('Platform Ops open once your access is confirmed.');
            }
            return;
        }

        current = matched;
        if (HivemindLegacyHost.spaceBase.transition(matched)) return;
        // Disposes the previous route mount, advances the epoch and drops the
        // refresh registration before anything paints (#1195).
        HivemindLegacyHost.beginRoute({ releaseDialog: false });
        _setActiveNav(matched.view);

        const renderFn = AdminViews.get(matched.view);
        const contentEl = document.getElementById('content');
        if (!contentEl) return;
        if (!renderFn) {
            if (!HivemindLegacyHost.routeFailure.show(contentEl, 'View unavailable', 'This view is not available in this build.')) {
                contentEl.innerHTML = stateUnavailable('This view is not available in this build.');
            }
            return;
        }
        contentEl.focus({ preventScroll: true });
        HivemindLegacyHost._renderRoute(contentEl, matched.view, matched.params, renderFn);
    }

    return {
        go(path) {
            location.hash = '#' + path;
        },
        // Records a scope change of the current view as a history entry without dispatching it
        // (#1458): the open page keeps its state; back/forward re-dispatch from the fragment.
        record(path, { replace = false } = {}) {
            const hash = '#' + path;
            if (location.hash === hash) return;
            if (replace) history.replaceState(null, '', hash);
            else history.pushState(null, '', hash);
            current = { ...current, raw: path };
        },
        refresh() {
            dispatch();
        },
        current() {
            return current;
        },
        // Host-only: a route mounted without a hash change (HivemindLegacyHost.mountRoute).
        _setCurrent(route) {
            current = route;
        },
        // §3.3.2 rule 3: views compare a captured ctx.epoch against the
        // *current* AdminRouter.epoch before touching the DOM after an
        // await, so this must read live state, not a dispatch-time snapshot.
        get epoch() {
            return _epoch;
        },
        _dispatch: dispatch,
    };
})();

function _setActiveNav(view) {
    const activeName = view === 'space-detail' ? 'spaces'
        : (view === 'mesh-detail' || view === 'mesh-join') ? 'mesh'
        : view === 'operator' ? 'maintenance'
        : view;
    document.querySelectorAll('.sidebar a[data-nav]').forEach(a => {
        const isActive = a.dataset.nav === activeName;
        a.classList.toggle('active', isActive);
        if (isActive) a.setAttribute('aria-current', 'page');
        else a.removeAttribute('aria-current');
    });
}

// ═══════════════ SHELL STATE-PATTERN COMPONENTS (contract §2.7) ═══════════════

function stateEmpty(opts = {}) {
    const safeTitle = esc(opts.title || 'Nothing here yet');
    const hint = opts.hint ? `<p class="state-hint">${esc(opts.hint)}</p>` : '';
    const action = opts.actionHtml || '';
    if (opts.compact) return `<div class="state state-empty state-empty--compact"><p>${safeTitle}</p>${hint}${action}</div>`;
    return `<div class="state state-empty">${icon('spaces')}<h3>${safeTitle}</h3>${hint}${action}</div>`;
}

function stateLoading(label) {
    const text = esc(label || 'Loading…');
    return `<div class="state state-loading"><span class="spinner" aria-hidden="true"></span><span>${text}</span></div>`;
}

function stateError(opts = {}) {
    const safeTitle = esc(opts.title || "Couldn't load this data");
    const msg = opts.message ? serverMessage(opts.message) : '';
    const retryAttr = opts.retryAction ? ` data-action="${esc(opts.retryAction)}"` : '';
    const retry = opts.retryAction ? `<button class="btn btn-secondary btn-sm"${retryAttr}>Retry</button>` : '';
    return `<div class="state state-error" role="alert">${icon('alert')}<h3>${safeTitle}</h3>${msg}${retry}</div>`;
}

function stateUnavailable(reason) {
    const text = esc(reason || 'This data is not available.');
    return `<div class="state state-unavailable"><span class="micro-label">Not available</span><p>${text}</p></div>`;
}

// Verbatim server text — never parsed, never rendered as
// HTML/markdown (R4). msg is escaped once here at the sink.
function serverMessage(msg) {
    if (!msg) return '';
    return `<div class="server-msg"><span class="server-msg-label">Server message</span><span class="server-msg-text" lang="en">${esc(String(msg))}</span></div>`;
}

// ═══════════════ SHELL LAYOUT COMPONENTS (contract §2.3.4) ═══════════════

function pageHeader(title, actionsHtml = '', accessibleTitle = '') {
    const label = accessibleTitle ? ` aria-label="${esc(String(accessibleTitle))}"` : '';
    return `<div class="page-header"><h1${label}>${esc(title)}</h1><div class="page-header-actions">${actionsHtml}</div></div>`;
}

function panel(bodyHtml) {
    return `<div class="panel">${bodyHtml}</div>`;
}

function dataTable(headers, rowsHtml) {
    const thead = headers.map(h => `<th scope="col">${esc(h)}</th>`).join('');
    return `<div class="table-scroll"><table class="data-table"><thead><tr>${thead}</tr></thead><tbody>${rowsHtml}</tbody></table></div>`;
}

function renderAutoCompaction(result) {
    const data = result && result.auto_compaction;
    if (!data || typeof data !== 'object') return '';
    const labels = { ok: 'Files compacted', not_needed: 'No oversized files', disabled: 'Disabled by configuration', not_applicable: 'Space not eligible', error: 'Compaction failed', partial: 'Compaction incomplete', cancelled: 'Compaction interrupted' };
    const label = labels[data.status] || 'Unknown outcome';
    const failed = ['error', 'partial', 'cancelled'].includes(data.status) || data.recovery_required === true;
    const dates = ['started_at', 'finished_at'].filter(key => typeof data[key] === 'string').map(key =>
        `<div>${key === 'started_at' ? 'Started' : 'Finished'}: ${renderTimestamp(data[key])}</div>`).join('');
    const reason = typeof (data.failure_reason || data.reason) === 'string' ? `<p>${esc(data.failure_reason || data.reason)}</p>` : '';
    const recovery = data.recovery_required === true ? '<p>Recovery must be checked before retrying.</p>' : '';
    const preimage = typeof data.preimage_id === 'string' && data.preimage_id ? `<p>Retained source: ${esc(data.preimage_id)}</p>` : '';
    const files = Array.isArray(data.files) ? data.files.filter(f => f && typeof f.filename === 'string' && f.over_limit === true) : [];
    const rows = files.map(f => `<li>${esc(f.filename)}${typeof f.error === 'string' ? ` — ${esc(f.error)}` : ''}</li>`).join('');
    return `<section class="state ${failed ? 'state-error' : ''}" role="${failed ? 'alert' : 'status'}"><div><h4>Automatic MID compaction — ${esc(label)}</h4>${dates}${reason}${recovery}${preimage}${rows ? `<ul>${rows}</ul>` : ''}${preimage ? '<p class="body-small">Originals are retained before compaction. LONG indexing has its own status.</p>' : ''}</div></section>`;
}

// All Portal entry points use this explicit scope choice and enqueue once.
// The caller supplies its already-loaded spaces/lanes; no inventory is fetched.
function openConsolidationLauncher({ spaces, lanes = [], spaceId = '', ctx, onSubmitted }) {
    const identity = ctx && ctx.identity || {};
    const permissions = Array.isArray(identity.permissions) ? identity.permissions : [];
    // Profile L permits both own and explicit all-agent consolidation on
    // common spaces; the hint is presentation only and the server rechecks it.
    const localConsolidation = identity.caller_kind === 'local_declared'
        && toolCapabilityHint('mid_consolidate', identity).available === true;
    const canManage = localConsolidation || permissions.includes('manage') || permissions.includes('admin');
    const canWrite = canManage || permissions.includes('write');
    const available = (Array.isArray(spaces) ? spaces : []).filter(space => space
        && typeof space.space_id === 'string' && /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/.test(space.space_id));
    const ids = new Set(available.map(space => space.space_id));
    const epoch = ctx.epoch;
    const generation = ctx.sessionGeneration ?? currentSessionGeneration();
    if (AdminRouter.epoch !== epoch || !sessionGenerationIsCurrent(generation)) return;
    // The React Dashboard and Consolidation screens supply typed presentation
    // controls. The same controller below owns every presentation; the frozen
    // showModal API is unchanged.
    const owned = AdminRouter.current().view === 'dashboard' ? HivemindLegacyHost.dashboardView.launcher()
        : HivemindLegacyHost.consolidationView.launcher();
    // The Spaces list and Space Detail screens share the Dashboard's port (#1197);
    // each owner returns one only where its screen is current.
    const presentation = owned || (AdminRouter.current().view === 'dashboard' ? null : HivemindLegacyHost.dashboardView.launcher());
    const unavailable = !canWrite ? 'Write permission is required.'
        : !ids.size ? 'No accessible spaces loaded. Refresh to try again.' : '';
    if (unavailable) {
        if (presentation) presentation.show({ title: 'Start a consolidation', message: unavailable, unavailable: true });
        else showModal('Start a consolidation', stateUnavailable(unavailable));
        return;
    }
    const fieldNames = { portalConsolidationForm:'form', portalConsolidationSpace:'space', portalConsolidationScope:'scope', portalConsolidationSummary:'summary', modalConfirmBtn:'confirm' };
    const element = id => presentation ? presentation.control(fieldNames[id]) : document.getElementById(id);
    const setError = message => {
        if (presentation) presentation.error(message);
        else document.getElementById('portalConsolidationError').innerHTML = message ? serverMessage(message) : '';
    };
    const close = () => presentation ? presentation.close() : closeModal();
    let form, inFlight = false;
    const current = () => AdminRouter.epoch === epoch && sessionGenerationIsCurrent(generation)
        && (presentation ? presentation.active() && presentation.control('form') === form
            : form && form.isConnected && document.getElementById('portalConsolidationForm') === form
              && document.getElementById('adminModal')?.style.display === 'flex');
    const options = [...ids].map(id => `<option value="${esc(id)}">${esc(id)}</option>`).join('');
    const show = (title, html, label, onConfirm) => presentation
        ? presentation.show({title,spaces:[...ids],canManage,onConfirm})
        : showModal(title,html,label,onConfirm);
    show('Start a consolidation', `<div id="portalConsolidationForm">
        <div class="form-group"><label class="form-label" for="portalConsolidationSpace">Space</label><select id="portalConsolidationSpace" class="form-input"><option value="">Select a space</option>${options}</select></div>
        <div class="form-group"><label class="form-label" for="portalConsolidationScope">Notes to consolidate</label><select id="portalConsolidationScope" class="form-input"><option value="mine">My notes</option><option value="all"${canManage ? '' : ' disabled'}>All agents</option></select>${canManage ? '' : '<p class="form-hint">All agents requires manage or admin permission.</p>'}</div>
        <p id="portalConsolidationSummary" class="body-small"></p><div id="portalConsolidationError" role="alert"></div>
        </div>`, 'Start a consolidation', async () => {
        if (!current() || inFlight) return false;
        const selected = element('portalConsolidationSpace').value;
        const scope = element('portalConsolidationScope').value;
        const agent = typeof identity.client_name === 'string' ? identity.client_name : '';
        if (!ids.has(selected) || !['mine', 'all'].includes(scope)
            || (scope === 'all' && !canManage) || (scope === 'mine' && !agent.trim())) {
            setError('Choose a space and the notes you have permission to consolidate.');
            return false;
        }
        inFlight = true;
        element('portalConsolidationSpace').disabled = true;
        element('portalConsolidationScope').disabled = true;
        setError('');
        let result;
        try { result = await callTool('bank_consolidate', { space_id: selected, agent: scope === 'all' ? '' : agent }); }
        catch (_) { result = { status: 'error', message: 'The request failed. Its outcome is unknown; check the jobs before trying again.' }; }
        if (AdminRouter.epoch === epoch && sessionGenerationIsCurrent(generation)
            && ['running', 'queued'].includes(result && result.status)) {
            showToast('ok', result.status === 'running' ? 'Consolidation running' : 'Consolidation queued');
        }
        if (!current()) return false;
        inFlight = false;
        element('portalConsolidationSpace').disabled = false;
        element('portalConsolidationScope').disabled = false;
        if (!result || !['running', 'queued'].includes(result.status)) {
            // Replace the form: the shared modal wrapper re-enables its old
            // confirm button, so disabling that button here would not suffice.
            const message = result && result.message || 'The outcome is unknown; check the jobs before trying again.';
            if (presentation) presentation.show({title:'Consolidation not confirmed',message,spaceId:selected});
            else showModal('Consolidation not confirmed',
                serverMessage(message)
                + `<p><a href="#/spaces/${esc(selected)}/consolidation" data-action="portal-open-jobs" data-space-id="${esc(selected)}">View jobs</a> before starting another consolidation.</p>`);
            return false;
        }
        // Close our modal before the caller refreshes or opens an inspector.
        // Returning false prevents showModal's wrapper from closing that next UI.
        close();
        if (AdminRouter.epoch === epoch && sessionGenerationIsCurrent(generation) && onSubmitted) onSubmitted(result);
        return false;
    });
    form = element('portalConsolidationForm');
    const picker = element('portalConsolidationSpace');
    const scopePicker = element('portalConsolidationScope');
    picker.value = ids.has(spaceId) ? spaceId : ids.size === 1 ? [...ids][0] : '';
    const update = () => {
        if (!current()) return;
        const lane = lanes.find(item => item && item.space_id === picker.value);
        const button = element('modalConfirmBtn');
        button.textContent = lane && lane.running_job ? 'Queue after current job' : 'Start a consolidation';
        button.disabled = !ids.has(picker.value);
        element('portalConsolidationSummary').textContent = scopePicker.value === 'all'
            ? 'This confirms consolidation of all agents’ notes in the selected space.'
            : 'This confirms consolidation of only your own notes in the selected space.';
    };
    picker.addEventListener('change', update);
    scopePicker.addEventListener('change', update);
    update();
}

function statusDot(severity, label) {
    const sev = ['ok', 'warn', 'error', 'neutral'].includes(severity) ? severity : 'neutral';
    return `<span class="status-dot-wrap"><span class="status-dot dot-${sev}"></span><span class="status-dot-label">${esc(String(label ?? ''))}</span></span>`;
}

function pill(kind, label) {
    const k = ['ok', 'warn', 'error', 'neutral'].includes(kind) ? kind : 'neutral';
    return `<span class="pill pill-${k}">${esc(String(label ?? ''))}</span>`;
}

function copyable(value, display) {
    const full = String(value ?? '');
    const shown = display !== undefined ? String(display) : full;
    const payload = esc(JSON.stringify(full));
    return `<span class="mono-chip"><span class="mono-chip-value">${esc(shown)}</span><button type="button" class="copy-btn" data-action="copy-value" data-value="${payload}" aria-label="Copy ${esc(shown)}">${icon('copy')}</button></span>`;
}

function monoBlock(text) {
    return `<div class="mono-block">${esc(String(text ?? ''))}</div>`;
}

// ═══════════════ ACTION DELEGATION EXTENSION POINT (contract §2.3.4) ═══════════════

const _actionHandlers = Object.create(null);

// First registration wins (#1195): repeating it is a no-op and a different
// handler can never replace an action another module owns.
function registerAction(name, handler) {
    if (Object.prototype.hasOwnProperty.call(_actionHandlers, name)) return _actionHandlers[name] === handler;
    _actionHandlers[name] = handler;
    return true;
}

registerAction('close-modal', () => closeModal());
registerAction('portal-open-jobs', data => {
    if (typeof data.spaceId !== 'string' || !/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/.test(data.spaceId)) return;
    closeModal();
    AdminRouter.go(`/spaces/${encodeURIComponent(data.spaceId)}/consolidation`);
});
registerAction('copy-value', (data) => {
    let value = '';
    try { value = JSON.parse(data.value || '""'); } catch { value = data.value || ''; }
    _copyText(value);
});

// ═══════════════ GENERIC RUN ACTION (contract §4 row S2 — kept, restyled
// per §2; same POST /api/tool path via callTool(), same TOOL_TITLES
// mechanism) ═══════════════

// Shared #1446/Home handoff. Callers own selection/eligibility, this host owns
// the bounded sequential submission and uncertainty semantics. No retries.
let _portalBatchRunning = false;
async function runConsolidationBatch({ ids, agent, current, result, queues: applyQueues = () => {} }) {
    if (_portalBatchRunning || !current() || !Array.isArray(ids) || !ids.length || ids.length > 50
        || new Set(ids).size !== ids.length || ids.some(id => !/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/.test(id))) {
        return { error: 'Another batch is active or the selection is invalid.' };
    }
    _portalBatchRunning = true;
    const update = (id, outcome, message = '') => { if (current()) result(id, outcome, message); };
    try {
        const queues = await callTool('bank_consolidation_queues', { space_ids: ids.join(',') }).catch(() => null);
        if (!current()) return {};
        if (!queues || queues.status !== 'ok' || !Array.isArray(queues.lanes)) {
            ids.forEach(id => update(id, 'not_sent', 'Jobs could not be checked. Nothing was submitted.'));
            return { error: "Couldn't check the running jobs, so nothing was started. Try again." };
        }
        applyQueues(queues, ids);
        const lanes = new Map(queues.lanes.filter(lane => lane && ids.includes(lane.space_id)).map(lane => [lane.space_id, lane]));
        const denied = new Map((Array.isArray(queues.denied_spaces) ? queues.denied_spaces : []).filter(Boolean).map(item => [item.space_id, item]));
        let stop = '';
        for (const id of ids) {
            if (!current()) return {};
            if (stop) { update(id, 'not_sent', stop); continue; }
            if (denied.has(id)) { update(id, 'refused', denied.get(id).message || 'Access denied.'); continue; }
            const lane = lanes.get(id);
            if (!lane) { update(id, 'not_sent', 'Jobs could not be checked.'); continue; }
            if (lane.running_job || lane.manual_compaction || lane.queued_count > 0 || lane.queued_jobs?.length) {
                update(id, 'already', 'Work is already active.'); continue;
            }
            let answer;
            try { answer = await callTool('bank_consolidate', { space_id: id, agent }); } catch (_) { answer = null; }
            if (!current()) return {};
            if (answer?.status === 'rate_limited') {
                update(id, 'refused', 'Rate limited (429). No automatic retry.');
                stop = 'Batch stopped after rate limiting. Not submitted.';
            } else if (answer && ['running', 'queued'].includes(answer.status) && typeof answer.job_id === 'string' && answer.job_id) {
                update(id, answer.status, 'Accepted, not completed.');
            } else if (!answer || answer.transport_unconfirmed || answer.status === 'truncated'
                || !['error', 'read_only', 'permission_denied'].includes(answer.status) || !answer.message) {
                update(id, 'unknown', 'Outcome unknown. Inspect jobs before starting another request.');
                // Continue only with different targets, never replay this request.
            } else update(id, 'refused', String(answer.message));
        }
        return {};
    } finally { _portalBatchRunning = false; }
}

const TOOL_TITLES = {
    space_list: 'Spaces',
    space_info: 'Space info',
    space_create: 'Space created',
    space_delete: 'Space deleted',
    space_rules: 'Space rules',
    space_summary: 'Space summary',
    space_update_rules: 'Rules updated',
    admin_list_tokens: 'Tokens',
    admin_create_token: 'Token created',
    admin_update_token: 'Token updated',
    admin_revoke_token: 'Token revoked',
    admin_delete_token: 'Token deleted',
    admin_purge_tokens: 'Tokens purged',
    admin_gc_notes: 'Garbage collection',
    admin_audit_recent: 'Recent audit entries',
    live_read: 'Live notes',
    bank_list: 'Bank files',
    bank_read: 'Bank file',
    bank_consolidate: 'Consolidation',
    bank_consolidation_status: 'Consolidation status',
    bank_consolidation_queues: 'Consolidation queues',
    bank_compact: 'Compact result',
    bank_repair: 'Repair result',
    bank_stale_spaces: 'Stale spaces',
    backup_create: 'Backup created',
    backup_list: 'Backups',
    backup_restore: 'Backup restored',
    backup_delete: 'Backup deleted',
    graph_status: 'Long tier status',
    graph_push: 'Long tier push',
    graph_disconnect: 'Long tier disconnected',
    system_health: 'System health',
    system_whoami: 'Identity',
};

// Generic result renderer for the shared "run" action — restyled with the
// §2 component set. Views with a dedicated surface (e.g. Space Detail,
// Consolidation) render their own tool results directly; this generic path
// covers the rest, same role as the inherited renderPretty()/renderJSON().
function renderToolResult(data) {
    if (data && typeof data.message === 'string' && data.message) {
        return serverMessage(data.message);
    }
    if (data && Array.isArray(data.items) && data.items.length) {
        const keys = Object.keys(data.items[0]);
        const rows = data.items
            .map(item => `<tr>${keys.map(k => `<td>${monoBlock(typeof item[k] === 'string' ? item[k] : JSON.stringify(item[k]))}</td>`).join('')}</tr>`)
            .join('');
        return dataTable(keys, rows);
    }
    return monoBlock(JSON.stringify(data, null, 2));
}

function runAndShow(tool, args) {
    const title = TOOL_TITLES[tool] || tool;
    // §3.3.2 rule 3: capture the epoch before the await and drop both the
    // success and error continuations if the operator has navigated away
    // in the meantime — a stale result must never paint over a new view.
    const epochAtCall = AdminRouter.epoch;
    showModal(title, stateLoading(''));
    callTool(tool, args || {})
        .then(result => {
            if (AdminRouter.epoch !== epochAtCall) return;
            showModal(title, renderToolResult(result));
        })
        .catch(() => {
            if (AdminRouter.epoch !== epochAtCall) return;
            showModal(title, stateError({ title: 'Request failed' }));
        });
}

registerAction('run', (data) => {
    let args = {};
    try { args = JSON.parse(data.args || '{}'); } catch { args = {}; }
    runAndShow(data.tool, args);
});

function _copyText(text) {
    const done = () => showToast('ok', 'Copied');
    if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done).catch(() => _copyFallback(text, done));
    } else {
        _copyFallback(text, done);
    }
}

function _copyFallback(text, done) {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); done(); } catch { /* no-op */ }
    document.body.removeChild(ta);
}

// ═══════════════ GLOBAL EVENT DELEGATION (CSP-safe, data-action switchboard) ═══════════════

document.addEventListener('click', e => {
    // Document content never carries console commands, even if command
    // attributes reach the DOM despite the Markdown sanitizer. The React
    // entry marks MID with [data-document-content] (#1197); the public V2
    // Settings/current-preview and LONG regions use their existing classes.
    // Keep this seam outside child controls, which still dispatch normally.
    if (e.target.closest('.markdown-body, [data-document-content], .hm-space-settings-markdown, .hm-ldocs-markdown')) return;
    const btn = e.target.closest('[data-action]');
    if (!btn) return;
    const action = btn.dataset.action;
    const handler = Object.prototype.hasOwnProperty.call(_actionHandlers, action) ? _actionHandlers[action] : null;
    if (!handler) return;
    e.preventDefault();
    handler(btn.dataset, btn);
});

// ═══════════════ MODAL (single #adminModal architecture, contract §2.4.6) ═══════════════

// showModal(title, bodyHTML, btnLabel, onConfirm)
//   title    — plain text, ALWAYS escaped by the shell (this is the XSS fix).
//   bodyHTML — caller-owned HTML. Callers must esc() any dynamic fragment
//              they interpolate into it before passing it here.
//   btnLabel — plain text, escaped by the shell.
//   onConfirm — async () => boolean; truthy return closes the modal.
//
// `_modalReturnFocus` is intentionally owned by the shell instead of a view:
// views are free to replace one modal body with another (for example, the
// Mesh invitation form with its one-time-code acknowledgement), but closing
// the eventual dialog must return a keyboard user to the control that opened
// the flow.  Capture it only when a previously closed dialog is opened.
let _modalReturnFocus = null;
// Scoped staleness (#1195): every open, close and disposal advances the
// generation. A confirm continuation may close only the dialog it belongs to,
// never one that replaced it while its request was pending.
let _modalGeneration = 0;
// Generation at which the visible dialog flow was first opened (a body
// replacement keeps the flow), so a disposed mount can release the flow it
// may own.
let _modalFlowStart = 0;

function _activeFocusSurface() {
    const login = document.getElementById('loginOverlay');
    if (login && !login.classList.contains('hidden')) return login;
    const modal = document.getElementById('adminModal');
    if (modal && modal.style.display === 'flex') return modal;
    const sidebar = document.getElementById('sidebar');
    return sidebar && sidebar.classList.contains('sidebar--drawer-open') ? sidebar : null;
}

function _syncInteractionSurfaces() {
    const login = document.getElementById('loginOverlay');
    const loginVisible = !!login && !login.classList.contains('hidden');
    const modal = document.getElementById('adminModal');
    const modalVisible = !!modal && modal.style.display === 'flex';
    const app = document.querySelector('.app');
    const content = document.getElementById('content');
    const sidebar = document.getElementById('sidebar');
    if (login) login.inert = !loginVisible;
    if (modal) modal.inert = loginVisible || !modalVisible;
    if (app) app.inert = loginVisible || modalVisible;
    if (content) content.inert = !!sidebar && sidebar.classList.contains('sidebar--drawer-open');
    const topbar = document.getElementById('portalTopbar');
    if (topbar) topbar.inert = !!sidebar && sidebar.classList.contains('sidebar--drawer-open');
}

function _visibleFocusTarget(element) {
    return element instanceof HTMLElement && element.isConnected
        && !element.closest('[inert]') && !element.disabled
        && element.getClientRects().length > 0
        && getComputedStyle(element).visibility !== 'hidden';
}

function _wireFocusContainment() {
    // Recompute on every Tab: a pending request may disable or replace every
    // control. A document listener also handles focus falling back to BODY.
    document.addEventListener('keydown', event => {
        if (event.key !== 'Tab') return;
        const surface = _activeFocusSurface();
        if (!surface) return;
        const controls = [...surface.querySelectorAll('a[href], button, input, textarea, select, summary, [tabindex], [contenteditable="true"]')]
            .filter(element => element.tabIndex >= 0 && _visibleFocusTarget(element));
        event.preventDefault();
        if (!controls.length) {
            const fallback = surface.querySelector('.modal-card, .login-card') || surface;
            fallback.focus();
            return;
        }
        const index = controls.indexOf(document.activeElement);
        const next = index < 0 ? (event.shiftKey ? controls.length - 1 : 0)
            : (index + (event.shiftKey ? -1 : 1) + controls.length) % controls.length;
        controls[next].focus();
    });
}

function showModal(title, bodyHTML, btnLabel, onConfirm) {
    HivemindLegacyHost.rulesUI.editor(null);
    let m = document.getElementById('adminModal');
    if (!m) {
        m = document.createElement('div');
        m.id = 'adminModal';
        m.className = 'modal-overlay';
        document.body.appendChild(m);
    }
    if (m.style.display !== 'flex') {
        _modalReturnFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
        _modalFlowStart = _modalGeneration + 1;
    }
    const generation = ++_modalGeneration;
    const footer = btnLabel
        ? `<div class="modal-footer"><button class="btn btn-secondary" data-action="close-modal">Cancel</button><button class="btn btn-primary" id="modalConfirmBtn">${esc(btnLabel)}</button></div>`
        : '';
    m.innerHTML = `<div class="modal-card" tabindex="-1" role="dialog" aria-modal="true" aria-labelledby="modalTitle">
        <div class="modal-header"><h3 id="modalTitle">${esc(title)}</h3><button class="modal-close" type="button" data-action="close-modal" aria-label="Close">${icon('close')}</button></div>
        <div class="modal-body">${bodyHTML}</div>
        ${footer}
    </div>`;
    m.style.display = 'flex';
    _syncInteractionSurfaces();
    const firstFocusable = m.querySelector('input, textarea, select, button');
    if (firstFocusable && _activeFocusSurface() === m) firstFocusable.focus();

    // The close action is the single cleanup path.  In particular, Mesh's
    // one-time invitation display attaches its secret-destruction handler to
    // this control, so Escape must invoke the control rather than hiding the
    // overlay directly.
    m.onkeydown = event => {
        if (event.key !== 'Escape') return;
        const close = m.querySelector('[data-action="close-modal"]');
        if (!close) return;
        event.preventDefault();
        close.click();
    };

    if (btnLabel && onConfirm) {
        const confirmBtn = document.getElementById('modalConfirmBtn');
        confirmBtn.addEventListener('click', async () => {
            // A hidden, replaced or released dialog's confirm control is inert.
            if (generation !== _modalGeneration || m.style.display !== 'flex') return;
            // Disabling a focused button can move focus outside the dialog.
            m.querySelector('.modal-card')?.focus({ preventScroll: true });
            confirmBtn.disabled = true;
            const original = confirmBtn.textContent;
            confirmBtn.textContent = 'Working…';
            try {
                const ok = await onConfirm();
                if (ok && generation === _modalGeneration) closeModal();
            } finally {
                if (confirmBtn.isConnected) {
                    confirmBtn.disabled = false;
                    confirmBtn.textContent = original;
                }
            }
        });
    }
}

function closeModal() {
    HivemindLegacyHost.rulesUI.editor(null);
    _modalGeneration += 1;
    const m = document.getElementById('adminModal');
    if (m) m.style.display = 'none';
    _syncInteractionSurfaces();
    const returnFocus = _modalReturnFocus;
    _modalReturnFocus = null;
    if (_visibleFocusTarget(returnFocus)) returnFocus.focus();
    else {
        const surface = _activeFocusSurface();
        const fallback = surface ? surface.querySelector('input, button, a[href]') : document.getElementById('content');
        if (fallback) fallback.focus();
    }
}

// Complete disposal (logout, session expiry, host teardown): the dialog node,
// its handlers and its return-focus target are dropped and every pending
// confirm continuation becomes stale. Focus is not restored into a surface
// that is being torn down.
function disposeModal() {
    HivemindLegacyHost.rulesUI.editor(null);
    _modalGeneration += 1;
    _modalReturnFocus = null;
    const m = document.getElementById('adminModal');
    if (m) {
        m.onkeydown = null;
        m.remove();
    }
    _syncInteractionSurfaces();
}

// Fail closed when a mount that may own the visible dialog is disposed: a
// flow opened during its lifetime is closed through its close control, the
// single cleanup path (Mesh's one-time secret), so its confirm becomes inert.
function _releaseDialogOpenedSince(since) {
    const m = document.getElementById('adminModal');
    if (!m || m.style.display !== 'flex' || _modalFlowStart <= since) return;
    const close = m.querySelector('[data-action="close-modal"]');
    if (close) close.click();
    else closeModal();
}

// showDestructiveModal({title, bodyHtml, verb, danger, typedConfirmation})
// Typed-confirmation destructive variant (contract §2.4.6/D10): the Danger
// confirm button stays disabled until the input strictly (case-sensitive)
// equals typedConfirmation.
function showDestructiveModal(opts) {
    const { title, bodyHtml, verb, typedConfirmation, onConfirm } = opts;
    const challenge = esc(String(typedConfirmation ?? ''));
    const body = `
        <div class="destructive-summary">${bodyHtml || ''}</div>
        <div class="form-group">
            <label class="form-label" for="destructiveConfirmInput">Type <code class="typed-challenge">&quot;${challenge}&quot;</code> to confirm</label>
            <input class="form-input mono" id="destructiveConfirmInput" autocomplete="off" data-1p-ignore data-lpignore="true">
        </div>`;
    showModal(title, body, verb || 'Delete', async () => onConfirm && onConfirm());

    // showModal()'s 4-arg signature is frozen (§2.3.4) and always renders a
    // neutral primary confirm button — the destructive variant (§2.4.6,
    // §7.4.4: Critical Red family, alert-icon header) is applied here as a
    // post-render adjustment, without touching showModal itself.
    const header = document.querySelector('#adminModal .modal-header');
    const headerTitle = document.getElementById('modalTitle');
    if (header && headerTitle && !header.querySelector('.modal-header-icon')) {
        header.classList.add('modal-header--danger');
        const iconSpan = document.createElement('span');
        iconSpan.className = 'modal-header-icon';
        iconSpan.setAttribute('aria-hidden', 'true');
        iconSpan.innerHTML = icon('alert');
        header.insertBefore(iconSpan, headerTitle);
    }

    const input = document.getElementById('destructiveConfirmInput');
    const confirmBtn = document.getElementById('modalConfirmBtn');
    if (!input || !confirmBtn) return;
    confirmBtn.classList.remove('btn-primary');
    confirmBtn.classList.add('btn-danger');
    confirmBtn.disabled = true;
    input.addEventListener('input', () => {
        confirmBtn.disabled = input.value !== String(typedConfirmation ?? '');
    });
}

// ═══════════════ TOASTS (contract §2.4.8) ═══════════════

function showToast(kind, text) {
    if (typeof HivemindLegacyHost !== 'undefined' && (HivemindLegacyHost.dashboardView.toast(kind, String(text ?? ''))
        || HivemindLegacyHost.consolidationView.toast(kind, String(text ?? '')))) return;
    const stack = document.getElementById('toastStack');
    if (!stack) return;
    const sev = ['ok', 'warn', 'error'].includes(kind) ? kind : 'ok';
    const el = document.createElement('div');
    el.className = `toast toast-${sev}`;
    if (sev === 'error') el.setAttribute('role', 'alert');
    el.innerHTML = `${icon(sev === 'error' ? 'alert' : 'check')}<span class="toast-text">${esc(String(text ?? ''))}</span><button type="button" class="toast-close" aria-label="Dismiss">${icon('close')}</button>`;
    el.querySelector('.toast-close').addEventListener('click', () => el.remove());
    stack.appendChild(el);
    while (stack.children.length > 3) stack.removeChild(stack.firstElementChild);
    if (sev !== 'error') {
        setTimeout(() => { if (el.isConnected) el.remove(); }, 5000);
    }
}

// ═══════════════ LEGACY HOST LIFECYCLE (#1195, DESIGN/hivemind/ADMIN_LEGACY_HOST.md) ═══════════════
// One host per page. It owns the bootstrap choice, the route and nested
// fragment mounts, and the single #adminModal above. A mount carries its
// explicit view/space/session/route identity; disposal aborts its signal,
// removes the listeners and timers it registered and, for a route, ends the
// route epoch so every legacy continuation guarded by it becomes stale.

const HivemindLegacyHost = (() => {
    // The old default shell and the later React shell are mutually exclusive.
    // `<html data-hm-shell>` may pin the choice; otherwise the first owner wins.
    const BOOTSTRAP_OWNERS = Object.freeze({ 'legacy-shell': 'legacy', 'react-shell': 'react' });
    // Views that may be mounted as nested fragments, with their identity
    // checks. The Space frame itself is never a fragment: a host embeds the
    // Space sections it needs, never an implicit full Space Detail page.
    const FRAGMENT_VIEWS = Object.freeze({
        consolidation: params => params.embedded === true,
        operator: params => params.tab === 'backups' || params.tab === 'maintenance',
    });
    let bootstrapOwner = null;
    let nextMountId = 0;
    let routeMount = null;
    const fragments = new Set();

    function selectBootstrap(owner) {
        if (!Object.hasOwn(BOOTSTRAP_OWNERS, owner)) throw new TypeError('Unknown Portal bootstrap');
        if (bootstrapOwner !== null) return false;
        const root = document.documentElement;
        const pinned = root && typeof root.getAttribute === 'function' ? root.getAttribute('data-hm-shell') : null;
        if (pinned !== null && pinned !== BOOTSTRAP_OWNERS[owner]) return false;
        bootstrapOwner = owner;
        if (root && typeof root.setAttribute === 'function') root.setAttribute('data-hm-bootstrap', owner);
        return true;
    }

    function plainParams(params) {
        return params && typeof params === 'object' && !Array.isArray(params) ? { ...params } : null;
    }

    function createMount(kind, container, view, params, sessionGeneration, epoch) {
        const controller = typeof AbortController === 'function' ? new AbortController() : null;
        const listeners = [];
        const timers = new Set();
        const dialogSince = _modalGeneration;
        let disposed = false;
        const mount = {
            id: ++nextMountId,
            kind,
            view,
            // Identity snapshot; the view still receives its own params object.
            params: Object.freeze({ ...params }),
            spaceId: typeof params.spaceId === 'string' ? params.spaceId : null,
            sessionGeneration,
            epoch,
            container,
            signal: controller ? controller.signal : null,
            get disposed() { return disposed; },
            isCurrent() {
                return !disposed && sessionGenerationIsCurrent(sessionGeneration) && AdminRouter.epoch === epoch;
            },
            listen(target, type, listener, options) {
                if (disposed || !target || typeof target.addEventListener !== 'function') return () => {};
                target.addEventListener(type, listener, options);
                const entry = { target, type, listener, options };
                listeners.push(entry);
                return () => {
                    const index = listeners.indexOf(entry);
                    if (index < 0) return;
                    listeners.splice(index, 1);
                    target.removeEventListener(type, listener, options);
                };
            },
            setTimeout(callback, delay) {
                if (disposed) return null;
                const id = setTimeout(() => {
                    timers.delete(id);
                    if (mount.isCurrent()) callback();
                }, delay);
                timers.add(id);
                return id;
            },
            clearTimeout(id) {
                if (!timers.delete(id)) return;
                clearTimeout(id);
            },
            // `releaseDialog: false` is reserved for the hash router and session
            // teardown, which keep the historical dialog behavior.
            dispose({ clear = true, endRoute = true, releaseDialog = true } = {}) {
                if (disposed) return;
                disposed = true;
                if (controller) controller.abort();
                for (const entry of listeners.splice(0)) {
                    entry.target.removeEventListener(entry.type, entry.listener, entry.options);
                }
                for (const id of timers) clearTimeout(id);
                timers.clear();
                if (kind === 'route') {
                    for (const fragment of [...fragments]) {
                        if (fragment.epoch === epoch) fragment.dispose({ clear: false, endRoute: false, releaseDialog: false });
                    }
                    if (routeMount === mount) routeMount = null;
                } else {
                    fragments.delete(mount);
                }
                // Ending a still-current mount ends its epoch: every legacy
                // continuation guarded by it (pending confirms, their follow-up
                // dialogs and reads) and its refresh registration become stale.
                // The router advances the epoch itself, exactly once per route.
                if (endRoute && AdminRouter.epoch === epoch) {
                    _epoch += 1;
                    if (typeof PortalRefresh !== 'undefined') PortalRefresh.clearRoute();
                }
                if (releaseDialog) _releaseDialogOpenedSince(dialogSince);
                if (clear && container && typeof container.replaceChildren === 'function') container.replaceChildren();
            },
        };
        return mount;
    }

    function mountContext(mount) {
        return { ..._ctx(), epoch: mount.epoch, mount, signal: mount.signal };
    }

    // Route transition, for the hash router and for a host route that is not
    // a legacy route (the later React Space frame): the previous route and
    // every fragment are disposed without clearing their containers, the
    // epoch advances and the refresh registration is dropped before anything
    // paints. Returns the identity that new fragments must present. The hash
    // router passes `releaseDialog: false`: a legacy route change never closed
    // the dialog, and legacy confirms stay guarded by the route epoch.
    function beginRoute({ releaseDialog = true } = {}) {
        if (routeMount) routeMount.dispose({ clear: false, endRoute: false, releaseDialog });
        for (const fragment of [...fragments]) fragment.dispose({ clear: false, endRoute: false, releaseDialog });
        _epoch += 1;
        if (typeof PortalRefresh !== 'undefined') PortalRefresh.clearRoute();
        return Object.freeze({ epoch: _epoch, sessionGeneration: currentSessionGeneration() });
    }

    function renderRoute(container, view, params, renderFn) {
        const mount = createMount('route', container, view, params, currentSessionGeneration(), _epoch);
        routeMount = mount;
        try {
            if (view !== 'space-detail' || !spaceBase.renderPublic(container, params, mountContext(mount))) {
                renderFn(container, params, mountContext(mount));
            }
        } catch {
            // A partially mounted view may already own listeners, requests or
            // dialogs. Fence and dispose it before replacing its presentation.
            mount.dispose({ clear: false });
            if (!routeFailure.show(container, "Couldn't load this view", '', 'danger')) {
                container.innerHTML = stateError({ title: "Couldn't load this view" });
            }
        }
        return mount;
    }

    // Logout, session expiry or a current-session 401 already advanced the
    // session generation and the epoch; the live mounts are torn down so
    // their listeners, timers and signals do not outlive the session.
    function endSession() {
        if (routeMount) routeMount.dispose({ clear: false, endRoute: false, releaseDialog: false });
        for (const fragment of [...fragments]) fragment.dispose({ clear: false, endRoute: false, releaseDialog: false });
    }

    // Public route mount for a host that is not the hash router (the later
    // React shell): explicit view, params and session generation.
    function mountRoute(container, identity) {
        const { view, sessionGeneration } = identity || {};
        const params = plainParams(identity && identity.params);
        const renderFn = typeof view === 'string' ? AdminViews.get(view) : null;
        if (!container || !params || !renderFn || !sessionGenerationIsCurrent(sessionGeneration)) return null;
        AdminRouter._setCurrent({ view, params, raw: '' });
        beginRoute();
        return renderRoute(container, view, params, renderFn);
    }

    function mountFragment(container, identity) {
        const { view, sessionGeneration, epoch } = identity || {};
        const params = plainParams(identity && identity.params);
        if (!container || !params || typeof view !== 'string' || !Object.hasOwn(FRAGMENT_VIEWS, view)) return null;
        if (typeof params.spaceId !== 'string' || !SPACE_ID_RE.test(params.spaceId) || !FRAGMENT_VIEWS[view](params)) return null;
        if (!sessionGenerationIsCurrent(sessionGeneration) || epoch !== AdminRouter.epoch) return null;
        const renderFn = AdminViews.get(view);
        if (!renderFn) return null;
        // Fragments belong to a host route (beginRoute), never beside a live
        // legacy route, which renders or embeds these sections itself. One
        // live fragment per host route: the fragment owns that epoch, so its
        // disposal can end every continuation it started without affecting
        // another live mount, and no second copy can duplicate element IDs.
        if (routeMount && routeMount.isCurrent()) return null;
        for (const fragment of [...fragments]) {
            if (!fragment.isCurrent()) fragment.dispose({ clear: false });
            else return null;
        }
        const mount = createMount('fragment', container, view, params, sessionGeneration, epoch);
        fragments.add(mount);
        try {
            renderFn(container, params, mountContext(mount));
        } catch (error) {
            mount.dispose({ clear: false });
            throw error;
        }
        return mount;
    }

    function activeMounts() {
        return [routeMount, ...fragments].filter(mount => mount && mount.isCurrent()).map(mount => ({
            id: mount.id, kind: mount.kind, view: mount.view, spaceId: mount.spaceId,
            sessionGeneration: mount.sessionGeneration, epoch: mount.epoch,
        }));
    }

    // Named shared contracts consumed by every legacy view (#1195 inventory).
    // Getters resolve at use, so script order cannot freeze a stale binding.
    const contracts = Object.freeze(Object.defineProperties({}, {
        esc: { get: () => esc, enumerable: true },
        icon: { get: () => icon, enumerable: true },
        pageHeader: { get: () => pageHeader, enumerable: true },
        panel: { get: () => panel, enumerable: true },
        dataTable: { get: () => dataTable, enumerable: true },
        pill: { get: () => pill, enumerable: true },
        copyable: { get: () => copyable, enumerable: true },
        showModal: { get: () => showModal, enumerable: true },
        showDestructiveModal: { get: () => showDestructiveModal, enumerable: true },
        showToast: { get: () => showToast, enumerable: true },
        registerAction: { get: () => registerAction, enumerable: true },
        AdminRouter: { get: () => AdminRouter, enumerable: true },
        callTool: { get: () => callTool, enumerable: true },
        cache: { get: () => cache, enumerable: true },
        fmtTimestamp: { get: () => fmtTimestamp, enumerable: true },
    }));

    // Session authority for the React shell (#1196), which cannot assign this
    // script's bindings: the same generation counter, cookie-mutation lock,
    // identity and caches the old shell uses. No new session semantics.
    const session = Object.freeze({
        current: () => currentSessionGeneration(),
        isCurrent: generation => sessionGenerationIsCurrent(generation),
        begin: () => _beginSessionGeneration(),
        invalidate: () => _invalidateSessionGeneration(),
        beginCookieMutation: () => _beginSessionCookieMutation(),
        endCookieMutation: () => _endSessionCookieMutation(),
        cookieMutationPending: () => _sessionCookieMutationPending,
        identity: () => _currentIdentity,
        setIdentity(identity) {
            _currentIdentity = identity && typeof identity === 'object' && !Array.isArray(identity) ? identity : {};
        },
        resetCaches: () => _resetCaches(),
    });

    // Space frame owner of the React document (#1197): the React shell renders
    // the breadcrumb, name, counts, status and section tabs, and Space Detail
    // publishes that frame's state instead of rendering it. Only the React
    // bootstrap may attach, once; the legacy document never has an owner.
    let spaceFrameOwner = null;
    const spaceFrame = Object.freeze({
        attach(owner) {
            if (bootstrapOwner !== 'react-shell' || spaceFrameOwner !== null) return false;
            if (!owner || typeof owner.update !== 'function' || typeof owner.activeTabId !== 'function') return false;
            spaceFrameOwner = owner;
            return true;
        },
        external: () => spaceFrameOwner !== null,
        publish(state) {
            if (spaceFrameOwner && state && typeof state === 'object') spaceFrameOwner.update(Object.freeze({ ...state }));
        },
        activeTabId() {
            const id = spaceFrameOwner ? spaceFrameOwner.activeTabId() : '';
            return typeof id === 'string' ? id : '';
        },
    });

    // Presentation only; the existing Rules controller retains all authority.
    let rulesOwner = null;
    const rulesUI = Object.freeze({
        attach(owner) {
            if (bootstrapOwner !== 'react-shell' || rulesOwner || !owner
                || typeof owner.panel !== 'function' || typeof owner.editor !== 'function') return false;
            rulesOwner = owner;
            return true;
        },
        external: () => rulesOwner !== null,
        panel: state => { if (rulesOwner) rulesOwner.panel(state); },
        editor: state => { if (rulesOwner) rulesOwner.editor(state); },
    });

    // LONG overview and ontology owner of the React document (#1202): the
    // React shell draws the connection, volume, automation, watermark and
    // ontology definition presentations, and Space Detail keeps every read,
    // derivation, permission and control, handing the owner display-ready
    // view-models in placeholders. Only the React bootstrap may attach, once;
    // the legacy document never has an owner.
    let longViewOwner = null;
    const longView = Object.freeze({
        attach(owner) {
            if (bootstrapOwner !== 'react-shell' || longViewOwner !== null) return false;
            if (!owner || typeof owner !== 'object') return false;
            longViewOwner = owner;
            return true;
        },
        external: () => longViewOwner !== null,
        dialog(view) {
            if (typeof longViewOwner?.dialog === 'function') longViewOwner.dialog(view && typeof view === 'object' ? Object.freeze({ ...view }) : null);
        },
    });

    // Presentation only: the selected React bootstrap commits before the
    // legacy Join controller looks up and binds its existing DOM controls.
    let meshJoinOwner = null;
    const meshJoin = Object.freeze({
        attach(owner) {
            if (bootstrapOwner !== 'react-shell' || meshJoinOwner !== null
                || !owner || typeof owner.render !== 'function' || typeof owner.sync !== 'function') return false;
            meshJoinOwner = owner;
            return true;
        },
        external: () => meshJoinOwner !== null,
        render(view) { if (meshJoinOwner) meshJoinOwner.render(view); },
        sync(view) { if (meshJoinOwner) meshJoinOwner.sync(view); },
    });

    // #1204: presentation only. The existing Space controller owns every read,
    // cancellation and refresh budget. The legacy entry never attaches an owner.
    let jobsViewOwner = null;
    const jobsView = Object.freeze({
        attach(owner) {
            if (bootstrapOwner !== 'react-shell' || jobsViewOwner !== null) return false;
            if (!owner || typeof owner.update !== 'function') return false;
            jobsViewOwner = owner;
            return true;
        },
        external: () => jobsViewOwner !== null,
        publish(state) {
            if (jobsViewOwner && state && typeof state === 'object') jobsViewOwner.update(Object.freeze({ ...state }));
        },
    });

    // Route errors retain the router's ownership; React supplies only the presentation.
    let routeFailureOwner = null;
    const routeFailure = Object.freeze({
        attach(owner) {
            if (bootstrapOwner !== 'react-shell' || routeFailureOwner || typeof owner?.show !== 'function') return false;
            routeFailureOwner = owner;
            return true;
        },
        show(container, title, message, status = 'warning') {
            if (!routeFailureOwner) return false;
            container.replaceChildren();
            routeFailureOwner.show(container, title, message, status);
            return true;
        },
    });

    // #1199: the Dashboard controller keeps every read and session guard.
    // Only the React entry may own its complete presentation.
    let dashboardViewOwner = null;
    const dashboardView = Object.freeze({
        attach(owner) {
            if (bootstrapOwner !== 'react-shell' || dashboardViewOwner !== null) return false;
            if (!owner || typeof owner !== 'object' || typeof owner.update !== 'function') return false;
            dashboardViewOwner = owner;
            return true;
        },
        external: () => dashboardViewOwner !== null,
        launcher: () => typeof dashboardViewOwner?.launcher === 'function' ? dashboardViewOwner.launcher() : null,
        toast: (kind, text) => typeof dashboardViewOwner?.toast === 'function' && dashboardViewOwner.toast(kind, text) === true,
        publish(view) {
            if (dashboardViewOwner && view && typeof view === 'object') dashboardViewOwner.update(Object.freeze({ ...view }));
        },
    });

    // #1197 recovery: the Spaces list and the Space Detail Memory, Active work
    // and frame regions keep every read, guard and action in their legacy
    // controllers; only the React entry may own their presentation, once.
    function presentationSurface() {
        let owner = null;
        return Object.freeze({
            attach(candidate) {
                if (bootstrapOwner !== 'react-shell' || owner !== null) return false;
                if (!candidate || typeof candidate !== 'object' || typeof candidate.update !== 'function') return false;
                owner = candidate;
                return true;
            },
            external: () => owner !== null,
            publish(view) {
                if (owner && view && typeof view === 'object') owner.update(Object.freeze({ ...view }));
            },
        });
    }
    const spacesView = presentationSurface();
    const spaceView = presentationSurface();
    // #1510: dormant production composition port. Only the selected bootstrap
    // supplies its renderer. It registers no view or public hash route.
    let spaceBaseOwner = null;
    const spaceBase = Object.freeze({
        attach(owner) {
            if (bootstrapOwner !== 'react-shell' || spaceBaseOwner !== null) return false;
            if (!owner || typeof owner.render !== 'function') return false;
            spaceBaseOwner = owner;
            return true;
        },
        render(container, params, ctx, composition) {
            return spaceBaseOwner ? spaceBaseOwner.render(container, params, ctx, composition) : null;
        },
        renderPublic(container, params, ctx) {
            return spaceBaseOwner?.renderPublic?.(container, params, ctx) === true;
        },
        transition(matched) {
            return spaceBaseOwner?.transition?.(matched) === true;
        },
    });
    const configurationView = presentationSurface();
    // #1875: presentation only. views-mesh.js owns every Mesh read, guard,
    // confirmation and the one-time invitation secret, which never enters
    // a published view.
    const meshWorkspace = presentationSurface();
    const backupsView = presentationSurface();
    // #1874: the global Maintenance route publishes only its choose-space container.
    const maintenanceView = presentationSurface();
    // #1682: Account and Users & Groups. Their native client owns every read and
    // action; the route only publishes the empty container it renders into.
    const identityView = presentationSurface();
    // #1482: Audit. views-audit.js keeps the request, the identity gate, the
    // route/session guards and the payload; the owner only draws its model.
    const auditView = presentationSurface();

    // Consolidation view owner of the React document (#1198): the React shell
    // draws the whole Consolidation screen from the snapshots the view
    // publishes (the view keeps every read, guard and action), and the shared
    // tiles and job inspector body from display-ready view-models directly.
    // Only the React bootstrap may attach, once; the legacy document never
    // has an owner.
    let consolidationViewOwner = null;
    const consolidationView = Object.freeze({
        attach(owner) {
            if (bootstrapOwner !== 'react-shell' || consolidationViewOwner !== null) return false;
            if (!owner || typeof owner !== 'object') return false;
            consolidationViewOwner = owner;
            return true;
        },
        external: () => consolidationViewOwner !== null,
        launcher: () => typeof consolidationViewOwner?.launcher === 'function' ? consolidationViewOwner.launcher() : null,
        toast: (kind, text) => typeof consolidationViewOwner?.toast === 'function' && consolidationViewOwner.toast(kind, text) === true,
        publish(view) {
            if (typeof consolidationViewOwner?.update === 'function' && view && typeof view === 'object') consolidationViewOwner.update(Object.freeze({ ...view }));
        },
    });

    // Documents catalogue owner of the React document (#1203): the React shell
    // draws the whole Documents panel (filters, catalogue, states, pager and the
    // detail Drawer) from the state Space Detail publishes. Space Detail keeps
    // every read, filter, cursor and action; the owner only draws, reports the
    // draft filters it holds and calls back to close the inspector. Only the
    // React bootstrap may attach, once; the legacy document never has an owner.
    let documentsViewOwner = null;
    const documentsView = Object.freeze({
        attach(owner) {
            if (bootstrapOwner !== 'react-shell' || documentsViewOwner !== null) return false;
            if (!owner || typeof owner !== 'object' || typeof owner.update !== 'function' || typeof owner.filters !== 'function') return false;
            documentsViewOwner = owner;
            return true;
        },
        external: () => documentsViewOwner !== null,
        publish(state) {
            if (documentsViewOwner && state && typeof state === 'object') documentsViewOwner.update(Object.freeze({ ...state }));
        },
        // The filter drafts the owner holds, or null when it has none to report.
        filters: () => (documentsViewOwner ? documentsViewOwner.filters() : null),
    });

    // Graph explorer owner of the React document (#1205): the React shell draws
    // the controls, search results, legend and node details around the Graph
    // engine, which Space Detail keeps (layout, SVG canvas, pan/zoom, selection)
    // and mounts into the canvas host the owner provides. `publish` hands a
    // display-ready view-model for one mount and must commit before it returns,
    // so the engine can mount and restore focus; `withdraw` drops that mount's
    // draw. Only the React bootstrap may attach, once; the legacy document never
    // has an owner and keeps its own markup.
    let graphViewOwner = null;
    const graphView = Object.freeze({
        attach(owner) {
            if (bootstrapOwner !== 'react-shell' || graphViewOwner !== null) return false;
            if (!owner || typeof owner !== 'object' || typeof owner.update !== 'function' || typeof owner.withdraw !== 'function') return false;
            graphViewOwner = owner;
            return true;
        },
        external: () => graphViewOwner !== null,
        publish(view) {
            if (graphViewOwner && view && typeof view === 'object') graphViewOwner.update(Object.freeze({ ...view }));
        },
        withdraw(mount) {
            if (graphViewOwner && mount) graphViewOwner.withdraw(mount);
        },
    });

    return Object.freeze({
        rulesUI,
        contracts,
        session,
        spaceFrame,
        longView,
        meshJoin,
        meshWorkspace,
        jobsView,
        routeFailure,
        dashboardView,
        spacesView,
        spaceView,
        spaceBase,
        configurationView,
        backupsView,
        maintenanceView,
        identityView,
        auditView,
        consolidationView,
        documentsView,
        graphView,
        selectBootstrap,
        bootstrapOwner: () => bootstrapOwner,
        endSession,
        beginRoute,
        mountRoute,
        mountFragment,
        activeMounts,
        disposeModal,
        modalGeneration: () => _modalGeneration,
        _renderRoute: renderRoute,
    });
})();
