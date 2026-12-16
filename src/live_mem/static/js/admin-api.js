/**
 * Live Memory Admin — API layer (cookie HttpOnly auth, same as /live)
 *
 * Global client rules (contract §5.0): callTool() is the single funnel for
 * every /api/tool call. Before any caller reads `status`, it applies, in
 * order: (1) the 512 KB truncation guard, (2) the 429 rate-limit guard,
 * (3) the read-only 403 guard. The 401 and response paths are also bound to
 * the browser-session generation that started the request.
 */

// The server puts the startup context in the entry document. It is a
// precondition, never identity: the backend still authenticates each request.
let _deploymentContext = document.documentElement?.dataset?.hivemindAuth
    ? document.documentElement.dataset.hivemindAuth + ':' + document.documentElement.dataset.hivemindEpoch : null;
let _deploymentChanging = false;
function deploymentContextHeaders() {
    return _deploymentContext ? { 'X-Hivemind-Context': _deploymentContext } : {};
}
// #1592: a state-changing Portal request under the browser session carries
// that session's own CSRF value; the HttpOnly session cookie never leaves it.
function sessionCsrfHeaders() {
    const value = document.cookie.split(';').map(item => item.trim())
        .find(item => item.startsWith('__Host-hivemind_csrf='));
    return value ? { 'X-Hivemind-CSRF': value.slice('__Host-hivemind_csrf='.length) } : {};
}
function deploymentIsLocal() {
    return !!_deploymentContext && _deploymentContext.startsWith('off:');
}
function _deploymentChanged() {
    if (_deploymentChanging) return;
    _deploymentChanging = true;
    // Wipe synchronously before reload: no late response may paint the old
    // owner's data while the browser fetches the new deployment document.
    showLogin('Deployment mode changed. Reloading…');
    location.reload();
}
function observeDeploymentResponse(response) {
    const mode = response.headers.get('X-Hivemind-Mode');
    const epoch = response.headers.get('X-Hivemind-Epoch');
    if (!['on', 'off'].includes(mode) || !/^(0|[1-9][0-9]*)$/.test(epoch || '')) return;
    const next = mode + ':' + epoch;
    if (_deploymentContext && _deploymentContext !== next) {
        _deploymentChanged();
        throw new Error('Stale deployment context');
    }
    _deploymentContext = next;
    try { localStorage.setItem('hivemind.portal.context', next); } catch (_) { /* optional cross-tab hint */ }
}
window.addEventListener('storage', event => {
    if (event.key === 'hivemind.portal.context' && event.newValue && _deploymentContext
        && event.newValue !== _deploymentContext) _deploymentChanged();
});
window.addEventListener('focus', () => { if (_deploymentContext && !_deploymentChanging) void adminHealth({ timeoutMs: 10000 }); });
document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && _deploymentContext && !_deploymentChanging) void adminHealth({ timeoutMs: 10000 });
});

async function adminLogin(token) {
    const r = await fetch('/api/login', {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', ...deploymentContextHeaders() },
        body: JSON.stringify({ token }),
        signal: AbortSignal.timeout(10000),
    });
    observeDeploymentResponse(r);
    if (r.status === 401) return { status: 'error', message: 'Invalid token' };
    try { return await r.json(); } catch { return { status: 'error', message: 'Bad response' }; }
}

async function adminLogout() {
    try { await fetch('/api/logout', { method: 'POST', credentials: 'same-origin', signal: AbortSignal.timeout(10000) }); } catch {}
}

// Anonymous GET /health (§18.3). `timeoutMs` bounds the read; a network
// failure, an abort or a non-JSON body resolves to `{}`, never throws.
async function adminHealth({ timeoutMs = 0 } = {}) {
    const controller = timeoutMs > 0 && typeof AbortController === 'function' ? new AbortController() : null;
    const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
    try {
        const r = await fetch('/health', controller ? { cache: 'no-store', signal: controller.signal } : { cache: 'no-store' });
        observeDeploymentResponse(r);
        return await r.json();
    } catch { return {}; }
    finally { if (timer !== null) clearTimeout(timer); }
}

/**
 * Call an MCP tool via POST /api/tool.
 * Auth cookie is attached automatically by the browser.
 * `signal` (optional, #1195) lets a disposed mount abort its own request. An
 * abort rejects with the AbortError and is never retried: for a mutation it
 * is not proof that the server did not apply the request.
 */
/** #1665: announce a step-up refusal to the shell and give the caller its one message. */
function stepUpRequired(action) {
    try { window.dispatchEvent(new CustomEvent('hivemind:step-up-required', { detail: { action } })); } catch {}
    return { status: 'error', code: 'step_up_required', message: 'Confirm your identity to continue. Nothing was changed.' };
}

