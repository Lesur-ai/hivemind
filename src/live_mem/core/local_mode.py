# -*- coding: utf-8 -*-
"""LOCAL-2 (#756): durable auth mode, the local caller and its fixed profile.

Contract: DESIGN/hivemind/AUTH_LOCAL_NONE_V170.md §§4–7; PLAN:
DESIGN/hivemind/plans/PLAN-local-declared-access.md.

The process admits its mode once at startup from the audited authority store
(``admit_store_mode``) and keeps it for its whole lifetime: transitions are
offline (``maintenance_cli auth-mode``) and take effect at restart. Under
``off`` every request admitted by the ingress becomes one ``LocalCaller``; it
carries no token, permission level, principal or grant. Deferred work captures
the caller's closed provenance and re-reads the record before each effect, so
work from another epoch is held instead of executed.
"""

from __future__ import annotations

import asyncio
import contextvars
from contextlib import contextmanager
from hashlib import sha256

from hivemind_identity import local_mode_values as values
from hivemind_identity.local_mode_values import LocalModeValueError


class LocalModeStartupError(RuntimeError):
    """This deployment cannot serve its configured mode; nothing was opened."""


class LocalModeError(RuntimeError):
    """A local effect is refused; ``str(error)`` is a fixed code."""


class LocalEffectUnsupported(LocalModeError, AttributeError):
    """An effect with no proof point; ``getattr(storage, name, None)`` sees none."""


# ─── Process mode state ──────────────────────────────────────────────────────


class ModeState:
    """Mode admitted at startup; immutable for the process lifetime."""

    __slots__ = ("mode", "epoch", "sealed_spaces", "origin_instance_id", "stale_sessions", "stale_oauth", "store_bound")

    def __init__(self, mode, epoch, sealed_spaces=frozenset(), origin_instance_id=None,
                 stale_sessions=(), stale_oauth=(), store_bound=False):
        object.__setattr__(self, "mode", mode)
        object.__setattr__(self, "epoch", epoch)
        object.__setattr__(self, "sealed_spaces", frozenset(sealed_spaces))
        object.__setattr__(self, "origin_instance_id", origin_instance_id)
        object.__setattr__(self, "stale_sessions", frozenset(stale_sessions))
        object.__setattr__(self, "stale_oauth", frozenset(stale_oauth))
        object.__setattr__(self, "store_bound", store_bound)

    def __setattr__(self, name, value):
        raise AttributeError("ModeState is immutable")

    def __repr__(self):
        return f"ModeState(mode={self.mode!r}, epoch={self.epoch})"


_state: ModeState | None = None


def current_mode_state() -> ModeState | None:
    return _state


def local_mode_active() -> bool:
    """True only in a process whose startup admitted ``off``."""
    state = _state
    return state is not None and state.mode == "off"


def sealed_spaces() -> frozenset:
    state = _state
    return state.sealed_spaces if state is not None and state.mode == "off" else frozenset()


def space_visible(space_id) -> bool:
    """Sealed spaces are absent from every listing, count and search (§5)."""
    if _state is not None and _state.mode == 'off' and _state.store_bound:
        try:
            return _store_space_allowed(_state, space_id)
        except Exception:
            return False
    return space_id not in sealed_spaces()


def space_unavailable() -> dict:
    """The uniform refusal of a sealed space; it names nothing."""
    return {"status": "error", "code": "space_unavailable",
            "message": "This space is unavailable in local mode"}


def admit_store_mode(store, configured: str, *, worker=False) -> ModeState:
    """Admit one audited store mode and capture its durable transition epoch."""
    global _state
    _state = None
    try:
        if not worker:
            store.verify_audit()
        mode, epoch, instance = store.read(None, lambda q: (q.auth_mode, q.auth_mode_epoch, q.instance_id))
        if configured not in ('on', 'off') or mode != configured:
            raise LocalModeStartupError('auth_mode_mismatch')
        if not instance or instance == store.deployment_id:
            raise LocalModeStartupError('mode_unverifiable')
        _state = ModeState(mode, epoch, origin_instance_id=instance if mode == 'off' else None, store_bound=True)
        return _state
    except LocalModeStartupError:
        raise
    except Exception:
        raise LocalModeStartupError('mode_unverifiable') from None


