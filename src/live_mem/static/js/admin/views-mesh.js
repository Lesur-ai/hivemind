/**
 * Mesh view (P10-4, issue #192; one workspace since #1875) — routes #/mesh,
 * #/mesh/<space-id> and #/mesh/join/invitation[/<space-id>].
 *
 * Contract: DESIGN/hivemind/P10_DESIGN_PACK.md §3-§8, DESIGN/hivemind/PROJECT_MESH.md,
 * DESIGN/hivemind/P10_THREAT_MODEL.md (T5, T15), docs/adr/0024. Consumes ONLY the
 * `/api/admin/mesh/*` admin control plane (a distinct REST surface from `/api/tool`
 * — mesh_admin.py's own docstring: "never an MCP mesh_* tool"), never a `mesh_*`
 * MCP tool.
 *
 * Reconciliation note (documented deviation from the design pack's §6 aspirational
 * data-source matrix, since the shipped P10-3 backend has a narrower/different
 * shape — see CHANGELOG.md): `capabilities{}` is not a server field (reaching this
 * view at all already requires admin+enabled, so every mutating action is
 * inherently available — rendered as a plain statement, never a fabricated
 * per-action toggle); source readiness comes only from the server-owned
 * `source_readiness[]` predicate and its derived `eligible_spaces[]` projection —
 * the Create picker never guesses from `space_list`; `pending_actions[]` is
 * derived client-side from the real `pairings[]` state via
 * the state→action matrix below, never fabricated; the signed policy export
 * (`GET /spaces/<id>/policy-export`) has zero backend implementation anywhere and
 * ships as an explanatory absence, never a disabled button that would fire a
 * request (T15).
 *
 * #1875: #/mesh and #/mesh/<space-id> are one workspace. This controller owns
 * every read, guard, confirmation and the one-time secret; it publishes a
 * frozen view (workspace, selected space, members, dialog) through
 * HivemindLegacyHost.meshWorkspace and React renders it with DS components.
 * Row controls keep their data-action hooks; dialogs forward the operator's
 * values, which are validated again here before any request.
 *
 * The normal successful pairing is three actions across two administrators
 * (create → paste "invitation code" + accept → approve); bootstrap transfer and
 * the final acknowledgement are internal continuations of the accept step. The
 * v1.7.0 Join page (#604) previews the code server-side, creates or reuses the
 * blank target named by the signed invitation, watches approval through a
 * read-only endpoint while open, and then enrolls once. The "Complete
 * enrollment" affordance in the CLAIMED/AWAITING_ACKS target states remains the
 * explicit, re-entrant path after leaving the page or a step fails (never a
 * hidden retry the operator cannot see or drive).
 *
 * The invitation code bundles the four separate values create_invitation()
 * returns (secret, source_endpoint, invitation bytes, source_fingerprint is
 * display-only) into ONE copyable opaque string so accept stays a single paste —
 * no form ever asks the target administrator to type/edit an endpoint. It carries
 * the one-time secret and follows the exact same display-once/teardown discipline
 * as the former views-access.js token secret (#1740) (closure-only storage, zeroed on every exit
 * path, navigation-locked while displayed) — see _navLock* / _copySecret below.
 * The code never enters a published view: React renders an empty node and the
 * controller writes and clears its text through a stable ref callback.
 *
 * Escaping: the workspace publishes plain values and React renders them as
 * text; the legacy Join fallback still passes every dynamic value through esc().
 */