async function callTool(toolName, args = {}, { signal } = {}) {
    // Bind this request to the exact authenticated browser session that
    // launched it. A response can arrive after logout + re-login, when the
    // HttpOnly cookie already belongs to a different operator. In particular,
    // a late 401 from the old request must not wipe the newer session.
    const requestSessionGeneration = currentSessionGeneration();
    let r;
    try {
        r = await fetch('/api/tool', {
            method: 'POST', credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json', ...deploymentContextHeaders(), ...sessionCsrfHeaders() },
            body: JSON.stringify({ tool: toolName, arguments: args }),
            ...(signal ? { signal } : {}),
        });
    } catch (e) {
        if (!sessionGenerationIsCurrent(requestSessionGeneration)) {
            throw new Error('Stale session');
        }
        throw e;
    }

    observeDeploymentResponse(r);

    if (r.status === 401) {
        if (sessionGenerationIsCurrent(requestSessionGeneration)) {
            showLogin('Session expired.');
        }
        throw new Error('Unauthorized');
    }

    // A successful or typed-error response from an older cookie owner is just
    // as stale as an old 401. Drop it at the shared funnel so even a view that
    // forgets its own post-await guard cannot consume cross-session data.
    if (!sessionGenerationIsCurrent(requestSessionGeneration)) {
        throw new Error('Stale session');
    }

    // §5.0 truncation guard — checked before any status/JSON handling.
    // ResponseLimitMiddleware injects either the header or (when it still
    // manages to emit a JSON body) the _truncated flag.
    if (r.headers.get('X-Response-Truncated') === 'true') {
        return {
            status: 'truncated',
            message: "Response exceeded the console's 512 KB limit — use an MCP client for this operation.",
        };
    }

    // §5.0 rate-limit guard — no automatic retry, ever.
    if (r.status === 429) {
        return {
            status: 'rate_limited',
            message: 'Rate limited by the gateway — retry in a moment',
        };
    }

    let text;
    try {
        text = await r.text();
    } catch (e) {
        if (!sessionGenerationIsCurrent(requestSessionGeneration)) {
            throw new Error('Stale session');
        }
        if (e && e.name === 'AbortError') throw e;
        return { status: 'error', transport_unconfirmed: true, message: 'Invalid JSON: ' + e.message };
    }
    if (!sessionGenerationIsCurrent(requestSessionGeneration)) {
        throw new Error('Stale session');
    }
    if (!text) return { status: 'error', transport_unconfirmed: true, message: 'Empty response' };

    let body;
    try {
        body = JSON.parse(text);
    } catch (e) {
        return { status: 'error', transport_unconfirmed: true, message: 'Invalid JSON: ' + e.message };
    }

    // §5.0 truncation guard, body-flag variant (belt-and-suspenders with
    // the header check above — either signal alone must trip this).
    if (body && body._truncated === true) {
        return {
            status: 'truncated',
            message: "Response exceeded the console's 512 KB limit — use an MCP client for this operation.",
        };
    }

    // #1665: the session may do this, but not before a fresh identity confirmation.
    // The shell opens its one step-up prompt; the action is never re-sent for the person.
    if (body && body.code === 'step_up_required') return stepUpRequired(toolName);

    // #1592/#1593: a function with no native path for the signed-in browser session
    // yet. It is neither a missing sign-in nor insufficient rights, so it is named
    // before the read-only guard, whose "write" test would otherwise swallow it
    // whenever the tool name contains that word. No token or second login helps.
    if (r.status === 403 && body && body.code === 'auth17_session_unavailable') {
        return { status: 'error', code: 'auth17_session_unavailable',
            message: 'Not available yet with your sign-in.' };
    }

    // §5.0 read-only guard — ADM-06 shape: 403 + "write" in the message. Since
    // v1.7.0 a read token has a read-only session (§17.8) and only reaches this
    // for a refused tool, so the copy names the permission, not /live.
    if (r.status === 403 && typeof body.message === 'string' && body.message.toLowerCase().includes('write')) {
        return {
            status: 'read_only',
            message: "Not available with this token's permissions.",
        };
    }

    return body;
}

/**
 * Check if current session is valid (cookie present & working).
 */
async function checkSession() {
    try {
        const r = await fetch('/api/spaces', { credentials: 'same-origin', cache: 'no-store', headers: deploymentContextHeaders() });
        observeDeploymentResponse(r);
        if (r.status === 401) return null;
        const data = await r.json();
        return data.status === 'ok' ? data : null;
    } catch { return null; }
}