def _store_mode():
    from .auth_runtime import get_auth_runtime
    runtime = get_auth_runtime()
    if runtime is None or not getattr(runtime, '_store_only', False):
        return None
    try:
        return runtime.authority.read(None, lambda q: (q.auth_mode, q.auth_mode_epoch))
    except Exception:
        raise LocalModeError('mode_unverifiable') from None


def _store_space_allowed(state, space_id):
    def read(q):
        if (q.auth_mode, q.auth_mode_epoch) != ('off', state.epoch) or q.instance_id != state.origin_instance_id:
            raise LocalModeError('mode_changed')
        if space_id is None:
            return True
        tenant = q.default_tenant_id
        if tenant is None:
            raise LocalModeError('mode_unverifiable')
        space = q.scoped(tenant).get('spaces', (space_id,))
        return space is not None and space['kind'] == 'common' and space['status'] == 'active' and space['mesh_bound'] == 0
    try:
        from .auth_runtime import get_auth_runtime
        runtime = get_auth_runtime()
        if runtime is None or not getattr(runtime, '_store_only', False):
            raise LocalModeError('mode_unverifiable')
        return runtime.authority.read(None, read)
    except LocalModeError:
        raise
    except Exception:
        raise LocalModeError('mode_unverifiable') from None


def mode_fields():
    """Public deployment context; service health is independent of authentication."""
    state = current_mode_state()
    return {'auth_mode': 'on' if state is None else state.mode,
            'mode_epoch': 0 if state is None else state.epoch}


def capture_job_context():
    """New work captures the admitted epoch; old epoch-zero inputs stay old."""
    context = mode_fields()
    return context if context['mode_epoch'] else None


# ─── Local caller (§4.1) ─────────────────────────────────────────────────────

_INGRESS_ADMISSION = object()
LOCAL_TYPE = values.CALLER_KIND


class LocalCaller:
    """Request-local ``local_declared`` value. Only the ``off`` ingress builds it."""

    __slots__ = ("declared_agent", "local_actor_id", "mode_epoch", "origin_instance_id")

    def __init__(self, declared_agent: str, *, _admission=None):
        state = _state
        if _admission is not _INGRESS_ADMISSION or state is None or state.mode != "off":
            raise LocalModeError("local_caller_not_admitted")
        declared = values.declaration_value(declared_agent)
        for name, value in (("declared_agent", declared),
                            ("local_actor_id", values.local_actor_id(declared)),
                            ("mode_epoch", state.epoch),
                            ("origin_instance_id", state.origin_instance_id)):
            object.__setattr__(self, name, value)

    def __setattr__(self, name, value):
        raise AttributeError("LocalCaller is immutable")

    def __repr__(self):
        return f"LocalCaller(declared_agent={self.declared_agent!r})"

    caller_kind = LOCAL_TYPE

    def token_view(self) -> dict:
        """Projection read by legacy handlers: a label, no permission and no resource."""
        return {"type": LOCAL_TYPE, "client_name": self.declared_agent,
                "permissions": [], "allowed_resources": []}

    def submission(self) -> dict:
        return values.submission(self.declared_agent, self.origin_instance_id, self.mode_epoch)

    def descriptor(self) -> dict:
        """Honest ``system_whoami`` value (§5): never a token, level or admin state."""
        return {"status": "ok", "caller_kind": LOCAL_TYPE, "authenticated": False,
                "scope": "local-common", "auth_mode": "off", "mode_epoch": self.mode_epoch,
                "declared_agent": self.declared_agent, "client_name": self.declared_agent,
                "local_actor_id": self.local_actor_id,
                "origin_instance_id": self.origin_instance_id}