(function () {
    'use strict';

    const SPACE_ID_RE = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/;
    const SOURCE_STATE_TOKEN_RE = /^[0-9a-f]{64}$/;
    const SOURCE_READINESS_STATES = new Set([
        'local_only_can_prepare', 'preparing', 'prepare_recovery_required',
        'ready', 'busy', 'pairing_in_flight', 'mutation_in_progress',
        'insufficient_scope', 'multi_member', 'identity_mismatch', 'unavailable', 'unsafe',
        'resync_required', 'not_a_space',
    ]);

    // ─────────────── dialog generation & staleness ───────────────
    // The workspace shows at most one controller-owned dialog. Opening,
    // replacing or closing it advances the generation, so a late awaited
    // continuation of an earlier dialog can never act on a newer one.
    let _modalGen = 0;

    function _sessionIdentity() {
        return (typeof _ctx === 'function') ? _ctx().identity : null;
    }

    function _sessionEnded(sessionAtCall) {
        const overlay = document.getElementById('loginOverlay');
        if (overlay && !overlay.classList.contains('hidden')) return true;
        if (sessionAtCall === undefined) return false;
        if (typeof _ctx !== 'function') return false;
        const current = _ctx().identity;
        if (current === sessionAtCall) return false;
        // Activity renews presentation without rotating the native session.
        // Reference equality alone would discard the preview of that input.
        return !(current && sessionAtCall && current.auth_mode === 'browser'
            && sessionAtCall.auth_mode === 'browser'
            && typeof current.user_id === 'string' && current.user_id.length > 0
            && typeof current.session_id === 'string' && current.session_id.length > 0
            && current.user_id === sessionAtCall.user_id
            && current.session_id === sessionAtCall.session_id
            && current.operator_scope === sessionAtCall.operator_scope);
    }

    function _isStale(epochAtCall, genAtCall, sessionAtCall) {
        return AdminRouter.epoch !== epochAtCall
            || _modalGen !== genAtCall
            || _sessionEnded(sessionAtCall);
    }

    // Navigation lock for the one-time invitation-code display (mirrors
    // the former views-access.js one-time-secret nav lock): while the code is on screen,
    // Back/Forward and hash edits are reverted to this route so the secret is
    // never left rendered over a route the operator navigated to. Self-heals on
    // a session wipe via the captured session identity.
    let _navLock = null;
    let _invitationRequest = null;

    function _navLockAcquire() {
        const lock = {
            hash: location.hash,
            session: _sessionIdentity(),
            sessionGeneration: state.sessionGeneration,
        };
        _navLock = lock;
        return lock;
    }

    function _navLockRelease(lock) {
        if (_navLock === lock) _navLock = null;
    }

    // Browser activity renews the identity object without ending the
    // session; the lock follows the same continuity rule as _sessionEnded().
    function _navLockSessionCurrent(lock) {
        const overlay = document.getElementById('loginOverlay');
        if (overlay && !overlay.classList.contains('hidden')) return false;
        return !_sessionEnded(lock.session)
            && state.sessionGeneration === lock.sessionGeneration;
    }

    window.addEventListener('hashchange', () => {
        if (!_navLock || location.hash === _navLock.hash) return;
        if (!_navLockSessionCurrent(_navLock)) {
            _navLock = null;
            return;
        }
        location.hash = _navLock.hash;
    });

    function _copySecret(holder, epochAtCopy, genAtCopy, sessionAtCopy, copiedLabel) {
        function stale() {
            return !holder.value || _isStale(epochAtCopy, genAtCopy, sessionAtCopy);
        }
        function finish(ok) {
            if (stale()) return;
            const successLabel = copiedLabel || 'Copied';
            if (ok) { showToast('ok', successLabel); return; }
            const ta = document.createElement('textarea');
            ta.value = holder.value;
            ta.setAttribute('readonly', '');
            ta.style.position = 'fixed';
            ta.style.opacity = '0';
            document.body.appendChild(ta);
            ta.select();
            let copied = false;
            try { copied = document.execCommand('copy'); } catch { copied = false; }
            document.body.removeChild(ta);
            showToast(copied ? 'ok' : 'warn',
                copied ? successLabel : 'Copy failed — select the value and copy manually');
        }
        const value = holder.value;
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(value).then(() => finish(true)).catch(() => finish(false));
        } else {
            finish(false);
        }
    }

    // ─────────────────────────── permission helpers ───────────────────────────

    function isAdmin(identity) {
        return !!(identity && ((identity.auth_mode === 'browser' && identity.operator_scope === 'deployment_operator')
            || (Array.isArray(identity.permissions) && identity.permissions.includes('admin'))));
    }

    // Source readiness is server-owned. These helpers validate/project the
    // documented response shape but never infer eligibility from hive labels,
    // local space metadata, or pairing state in the browser.
    function sourceReadinessUnavailable(status) {
        return !!(status && status.source_readiness_unavailable === true);
    }

    function sourceReadinessUnavailableNotice(status) {
        // Map only the closed server contract to fixed operator copy. Never
        // render source_readiness_unavailable_reason: it is diagnostic input,
        // not trusted display text.
        const inventoryLimitExceeded = !!(status
            && (status.source_readiness_truncated === true
                || status.source_readiness_unavailable_reason === 'mesh_status_inventory_too_large'));
        const detail = inventoryLimitExceeded
            ? 'The bounded source inventory limit was exceeded, so no partial source list is shown. Pairing history and recovery controls remain available.'
            : 'Source readiness could not be loaded. Pairing history and recovery controls remain available.';
        return `${detail} Refresh to retry; source preparation and invitation creation stay hidden until the inventory is authoritative.`;
    }

    function sourceReadinessIsCoherent(entry) {
        if (entry.reason_code !== entry.state) return false;
        if (entry.can_create_invitation === true
            && entry.source_ready !== true) return false;
        if (entry.source_ready === true
            && entry.state !== 'ready' && entry.state !== 'pairing_in_flight') return false;
        if (entry.source_initializable === true
            && entry.state !== 'local_only_can_prepare' && entry.state !== 'preparing') return false;
        if (entry.resumable === true && entry.state !== 'preparing') return false;
        if (entry.state === 'local_only_can_prepare') {
            return entry.source_ready === false
                && entry.source_initializable === true
                && entry.can_create_invitation === false
                && entry.resumable === false;
        }
        if (entry.state === 'preparing') {
            return entry.source_ready === false
                && entry.source_initializable === true
                && entry.can_create_invitation === false
                && entry.resumable === true;
        }
        if (entry.state === 'ready') {
            return entry.source_ready === true
                && entry.source_initializable === false
                && entry.can_create_invitation === true
                && entry.resumable === false;
        }
        if (entry.state !== 'pairing_in_flight') {
            return entry.source_ready === false
                && entry.source_initializable === false
                && entry.can_create_invitation === false
                && entry.resumable === false;
        }
        return entry.source_initializable === false && entry.resumable === false;
    }

    function sourceReadinessEntries(status) {
        if (sourceReadinessUnavailable(status)) return [];
        if (!status || !Array.isArray(status.source_readiness)) return [];
        const entries = status.source_readiness.filter(entry => entry
            && typeof entry.space_id === 'string'
            && SPACE_ID_RE.test(entry.space_id)
            && SOURCE_READINESS_STATES.has(entry.state)
            && typeof entry.source_ready === 'boolean'
            && typeof entry.source_initializable === 'boolean'
            && typeof entry.can_create_invitation === 'boolean'
            && typeof entry.resumable === 'boolean'
            && typeof entry.reason_code === 'string'
            && typeof entry.message === 'string'
            && typeof entry.state_token === 'string'
            && SOURCE_STATE_TOKEN_RE.test(entry.state_token)
            && sourceReadinessIsCoherent(entry));
        const counts = new Map();
        entries.forEach(entry => counts.set(entry.space_id, (counts.get(entry.space_id) || 0) + 1));
        return entries.filter(entry => counts.get(entry.space_id) === 1);
    }

    function sourceReadinessFor(spaceId, status) {
        return sourceReadinessEntries(status || state.status)
            .find(entry => entry.space_id === spaceId) || null;
    }

    function eligibleSourceEntries(status) {
        if (!status || !Array.isArray(status.eligible_spaces)) return [];
        const readiness = sourceReadinessEntries(status);
        const byId = new Map(readiness.map(entry => [entry.space_id, entry]));
        const seen = new Set();
        const eligible = [];
        status.eligible_spaces.forEach(item => {
            if (typeof item !== 'string' || !SPACE_ID_RE.test(item)) return;
            const spaceId = item;
            const entry = byId.get(spaceId);
            if (!entry || seen.has(spaceId) || entry.can_create_invitation !== true) return;
            seen.add(spaceId);
            eligible.push(entry);
        });
        return eligible;
    }

    function sourceCanPrepare(entry) {
        if (!entry || typeof entry.state_token !== 'string'
            || !SOURCE_STATE_TOKEN_RE.test(entry.state_token)) return false;
        if (entry.state === 'preparing') {
            return entry.source_initializable === true && entry.resumable === true;
        }
        return entry.state === 'local_only_can_prepare' && entry.source_initializable === true;
    }

    function sourceTone(entry) {
        const value = entry && entry.state ? entry.state : 'unavailable';
        return value === 'ready' ? 'success'
            : (value === 'local_only_can_prepare' || value === 'preparing' || value === 'pairing_in_flight') ? 'warning'
            : 'danger';
    }

    // ─────────────────────── state → action matrix (PLAN §4) ───────────────────────

    const SOURCE_ACTIONS = {
        issued: ['cancel'],
        claimed: ['approve', 'cancel'],
        approved: ['cancel', 'evict'],
        transferring: ['evict'],
        awaiting_acks: ['resume', 'evict'],
        active: [],
        expired: [], cancelled: [], refused: [],
    };
    const TARGET_ACTIONS = {
        claimed: ['enroll', 'abandon'],
        transferring: ['resync', 'abandon'],
        awaiting_acks: ['enroll', 'abandon'],
        blocked_recovery: ['resync', 'abandon'],
        active: [],
        expired: [], cancelled: [], refused: [],
    };

    // The middleware's process-lock check is unconditional and precedes even
    // GET /status (mesh_admin.py __call__), so healthy:false in a successful
    // response can only happen if the lock was lost between that entry check
    // and _status()'s own read of it — a narrow but real race. Treat it
    // exactly like an unreachable Mesh: mutations would 503, so no control
    // that would fire one may render (§3, T15).
    function meshAvailable(status) {
        return !!(status && status.healthy === true);
    }

    function actionsFor(pairing, available) {
        if (!available) return [];
        if (pairing.role === 'source') {
            if (pairing.state === 'blocked_recovery') {
                if (pairing.next_action === 'resume') return ['resume'];
                if (pairing.next_action === 'evict') return ['evict'];
                // Recorded evidence is unavailable/unverifiable — offer both
                // recovery actions rather than guessing (never fabricate which
                // one is correct; the backend re-verifies before acting either way).
                return ['resume', 'evict'];
            }
            return SOURCE_ACTIONS[pairing.state] || [];
        }
        return TARGET_ACTIONS[pairing.state] || [];
    }

    const ACTION_META = {
        approve: {
            label: 'Approve', tier: 'plain', verb: 'Approve',
            body: () => 'Approves the pending pairing claim, admits the target as a pending member, and starts the automated bootstrap transfer.',
        },
        cancel: {
            label: 'Cancel', tier: 'plain', verb: 'Cancel invitation',
            body: () => 'Cancels this pairing before it mutated shared membership. No member is added or removed.',
        },
        resume: {
            label: 'Resume', tier: 'plain', verb: 'Resume',
            body: () => 'Idempotently re-delivers the pending membership activation to the target. Safe to retry.',
        },
        enroll: {
            label: 'Complete enrollment', tier: 'plain', verb: 'Continue',
            body: () => 'Fetches the signed approval and bootstrap snapshot from the source, imports it, and sends the final acknowledgement. If the other administrator has not approved yet, this reports that clearly — retry once they have.',
        },
        evict: {
            label: 'Evict', tier: 'destructive', verb: 'Evict', reason: true,
            typed: p => p.space_id,
            body: p => `Removes the admitted candidate for space ${p.space_id} from shared membership and releases the reservation. Epoch-advancing and audited.`,
        },
        resync: {
            label: 'Resync', tier: 'destructive', verb: 'Resync',
            typed: p => p.space_id,
            body: p => `Tears this target's copy of ${p.space_id} back to blank and re-imports a fresh signed snapshot from the source. Use only after a failed or corrupted import.`,
        },
        abandon: {
            label: 'Abandon', tier: 'destructive', verb: 'Abandon',
            typed: p => p.space_id,
            body: () => 'Gives up this pairing after verifying the other administrator already gave up too, and tears this target back to blank so it can be reused. Refused while the pairing could still converge.',
        },
        'force-evict-member': {
            label: 'Force-evict member', tier: 'destructive', verb: 'Force-evict', reason: true,
            typed: p => p.space_id,
            warning: 'Danger — only if the peer is confirmed dead.',
            body: p => `Force-removes the active member for ${p.space_id} through ordinary epoch-advancing membership eviction. Removing a node that is actually alive causes a split-brain.`,
        },
    };

    // ─────────────────────────── module state ───────────────────────────

    const state = {
        identity: {},
        sessionGeneration: null,
        status: null,
        statusEpoch: null, // AdminRouter.epoch as of the last loadStatus() write — see meshAvailableNow()
        statusGeneration: 0, // increments whenever authoritative readiness/status is replaced
        members: {}, // spaceId -> { epoch, res } or { epoch, error } of the last meshAdminMembers() read
        view: null, // the current workspace route: { mount, epoch, spaceId, phase }
        dialog: null, // the one controller-owned dialog record, or null
    };

    function findPairing(pairId) {
        const s = state.status;
        if (!s || !Array.isArray(s.pairings)) return null;
        return s.pairings.find(p => p.pair_id === pairId) || null;
    }

    async function loadStatus(epoch) {
        let res;
        try { res = await meshAdminStatus(); } catch { res = null; }
        if (epoch !== AdminRouter.epoch) return;
        state.status = res || null;
        state.statusEpoch = epoch;
        state.statusGeneration += 1;
    }

    // Click-time-only re-check (used by every dialog's confirm, never at
    // render time — a render is always epoch-synchronized already by
    // construction). state.status survives an ordinary route change; only
    // loadStatus() overwrites it, asynchronously. A dialog reaching confirm
    // while AdminRouter.epoch has already advanced past state.statusEpoch
    // holds a stale answer to a question about a route that no longer exists.
    // Fail closed: treat "unknown/pending" the same as "unavailable", never
    // assume a stale healthy reading still holds.
    function meshAvailableNow() {
        return state.statusEpoch === AdminRouter.epoch && meshAvailable(state.status);
    }

    async function loadMembers(spaceId, epoch) {
        let res;
        try { res = await meshAdminMembers(spaceId); } catch { res = null; }
        if (epoch !== AdminRouter.epoch) return;
        // Positive match on 'ok' (not a negative match on 'error'): a
        // 'truncated' response (§5.0) has neither members[] nor
        // membership_epoch and must render as an honest error, never a
        // fabricated "no members" empty state.
        state.members[spaceId] = (res && res.status === 'ok')
            ? { epoch, res }
            : { epoch, error: (res && res.message) || 'Request failed' };
    }

    // ─────────────────────────── dialogs ───────────────────────────

    function openDialog(record) {
        _modalGen += 1;
        record.generation = _modalGen;
        if (record.dismissible === undefined) record.dismissible = true;
        record.busy = false;
        record.error = '';
        state.dialog = record;
        publish();
    }

    function closeDialog(record) {
        if (!state.dialog || (record && state.dialog !== record)) return;
        _modalGen += 1;
        state.dialog = null;
        publish();
    }

    function setDialogError(record, message) {
        if (state.dialog !== record) return;
        record.busy = false;
        record.error = String(message || 'The server refused or failed this operation.');
        publish();
    }

    // Explicit dismissal (Escape, close control, Cancel). A dialog whose
    // request may still create a durable secret refuses dismissal.
    function dismissDialog() {
        const record = state.dialog;
        if (!record || record.dismissible === false) return;
        if (typeof record.onDismiss === 'function') record.onDismiss();
        else closeDialog(record);
    }

    // Session end or a route leaving the workspace: zero any displayed
    // secret and invalidate every pending continuation.
    function destroyDialog() {
        const record = state.dialog;
        if (!record) return;
        if (typeof record.destroy === 'function') record.destroy();
        closeDialog(record);
    }

    function confirmMeshAction(pairId, actionKey) {
        const pairing = findPairing(pairId);
        if (!pairing) { showToast('error', 'Pairing not found — refresh and try again.'); return; }
        const meta = ACTION_META[actionKey];
        if (!meta) return;
        const record = {
            kind: 'action', action: actionKey, label: meta.label, verb: meta.verb,
            destructive: meta.tier === 'destructive', body: meta.body(pairing), warning: meta.warning || '',
            typed: meta.typed ? String(meta.typed(pairing)) : '', reason: !!meta.reason,
            spaceId: String(pairing.space_id || ''),
        };
        record.confirm = values => onActionConfirm(record, pairing, meta, values || {});
        openDialog(record);
    }

    // Every confirm resolves true only when its effect succeeded and the
    // dialog closed; a refusal, a stale continuation or a duplicate is false.
    async function onActionConfirm(record, pairing, meta, values) {
        if (state.dialog !== record || record.busy) return false;
        // Click-time re-check (defense in depth beyond the render-time
        // gate): the dialog can stay open across a background Refresh
        // that flips Mesh unhealthy/unavailable while the operator was
        // reading the confirmation — never fire a mutation the process-
        // lock middleware is guaranteed to 503 (§3, T15).
        if (!meshAvailableNow()) {
            setDialogError(record, 'Mesh became unavailable while this dialog was open — refresh and try again.');
            return false;
        }
        if (record.typed && values.typed !== record.typed) {
            setDialogError(record, 'Type the exact space id to confirm.');
            return false;
        }
        const epochAtCall = AdminRouter.epoch, genAtCall = _modalGen, sessionAtCall = _sessionIdentity();
        const args = { pair_id: pairing.pair_id };
        if (meta.reason) {
            const identity = _sessionIdentity();
            args.operator = (identity && identity.client_name) || 'admin';
            args.reason = typeof values.reason === 'string' ? values.reason.trim() : '';
        }
        record.busy = true;
        record.error = '';
        publish();
        let res;
        try { res = await meshAdminAction(record.action, args); }
        catch { res = { status: 'error', message: 'Request failed' }; }
        if (_isStale(epochAtCall, genAtCall, sessionAtCall)) return false;
        if (res && res.status === 'ok') {
            closeDialog(record);
            showToast('ok', meta.label + ' succeeded');
            AdminRouter.refresh();
            return true;
        }
        setDialogError(record, res && res.message);
        return false;
    }

    // ─────────────────────────── workspace model ───────────────────────────

    function text(value) {
        return value === null || value === undefined ? '' : String(value);
    }

    function pairingTone(pairingState) {
        return pairingState === 'active' ? 'success'
            : (pairingState === 'blocked_recovery' || pairingState === 'refused') ? 'danger'
            : (pairingState === 'expired' || pairingState === 'cancelled') ? 'neutral'
            : 'warning';
    }

    function pairingDiagnostics(pairing) {
        const rows = [
            ['Pair ID', pairing.pair_id],
            ['Base epoch', pairing.base_epoch],
            ['Source fingerprint', pairing.source_fingerprint],
            ['Source endpoint', pairing.source_endpoint],
            ['Target fingerprint', pairing.target_fingerprint],
            ['Target endpoint', pairing.target_endpoint],
            ['Granted scopes', (pairing.granted_scopes || []).join(', ')],
            ['Invitation digest', pairing.invitation_digest],
            ['Claim digest', pairing.claim_digest],
            ['Approval digest', pairing.approval_digest],
            ['Bootstrap manifest digest', pairing.bootstrap_manifest_digest],
            ['Activation event ID', pairing.activation_event_id],
            ['Last error', pairing.last_error],
        ];
        if (pairing.state === 'blocked_recovery') {
            rows.push(['Recorded next action', pairing.next_action || 'unavailable']);
            rows.push(['Blocked phase', pairing.phase || 'unavailable']);
        }
        return rows.map(([label, value]) => ({ label, value: value || value === 0 ? text(value) : '' }));
    }

    function pairingRow(pairing, available, withDiagnostics) {
        return {
            pairId: text(pairing.pair_id),
            spaceId: text(pairing.space_id),
            role: text(pairing.role),
            state: text(pairing.state),
            stateLabel: text(pairing.state).replace(/_/g, ' '),
            tone: pairingTone(pairing.state),
            updatedMs: typeof pairing.updated_at_ms === 'number' ? pairing.updated_at_ms : null,
            actions: actionsFor(pairing, available).filter(key => ACTION_META[key]).map(key => ({
                key, label: ACTION_META[key].label, destructive: ACTION_META[key].tier === 'destructive',
            })),
            diagnostics: withDiagnostics ? pairingDiagnostics(pairing) : null,
        };
    }

    function newestFirst(a, b) {
        const left = typeof a.updated_at_ms === 'number' ? a.updated_at_ms : -Infinity;
        const right = typeof b.updated_at_ms === 'number' ? b.updated_at_ms : -Infinity;
        return right - left;
    }

    // Unknown is never a state: unavailable readiness and a space the
    // server did not report both stay explicit and offer no source action.
    function readinessModel(entry, unavailable) {
        if (unavailable) return { known: false, label: 'Unknown', tone: 'neutral', message: 'Source readiness is unavailable.' };
        if (!entry) return { known: false, label: 'Not reported', tone: 'neutral', message: 'No authoritative source readiness was returned for this space.' };
        // A coherent entry's reason_code always equals its state (see
        // sourceReadinessIsCoherent), so the label states both once.
        return { known: true, label: entry.state.replace(/_/g, ' '), tone: sourceTone(entry), message: entry.message };
    }

    function sourceAction(entry, available, readinessUnavailable) {
        if (!available || readinessUnavailable || !sourceCanPrepare(entry)) return null;
        return entry.state === 'preparing' ? 'Resume preparation' : 'Prepare for Project Mesh';
    }

    function spaceRows(status, pairings, available, readinessUnavailable) {
        const rows = new Map();
        sourceReadinessEntries(status).forEach(entry => rows.set(entry.space_id, entry));
        pairings.forEach(pairing => {
            if (typeof pairing.space_id === 'string' && SPACE_ID_RE.test(pairing.space_id)
                && !rows.has(pairing.space_id)) rows.set(pairing.space_id, null);
        });
        return [...rows.keys()].sort((a, b) => a.localeCompare(b)).map(spaceId => {
            const entry = rows.get(spaceId);
            const own = pairings.filter(pairing => pairing.space_id === spaceId).sort(newestFirst);
            const latest = own.length ? pairingRow(own[0], available, false) : null;
            return {
                spaceId,
                readiness: readinessModel(entry, readinessUnavailable),
                sourceAction: sourceAction(entry, available, readinessUnavailable),
                latest: latest && { role: latest.role, stateLabel: latest.stateLabel, tone: latest.tone, updatedMs: latest.updatedMs },
                pairingCount: own.length,
                attentionCount: own.filter(pairing => actionsFor(pairing, available).length > 0).length,
            };
        });
    }

    function membersModel(view, spaceId, own, available, fresh) {
        if (!fresh) return { phase: 'loading' };
        if (!available) return { phase: 'unavailable' };
        const entry = state.members[spaceId];
        if (!entry || entry.epoch !== view.epoch) return { phase: 'loading' };
        if (!entry.res) return { phase: 'error', error: text(entry.error) };
        const res = entry.res;
        const rows = (Array.isArray(res.members) ? res.members : []).map(member => {
            const owner = own.find(pairing => pairing.role === 'source' && pairing.target_fingerprint
                && pairing.target_fingerprint === member.fingerprint
                && (pairing.state === 'active' || pairing.state === 'blocked_recovery'));
            return {
                displayName: text(member.display_name),
                fingerprint: text(member.fingerprint),
                endpoint: text(member.endpoint),
                scopes: Array.isArray(member.scopes) ? member.scopes.map(text) : [],
                evictPairId: owner ? text(owner.pair_id) : '',
            };
        });
        return {
            phase: 'ok',
            membershipEpoch: res.membership_epoch === null || res.membership_epoch === undefined ? '' : text(res.membership_epoch),
            metadataTruncated: res.pairing_metadata_truncated === true,
            rows,
        };
    }

    function selectedModel(view, status, pairings, available, fresh, readinessUnavailable) {
        const spaceId = view.spaceId;
        if (!SPACE_ID_RE.test(spaceId)) return { spaceId, invalid: true };
        const unknown = !status || readinessUnavailable;
        const entry = unknown ? null : sourceReadinessFor(spaceId, status);
        const own = pairings.filter(pairing => pairing.space_id === spaceId).sort(newestFirst);
        return {
            spaceId,
            invalid: false,
            readiness: readinessModel(entry, unknown),
            canInvite: available && !readinessUnavailable && !!entry && entry.can_create_invitation === true,
            sourceAction: sourceAction(entry, available, readinessUnavailable),
            pairings: own.map(pairing => pairingRow(pairing, available, true)),
            members: membersModel(view, spaceId, own, available, fresh),
        };
    }

    function dialogModel() {
        const record = state.dialog;
        if (!record) return null;
        const model = {
            kind: record.kind, generation: record.generation, label: record.label,
            busy: !!record.busy, error: record.error || '', dismissible: record.dismissible !== false,
            confirm: record.confirm, dismiss: dismissDialog,
        };
        if (record.kind === 'action') {
            Object.assign(model, {
                action: record.action, verb: record.verb, destructive: record.destructive, body: record.body,
                warning: record.warning, typed: record.typed, reason: record.reason, spaceId: record.spaceId,
            });
        } else if (record.kind === 'create') {
            Object.assign(model, { sources: record.sources.slice(), selected: record.selected });
        } else if (record.kind === 'prepare') {
            Object.assign(model, { spaceId: record.spaceId });
        } else if (record.kind === 'secret') {
            Object.assign(model, { sourceFingerprint: record.sourceFingerprint, bindCode: record.bindCode, copy: record.copy });
        }
        return model;
    }

    function workspaceModel(view) {
        const status = state.status;
        const fresh = !!status && state.statusEpoch === view.epoch;
        const available = fresh && meshAvailable(status);
        const readinessUnavailable = !!status && sourceReadinessUnavailable(status);
        const pairings = status && Array.isArray(status.pairings) ? status.pairings.filter(Boolean) : [];
        return {
            mount: view.mount,
            phase: view.phase,
            refreshing: view.phase === 'loading' && !!status,
            instance: status ? {
                displayName: text(status.display_name), fingerprint: text(status.fingerprint),
                publicUrl: text(status.public_url), healthy: status.healthy === true,
            } : null,
            available,
            readinessUnavailable,
            readinessNotice: readinessUnavailable ? sourceReadinessUnavailableNotice(status) : '',
            historyTruncated: !!status && status.pairings_truncated === true,
            canCreate: available && !readinessUnavailable,
            canJoin: available,
            attention: pairings.filter(pairing => actionsFor(pairing, available).length > 0)
                .sort(newestFirst).map(pairing => pairingRow(pairing, available, false)),
            spaces: spaceRows(status, pairings, available, readinessUnavailable),
            selected: view.spaceId === null ? null
                : selectedModel(view, status, pairings, available, fresh, readinessUnavailable),
            dialog: dialogModel(),
            closeDetail,
        };
    }

    function workspaceSurface() {
        return typeof HivemindLegacyHost !== 'undefined' ? HivemindLegacyHost.meshWorkspace : null;
    }

    function publish() {
        const view = state.view;
        const surface = workspaceSurface();
        if (!view || !surface || !surface.external()) return;
        surface.publish(workspaceModel(view));
    }

    function closeDetail() {
        const current = AdminRouter.current();
        if (current.view === 'mesh-detail') AdminRouter.go('/mesh');
    }

    // A disposed route mount (navigation or refresh) ends its view. A dialog
    // that holds the navigation lock (a Create in flight or a displayed code)
    // survives only a re-render of the same route while that lock is current:
    // a refresh. Any actual route exit destroys it with its secret, so a code
    // is never shown twice; any other dialog closes, so its pending
    // continuation becomes stale.
    function sameRouteUnderLock(record) {
        return !!(record.locked && record.navLock && _navLock === record.navLock
            && _navLockSessionCurrent(record.navLock) && location.hash === record.navLock.hash);
    }

    function releaseView(view) {
        if (state.view !== view) return;
        state.view = null;
        if (state.dialog && !sameRouteUnderLock(state.dialog)) destroyDialog();
        const surface = workspaceSurface();
        if (surface) surface.publish({ mount: null });
    }

    function renderWorkspace(contentEl, params, ctx, epoch) {
        const surface = workspaceSurface();
        if (!surface || !surface.external()) {
            // The React Portal is the only served entry; without its owner
            // there is no supported Mesh presentation to fall back to.
            contentEl.innerHTML = `<div class="page">${pageHeader('Project Mesh')}${panel(stateUnavailable('Project Mesh needs the Portal shell. Reload the page.'))}</div>`;
            return;
        }
        contentEl.innerHTML = '<div id="meshWorkspaceRoot"></div>';
        const view = {
            mount: document.getElementById('meshWorkspaceRoot'),
            epoch,
            spaceId: params && params.spaceId !== undefined ? String(params.spaceId) : null,
            phase: 'loading',
        };
        state.view = view;
        const routeMount = ctx && ctx.mount;
        if (routeMount && routeMount.signal) {
            routeMount.signal.addEventListener('abort', () => releaseView(view), { once: true });
        }
        if (!isAdmin(state.identity)) {
            view.phase = 'unauthorized';
            publish();
            return;
        }
        publish();
        // Sequenced, not parallel: if Mesh turns out to be unavailable,
        // members/<space_id> is guaranteed to fail the same way — firing it
        // anyway would be a wasted request against a control plane already
        // known to be unreachable.
        loadStatus(epoch).then(() => {
            if (epoch !== AdminRouter.epoch || state.view !== view) return;
            view.phase = state.status ? 'ready' : 'unavailable';
            publish();
            if (view.spaceId === null || !SPACE_ID_RE.test(view.spaceId) || !meshAvailable(state.status)) return;
            loadMembers(view.spaceId, epoch).then(() => {
                if (epoch === AdminRouter.epoch && state.view === view) publish();
            });
        });
    }

    // ─────────────────────────── create / accept invitation ───────────────────────────

    function encodeInvitationCode(res) {
        const json = JSON.stringify({
            v: 1, secret: res.secret, source_endpoint: res.source_endpoint, invitation: res.invitation,
        });
        const b64 = btoa(json);
        return b64.replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
    }

    function decodeInvitationCode(code) {
        let padded = String(code || '').trim().replace(/-/g, '+').replace(/_/g, '/');
        padded += '='.repeat((4 - (padded.length % 4)) % 4);
        const obj = JSON.parse(atob(padded));
        if (!obj || obj.v !== 1 || typeof obj.secret !== 'string' || !obj.secret
            || typeof obj.source_endpoint !== 'string' || !obj.source_endpoint
            || typeof obj.invitation !== 'string' || !obj.invitation) {
            throw new Error('bad invitation code');
        }
        return obj;
    }

    function openCreateInvitation(prefillSpaceId) {
        if (!isAdmin(_sessionIdentity())) { showToast('error', 'This action requires deployment operator authority.'); return; }
        if (!meshAvailableNow()) { showToast('error', 'Mesh status is stale or unavailable — refresh and try again.'); return; }
        // Only invitation-ready sources are offered here; spaces that still
        // need preparation stay in the workspace list with their reason.
        const sources = eligibleSourceEntries(state.status).map(entry => entry.space_id);
        const record = {
            kind: 'create', label: 'Create invitation', sources,
            selected: sources.includes(prefillSpaceId) ? prefillSpaceId : (sources[0] || ''),
        };
        // No ready source: the dialog only explains, with no mutation callback.
        record.confirm = sources.length ? values => onCreateInvitationConfirm(record, values || {}) : null;
        openDialog(record);
    }

    async function onCreateInvitationConfirm(record, values) {
        if (_invitationRequest) {
            // Refuse a duplicate from the same live session/dialog.  A request
            // abandoned by a session wipe must not permanently poison a new
            // login if its network response never arrives.
            if (_navLockSessionCurrent(_invitationRequest.navLock)) return false;
            _navLockRelease(_invitationRequest.navLock);
            _invitationRequest = null;
        }
        if (state.dialog !== record) return false;
        if (!meshAvailableNow()) {
            setDialogError(record, 'Mesh became unavailable while this dialog was open — refresh and try again.');
            return false;
        }
        const spaceId = typeof values.spaceId === 'string' ? values.spaceId : '';
        if (!spaceId) {
            setDialogError(record, 'Select a space.');
            return false;
        }
        const readiness = sourceReadinessFor(spaceId, state.status);
        const eligible = eligibleSourceEntries(state.status).some(entry => entry.space_id === spaceId);
        if (!readiness || readiness.can_create_invitation !== true || !eligible) {
            setDialogError(record, 'This source is no longer invitation-ready — refresh and try again.');
            return false;
        }
        const scopes = values.commit === true ? ['read', 'commit'] : ['read'];
        const navLock = _navLockAcquire();
        const ctx = {
            modalGeneration: _modalGen,
            sessionGeneration: state.sessionGeneration,
            sessionIdentity: _sessionIdentity(),
            navLock,
        };
        _invitationRequest = ctx;
        record.selected = spaceId;
        record.navLock = navLock;
        record.destroy = () => _navLockRelease(navLock);
        record.locked = true;
        record.dismissible = false;
        record.busy = true;
        record.error = '';
        publish();
        let res;
        try { res = await meshAdminAction('invitation', { space_id: spaceId, scopes }); }
        catch { res = { status: 'error', message: 'Request failed' }; }
        finally {
            if (_invitationRequest === ctx) _invitationRequest = null;
        }

        const stale = _modalGen !== ctx.modalGeneration
            || _navLock !== navLock
            || state.sessionGeneration !== ctx.sessionGeneration
            || _sessionEnded(ctx.sessionIdentity)
            || !_navLockSessionCurrent(navLock);
        if (stale) {
            _navLockRelease(navLock);
            return false;
        }
        if (res && res.status === 'ok'
            && typeof res.secret === 'string' && res.secret
            && typeof res.invitation === 'string' && res.invitation
            && typeof res.source_endpoint === 'string' && res.source_endpoint) {
            showInvitationCode(res, navLock);
            return false; // the secret step owns the dialog now
        }
        _navLockRelease(navLock);
        record.locked = false;
        record.navLock = null;
        record.destroy = null;
        record.dismissible = true;
        setDialogError(record, res && res.message);
        return false;
    }

    // Source preparation is an explicit, one-way maintenance action. It is
    // intentionally separate from invitation creation: success refreshes
    // readiness and never chains into an invitation POST.
    function prepareContextIsStale(ctx) {
        return _isStale(ctx.epoch, ctx.modalGeneration, ctx.sessionIdentity)
            || state.sessionGeneration !== ctx.sessionGeneration
            || state.statusGeneration !== ctx.statusGeneration
            || !meshAvailableNow();
    }

    function openPrepareSource(spaceId) {
        if (!isAdmin(_sessionIdentity())) { showToast('error', 'This action requires deployment operator authority.'); return; }
        if (!meshAvailableNow()) { showToast('error', 'Mesh status is stale or unavailable — refresh and try again.'); return; }
        const readiness = sourceReadinessFor(spaceId, state.status);
        if (!sourceCanPrepare(readiness)) {
            showToast('error', 'This space cannot be prepared from the current authoritative state. Refresh and inspect its reason.');
            return;
        }

        const record = {
            kind: 'prepare', spaceId,
            label: readiness.state === 'preparing' ? 'Resume preparation' : 'Prepare for Project Mesh',
        };
        openDialog(record);
        const ctx = {
            spaceId,
            stateToken: readiness.state_token,
            epoch: AdminRouter.epoch,
            modalGeneration: record.generation,
            sessionGeneration: state.sessionGeneration,
            sessionIdentity: _sessionIdentity(),
            statusGeneration: state.statusGeneration,
            inFlight: false,
        };
        record.confirm = values => onPrepareSourceConfirm(record, ctx, values || {});
        publish();
    }

    async function onPrepareSourceConfirm(record, ctx, values) {
        // This check is deliberately BEFORE the fetch. A stale dialog must
        // cause zero mutation, not merely discard a late response.
        if (prepareContextIsStale(ctx) || ctx.inFlight) return false;
        if (values.typed !== ctx.spaceId) {
            setDialogError(record, 'Type the exact space id to confirm.');
            return false;
        }
        if (values.quiesced !== true) {
            setDialogError(record, 'Confirm that all same-space writers are quiesced.');
            return false;
        }
        const current = sourceReadinessFor(ctx.spaceId, state.status);
        if (!sourceCanPrepare(current) || current.state_token !== ctx.stateToken) {
            setDialogError(record, 'Source readiness changed while this dialog was open — refresh and try again.');
            return false;
        }

        ctx.inFlight = true;
        record.busy = true;
        record.error = '';
        publish();
        let res;
        try {
            res = await meshAdminAction('prepare-source', {
                space_id: ctx.spaceId,
                quiesced: true,
                expected_state_token: ctx.stateToken,
            });
        } catch {
            res = { status: 'error', message: 'Request failed' };
        } finally {
            ctx.inFlight = false;
        }
        if (prepareContextIsStale(ctx)) return false;
        if (res && res.status === 'ok'
            && (res.result === 'prepared' || res.result === 'already_ready')) {
            closeDialog(record);
            showToast('ok', res.result === 'already_ready'
                ? 'This space is already ready for Project Mesh.'
                : 'Space prepared for Project Mesh.');
            AdminRouter.refresh();
            return true;
        }
        if (res && res.code === 'source_state_changed') {
            setDialogError(record, 'Source state changed. Refresh before trying again; preparation was not retried automatically.');
            return false;
        }
        setDialogError(record, res && res.message);
        return false;
    }

    // One-time invitation-code display (T5). Mirrored the former views-access.js one-time
    // token pattern: the code lives ONLY in the `holder` closure, destroyed —
    // DOM node emptied AND closure zeroed — on every exit path. React renders
    // an empty node; the stable `bindCode` ref writes and clears its text.
    function showInvitationCode(res, navLock) {
        const holder = { value: encodeInvitationCode(res) };
        let codeEl = null;
        const record = {
            kind: 'secret', label: 'Invitation created — save the code now',
            sourceFingerprint: text(res.source_fingerprint), locked: true, navLock,
        };
        const shownAt = { epoch: AdminRouter.epoch, session: _sessionIdentity(), generation: state.sessionGeneration };

        function destroySecret() {
            holder.value = '';
            if (codeEl) codeEl.textContent = '';
            codeEl = null;
            record.locked = false;
            _navLockRelease(navLock);
        }

        record.bindCode = el => {
            if (el) {
                codeEl = el;
                el.textContent = holder.value;
            } else if (codeEl) {
                codeEl.textContent = '';
                codeEl = null;
            }
        };
        record.copy = () => {
            if (!holder.value) { showToast('warn', 'Code already cleared — create a new invitation'); return; }
            _copySecret(holder, AdminRouter.epoch, _modalGen, _sessionIdentity(), 'Invitation code copied');
        };
        record.confirm = () => {
            if (state.dialog !== record) return;
            destroySecret();
            closeDialog(record);
            AdminRouter.refresh();
        };
        record.onDismiss = () => {
            destroySecret();
            closeDialog(record);
            // The issued invitation is durable: dismissal lists it,
            // like the acknowledgement path, on an unchanged route/session.
            if (AdminRouter.epoch === shownAt.epoch && !_sessionEnded(shownAt.session)
                && state.sessionGeneration === shownAt.generation) AdminRouter.refresh();
        };
        record.destroy = destroySecret;
        openDialog(record);
    }


    // The legacy Join fallback's expiry cell.
    function renderTimestampMs(ms) {
        if (typeof ms !== 'number') return '<span class="text-faint">—</span>';
        return renderTimestamp(new Date(ms).toISOString());
    }

    // ─────────────── Join a Mesh space (design screen 08, #604) ───────────────
    //
    // Contract: PLAN-604-mesh-join.md, P10_DESIGN_PACK.md §9. The pasted code is
    // decoded locally only to extract what the read-only server preview needs;
    // every displayed summary value and the target space id come from that
    // preview. Approval is watched through the read-only observation endpoint
    // (every 30 s, at most 15 minutes, only while this page is open); the
    // mutating enroll action is POSTed at most once per flow and never retried.

    const PAIR_ID_RE = /^pair_[0-9a-f]{32}$/;
    const JOIN_CHECK_INTERVAL_MS = 30 * 1000;
    const JOIN_WATCH_LIMIT_MS = 15 * 60 * 1000;
    const JOIN_SPACE_DESCRIPTION = 'Joined through Project Mesh';
    // Bootstrap import replaces _rules.md with the source rules; these only
    // describe a created space whose enrollment has not completed yet.
    const JOIN_PLACEHOLDER_RULES = '# Project Mesh member\n\nThis space was created to join a Project Mesh space. Its rules are replaced by the source space rules when enrollment completes.\n';
    const JOIN_STOP_CODES = new Set(['bad_response', 'bad_binding', 'source_unverified', 'unknown_pair']);
    const JOIN_TARGET_REASONS = {
        create_blank_space: id => `A new blank space “${id}” will be created on this instance, then the invitation is accepted.`,
        use_existing_blank_space: id => `The existing blank space “${id}” on this instance will be used.`,
        populated_target: id => `The local space “${id}” already has content. Project Mesh never merges a populated space, so this invitation cannot be accepted here.`,
        space_reserved: id => `The local space “${id}” is reserved by another pairing. Resolve it from Needs your attention first.`,
        pairing_exists: id => `This invitation was already accepted for “${id}” on this instance. Continue from Needs your attention.`,
        retry_claimed_accept: id => `This invitation was already accepted for “${id}” here, but the source may not have received it. Retry accept sends the same signed claim again with the scopes requested the first time.`,
        target_unavailable: () => 'The local target state could not be read. Refresh and try again.',
    };
    // Enrollment is single-flight per pairing across every rendered page.
    const _enrollInFlight = new Set();

    let _joinPageGeneration = 0;
    let _joinFormContext = null;
    let _activeJoinWatch = null;
    let _joinObservedSessionGeneration = null;

    function isJoinRouteCurrent() {
        const current = AdminRouter.current();
        return current.view === 'mesh-join' && location.hash === '#' + current.raw;
    }

    function clearJoinPageState() {
        _joinPageGeneration += 1;
        if (_joinFormContext) {
            _joinFormContext.dismissed = true;
            _joinFormContext.preview = { code: null, response: null };
            if (_joinFormContext.codeEl) _joinFormContext.codeEl.value = '';
            _joinFormContext = null;
        }
        if (_activeJoinWatch) {
            _activeJoinWatch.dismissed = true;
            stopJoinWatch(_activeJoinWatch);
            _activeJoinWatch = null;
        }
    }

    // The invitation and watcher are page-scoped. Tear them down as soon as
    // the hash leaves this route, before a timer or late response can reuse
    // their DOM. The code never enters the URL or survives navigation.
    window.addEventListener('hashchange', () => {
        if (location.hash !== '#/mesh/join/invitation') clearJoinPageState();
    });
    document.addEventListener('portal:session-generation-change', event => {
        _joinObservedSessionGeneration = Number.isInteger(event.detail && event.detail.generation)
            ? event.detail.generation : null;
        clearJoinPageState();
    });

    // The shell's global Refresh control must preserve the one-time code and
    // the page-owned approval watch. Refresh the current read-only step in
    // place instead of dispatching the route again.
    document.addEventListener('portal:mesh-join-refresh', () => {
        if (!isJoinRouteCurrent()) return;
        const watch = _activeJoinWatch;
        if (watch) {
            if (!joinWatchIsStale(watch) && !watch.inFlight) void runJoinCheck(watch, false);
            return;
        }
        const ctx = _joinFormContext;
        if (!ctx || joinContextIsStale(ctx)) return;
        const codeEl = document.getElementById('meshAccCode');
        if (codeEl && codeEl.value.trim()) void requestJoinPreview(ctx);
    });

    function joinSessionCurrent(ctx) {
        return !_sessionEnded(ctx.sessionIdentity)
            && state.sessionGeneration === ctx.sessionGeneration
            && (_joinObservedSessionGeneration === null || _joinObservedSessionGeneration === ctx.sessionGeneration);
    }

    function meshRouteAndSessionCurrent(ref) {
        const view = AdminRouter.current().view;
        return (view === 'mesh' || view === 'mesh-detail')
            && !_sessionEnded(ref.sessionIdentity)
            && state.sessionGeneration === ref.sessionGeneration;
    }

    // Once an Accept was sent, a durable pairing may exist (Accept persists it
    // before contacting the source), so leaving the page must surface it
    // in Needs your attention — after the request settles if still in flight.
    function refreshAfterJoinDismissal(ctx) {
        if (ctx.acceptSent && !ctx.refreshed
            && meshRouteAndSessionCurrent(ctx)) {
            ctx.refreshed = true;
            AdminRouter.refresh();
        }
    }

    // A mutating request that did not return success never proves that
    // nothing happened: a server error can follow a committed side effect
    // (e.g. a peer ACK processed before its response was lost). The console
    // therefore never states a negative outcome; it shows the diagnostic and
    // points to an authoritative re-read (code review or Needs your attention).
    function joinFailureDetail(res) {
        if (!res || res.transport_unconfirmed === true) return 'no confirmed response';
        if (res.status === 'truncated') return 'response truncated';
        return (res.message ? String(res.message) : 'no success reported');
    }

    // A mutating request that settles after its page lost ownership (closed
    // or route changed) still reports its outcome to the same session.
    function reportDetachedJoin(ref, kind, message) {
        if (joinSessionCurrent(ref)) {
            showToast(kind, message);
        }
    }

    function joinContextIsStale(ctx) {
        return _joinFormContext !== ctx
            || ctx.pageGeneration !== _joinPageGeneration
            || !isJoinRouteCurrent()
            || AdminRouter.epoch !== ctx.epoch
            || !joinSessionCurrent(ctx)
            || state.sessionGeneration !== ctx.sessionGeneration
            || state.statusGeneration !== ctx.statusGeneration
            || !meshAvailableNow();
    }

    function validJoinPreview(res) {
        if (!res || res.status !== 'ok' || !res.preview || !res.target) return null;
        const p = res.preview, t = res.target;
        const bools = ['can_accept_existing', 'can_create_and_accept', 'can_retry_accept'];
        if (typeof p.pair_id !== 'string' || !PAIR_ID_RE.test(p.pair_id)
            || typeof p.space_id !== 'string' || !SPACE_ID_RE.test(p.space_id)
            || t.space_id !== p.space_id
            || typeof p.source_fingerprint !== 'string' || typeof p.source_endpoint !== 'string'
            || !Number.isSafeInteger(p.expires_at_ms)
            || !Number.isFinite(new Date(p.expires_at_ms).getTime())
            || !Object.prototype.hasOwnProperty.call(JOIN_TARGET_REASONS, t.reason_code)
            || bools.some(k => typeof t[k] !== 'boolean')
            || bools.filter(k => t[k]).length > 1
            || (t.can_retry_accept && (!Array.isArray(t.requested_scopes)
                || !t.requested_scopes.includes('read')
                || t.requested_scopes.some(sc => sc !== 'read' && sc !== 'commit')))) return null;
        return res;
    }

    function setJoinError(id, message) {
        const errEl = document.getElementById(id);
        if (!errEl) return;
        errEl.textContent = String(message || 'The server refused or failed this operation.');
        errEl.hidden = false;
    }

    function notifyJoinRefreshState() {
        document.dispatchEvent(new CustomEvent('portal:refresh-change'));
    }

    function joinSummaryHtml(ctx) {
        const res = ctx.preview && ctx.preview.response;
        if (ctx.previewError) return `<div class="form-error">${esc(ctx.previewError)}</div>`;
        if (!res) {
            return ctx.previewPending
                ? '<p class="form-hint">Checking the invitation with this server…</p>'
                : '<p class="form-hint">Paste the code to review its source, space and expiry before accepting.</p>';
        }
        const p = res.preview, t = res.target;
        const kv = (label, value) => `<div class="sd-kv"><span class="micro-label">${esc(label)}</span>${value}</div>`;
        return `<div class="item-card mesh-join-summary">
            <div class="sd-meta-row">
                ${kv('Source instance', `<span class="mono-data mesh-join-id">${esc(p.source_fingerprint)}</span>`)}
                ${kv('Source endpoint', `<span class="mono-data mesh-join-id">${esc(p.source_endpoint)}</span>`)}
                ${kv('Space', `<span class="mono-data">${esc(p.space_id)}</span>`)}
                ${kv('Expires', renderTimestampMs(p.expires_at_ms))}
            </div>
            <p class="body-small">${esc(JOIN_TARGET_REASONS[t.reason_code](t.space_id))}</p>
        </div>`;
    }

    function joinActionable(ctx) {
        const res = ctx.preview && ctx.preview.response;
        return !!(res && (res.target.can_create_and_accept || res.target.can_accept_existing || res.target.can_retry_accept));
    }

    function syncJoinForm(ctx) {
        const summary = document.getElementById('meshJoinSummary');
        const external = typeof HivemindLegacyHost !== 'undefined' && HivemindLegacyHost.meshJoin.external();
        if (summary && !external) summary.innerHTML = joinSummaryHtml(ctx);
        const confirmBtn = document.getElementById('meshAccSubmit');
        const quiesced = document.getElementById('meshAccQuiesced');
        const codeEl = document.getElementById('meshAccCode');
        if (!confirmBtn) return;
        const res = ctx.preview && ctx.preview.response;
        const retry = !!(res && res.target.can_retry_accept);
        const commit = document.getElementById('meshAccCommit');
        if (commit) {
            // A retry must resend the scopes frozen by the first acceptance.
            if (retry) commit.checked = res.target.requested_scopes.includes('commit');
            commit.disabled = retry;
        }
        confirmBtn.textContent = res && res.target.can_create_and_accept ? 'Create space & accept'
            : retry ? 'Retry accept' : 'Accept';
        confirmBtn.disabled = ctx.inFlight
            || !joinActionable(ctx)
            || !codeEl || ctx.preview.code !== codeEl.value
            || !quiesced || quiesced.checked !== true;
        if (external) HivemindLegacyHost.meshJoin.sync({
            preview: res ? { ...res.preview, reason: JOIN_TARGET_REASONS[res.target.reason_code](res.target.space_id) } : null,
            pending: ctx.previewPending, error: ctx.previewError,
            commitChecked: !!commit && commit.checked === true,
            commitDisabled: !!commit && commit.disabled === true,
            quiescedChecked: !!quiesced && quiesced.checked === true,
            buttonLabel: confirmBtn.textContent, disabled: confirmBtn.disabled,
        });
        notifyJoinRefreshState();
    }

    async function requestJoinPreview(ctx) {
        const codeEl = document.getElementById('meshAccCode');
        if (!codeEl || joinContextIsStale(ctx)) return;
        const code = codeEl.value;
        ctx.preview = { code: null, response: null };
        ctx.previewError = '';
        if (ctx.previewPending) { ctx.previewDirty = true; syncJoinForm(ctx); return; }
        if (!code.trim()) { syncJoinForm(ctx); return; }
        let parsed;
        try { parsed = decodeInvitationCode(code); }
        catch {
            ctx.previewError = 'That does not look like a valid invitation code.';
            syncJoinForm(ctx);
            return;
        }
        ctx.previewPending = true;
        syncJoinForm(ctx);
        let res;
        try { res = await meshAdminInvitationPreview(parsed.invitation, parsed.source_endpoint); }
        catch { res = { status: 'error', message: 'Request failed' }; }
        ctx.previewPending = false;
        if (joinContextIsStale(ctx)) return;
        if (ctx.previewDirty) {
            // A newer paste arrived while this answer was in flight: only the
            // latest code may ever be reviewed or accepted.
            ctx.previewDirty = false;
            return requestJoinPreview(ctx);
        }
        const valid = validJoinPreview(res);
        if (valid) ctx.preview = { code, response: valid };
        else ctx.previewError = (res && res.status === 'error' && res.message) ? String(res.message) : 'The server could not validate this invitation.';
        syncJoinForm(ctx);
    }

    function joinPageFrame(mainContent, returnToSpaceId) {
        const canReturnToSpace = typeof returnToSpaceId === 'string' && SPACE_ID_RE.test(returnToSpaceId);
        const returnHref = canReturnToSpace ? `#/mesh/${encodeURIComponent(returnToSpaceId)}` : '#/mesh';
        const returnLabel = canReturnToSpace ? `Back to ${esc(returnToSpaceId)}` : 'Back to Project Mesh';
        const guide = '<aside class="panel mesh-join-guide" aria-labelledby="meshJoinGuideTitle">' +
            '<div class="panel-header"><h2 id="meshJoinGuideTitle">What happens next</h2></div>' +
            '<ol class="mesh-join-steps"><li>You accept the signed invitation for its target space.</li>' +
            '<li>The other administrator approves the pairing.</li>' +
            '<li>This instance imports the snapshot and completes enrollment.</li></ol>' +
            '<p class="body-small">The signed invitation determines the target. This page reviews the server’s current preview before you accept.</p></aside>';
        return '<div class="page mesh-join-page">' +
            `<nav class="sd-breadcrumb" aria-label="Breadcrumb"><a href="${esc(returnHref)}">${returnLabel}</a><span aria-hidden="true">›</span><span>Join a shared space</span></nav>` +
            '<header class="page-header"><h1 id="meshJoinPageHeading" tabindex="-1">Join a shared space</h1></header>' +
            `<div class="mesh-join-layout"><section class="panel mesh-join-main">${mainContent}</section>${guide}</div></div>`;
    }

    function renderJoinSurface(contentEl, mainContent, returnToSpaceId, phase, detail = {}) {
        if (typeof HivemindLegacyHost !== 'undefined' && HivemindLegacyHost.meshJoin.external()) {
            contentEl.innerHTML = '<div id="meshJoinReactHost"></div>';
            HivemindLegacyHost.meshJoin.render({ mount: document.getElementById('meshJoinReactHost'),
                phase, returnToSpaceId, ...detail });
        } else {
            contentEl.innerHTML = joinPageFrame(mainContent, returnToSpaceId);
        }
    }

    function renderJoinPage(contentEl, epoch, returnToSpaceId) {
        if (typeof returnToSpaceId !== 'string' || !SPACE_ID_RE.test(returnToSpaceId)) returnToSpaceId = '';
        if (!isAdmin(state.identity)) {
            renderJoinSurface(contentEl, '<div class="panel-header"><h2>Invitation</h2></div>' + stateUnavailable('Requires deployment operator authority.'), returnToSpaceId, 'unavailable', { message: 'Requires deployment operator authority.' });
            return;
        }
        renderJoinSurface(contentEl, '<div class="panel-header"><h2>Invitation</h2></div>' + stateLoading('Loading Mesh status…'), returnToSpaceId, 'loading');
        loadStatus(epoch).then(() => {
            if (epoch !== AdminRouter.epoch || !isJoinRouteCurrent()) return;
            const sessionCurrent = _joinObservedSessionGeneration === null
                || _joinObservedSessionGeneration === state.sessionGeneration;
            if (!isAdmin(state.identity) || !meshAvailableNow() || !sessionCurrent) {
                renderJoinSurface(contentEl, '<div class="panel-header"><h2>Invitation</h2></div>' +
                    stateUnavailable('Mesh status is stale or unavailable. Return to Project Mesh and refresh before accepting an invitation.'), returnToSpaceId, 'unavailable', { message: 'Mesh status is stale or unavailable. Return to Project Mesh and refresh before accepting an invitation.' });
                return;
            }
            const pageGeneration = ++_joinPageGeneration;
            const ctx = {
                epoch,
                pageGeneration,
                sessionGeneration: state.sessionGeneration,
                sessionIdentity: _sessionIdentity(),
                statusGeneration: state.statusGeneration,
                returnToSpaceId,
                preview: { code: null, response: null },
                previewPending: false, previewDirty: false, previewError: '',
                inFlight: false, createdSpaceId: '',
                acceptSent: false, acceptInFlight: false, dismissed: false, refreshed: false,
                codeEl: null,
            };
            _joinFormContext = ctx;
            const form = '<div class="panel-header"><h2>Review invitation</h2></div>' +
                '<div class="form-group"><label class="form-label" for="meshAccCode">Invitation code</label>' +
                '<textarea class="form-input mono" id="meshAccCode" rows="4" autocomplete="off" spellcheck="false" placeholder="Paste the invitation code from the other administrator"></textarea></div>' +
                '<div id="meshJoinSummary" aria-live="polite"></div>' +
                '<div class="form-group"><label class="space-check"><input type="checkbox" id="meshAccCommit"> Request commit scope (in addition to read)</label></div>' +
                '<p class="body-small">Before accepting, stop every same-space agent, direct writer, consolidation, repair, restore, garbage-collection, and maintenance job. This attestation is an operational precondition; it does not coordinate another running process.</p>' +
                '<div class="form-group"><label class="space-check"><input type="checkbox" id="meshAccQuiesced"> I confirm that every same-space writer and maintenance job is quiesced.</label></div>' +
                '<div class="form-error" id="meshAccErr" role="alert" hidden></div>' +
                '<div class="actions mesh-join-submit"><button type="button" class="btn btn-primary" id="meshAccSubmit" disabled>Accept</button></div>';
            renderJoinSurface(contentEl, form, returnToSpaceId, 'form');
            ctx.codeEl = document.getElementById('meshAccCode');
            const quiesced = document.getElementById('meshAccQuiesced');
            const submit = document.getElementById('meshAccSubmit');
            if (!ctx.codeEl || !quiesced || !submit) return;
            ctx.codeEl.addEventListener('input', () => { requestJoinPreview(ctx); });
            quiesced.addEventListener('change', () => syncJoinForm(ctx));
            const commit = document.getElementById('meshAccCommit');
            if (commit) commit.addEventListener('change', () => syncJoinForm(ctx));
            submit.addEventListener('click', () => onJoinConfirm(ctx));
            syncJoinForm(ctx);
            const heading = document.getElementById('meshJoinPageHeading');
            if (heading) heading.focus({ preventScroll: true });
        });
    }

    function openAcceptInvitation(spaceId) {
        if (!isAdmin(_sessionIdentity())) { showToast('error', 'This action requires deployment operator authority.'); return; }
        const returnPath = typeof spaceId === 'string' && SPACE_ID_RE.test(spaceId)
            ? `/${encodeURIComponent(spaceId)}` : '';
        AdminRouter.go('/mesh/join/invitation' + returnPath);
    }

    async function onJoinConfirm(ctx) {
        if (joinContextIsStale(ctx) || ctx.inFlight) {
            setJoinError('meshAccErr', 'Mesh became unavailable while this page was open — refresh and try again.');
            return false;
        }
        const codeEl = document.getElementById('meshAccCode');
        const res = ctx.preview && ctx.preview.response;
        if (!codeEl || !res || ctx.preview.code !== codeEl.value || !joinActionable(ctx)) {
            setJoinError('meshAccErr', 'Wait for the invitation review to finish before accepting.');
            return false;
        }
        const quiesced = document.getElementById('meshAccQuiesced');
        if (!quiesced || quiesced.checked !== true) {
            setJoinError('meshAccErr', 'Confirm that all same-space writers and maintenance jobs are quiesced.');
            return false;
        }
        let parsed;
        try { parsed = decodeInvitationCode(codeEl.value); }
        catch { setJoinError('meshAccErr', 'That does not look like a valid invitation code.'); return false; }
        const targetSpaceId = res.target.space_id;
        const create = res.target.can_create_and_accept === true;
        const commit = document.getElementById('meshAccCommit');
        const scopes = res.target.can_retry_accept === true
            ? res.target.requested_scopes.slice()
            : (commit && commit.checked ? ['read', 'commit'] : ['read']);
        ctx.inFlight = true;
        syncJoinForm(ctx);
        try {
            if (create) {
                let created;
                try {
                    created = await callTool('space_create', {
                        space_id: targetSpaceId, description: JOIN_SPACE_DESCRIPTION,
                        rules: JOIN_PLACEHOLDER_RULES,
                    });
                } catch { created = null; }
                const createdOk = !!(created && ['ok', 'created'].includes(created.status));
                const createOutcome = createdOk
                    ? `Space “${targetSpaceId}” was created and is still blank; the invitation was not accepted.`
                    : `Creating space “${targetSpaceId}” did not confirm success (${joinFailureDetail(created)}), so the invitation was not accepted. The space may exist; check it before retrying.`;
                if (ctx.dismissed || joinContextIsStale(ctx)) {
                    // Detached while creating: never accept, but report every
                    // outcome, including one that may have created the space.
                    reportDetachedJoin(ctx, 'warn', createOutcome);
                    return false;
                }
                if (!createdOk) {
                    setJoinError('meshAccErr', `${createOutcome} The review below shows its current state.`);
                    requestJoinPreview(ctx);
                    return false;
                }
                ctx.createdSpaceId = targetSpaceId;
            }
            let accepted;
            ctx.acceptSent = true;
            ctx.acceptInFlight = true;
            try {
                accepted = await meshAdminAction('accept', {
                    invitation: parsed.invitation, secret: parsed.secret,
                    source_endpoint: parsed.source_endpoint, target_space_id: targetSpaceId, scopes,
                    quiesced: true,
                });
            } catch { accepted = { status: 'error', transport_unconfirmed: true, message: 'No response received' }; }
            finally { ctx.acceptInFlight = false; }
            parsed = null;
            const acceptedOk = !!(accepted && accepted.status === 'ok' && accepted.pair_id === res.preview.pair_id);
            const message = `Accept did not confirm success (${joinFailureDetail(accepted)}); the pairing may have been recorded.`;
            if (ctx.dismissed || joinContextIsStale(ctx)) {
                reportDetachedJoin(ctx, acceptedOk ? 'ok' : 'warn', acceptedOk
                    ? `Invitation for “${targetSpaceId}” accepted. Continue from Needs your attention.`
                    : ctx.createdSpaceId
                        ? `Space “${ctx.createdSpaceId}” was created and is still blank; it was not deleted. ${message} Check Needs your attention.`
                        : `${message} Check Needs your attention for “${targetSpaceId}”.`);
                if (ctx.dismissed) refreshAfterJoinDismissal(ctx);
                return false;
            }
            if (acceptedOk) {
                showJoinWatch(ctx, res.preview, accepted.state);
                return false; // the approval watch owns the page now
            }
            setJoinError('meshAccErr', ctx.createdSpaceId
                ? `Space “${ctx.createdSpaceId}” was created and is still blank; it was not deleted. ${message} The review below shows the next action (accept the existing blank space or retry).`
                : `${message} The review below shows the current state and whether Retry accept is needed.`);
            // Accept may have persisted the pairing before failing: re-review
            // so the next action (create, reuse or retry) is authoritative.
            requestJoinPreview(ctx);
            return false;
        } finally {
            ctx.inFlight = false;
            if (!joinContextIsStale(ctx)) syncJoinForm(ctx);
        }
    }

    // Leaving the page shows the pairing and its recovery actions in Needs
    // your attention — after an in-flight enrollment settles, so the list
    // never captures a transient state.
    function refreshAfterWatchDismissal(w) {
        if (!w.enrollInFlight && !w.refreshed && meshRouteAndSessionCurrent(w)) {
            w.refreshed = true;
            AdminRouter.refresh();
        }
    }

    function joinWatchIsStale(w) {
        return w.done
            || _activeJoinWatch !== w
            || w.pageGeneration !== _joinPageGeneration
            || !isJoinRouteCurrent()
            || AdminRouter.epoch !== w.epoch
            || !joinSessionCurrent(w)
            || !document.getElementById('meshJoinWait');
    }

    function setJoinStep(id, text) {
        const el = document.getElementById(id);
        if (el) el.textContent = text;
    }

    function stopJoinWatch(w, message) {
        if (w.timer !== null) { clearTimeout(w.timer); w.timer = null; }
        w.done = true;
        const btn = document.getElementById('meshJoinCheckNow');
        if (btn) btn.disabled = true;
        if (message) setJoinStep('meshJoinStatus', message);
        notifyJoinRefreshState();
    }

    function scheduleJoinCheck(w) {
        if (w.timer !== null) { clearTimeout(w.timer); w.timer = null; }
        const next = Date.now() + JOIN_CHECK_INTERVAL_MS;
        if (next > w.deadline) {
            w.timer = setTimeout(() => {
                w.timer = null;
                if (joinWatchIsStale(w)) return;
                w.autoStopped = true;
                if (!w.inFlight) setJoinStep('meshJoinStatus', 'Automatic checks stopped after 15 minutes. Use Check now once the other administrator has approved, or leave this page — the pairing stays in Needs your attention.');
            }, Math.max(0, w.deadline - Date.now()));
            return;
        }
        w.timer = setTimeout(() => {
            w.timer = null;
            if (joinWatchIsStale(w)) return;
            // A manual check in flight answers for this tick; keep the cadence.
            if (w.inFlight) { scheduleJoinCheck(w); return; }
            runJoinCheck(w, true);
        }, JOIN_CHECK_INTERVAL_MS);
    }

    async function runJoinCheck(w, automatic) {
        if (joinWatchIsStale(w) || w.inFlight || w.enrollStarted) return;
        w.inFlight = true;
        const btn = document.getElementById('meshJoinCheckNow');
        if (btn) btn.disabled = true;
        notifyJoinRefreshState();
        let res;
        try { res = await meshAdminApproval(w.pairId); }
        catch { res = { status: 'error', message: 'Request failed' }; }
        w.inFlight = false;
        if (joinWatchIsStale(w)) return;
        if (btn) btn.disabled = false;
        notifyJoinRefreshState();
        const when = new Date().toLocaleTimeString();
        const keepWatching = () => { if (automatic && !w.autoStopped) scheduleJoinCheck(w); };
        if (!res || res.status !== 'ok' || res.pair_id !== w.pairId) {
            const message = (res && res.message) ? String(res.message) : 'Request failed';
            if (res && JOIN_STOP_CODES.has(res.code)) {
                setJoinStep('meshJoinApproval', 'Approval: could not be verified');
                stopJoinWatch(w, `Automatic checks stopped: ${message}. The pairing stays in Needs your attention.`);
                return;
            }
            setJoinStep('meshJoinStatus', `Last check failed at ${when}: ${message}. Checking continues while this page is open.`);
            keepWatching();
            return;
        }
        if (res.approval === 'approved') {
            setJoinStep('meshJoinApproval', 'Approval: observed');
            startJoinEnrollment(w);
            return;
        }
        if (res.approval === 'pending' || res.approval === 'unreachable') {
            setJoinStep('meshJoinStatus', res.approval === 'pending'
                ? `Not approved yet (last checked ${when}).${w.autoStopped ? ' Automatic checks have stopped; use Check now.' : ''}`
                : `The source instance could not be reached (last checked ${when}).${w.autoStopped ? ' Automatic checks have stopped; use Check now.' : ''}`);
            keepWatching();
            return;
        }
        if (res.approval === 'cancelled') {
            setJoinStep('meshJoinApproval', 'Approval: cancelled by the other administrator');
            stopJoinWatch(w, 'The other administrator cancelled this pairing. Use Abandon in Needs your attention to release this space.');
            return;
        }
        const localState = String(res.state || '').replace(/_/g, ' ');
        if (res.state === 'active') {
            setJoinStep('meshJoinApproval', 'Approval: observed');
            setJoinStep('meshJoinImport', 'Snapshot import: complete');
            setJoinStep('meshJoinAcks', 'Acknowledgements: complete');
            stopJoinWatch(w, 'This pairing is already active on this instance.');
            return;
        }
        // Another tab or an operator action already moved this pairing on:
        // never enroll again from here (that would be an automatic retry).
        stopJoinWatch(w, `This pairing is now ${localState}. Continue from Needs your attention.`);
    }

    async function startJoinEnrollment(w) {
        if (joinWatchIsStale(w) || w.enrollStarted || _enrollInFlight.has(w.pairId)) return;
        w.enrollStarted = true;
        _enrollInFlight.add(w.pairId);
        if (w.timer !== null) { clearTimeout(w.timer); w.timer = null; }
        const btn = document.getElementById('meshJoinCheckNow');
        if (btn) btn.disabled = true;
        notifyJoinRefreshState();
        setJoinStep('meshJoinImport', 'Snapshot import: in progress');
        setJoinStep('meshJoinAcks', 'Acknowledgements: waiting for the import');
        setJoinStep('meshJoinStatus', 'Enrollment started: importing the signed snapshot, then sending the final acknowledgement. Keep this page open to follow it.');
        let res;
        w.enrollInFlight = true;
        try { res = await meshAdminAction('enroll', { pair_id: w.pairId }); }
        catch { res = { status: 'error', transport_unconfirmed: true, message: 'No response received' }; }
        finally { _enrollInFlight.delete(w.pairId); w.enrollInFlight = false; }
        if (w.dismissed || joinWatchIsStale(w)) {
            const ok = !!(res && res.status === 'ok');
            reportDetachedJoin(w, ok ? 'ok' : 'warn', ok
                ? `Enrollment of “${w.spaceId}” returned ${String(res.state || 'unknown').replace(/_/g, ' ')}. Check Needs your attention.`
                : `Enrollment of “${w.spaceId}” did not confirm success (${joinFailureDetail(res)}) and was not retried; it may have progressed. Check Needs your attention.`);
            if (w.dismissed) refreshAfterWatchDismissal(w);
            return;
        }
        if (res?.stepUp === true) {
            // A typed 403 refused this attempt before enrollment. Stay on the
            // watch, but recheck approval only after the person chooses Check now.
            w.enrollStarted = false;
            w.autoStopped = true;
            if (btn) btn.disabled = false;
            setJoinStep('meshJoinImport', 'Snapshot import: waiting for identity confirmation');
            setJoinStep('meshJoinAcks', 'Acknowledgements: waiting for enrollment');
            setJoinStep('meshJoinStatus', 'After confirming your identity, use Check now to continue enrollment.');
            notifyJoinRefreshState();
            return;
        }
        if (res && res.status === 'ok' && res.state === 'active' && res.source_confirmation_pending !== true && res.ack_status !== 202) {
            setJoinStep('meshJoinImport', 'Snapshot import: complete');
            setJoinStep('meshJoinAcks', 'Acknowledgements: complete');
            stopJoinWatch(w, `Enrollment complete — this instance is now an active member of “${w.spaceId}”.`);
            setJoinStep('meshJoinHint', 'Return to Project Mesh when you are ready.');
            return;
        }
        if (res && res.status === 'ok') {
            setJoinStep('meshJoinImport', 'Snapshot import: complete');
            setJoinStep('meshJoinAcks', 'Acknowledgements: waiting for the source confirmation');
            stopJoinWatch(w, `The snapshot was imported (state: ${String(res.state || 'unknown').replace(/_/g, ' ')}). The source has not confirmed the final acknowledgement yet; continue from Needs your attention if it does not settle.`);
            return;
        }
        setJoinStep('meshJoinImport', 'Snapshot import: not confirmed');
        setJoinStep('meshJoinAcks', 'Acknowledgements: not confirmed');
        stopJoinWatch(w, 'Enrollment did not confirm success and was not retried automatically; it may have progressed. Return to Project Mesh to see its current state in Needs your attention, where Complete enrollment, Resync, or Abandon remain available.');
        setJoinError('meshJoinErr', `Server diagnostic: ${joinFailureDetail(res)}`);
    }

    function showJoinWatch(ctx, preview, acceptedState) {
        const body =
            '<div id="meshJoinWait">' +
            '<div class="panel-header"><h2 id="meshJoinStateHeading" tabindex="-1">Pairing approval and enrollment</h2></div>' +
            `<p class="body-small">Joining space <strong>${esc(preview.space_id)}</strong> from the source instance <span class="mono-data mesh-join-id">${esc(preview.source_fingerprint)}</span>. Its administrator approves the pairing.</p>` +
            '<ol class="mesh-join-steps">' +
            '<li id="meshJoinAccepted">Invitation: accepted</li>' +
            '<li id="meshJoinApproval">Approval: waiting</li>' +
            '<li id="meshJoinImport">Snapshot import: not started</li>' +
            '<li id="meshJoinAcks">Acknowledgements: not started</li>' +
            '</ol>' +
            '<p class="body-small" id="meshJoinStatus" role="status" aria-live="polite">Checking every 30 seconds for up to 15 minutes while this page is open.</p>' +
            '<div class="actions"><button type="button" class="btn btn-secondary btn-sm" id="meshJoinCheckNow">Check now</button></div>' +
            '<p class="form-hint" id="meshJoinHint">Return to Project Mesh at any time. The pairing stays in Needs your attention, where Complete enrollment remains available.</p>' +
            '<div class="form-error" id="meshJoinErr" role="alert" hidden></div>' +
            '</div>';
        if (ctx.codeEl) ctx.codeEl.value = '';
        ctx.preview = { code: null, response: null };
        _joinFormContext = null;
        const w = {
            pairId: preview.pair_id, spaceId: preview.space_id,
            epoch: ctx.epoch, pageGeneration: ctx.pageGeneration,
            sessionGeneration: ctx.sessionGeneration, sessionIdentity: ctx.sessionIdentity,
            deadline: Date.now() + JOIN_WATCH_LIMIT_MS,
            timer: null, inFlight: false, enrollStarted: false, autoStopped: false, done: false,
            enrollInFlight: false, dismissed: false, refreshed: false,
        };
        const contentEl = document.getElementById('content');
        if (!contentEl) return;
        _activeJoinWatch = w;
        renderJoinSurface(contentEl, body, ctx.returnToSpaceId, 'watch', { spaceId: preview.space_id, fingerprint: preview.source_fingerprint });
        const heading = document.getElementById('meshJoinStateHeading');
        if (heading) heading.focus();
        const btn = document.getElementById('meshJoinCheckNow');
        if (btn) btn.addEventListener('click', () => { runJoinCheck(w, false); });
        notifyJoinRefreshState();
        if (acceptedState !== 'claimed') {
            // An idempotent accept retry of an already-progressed pairing:
            // report it, but let the observation decide (it never enrolls).
            runJoinCheck(w, false);
            return;
        }
        scheduleJoinCheck(w);
    }

    // ─────────────────────────── render entry ───────────────────────────

    function render(contentEl, params, ctx) {
        clearJoinPageState();
        const nextSessionGeneration = (ctx && Number.isInteger(ctx.sessionGeneration)) ? ctx.sessionGeneration : null;
        if (state.sessionGeneration !== nextSessionGeneration) {
            destroyDialog();
            state.status = null;
            state.statusEpoch = null;
            state.statusGeneration += 1;
            state.members = {};
            _modalGen += 1;
        }
        state.sessionGeneration = nextSessionGeneration;
        state.identity = (ctx && ctx.identity) || {};
        const epoch = ctx ? ctx.epoch : AdminRouter.epoch;
        if (AdminRouter.current().view === 'mesh-join') {
            destroyDialog();
            state.view = null;
            renderJoinPage(contentEl, epoch, params && params.returnToSpaceId);
        } else {
            renderWorkspace(contentEl, params, ctx, epoch);
        }
    }

    // A new or ended session never inherits a dialog or a displayed code.
    document.addEventListener('portal:session-generation-change', () => destroyDialog());

    // ─────────────────────────── action registration ───────────────────────────

    // Row controls keep these hooks; dialogs use the view's callbacks.
    registerAction('mesh-refresh', () => AdminRouter.refresh());
    registerAction('mesh-run-action', d => confirmMeshAction(d.pairId, d.meshAction));
    registerAction('mesh-prepare-source', d => openPrepareSource(d.spaceId));
    registerAction('mesh-create-invitation', d => openCreateInvitation(d.spaceId));
    registerAction('mesh-accept-invitation', d => openAcceptInvitation(d && d.spaceId));

    AdminViews.register('mesh', render);
    AdminViews.register('mesh-detail', render);
    AdminViews.register('mesh-join', render);
})();