/**
 * Project Mesh admin control plane — /api/admin/mesh/* (P10-4). A distinct
 * REST surface from /api/tool: mesh_admin.py's own docstring is explicit
 * that the console consumes this "never an MCP mesh_* tool" (no ADM-06
 * read-only-token shape — mesh_admin.py has no such concept), but it is
 * bound to the browser-session generation exactly like callTool(), and
 * ResponseLimitMiddleware wraps every route including /api/admin/mesh/*
 * (src/live_mem/server.py: applied after MeshAdminMiddleware in the stack,
 * so it is the outermost layer), so the same truncation guard callTool()
 * applies is required here too — a large pairing/members list can be cut by
 * the shared 512 KB limit exactly like any other response.
 */
async function _meshFetch(path, opts = {}) {
    // Bind this request to the exact authenticated browser session that
    // launched it — same race callTool() guards against: a Mesh request from
    // session A can resolve with 401 after logout + re-login to session B,
    // and a bare showLogin() here would wipe B for A's stale failure.
    const requestSessionGeneration = currentSessionGeneration();
    let r;
    try {
        r = await fetch('/api/admin/mesh/' + path, { credentials: 'same-origin', ...opts,
            headers: { ...opts.headers, ...deploymentContextHeaders(), ...sessionCsrfHeaders() } });
    } catch {
        if (!sessionGenerationIsCurrent(requestSessionGeneration)) {
            return { status: 'error', message: 'Stale session' };
        }
        // No response: the request may or may not have been applied.
        return { status: 'error', transport_unconfirmed: true, message: 'Server unreachable' };
    }
    observeDeploymentResponse(r);
    if (r.status === 401) {
        if (sessionGenerationIsCurrent(requestSessionGeneration)) {
            showLogin('Session expired.');
        }
        return { status: 'error', message: 'Unauthorized' };
    }
    // A successful or typed-error response from an older cookie owner is just
    // as stale as an old 401 — drop it here so a caller cannot consume
    // cross-session data even if it forgets its own post-await guard.
    if (!sessionGenerationIsCurrent(requestSessionGeneration)) {
        return { status: 'error', message: 'Stale session' };
    }
    // §5.0 truncation guard (header) — checked before any status/JSON handling,
    // mirroring callTool().
    if (r.headers.get('X-Response-Truncated') === 'true') {
        return {
            status: 'truncated',
            message: "Response exceeded the console's 512 KB limit — use an MCP client for this operation.",
        };
    }
    let body;
    try {
        body = await r.json();
    } catch {
        return { status: 'error', transport_unconfirmed: true, message: 'Invalid response' };
    }
    if (!sessionGenerationIsCurrent(requestSessionGeneration)) {
        return { status: 'error', message: 'Stale session' };
    }
    // §5.0 truncation guard (body-flag variant, belt-and-suspenders).
    if (body && body._truncated === true) {
        return {
            status: 'truncated',
            message: "Response exceeded the console's 512 KB limit — use an MCP client for this operation.",
        };
    }
    if (r.status === 403 && body?.code === 'step_up_required') {
        return { ...stepUpRequired('mesh:' + path), stepUp: true };
    }
    return body;
}

/** GET /api/admin/mesh/availability. Lightweight admin capability probe;
 * returns null on any failure or non-'ok' response. */
async function meshAdminAvailability() {
    const body = await _meshFetch('availability');
    return body && body.status === 'ok' ? body : null;
}

/** GET /api/admin/mesh/status. Returns null on any failure (network error,
 * non-JSON body, or a non-'ok' status) — callers use this as the single
 * authoritative readiness/status projection for the Mesh view, never a
 * fabricated {enabled:false} shape. */
async function meshAdminStatus() {
    // The source-readiness list is served in bounded pages (128 spaces each) bound to
    // one inventory snapshot: follow the cursor to the end, whatever the number of
    // spaces. If the inventory changes between pages the server answers
    // mesh_status_inventory_changed and the walk restarts from the first page; after
    // MESH_STATUS_RESTARTS consecutive changes the list is explicitly unavailable.
    // A failing page or a cursor that does not advance also leaves it unavailable
    // (never partial, never stale).
    const unavailable = (body, reason) => {
        const out = { ...body, source_readiness: [], eligible_spaces: [],
            source_readiness_unavailable: true, source_readiness_unavailable_reason: reason };
        delete out.source_readiness_next_cursor;
        return out;
    };
    let first = null;
    for (let restart = 0; restart <= MESH_STATUS_RESTARTS; restart += 1) {
        let body = await _meshFetch('status');
        if (!(body && body.status === 'ok')) {
            if (body && body.code === 'mesh_status_inventory_changed') continue;
            return first ? unavailable(first, 'mesh_status_inventory_unavailable') : null;
        }
        first = body;
        const seen = new Set();
        let cursor = body.source_readiness_next_cursor;
        let changed = false;
        while (cursor) {
            if (seen.has(cursor)) return unavailable(body, 'mesh_status_inventory_unavailable');
            seen.add(cursor);
            const next = await _meshFetch('status?source_cursor=' + encodeURIComponent(cursor));
            if (!(next && next.status === 'ok')) {
                if (next && next.code === 'mesh_status_inventory_changed') { changed = true; break; }
                return unavailable(body, 'mesh_status_inventory_unavailable');
            }
            body = { ...body, source_readiness: body.source_readiness.concat(next.source_readiness || []),
                eligible_spaces: body.eligible_spaces.concat(next.eligible_spaces || []),
                source_readiness_unavailable: next.source_readiness_unavailable === true,
                source_readiness_unavailable_reason: next.source_readiness_unavailable_reason || '' };
            cursor = next.source_readiness_next_cursor;
        }
        if (changed) continue;
        delete body.source_readiness_next_cursor;
        return body;
    }
    // Never invent a status when no first page ever succeeded.
    return first ? unavailable(first, 'mesh_status_inventory_changed') : null;
}
const MESH_STATUS_RESTARTS = 3;