def admit_caller(header_values) -> LocalCaller:
    """Build the caller of one admitted ``off`` request (ingress only)."""
    return LocalCaller(values.parse_declaration(header_values), _admission=_INGRESS_ADMISSION)


# ─── Durable effect proof (§7.5) ─────────────────────────────────────────────


async def prove_local_effect(mode_epoch: int, space_id: str | None = None, *, storage=None) -> None:
    """Re-read the record: ``off`` at ``mode_epoch`` and a common target, else refuse.

    Called at job start, before each job effect and before a SHORT write. A
    running process cannot observe a legitimate change (transitions need a
    stopped deployment), so this defends against an operator or restore acting
    under a live process. Unreadable is never a pass.
    """
    from .storage import get_storage

    state = _state
    if state is None or (state.mode, state.epoch) != ("off", mode_epoch):
        raise LocalModeError("mode_changed")
    current = _store_mode()
    if state.store_bound and current is None:
        raise LocalModeError('mode_unverifiable')
    if current is not None:
        if current != ('off', mode_epoch):
            raise LocalModeError('mode_changed')
        if not _store_space_allowed(state, space_id):
            raise LocalModeError('space_unavailable')
        return
    storage = get_storage() if storage is None else storage
    try:
        observed = await storage.read_exact_observation(values.MODE_RECORD_KEY,
                                                        max_bytes=values.MAX_RECORD_BYTES)
        record = None if observed is None else values.parse_mode_record(observed.content)
    except asyncio.CancelledError:
        raise
    except Exception:
        raise LocalModeError("mode_unverifiable") from None
    if values.record_mode(record) != ("off", mode_epoch):
        raise LocalModeError("mode_changed")
    if space_id is not None and space_id in record.sealed_spaces:
        raise LocalModeError("space_unavailable")


async def job_hold(submission, space_id: str | None = None, *, storage=None) -> str | None:
    """Hold code of deferred work, ``None`` when it may run now (§7.5).

    Work without provenance belongs to ``on``/epoch 0. Under ``on`` with no
    record that is the current mode, so historical work runs with no extra I/O;
    any other combination compares with the admitted mode and, under ``off``,
    re-reads the durable record.
    """
    try:
        expected = values.job_mode(submission)
    except LocalModeValueError:
        return "local_submission_invalid"
    state = _state
    current = ("on", 0) if state is None else (state.mode, state.epoch)
    if expected != current:
        return "mode_changed"
    if expected[0] == "off":
        try:
            await prove_local_effect(expected[1], space_id, storage=storage)
        except LocalModeError as error:
            return str(error)
    else:
        try:
            if expected[1] > 0 or _store_mode() is not None:
                await prove_job_effect(submission, space_id, storage=storage)
        except LocalModeError as error:
            return str(error)
    return None


async def prove_job_effect(context, space_id=None, *, storage=None):
    """Both modes: a new on/epoch N job is distinct from historical on/zero."""
    from .storage import get_storage
    expected = values.job_mode(context)
    if (mode_fields()['auth_mode'], mode_fields()['mode_epoch']) != expected:
        raise LocalModeError('mode_changed')
    current = _store_mode()
    if _state is not None and _state.store_bound and current is None:
        raise LocalModeError('mode_unverifiable')
    if current is not None:
        if current != expected:
            raise LocalModeError('mode_changed')
        if expected[0] == 'off' and not _store_space_allowed(_state, space_id):
            raise LocalModeError('space_unavailable')
        return
    if expected == ('on', 0):
        return
    storage = get_storage() if storage is None else storage
    try:
        observed = await storage.read_exact_bytes(values.MODE_RECORD_KEY, max_bytes=values.MAX_RECORD_BYTES)
        record = None if observed is None else values.parse_mode_record(observed)
    except Exception:
        raise LocalModeError('mode_unverifiable') from None
    if values.record_mode(record) != expected:
        raise LocalModeError('mode_changed')
    if expected[0] == 'off' and space_id in record.sealed_spaces:
        raise LocalModeError('space_unavailable')


