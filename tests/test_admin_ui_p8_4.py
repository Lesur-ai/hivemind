# -*- coding: utf-8 -*-
"""
P8-4 (#142) source-contract pins — Consolidation view + Operator tools.

Same technique as the ADM-01 pins in test_admin_console_security.py: read the
shipped frontend source and assert the contract-critical invariants that a
browser test could regress silently. These are NOT happy-path checks; each one
targets a specific data-honesty / security / feature-parity requirement of the
frozen design contract (DESIGN/hivemind/ADMIN_CONSOLE_DESIGN.md §4.6, §4.8,
§5.5, §5.8, §7.4, §8.2). Emoji-guard and forbidden-sink fences over these two
files live in test_admin_console_security.py (whole-wave scope).
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

_STATIC = Path(__file__).resolve().parents[1] / "src" / "live_mem" / "static"
_CONSOL = _STATIC / "js" / "admin" / "views-consolidation.js"
# #1195: the shared consolidation launcher is owned by the legacy host.
_HOST = _STATIC / "js" / "admin" / "legacy-host.js"
_OPER = _STATIC / "js" / "admin" / "views-operator.js"
_CSS = _STATIC / "css" / "admin.css"
_GC_RUNTIME = Path(__file__).resolve().parent / "js" / "admin_gc_runtime.mjs"
# #1874: per-space maintenance (compact, repair, orphan-note GC) moved from the
# retired operator page into Space Settings. Its pins follow the new owner; the
# behavioral GC/compaction oracles run in tests/js/space_settings_runtime.mjs.
_SPACE_BASE = Path(__file__).resolve().parents[1] / "frontend" / "portal" / "src" / "shell" / "space-base"
_MAINT_JS = _SPACE_BASE / "maintenance.js"
_MAINT_JSX = _SPACE_BASE / "Maintenance.jsx"

# §8.2 forbidden non-claims vocabulary (the ADR-0018 8-token guardrail),
# extended by this contract to every UI string.
_FORBIDDEN_TOKENS = (
    "quorum",
    "hub topology",
    "permanent master",
    "leader runtime",
    "crdt",
    "multi-space merge",
    "parallel consolidation",
    "multi-tenant",
)


@pytest.fixture(scope="module")
def consol() -> str:
    return _CONSOL.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def launcher() -> str:
    source = _HOST.read_text(encoding="utf-8")
    start = source.index("function openConsolidationLauncher(")
    return source[start:source.index("\nfunction ", start + 1)]


@pytest.fixture(scope="module")
def oper() -> str:
    return _OPER.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def maint() -> str:
    return _MAINT_JS.read_text(encoding="utf-8") + "\n" + _MAINT_JSX.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def css() -> str:
    return _CSS.read_text(encoding="utf-8")


def _extract_fn(src: str, signature: str) -> str:
    """Return the source of a JS function by brace-matching from its signature."""
    i = src.index(signature)
    b = src.index("{", i)
    depth = 0
    for j in range(b, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[i : j + 1]
    return src[i:]


def _css_banner(css: str, start_marker: str, end_marker: str | None) -> str:
    i = css.index(start_marker)
    j = css.index(end_marker, i) if end_marker else len(css)
    return css[i:j]


# ─────────────────────────── registration & tool binding ───────────────────────────


class TestRegistration:
    def test_consolidation_registers(self, consol):
        assert "AdminViews.register('consolidation'" in consol

    def test_operator_registers(self, oper):
        assert "AdminViews.register('operator'" in oper


def test_operator_runtime_contract():
    """Exercise the shipped operator view (backups, maintenance entry) with deferred promises."""
    node = shutil.which("node") or shutil.which("nodejs")
    assert node is not None, "Node.js is required for the admin GC runtime harness"
    completed = subprocess.run(
        [node, str(_GC_RUNTIME), str(_OPER)],
        cwd=_STATIC.parent.parent.parent,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert completed.stdout.strip() == "admin operator runtime: ok"


class TestRealToolBinding:
    """Data honesty (§5): every widget consumes a real tool — no invented data."""

    def test_consolidation_tools(self, consol):
        for tool in (
            "bank_consolidation_queues",
            "bank_consolidation_status",
            "bank_consolidate",
            "bank_stale_spaces",
        ):
            assert f"'{tool}'" in consol, f"consolidation view missing {tool}"

    def test_operator_tools(self, oper, maint):
        for tool in ("backup_list", "backup_create", "backup_restore", "backup_delete", "space_list"):
            assert f"'{tool}'" in oper, f"operator view missing {tool}"
        for tool in ("bank_compact", "bank_repair", "admin_gc_notes"):
            assert f"'{tool}'" in maint, f"Settings maintenance missing {tool}"
            assert f"callTool('{tool}'" not in oper, f"retired operator maintenance still calls {tool}"

    def test_no_n_plus_one_or_wrong_source(self, consol, oper):
        # §5.0: list/lane views never fan out to space_info / graph_status.
        for src, name in ((consol, "consolidation"), (oper, "operator")):
            assert "space_info" not in src, f"{name} calls space_info (N+1 hazard)"
            assert "graph_status" not in src, f"{name} calls graph_status"

    def test_only_shared_controller_schedules_reads(self, consol, oper):
        # Portal §17 replaces both view-local loops with one shared controller.
        # Runtime proof exercises defaults, backoff and lifecycle in the browser code.
        for src in (consol, oper):
            assert "setInterval" not in src
            assert "setTimeout" not in src
        assert consol.count("PortalRefresh.register(") == 1
        assert "anyLaneActive(state.data) || detailActive()" in consol


# ─────────────────────────── scope-widening guard (§4.5 E4) ───────────────────────────


class TestConsolidateScope:
    def test_mine_sends_agent(self, launcher):
        assert "agent: scope === 'all' ? '' : agent" in launcher

    def test_mine_hard_refuses_empty_client_name(self, launcher):
        guard = launcher.index("(scope === 'mine' && !agent.trim())")
        call = launcher.index("callTool('bank_consolidate'")
        assert guard < call
        assert "return false;" in launcher[guard:call]

    def test_all_scope_is_manage_gated(self, launcher):
        assert "permissions.includes('manage') || permissions.includes('admin')" in launcher
        assert "(scope === 'all' && !canManage)" in launcher
        assert "agent: scope === 'all' ? '' : agent" in launcher

    def test_stale_paths_make_privileged_global_scope_explicit(self, consol):
        # Individual stale rows use the shared explicit scope selector.
        assert "openPicker(d.space, spaces)" in consol
        body = _extract_fn(consol, "async function submitAllStale(")
        assert "bank_consolidate" in body
        assert "if (hasManage()) args.agent = '';" in body

    def test_bulk_stale_confirmation_names_the_exact_scope(self, consol):
        body = _extract_fn(consol, "async function startConsolidateAllStale(")
        assert "All agents' live notes in every listed space" in body
        assert "Only your own live notes in every listed space" in body

    def test_result_modals_are_not_auto_closed(self, consol):
        # A confirm-modal onConfirm that REPLACES the shared modal with a result
        # or error must return false — returning true lets the shell's confirm
        # wrapper closeModal() the just-shown modal.
        assert "await submitAllStale(captured, epoch, confirmOp); return false;" in consol

    def test_stale_epoch_guards_return_false_not_true(self, consol):
        # A stale continuation must NOT return true: the shell's confirm
        # wrapper would closeModal() a newer route's modal.
        assert "AdminRouter.epoch !== epoch) return true" not in consol

    def test_all_stale_scans_before_confirmation(self, consol):
        # Re-scan first, confirm the exact captured set, then submit only that
        # set (never re-scan after confirm).
        body = _extract_fn(consol, "async function startConsolidateAllStale(")
        assert "bank_stale_spaces" in body, "all-stale does not re-scan before confirming"
        assert "captured" in body
        submit = _extract_fn(consol, "async function submitAllStale(")
        assert "bank_stale_spaces" not in submit, "submission must not re-scan (uses captured set)"

    def test_fifo_queue_jobs_rendered_as_inspectable_rows(self, consol):
        # MEDIUM fix: the FIFO queue payload (queued_jobs[]) renders as position +
        # scope chips that open the job inspector — not just a bare queued_count.
        # #1198: display-ready row fields (incl. queue_position) moved into rowView.
        body = (
            _extract_fn(consol, "function collectJobs(")
            + _extract_fn(consol, "function rowView(")
            + _extract_fn(consol, "function jobRow(")
        )
        assert "queued_jobs" in body
        assert "consol-job" in body
        assert "queue_position" in body
        assert "scope_label" in body

    def test_job_inspector_renders_full_payload(self, consol):
        # The inspector surfaces provenance, guarantee, and lifecycle
        # timestamps, not just space/scope/progress.
        body = _extract_fn(consol, "function renderJob(")
        for field in ("requested_by", "guarantee", "requested_at", "started_at", "finished_at"):
            assert field in body, f"job inspector omits {field}"

    def test_all_notes_control_visible_but_disabled_without_manage(self, launcher):
        assert "canManage ? '' : ' disabled'" in launcher
        assert "All agents requires manage or admin permission." in launcher


# ─────────────────────────── typed-confirmation & destructive UX (§7.4) ───────────────────────────


class TestTypedConfirmation:
    def test_uses_destructive_modal_for_backup_restore_and_delete(self, oper, maint):
        # Backup restore/delete use the typed-confirmation modal. GC delete is a
        # danger button behind a typed challenge; consolidation is not destructive.
        assert oper.count("showDestructiveModal(") >= 2
        assert '<Button variant="danger" disabled={working || typed !== gcChallenge(proof)' in maint
        assert '<Button variant="primary" disabled={working || !proof || !snapshot.actions.maintenanceGcConsolidate?.enabled}' in maint

    def test_backup_id_challenge(self, oper):
        assert "typedConfirmation: backupId" in oper

    def test_gc_exact_count_challenge_and_warning(self, maint):
        assert "export const gcChallenge = proof => `delete ${proof.count} notes`;" in maint
        assert "without consolidation`}>Their content is lost." in maint
        assert "if (confirmation !== gcChallenge(proof))" in maint

    def test_empty_target_guard(self, oper):
        # Never open a typed-confirm with an empty challenge (§7.4.1 nit).
        assert "if (!backupId)" in oper


# ─────────────────────────── restore fail-closed honesty (§5(a)/D7) ───────────────────────────


class TestRestoreFailClosed:
    def test_never_sends_unsafe_recovery(self, oper):
        assert "unsafe_recovery" not in oper

    def test_uniform_error_no_message_parsing(self, oper):
        # §5(a)/D7: French server messages are never parsed / pattern-matched to
        # branch. Restore errors get ONE uniform treatment.
        for bad in (".message.includes(", ".message.indexOf(", ".message.match("):
            assert bad not in oper, f"operator view parses a server message: {bad}"
        # no hardcoded French-message matching of the target-exists refusal
        assert "Supprimez" not in oper
        assert "restoreErrorHtml" in oper
        assert "unsafe-recovery path is an MCP-client operation" in oper

    def test_restore_discloses_data_only_and_bootstrap_regrant_boundary(self, oper):
        restore = _extract_fn(oper, "function confirmRestore(")
        assert restore.count("restore never restores token allowlists") == 1
        assert restore.count("Access was not restored.") == 1
        assert restore.count("space_invite_token") == 2
        assert restore.count("admin_update_token") == 2
        assert restore.count("admin_bulk_update_tokens") == 2
        assert restore.count("Never delete and recreate") == 2


# ─────────────────────────── token purge lives in Access only (§4.8 M6) ───────────────────────────


class TestPurgeCrossLink:
    # #1874: the token console is retired (#1740). No purge control and no link
    # to the removed #/access route; Settings explains the unavailability instead.
    def test_no_purge_control(self, oper, maint):
        assert "admin_purge_tokens" not in oper + maint, "a purge control is rendered"

    def test_no_link_to_retired_access_route(self, oper, maint):
        settings = (_SPACE_BASE / "Settings.jsx").read_text(encoding="utf-8")
        for src in (oper, maint, settings):
            assert "#/access" not in src and "#/identity/tokens" not in src
        assert "Token administration, revocation and purge are no longer available in the Portal." in settings


# ─────────────────────────── GC space-scoped only (§4.8 M5) ───────────────────────────


class TestGcConstraints:
    def test_gc_never_global(self, maint):
        # Every GC call goes through the mount's scoped call(), which adds this
        # space's id and refuses another; no space_id literal can widen it.
        calls = re.findall(r"call\('admin_gc_notes', ([^)]*)\)", maint)
        assert len(calls) == 2  # check, and the shared mutation lane
        for args in calls:
            assert "space_id" not in args

    def test_only_backup_all_uses_empty_space(self, oper):
        # The single legitimate empty space_id is the admin all-spaces backup.
        assert oper.count("space_id: ''") == 1
        assert "backup_create" in oper

    def test_gc_is_admin_gated(self, maint):
        assert "export const canCollectGarbage = identity =>" in maint
        # The server refuses every signed-in browser session (#1891 round 1): explain, never offer.
        assert "export const gcUnavailableToSession = identity => identity?.auth_mode === 'browser';" in maint
        assert "!!identity && !gcUnavailableToSession(identity)" in maint and "permitted(identity, 'admin');" in maint
        assert "{gc && canCollectGarbage(session()) ? <OldNotes" in maint
        assert ": gc && gcUnavailableToSession(session()) ? <div className=\"hm-space-settings-row\" data-gc-row=\"unavailable\">" in maint
        for action in ("maintenanceGcScan", "maintenanceGcConsolidate", "maintenanceGcDelete"):
            assert f"{action}: action(" in maint and "canCollectGarbage)" in maint

    def test_gc_exposes_all_three_explicit_modes(self, maint):
        # The check binds the chosen action; both mutations send the reviewed token.
        assert "{ max_age_days: maxAgeDays, confirm: false, delete_only: mode === 'delete' }" in maint
        assert "{ max_age_days: proof.maxAgeDays, confirm: true, delete_only: false,\n        expected_eligible_set_token: proof.token }" in maint
        assert "{ max_age_days: proof.maxAgeDays, confirm: true, delete_only: true,\n        expected_eligible_set_token: proof.token }" in maint
        assert "unavailable pending" not in maint.lower()

    def test_gc_proof_cache_has_exact_identity_fields(self, maint):
        start = maint.index("? Object.freeze({ spaceId: identity.spaceId")
        cache = maint[start:maint.index("}) : null;", start)]
        keys = {part.split(":")[0].strip() for part in cache.replace("? Object.freeze({", "").split(",") if part.strip()}
        assert keys == {"spaceId", "view", "sessionGeneration", "epoch", "maxAgeDays", "mode", "count", "token"}
        for field in ("spaceId: identity.spaceId", "view: identity.view", "sessionGeneration: identity.sessionGeneration",
                      "epoch: identity.epoch", "maxAgeDays,", "mode,", "count: total,", "token"):
            assert field in cache, field
        assert "typeof token === 'string' && token.length > 0" in maint

    def test_gc_threshold_is_exact_nonnegative_integer_or_refused(self, maint):
        parser = _extract_fn(maint, "export function gcAge(")
        assert r"if (!/^\d+$/.test(text)) return null;" in parser
        assert "Number.isSafeInteger(value)" in parser
        assert "parseInt" not in parser

    def test_gc_messages_are_never_parsed_and_always_use_server_slot(self, maint):
        for bad in (".message.includes(", ".message.indexOf(", ".message.match("):
            assert bad not in maint
        assert maint.count("<ServerMessage>") >= 4

    def test_gc_typed_partial_and_conflict_are_not_success(self, maint):
        result = _extract_fn(maint, "export function gcReceipt(")
        assert "status === 'partial' && reason === 'partial_delete'" in result
        assert "status === 'partial' && reason === 'partial_consolidation'" in result
        assert "status === 'conflict'" in result
        assert "Nothing was retried." in result
        assert "remove && status === 'deleted'" in result
        assert "failure_reason" in result
        assert "It is not resent automatically." in result


class TestCompactionDiagnostics:
    def test_compact_result_never_fabricates_null_post_size(self, maint):
        assert "export const knownBytes = value => typeof value === 'number' && Number.isFinite(value) && value >= 0" in maint
        assert "'Final size could not be verified.'" in maint
        assert "typeof result.total_size_after !== 'number' ? <p>Final size could not be verified.</p>" in maint

    def test_compact_partial_and_error_preserve_typed_safe_diagnostics(self, maint):
        failure = _extract_fn(maint, "export function compactionFailure(")
        assert "result?.recovery_required === true || result?.apply_may_have_mutated === true" in failure
        for field in ("failure_reason", "failed_phase", "rollback_outcome", "failures", "remediation", "files_applied_before_failure"):
            assert field in failure
        for field in ("preimage_id", "source_sha256", "result_sha256"):
            assert field in maint
        assert "Recovery is required. No automatic retry was attempted." in maint

    def test_compact_target_diagnostic_is_closed_and_content_free(self, maint):
        detail = _extract_fn(maint, "export function safeTargetDetail(")
        for field in ("operation_index", "target_resolution", "target_match_count", "target_heading_sha256"):
            assert field in detail
        assert "failure.heading" not in detail and ".heading" not in detail
        assert "target: safeTargetDetail(file)" in maint

    def test_job_inspector_reports_the_bank_size_advisory_and_no_compaction_envelope(self, consol, oper):
        """The pre-consolidation advisory appears on succeeded AND failed jobs."""
        render = _extract_fn(consol, "function renderBankSizeAdvisory(")
        items = _extract_fn(consol, "function advisoryItems(")
        job = _extract_fn(consol, "function renderJob(")
        # Both owners consume the same validated rows after the React extraction.
        assert "result.bank_size_advisory" in items
        assert "Number.isSafeInteger(item.utf8_bytes)" in items and "Number.isSafeInteger(item.max_size)" in items
        assert "advisoryItems(result).map(" in render
        assert "advisory: advisoryItems(job.result)" in _extract_fn(consol, "function jobView(")
        assert "esc(item.filename)" in render and "esc(String(item.utf8_bytes))" in render
        assert "automatic compaction result" in render
        assert job.count("renderBankSizeAdvisory(job.result)") == 2
        for banned in ("renderCompactionAdvisory", "renderSafeCompactionFailures", "compaction_advisory", "compaction_failures"):
            assert banned not in consol, banned
        # the operator GC banner has no compaction branch either
        assert "compaction_advisory" not in oper and "gcAdvisoryAgents" not in oper
        assert "bank_consolidation_status" in consol

# ─────────────────────────── dry-run defaults (§4.8 M3/M4) ───────────────────────────


class TestDryRunDefaults:
    def test_compact_repair_two_step(self, maint):
        for action in ("settingsCheckSize", "maintenanceCompact", "maintenanceRepairScan", "maintenanceRepair"):
            assert f"{action}: action(" in maint, f"missing maintenance action {action}"

    def test_dry_is_the_default_action(self, maint):
        # Opening a row always runs its dry check; the write is a separate button
        # offered only from that check's successful result in the same dialog.
        assert "open('compact', 'settingsCheckSize')" in maint and "settingsCheckSize: action(ctx => ctx.call('bank_compact', { dry_run: true }))" in maint
        assert "open('repair', 'maintenanceRepairScan')" in maint and "maintenanceRepairScan: action(ctx => ctx.call('bank_repair', { dry_run: true }))" in maint
        assert "{size && result.files_over_limit > 0 ? <Button variant=\"primary\" disabled={busy} onClick={() => { void apply('maintenanceCompact'); }}>" in maint
        assert "{repairs && result.repairs.length + result.duplicates.length > 0 ? <Button" in maint

    def test_apply_bound_to_the_mounted_space(self, maint):
        # Every maintenance call goes through the mount's scoped call() and is
        # refused once that space, session or route is no longer current.
        assert "if (!allowed(session()) || !ctx.isCurrent()) return { status: 'refused', code: 'access_denied' };" in maint

    def test_no_pre_checked_confirm_control(self, oper, maint):
        # §7.4.1 / M5: confirm is never defaulted by a pre-checked control.
        assert 'type="checkbox"' not in oper + maint
        assert "Checkbox" not in maint
        assert "confirm: false" in maint  # GC check
        assert "confirm: true" in oper    # backup restore / delete typed confirm


# ─────────────────────────── escaping & static modal titles (§7.3.3) ───────────────────────────


class TestEscapingDiscipline:
    def test_dataset_derived_job_id_is_escaped(self, consol):
        # data-job-id carries a dataset value reused in HTML -> must be esc()'d.
        # #1198: the id flows through rowView, coerced to a string from job.job_id.
        assert 'data-job-id="${esc(row.job_id)}"' in _extract_fn(consol, "function jobRow(")
        row_view = _extract_fn(consol, "function rowView(")
        assert "const jid = String(job.job_id || '');" in row_view
        assert "job_id: jid," in row_view

    def test_job_modal_title_is_static_not_raw_dataset(self, consol):
        # R3 class: the modal title must be a constant, never a raw dataset value.
        assert "showModal('Consolidation job'" in consol

    def test_space_anchors_encode_and_escape(self, consol, oper):
        for src in (consol, oper):
            assert "encodeURIComponent(sid)" in src or "encodeURIComponent(spaceId)" in src


# ───────────────────── modal ownership and staleness ─────────────────────


class TestRoundThreeFixes:
    def test_all_stale_summary_renders_server_messages(self, consol):
        # §5.0/§5(a): the batch summary shows each row's verbatim server message,
        # not a bare status.
        body = _extract_fn(consol, "function showAllStaleSummary(")
        assert "serverMessage(r.message)" in body

    def test_gc_dry_run_renders_message_for_every_shape(self, maint):
        # The check's message is rendered always, not only on the empty branch.
        scan = maint[maint.index("function GcScan("):maint.index("/** Old SHORT notes")]
        assert scan.count("<ServerMessage>{typeof data.message === 'string' ? data.message : ''}</ServerMessage>") == 2

    def test_backup_not_found_is_neutral_not_error(self, oper):
        # §5(a)/§5.8.1: typed not_found is a neutral state, never red "failed".
        r = _extract_fn(oper, "function confirmRestore(")
        assert "status === 'not_found'" in r
        d = _extract_fn(oper, "function confirmDeleteBackup(")
        assert "status === 'not_found'" in d

    def test_absent_metrics_use_dash_not_fabricated_zero(self, oper, maint):
        # numOr renders a real number (incl. 0) but "—" for an ABSENT field.
        assert "function numOr(" in oper
        for metric in ("numOr(data.spaces_backed_up)",):
            assert metric in oper, f"missing {metric} — a required metric may fabricate 0"
        assert "const n = value => typeof value === 'number' ? String(value) : '—';" in maint
        assert "n(result.files_scanned)" in maint

    def test_same_route_modal_instance_token_present(self, consol, oper):
        # A slow/out-of-order continuation must not close/overwrite
        # a newer same-route modal — guarded by a modal-instance token.
        for src in (consol, oper):
            assert "beginModalOp()" in src
            assert "modalOpCurrent(op)" in src

    def test_maintenance_dry_runs_have_target_guard(self, maint):
        # A check resolving after a newer check, an age edit, a mutation or a
        # change of space/session must not repaint or arm anything.
        assert "if (seq !== scans || mutation || !ctx.isCurrent()) {" in maint

    def test_session_ownership_guards_and_batch_abort(self, consol, oper):
        # Logout/401 wipes the shell but doesn't bump the epoch, so
        # continuations must verify the session is still active. The sequential
        # batch must ABORT on session loss (no cross-session mutation).
        for src in (consol, oper):
            assert "function sessionActive(" in src
            assert "sessionActive()" in src
        assert "sessionActive()" in _extract_fn(consol, "async function submitAllStale(")

    def test_all_stale_rescan_branches_on_status(self, consol):
        # An error/sentinel re-scan is never a false "No stale banks" —
        # only status:ok + empty spaces[] is empty.
        body = _extract_fn(consol, "async function startConsolidateAllStale(")
        assert "rate_limited" in body and "truncated" in body
        assert "scan.status !== 'ok'" in body

    def test_gc_mutation_has_its_own_lane(self, maint):
        # A check never invalidates a pending mutation; a mutation cancels any
        # pending check and owns the single lane until it settles.
        assert "if (mutation) return blocked('Another cleanup is still running.');" in maint
        assert "const owner = mutation = Object.freeze({ action });\n    scans += 1;" in maint
        assert "if (mutation === owner) mutation = null;" in maint

    def test_stale_scan_drops_out_of_order_responses(self, consol):
        # Two scans on the same route must not let the
        # earlier response overwrite the newer result / state.staleData.
        assert "_staleGen" in consol
        body = _extract_fn(consol, "async function scanStale(")
        assert "++_staleGen" in body and "_staleGen" in body

    def test_all_stale_and_create_backup_have_modal_token(self, consol, oper):
        # The all-stale flow and create/all-spaces backup
        # also carry the modal-instance token (not just restore/delete).
        assert "beginModalOp()" in _extract_fn(consol, "async function startConsolidateAllStale(")
        assert "beginModalOp()" in _extract_fn(oper, "function openCreateBackup(")
        assert "beginModalOp()" in _extract_fn(oper, "function backupAll(")


class TestRoundSevenFixes:
    def test_all_spaces_backup_forwards_optional_description(self, oper):
        # The fleet-backup modal must expose the optional description and
        # forward it only when non-empty.
        body = _extract_fn(oper, "function backupAll(")
        assert "opBackupAllDesc" in body
        assert "args.description = desc" in body
        # never send an empty description key
        assert "if (desc)" in body

    def test_stale_mode_scans_on_activation(self, consol):
        # Entering stale mode runs an initial scan
        # and never flashes a prior activation's cached rows.
        body = _extract_fn(consol, "registerAction('consol-stale-toggle'")
        assert "scanStale()" in body
        assert "state.staleData = null" in body

    def test_dry_run_revokes_prior_apply_authorization(self, maint):
        # A NEW check must clear the prior Apply authorization immediately, so
        # a stale/failed newer preview can never leave Apply enabled.
        assert "function open(kind, action) { setDialog(kind); setSelected(null); setApplied(false); setResult(null); void run(action); }" in maint
        assert "      // Starting any check revokes the prior proof before validation or I/O.\n      set({ proof: null });" in maint

    def test_stale_cache_marker_is_unique_hash_and_fails_closed(self, consol):
        # The owner marker must be the UNIQUE token_hash only — never the
        # non-unique client_name — and must FAIL CLOSED (drop the cache)
        # whenever the hash is absent, so two
        # same-named sessions can never be equated and repaint prior stale rows.
        body = _extract_fn(consol, "function render(")
        assert "identity.token_hash" in body
        assert "state.owner" in body
        # no non-unique fallback in the owner computation (comments may mention
        # client_name to explain WHY it is excluded; the code must not read it)
        assert "identity.client_name" not in body, (
            "owner marker must not fall back to non-unique client_name"
        )
        # absent hash => null => unconditional clear (fail closed)
        assert "owner === null" in body
        assert "state.staleData = null" in body
        assert "state.staleMode = false" in body

    def test_duplicate_enqueue_not_fabricated(self, consol):
        # The coalesced-duplicate payload is byte-identical to a fresh enqueue,
        # so the console renders its TRUE
        # running/queued state and must NOT fabricate an "already queued" label.
        assert "already queued" not in consol.lower()


# ─────────────────────────── forbidden vocabulary (§8.2) ───────────────────────────


class TestForbiddenVocabulary:
    def test_js_files_clean(self, consol, oper, maint):
        for src, name in ((consol.lower(), "consolidation"), (oper.lower(), "operator"), (maint.lower(), "maintenance")):
            for tok in _FORBIDDEN_TOKENS:
                assert tok not in src, f"{name} view contains forbidden token {tok!r}"

    def test_css_banners_clean(self, css):
        banners = _css_banner(
            css, "/* ===== view:consolidation (P8-4) ===== */", "/* ===== view:audit (P8-6) ===== */"
        ) + _css_banner(css, "/* ===== view:operator (P8-4) ===== */", None)
        low = banners.lower()
        for tok in _FORBIDDEN_TOKENS:
            assert tok not in low, f"CSS P8-4 banner contains forbidden token {tok!r}"


# ---------------------------------------------------------------------------
# Un run peut désormais RÉUSSIR alors que sa compaction a été refusée.
# Le rendu de succès doit donc porter l'aveu, sinon l'unique atténuation du
# risque résiduel de croissance non bornée ne fonctionne pas : l'opérateur
# verrait un succès propre.
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# L'aveu consultatif doit atteindre TOUS les consommateurs, pas
# seulement la vue Consolidation. Un correctif partiel laisse un run consultatif
# passer pour un succès propre partout ailleurs.
# ---------------------------------------------------------------------------