/** GET /api/admin/mesh/source-readiness/<spaceId>. */
async function meshAdminSourceReadiness(spaceId) {
    return _meshFetch('source-readiness/' + encodeURIComponent(spaceId));
}

/** GET /api/admin/mesh/members/<spaceId>. */
async function meshAdminMembers(spaceId) {
    return _meshFetch('members/' + encodeURIComponent(spaceId));
}

/** POST /api/admin/mesh/invitation-preview. Read-only server validation of a
 * pasted invitation (#604); deliberately sends neither confirm nor the
 * one-time secret, which the server's closed request shape refuses. */
async function meshAdminInvitationPreview(invitation, sourceEndpoint) {
    return _meshFetch('invitation-preview', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ invitation, source_endpoint: sourceEndpoint }),
    });
}

/** GET /api/admin/mesh/approval/<pairId>. Read-only approval observation for
 * a claimed target pairing (#604) — never the mutating enroll action. */
async function meshAdminApproval(pairId) {
    return _meshFetch('approval/' + encodeURIComponent(pairId));
}

/** POST /api/admin/mesh/<action> with an explicit confirm:true (every
 * mutating Mesh admin action requires it server-side). */
async function meshAdminAction(action, args = {}) {
    return _meshFetch(action, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirm: true, ...args }),
    });
}

// Binary archive transfer uses the same cookie/session/deployment authority.
// No retry: a failed import response never proves that restoration did not start.
async function backupArchiveTransfer(backupId, file = null) {
    const generation = currentSessionGeneration();
    // A supplied 1.6 import is {space, long}: one closed multipart form whose
    // boundary the browser sets. A 1.7 complete archive stays a gzip body.
    const parts = file && !(file instanceof Blob) ? file : null;
    let body = file;
    if (parts) {
        body = new FormData();
        body.append('space', parts.space, parts.space.name || 'space.tar.gz');
        if (parts.long) body.append('long', parts.long, parts.long.name || 'long.tar.gz');
    }
    const response = await fetch('/api/backups/archive?backup_id=' + encodeURIComponent(backupId), {
        method: file ? 'POST' : 'GET', credentials: 'same-origin', cache: 'no-store',
        headers: { ...deploymentContextHeaders(), ...sessionCsrfHeaders(), ...(file ? {'X-Hivemind-Archive':'1', ...(parts ? {} : {'Content-Type':'application/gzip'})} : {'X-Hivemind-Archive':'check'}) },
        ...(file ? {body} : {}),
    });
    observeDeploymentResponse(response);
    if (!sessionGenerationIsCurrent(generation)) throw new Error('Stale session');
    if (response.status === 401) { showLogin('Session expired.'); throw new Error('Unauthorized'); }
    if (response.headers.get('X-Response-Truncated') === 'true') throw new Error('Archive transfer exceeded its limit.');
    if (response.status === 429) throw new Error('Rate limited. Refresh before retrying.');
    const result = await response.json();
    if (!sessionGenerationIsCurrent(generation)) throw new Error('Stale session');
    // Whatever the status: a refusal after the upload carries the same code.
    if (result && result.code === 'step_up_required') throw new Error(stepUpRequired('archive').message);
    if (!response.ok) throw new Error(result.message || result.code || 'Transfer refused.');
    if (!file) {
        // Let the browser stream an attachment to disk (also Firefox/Safari).
        // The final GET rechecks cookies, rights and the deployment precondition.
        const url = new URL(result.download_url, location.origin);
        if (url.origin !== location.origin || url.pathname !== '/api/backups/archive'
            || url.searchParams.get('backup_id') !== backupId) throw new Error('Invalid download response.');
        const link = Object.assign(document.createElement('a'), {href:url.href, target:'_blank', rel:'noopener'});
        document.body.append(link); link.click(); link.remove();
        return {downloadStarted:true};
    }
    return result;
}