def _paused_runtime(kind):
    """The store runtime whose pause a local effect obeys, or ``None``.

    A complete backup or restore pauses only a store-bound ``off`` deployment
    (``store_space_backup`` refuses the others); without one no pause exists.
    """
    from .auth_runtime import get_auth_runtime
    state = _state
    runtime = get_auth_runtime()
    if (kind is None or state is None or state.mode != "off" or not state.store_bound
            or runtime is None or getattr(runtime, "authority", None) is None):
        return None
    return runtime


async def local_admission(space_id, kind) -> None:
    """#2962: refuse a new local effect while its space is paused (check only)."""
    runtime = _paused_runtime(kind)
    if runtime is None:
        return
    from hivemind_authority.loader import offload_read
    from .store_effect_guard import admit_memory_effect
    await offload_read(runtime.authority, admit_memory_effect, runtime, space_id, kind)


async def local_effect(space_id, kind, effect):
    """#2962: run one local effect behind the maintenance pause.

    Same rule as the authenticated adapters: with the store runtime the
    effect is an owned task, registered where ``pause_and_drain`` waits
    (SHORT or MID producers) before its first step, the maintenance admission.
    The pause commits before the drain reads those sets, so an effect whose
    admission saw no pause is drained, and one that saw it is refused with the
    retryable ``maintenance_paused``. Without the store runtime no pause can
    exist (``_paused_runtime``) and the effect runs as before.
    """
    runtime = _paused_runtime(kind)
    if runtime is None:
        return await effect()
    async def admitted():
        await local_admission(space_id, kind)
        return await effect()

    return await _registered(runtime, space_id, kind, admitted())


# #2962: running local effects per space, for the capture's own check.
_inflight: dict = {}


def local_inflight(space_id) -> int:
    """How many local effects on ``space_id`` are still running."""
    return sum(1 for task in _inflight.get(space_id, ()) if not task.done())


async def _registered(runtime, space_id, kind, coroutine):
    """Run ``coroutine`` as an owned task the maintenance drain waits for."""
    from hivemind_inference.selective_maintenance import spawn_owned
    from .job_fence import await_owned_effect

    tasks = runtime.short.tasks if kind == "short" else runtime.mid.tasks
    task = spawn_owned(coroutine, scope=space_id, kind="short" if kind == "short" else "mutation")
    tasks.add(task)
    _inflight.setdefault(space_id, set()).add(task)

    def finished(owned):
        tasks.discard(owned)
        running = _inflight.get(space_id)
        if running is not None:
            running.discard(owned)
            if not running:
                _inflight.pop(space_id, None)
        if not owned.cancelled():
            owned.exception()
    task.add_done_callback(finished)
    return await await_owned_effect(task)


def paused_answer() -> dict:
    """#2962: the closed, retryable answer of a local write refused by the pause."""
    return {"status": "error", "code": "maintenance_paused",
            "message": "Nothing was written: this space is paused for maintenance, "
                       "such as a backup. Retry shortly."}


async def local_tool_call(space_id, call):
    """#2962: one local mutating tool call, whole, behind the maintenance pause.

    Registered for the drain before its admission, like each effect, so a call
    admitted before a pause (including its Core-to-Graph requests) is waited
    for, and one judged after it answers ``maintenance_paused`` without running.
    Any other admission answer (unknown or sealed space, unreadable store)
    leaves the judgement to the handler and to the per-effect barriers.
    """
    from .store_effect_guard import MaintenanceRefusal
    runtime = _paused_runtime("mid")
    if runtime is None or type(space_id) is not str or not space_id:
        return await call()

    async def admitted():
        try:
            await local_admission(space_id, "mid")
        except MaintenanceRefusal as error:
            if str(error) == "maintenance_paused":
                return paused_answer()
        return await call()
    return await _registered(runtime, space_id, "mid", admitted())


def held_result(code: str) -> dict:
    """Terminal payload of work held instead of executed; its inputs are retained."""
    return {"status": "held", "code": code,
            "message": "Held: this work belongs to another auth mode epoch or an unavailable "
                       "space. It is retained, never executed; resubmit or cancel it."}


class LocalJobStorage:
    """Storage of local deferred work: every effect first proves its epoch and space.

    Reads pass through. One refused proof latches, so no later effect of the
    job (including a rollback) is issued. Synchronous exact-I/O effects have no
    proof point and are refused.
    """

    EFFECTS = frozenset({"put", "put_json", "delete", "delete_many", "copy_object",
                         "put_create_once"})
    UNPROVABLE = frozenset({"begin_exact_put", "begin_conditional_put", "begin_conditional_delete"})
    # #2962: the maintenance admission kind of each effect (any pause refuses it).
    MAINTENANCE_KIND = "background"

    def __init__(self, inner, submission: dict, space_id: str):
        self._inner = inner
        self._submission = values.parse_submission(submission)
        self._space = space_id
        self.refused = None

    def __getattr__(self, name):
        if name in self.UNPROVABLE:
            raise LocalEffectUnsupported("local_effect_unsupported")
        value = getattr(self._inner, name)
        if name not in self.EFFECTS:
            return value

        async def guarded(*args, **kwargs):
            await self.prove()
            return await self._effect(lambda: value(*args, **kwargs))
        return guarded

    async def prove(self) -> None:
        """The job's epoch and space, then (#2962) no maintenance pause; latched."""
        from .store_effect_guard import MaintenanceRefusal
        if self.refused is not None:
            raise LocalModeError(self.refused)
        try:
            await prove_local_effect(self._submission["mode_epoch"], self._space, storage=self._inner)
            await local_admission(self._space, self.MAINTENANCE_KIND)
        except (LocalModeError, MaintenanceRefusal) as error:
            self.refused = str(error)
            raise

    async def _effect(self, effect):
        """#2962: one effect behind the maintenance pause; a refusal latches."""
        from .store_effect_guard import MaintenanceRefusal
        try:
            return await local_effect(self._space, self.MAINTENANCE_KIND, effect)
        except MaintenanceRefusal as error:
            self.refused = str(error)
            raise


class LocalMidStorage(LocalJobStorage):
    """Consolidation storage of a local job (§6).

    ``selected`` is a ``local_actor_id`` (caller-only or explicit declaration)
    or ``""`` (explicit common selection, every provenance kind). Deletion of a
    SHORT note requires it to be in the captured selection with unchanged bytes.
    """

    def __init__(self, inner, submission: dict, space_id: str, selected: str):
        super().__init__(inner, submission, space_id)
        self._selected = selected
        self._origin = self._submission["origin_instance_id"]
        self._live = f"{space_id}/live/"
        self._candidates: dict = {}
        self._selection: dict = {}

    def selected_note(self, content) -> bool:
        from .auth_authorship import LocalNoteAuthor, read_local_author
        from .control_errors import ControlError

        if self._selected == "":
            return True
        try:
            author = read_local_author(content)
        except ControlError:
            return False
        return (type(author) is LocalNoteAuthor and author.local_actor_id == self._selected
                and author.origin_instance_id == self._origin)

    async def list_and_get(self, prefix, exclude_keep=True, *, nested=None):
        rows = await self._inner.list_and_get(prefix, exclude_keep, nested=nested)
        if prefix == self._live:
            self._candidates = {row["key"]: _digest(row.get("content")) for row in rows}
        return rows

    def capture_selection(self, keys) -> None:
        self._selection = {key: self._candidates[key] for key in keys}

    async def delete(self, key):
        await self._recheck(key)
        await self.prove()
        return await self._effect(lambda: self._inner.delete(key))

    async def delete_many(self, keys, *args, **kwargs):
        for key in keys:
            await self._recheck(key)
        await self.prove()
        return await self._effect(lambda: self._inner.delete_many(keys, *args, **kwargs))

    async def _recheck(self, key) -> None:
        if not isinstance(key, str) or not key.startswith(self._live):
            return
        expected = self._selection.get(key)
        current = await self._inner.get(key)
        if expected is None or current is None or _digest(current) != expected:
            raise LocalModeError("local_selection_changed")

    def note_provenance(self, key) -> dict:
        return {"key": key, "content_sha256": self._selection.get(key),
                "selected_by": dict(self._submission), "selection": self._selected or "common"}

    def provenance_result(self, applied, discarded) -> dict:
        keys = list(self._selection)
        return {"selection": self._selected or "common", "submission": dict(self._submission),
                "applied": [keys[i - 1] for i in applied],
                "discarded": [keys[i - 1] for i in discarded]}


class LocalAutomaticMidStorage(LocalMidStorage):
    """Consolidation storage of an automatic ``off`` run (#2913).

    It selects every ``local_declared`` note of this deployment, any actor, and
    nothing else: notes of another kind in an exposed space stay for the
    explicit common selection of §6, which needs a caller's decision.
    """

    def __init__(self, inner, submission: dict, space_id: str):
        super().__init__(inner, submission, space_id, "")

    def selected_note(self, content) -> bool:
        return local_origin_note(content, self._origin)

    def provenance_result(self, applied, discarded) -> dict:
        return {**super().provenance_result(applied, discarded), "selection": "automatic"}


def local_origin_note(content, origin_instance_id) -> bool:
    """True for a ``local_declared`` note written by this deployment."""
    from .auth_authorship import LocalNoteAuthor, read_local_author
    from .control_errors import ControlError

    try:
        author = read_local_author(content)
    except ControlError:
        return False
    return type(author) is LocalNoteAuthor and author.origin_instance_id == origin_instance_id


# ─── Automatic work under ``off`` (#2913) ────────────────────────────────────

# The automatic producer is the submitter of its own work. Its closed
# submission is captured at admission from the mode admitted at startup, the
# same source as every caller; it is not a caller and grants nothing.
AUTOMATIC_DECLARATION = "hivemind-automatic"


def automatic_submission() -> dict:
    state = _state
    if state is None or state.mode != "off" or not state.origin_instance_id:
        raise LocalModeError("local_caller_not_admitted")
    return values.submission(AUTOMATIC_DECLARATION, state.origin_instance_id, state.epoch)


class _LocalJobScope:
    __slots__ = ("submission", "space_id", "task")

    def __init__(self, submission, space_id, task):
        self.submission, self.space_id, self.task = submission, space_id, task


_local_job = contextvars.ContextVar("hivemind_local_job_scope", default=None)


@contextmanager
def local_job_scope(submission: dict, space_id: str):
    """Bind one local job's submission to the current task for its follow-up.

    Only the queue worker opens it, around the compaction of its own job. A
    task spawned inside inherits the variable but not the binding (task check).
    """
    parsed = values.parse_submission(submission)
    token = _local_job.set(_LocalJobScope(parsed, space_id, asyncio.current_task()))
    try:
        yield
    finally:
        _local_job.reset(token)


def current_local_job(space_id: str) -> dict | None:
    scope = _local_job.get()
    if (type(scope) is _LocalJobScope and scope.space_id == space_id
            and scope.task is not None and scope.task is asyncio.current_task()):
        return dict(scope.submission)
    return None


class EpochJobStorage(LocalJobStorage):
    """Keep the existing IAM facade, with an additional deployment-epoch guard."""
    EFFECTS = LocalJobStorage.EFFECTS | {'delete_journal_pending'}
    # Authenticated mode: the facade it wraps already admits each effect.
    MAINTENANCE_KIND = None

    def __init__(self, inner, context, space_id):
        self._inner, self._space, self.refused = inner, space_id, None
        self._context = values.parse_job_context(context)

    @property
    def inner(self):
        return self._inner

    async def prove(self):
        if self.refused is not None:
            raise LocalModeError(self.refused)
        try:
            await prove_job_effect(self._context, self._space)
        except LocalModeError as error:
            self.refused = str(error)
            raise


def _digest(content) -> str | None:
    if not isinstance(content, str):
        return None
    return sha256(content.encode("utf-8")).hexdigest()


# ─── Fixed capability profile L (§5) ─────────────────────────────────────────

LOCAL_COMMON = "common"
NOT_APPLICABLE = "not_applicable_in_local_mode"
UNCLASSIFIED = "local_mode_unclassified"

_COMMON = (
    "system_about", "system_health", "system_whoami",
    "space_list", "space_info", "space_rules", "space_summary", "space_create",
    "space_update", "space_update_rules", "space_export", "space_delete",
    "short_read", "short_search", "short_note",
    "mid_list", "mid_read", "mid_read_all", "mid_consolidate", "mid_write", "mid_delete",
    "mid_archive_retry", "bank_consolidation_queues", "bank_consolidation_status",
    "bank_stale_spaces", "bank_repair", "bank_compact",
    "long_query", "long_status", "long_push", "long_ingest", "long_ingest_async",
    "long_ingest_status", "long_ingest_list", "long_ingest_cancel", "long_document_list",
    "long_document_get", "long_reindex", "long_archive_reindex", "long_ontology_set", "ontology_list", "ontology_get", "ontology_validate",
    "backup_create", "backup_list", "backup_restore", "backup_download", "backup_delete",
    # Registered after the LOCAL-0 matrix, ratified read-only (#1666): same
    # common-space and sealed-space filtering as the reads above.
    "journal_query", "long_pending_list", "space_activity_summary", "space_activity_operations",
    # #2913: the automatic producer submits with its own captured provenance and
    # epoch, so the threshold of a common space is a profile L setting.
    "space_auto_consolidation",
)
_NOT_APPLICABLE = (
    "token_create", "space_invite_token", "admin_create_token", "admin_list_tokens",
    "admin_revoke_token", "admin_delete_token", "admin_purge_tokens", "admin_update_token",
    "admin_bulk_update_tokens", "admin_audit_recent", "admin_gc_notes",
    "long_connect", "long_disconnect", "inference_self_test",
    # Ratified after the matrix (#1666): deployment configuration is an operator surface.
    "admin_configuration",
    # AUTH17-owned surfaces (§5 "future AUTH17 tools").
    "space_personal",
    "publication_draft", "publication_revise", "publication_submit", "publication_cancel",
    "publication_apply",
    "publication_get", "publication_list", "publication_review", "publication_policy_get",
    "publication_policy_set",
)
# Registered after LOCAL-0 and absent from its matrix: deny until classified.
_UNCLASSIFIED = ("short_trash_list", "short_trash_read", "short_trash_restore",
                 "space_hourly_summaries", "space_hourly_sources")

LOCAL_ACCESS = {
    **{name: LOCAL_COMMON for name in _COMMON},
    **{name: NOT_APPLICABLE for name in _NOT_APPLICABLE},
    **{name: UNCLASSIFIED for name in _UNCLASSIFIED},
}


def validate_local_access(canonical_names) -> None:
    """Fail startup unless every canonical tool has exactly one ``off`` class."""
    names = set(canonical_names)
    missing, extra = names - set(LOCAL_ACCESS), set(LOCAL_ACCESS) - names
    if missing or extra or len(LOCAL_ACCESS) != len(_COMMON) + len(_NOT_APPLICABLE) + len(_UNCLASSIFIED):
        raise RuntimeError(
            f"local access classification drift: missing={sorted(missing)} extra={sorted(extra)}")


def local_tool_refusal(canonical_name) -> dict | None:
    """Refusal of one canonical tool for a local caller; ``None`` for profile L."""
    access = LOCAL_ACCESS.get(canonical_name, UNCLASSIFIED)
    if access == LOCAL_COMMON:
        return None
    message = ("is not applicable in local mode" if access == NOT_APPLICABLE
               else "is not classified for local mode")
    return {"status": "error", "code": access, "message": f"'{canonical_name}' {message}"}
