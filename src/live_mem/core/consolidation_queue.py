# -*- coding: utf-8 -*-
"""
In-memory consolidation queue.

Issue #20: make `bank_consolidate` asynchronous from the caller point of
view while preserving the existing single-process / per-space lock model.

The queue is intentionally in-memory for PR 1. Acknowledgements therefore
carry the explicit `in_memory_best_effort` guarantee: accepted jobs survive
normal async scheduling, but not a process restart.
"""

from __future__ import annotations
from hivemind_authority.loader import offload_read

import asyncio
import logging
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from ..config import get_settings
from .consolidator import (
    _sanitize_normal_operation_failure_payloads,
    get_consolidator,
)
from .analytics.activity import ConsolidationActivity, outcome, track_inference
from .locks import get_lock_manager
from .reservation_guard import assert_space_not_reserved

logger = logging.getLogger("live_mem.consolidation_queue")

QUEUE_GUARANTEE = "in_memory_best_effort"
TERMINAL_STATUSES = {"succeeded", "failed"}
NO_AUTO_POLLING_NEXT_ACTION = "return_to_user_without_polling"
NO_AUTO_POLLING_CONTRACT = {
    "recommended": False,
    "mode": "manual_only",
    "status_tool": "bank_consolidation_status",
    "instruction": (
        "Do not wait for completion or poll automatically. Store the job_id "
        "only if an explicit status check is needed."
    ),
}

def _sanitize_failure_diagnostics_in_result(result: dict[str, Any]) -> dict[str, Any]:
    """Keep the job-status relay from widening mutation diagnostics."""

    safe_result = dict(result)
    if "operation_failures" in safe_result:
        safe_operation_failures = _sanitize_normal_operation_failure_payloads(
            safe_result.get("operation_failures")
        )
        if safe_operation_failures:
            safe_result["operation_failures"] = safe_operation_failures
        else:
            safe_result.pop("operation_failures", None)
    return safe_result


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


_lane_listener: Callable[[str], None] | None = None


def set_lane_listener(listener: Callable[[str], None] | None) -> None:
    """Register the one OP3 observer notified when a space's lane changes."""
    global _lane_listener
    _lane_listener = listener


def _lane_changed(space_id: str) -> None:
    """Tell the operational observer a lane changed.

    Synchronous and I/O-free so it is safe inside the job finalization blocks,
    which must never suspend. A listener fault can never alter a job outcome.
    """
    listener = _lane_listener
    if listener is None:
        return
    try:
        listener(space_id)
    except Exception:
        logger.warning("Lane observation notice failed; the job is unaffected")


@dataclass
class ConsolidationJob:
    job_id: str
    space_id: str
    agent: str
    requested_by: str
    requested_at: str = field(default_factory=_now)
    queued_at: str | None = field(default_factory=_now)
    started_at: str | None = None
    finished_at: str | None = None
    status: str = "queued"
    result: dict[str, Any] | None = None
    error: str | None = None
    guarantee: str = QUEUE_GUARANTEE
    progress: dict[str, Any] = field(default_factory=dict)
    kind: str = "consolidation"
    native_identity: object = field(default=None, repr=False)
    activity: object = field(default=None, repr=False)
    origin_context: dict | None = None
    analytics_binding: tuple | None = field(default=None, repr=False)
    # LOCAL-2 (§7.5): closed provenance and mode epoch of a local submission.
    # ``agent`` then holds the selected ``local_actor_id`` or "" (common).
    local_submission: dict | None = None
    mode_context: dict | None = None
    trigger: dict | None = None
    automatic_incarnation: str | None = field(default=None, repr=False)
    maintenance_ticket: object = field(default=None, repr=False)


class ConsolidationQueueService:
    """FIFO queue with one background worker per active space."""

    parallelism_model = 'one_worker_per_space'

    def __init__(self, max_history: int = 100):
        self._sealed = False
        self._state_lock = asyncio.Lock()
        # Serializes queue admission with Project Mesh source preparation.
        # The lock is per-space so maintenance on one space never stalls the
        # independent queue lane of another space.
        self._admission_locks: dict[str, asyncio.Lock] = {}
        self._queues: dict[str, deque[str]] = defaultdict(deque)
        self._active_jobs: dict[str, str] = {}
        self._workers: dict[str, asyncio.Task] = {}
        self._jobs: dict[str, ConsolidationJob] = {}
        self._max_history = max_history

    async def observe_manual_compaction(
        self, space_id: str, requested_by: str, operation: Callable[[], Awaitable[dict]]
    ) -> dict:
        """Observe the locked caller's work; never enqueue or spawn it.

        The tool owns authorization, routing and the existing space lock. This
        record is only bounded process-local visibility, not mutation authority.
        """
        from .analytics.activity import binding_for
        job = ConsolidationJob(
            analytics_binding=binding_for(space_id),
            job_id=f"compact_{uuid.uuid4().hex}", space_id=space_id, agent="",
            requested_by=requested_by, queued_at=None, started_at=_now(),
            status="running", kind="manual_compaction", progress={"phase": "compacting"},
        )
        async with self._state_lock:
            self._jobs[job.job_id] = job
            self._trim_history_locked()
            _lane_changed(space_id)
        try:
            result = await operation()
            if type(result) is not dict:
                raise TypeError("Invalid compaction report")
        except BaseException:
            # A cancelled/disconnected caller can interrupt recovery. Never
            # retain exception text (which may contain a prompt or credential).
            # No await: these terminal writes are atomic on the event loop.
            # Waiting for the lock here would let cancellation orphan a record.
            job.status = "failed"
            job.finished_at = _now()
            job.progress = {"phase": "failed"}
            job.error = "Manual compaction was interrupted. Check recovery before retrying."
            job.result = {"status": "partial", "failed_phase": "unknown",
                          "failure_reason": "compaction_interrupted", "recovery_required": True}
            self._trim_history_locked()
            _lane_changed(space_id)
            from .analytics.activity import compaction
            compaction(space_id, job.job_id, job.result, origin="manual",
                       started_at=job.started_at, requested_by=requested_by, binding=job.analytics_binding)
            raise
        # Likewise, successful/report-based finalization must never suspend.
        # Aggregate diagnostics only: no Markdown, model output or per-file
        # completion content is copied into the job-history read surface.
        job.result = {key: value for key, value in result.items() if key in {
            "status", "failed_phase", "failure_reason", "preimage_id", "recovery_required",
            "rollback_outcome", "apply_may_have_mutated", "files_applied_before_failure",
            "files_total", "files_over_limit", "total_size_before", "total_size_after",
        } and type(value) in (str, int, bool)}
        job.status = "succeeded" if result.get("status") == "ok" else "failed"
        job.finished_at = _now()
        job.progress = {"phase": "done" if job.status == "succeeded" else "failed"}
        if job.status == "failed":
            job.error = "Manual compaction failed. Inspect its result before retrying."
        self._trim_history_locked()
        _lane_changed(space_id)
        from .analytics.activity import compaction
        compaction(space_id, job.job_id, result, origin="manual",
                   started_at=job.started_at, requested_by=requested_by, binding=job.analytics_binding)
        # The primary manual receipt above is already terminal. Auxiliary
        # automatic-admission cleanup cannot orphan or rewrite that result.
        from .mid_automation import _auto_consolidation_service
        if _auto_consolidation_service is not None:
            try:
                from .auth_maintenance import current_maintenance
                await _auto_consolidation_service.finish(space_id, result, compaction=True,
                    identity=current_maintenance.get())
            except Exception:
                logger.warning('Automatic consolidation remains paused after manual maintenance')
        return result

    async def enqueue(self, space_id: str, agent: str, requested_by: str, *, native_identity=None,
                      local_submission=None, automatic=False) -> dict:
        from hivemind_inference.selective_maintenance import operation
        async with operation('core', space_id, 'mutation'):
            return await self._enqueue(space_id, agent, requested_by, native_identity=native_identity,
                local_submission=local_submission, automatic=automatic)

    async def _enqueue(self, space_id: str, agent: str, requested_by: str, *, native_identity=None,
                       local_submission=None, automatic=False) -> dict:
        """
        Add a consolidation job and start the per-space worker if needed.

        Duplicate pending jobs are coalesced only for non-global agent scopes.
        A manage/admin `agent=""` job is kept distinct because it can process
        all agents and should not silently collapse narrower semantics.
        """
        # Project Mesh source preparation takes the same per-space admission
        # lock while it persists its durable intent and protocol state. Keeping
        # the reservation check inside this lock closes the check-before-intent
        # race: an enqueue either lands first and is observed by preparation, or
        # waits and then sees PREPARING and fails closed.
        async with self.space_admission_lock(space_id):
            await assert_space_not_reserved(space_id)
            from .auth_runtime import get_auth_runtime
            runtime = get_auth_runtime()
            if runtime is not None and getattr(runtime, 'authority', None) is not None:
                from .store_effect_guard import admit_memory_effect
                (await offload_read(getattr(runtime, 'authority', None), admit_memory_effect, runtime, space_id, 'background'))
            eligibility = None
            if automatic:
                if agent or native_identity is not None or local_submission is not None:
                    raise ValueError('Automatic admission requires the qualified operator scope')
                async with self._state_lock:
                    if self._active_jobs.get(space_id) or self._queues.get(space_id):
                        return {'status': 'waiting', 'reason': 'lane_busy'}
                from .mid_automation import get_auto_consolidation_service
                service = get_auto_consolidation_service()
                eligibility = await service.eligibility(space_id)
                if eligibility['status'] != 'ready':
                    return eligibility
                from .local_mode import automatic_submission, local_mode_active
                if local_mode_active():
                    # #2913 (§5, §7.5): the producer's own closed provenance,
                    # captured now from the admitted epoch; never a caller.
                    local_submission = automatic_submission()
                elif runtime is not None and getattr(runtime, 'authority', None) is not None:
                    # #3721: the instance policy's effects run only in the store-fenced
                    # deployment worker (DurableConsolidationQueue), never in-process.
                    return {'status': 'not_applicable', 'reason': 'native_maintenance_unqualified'}
            origin_context = None
            from .local_mode import capture_job_context
            mode_context = capture_job_context()
            if local_submission is not None:
                from hivemind_identity.local_mode_values import parse_submission
                local_submission = parse_submission(local_submission)
                if native_identity is not None:
                    raise ValueError('local submission excludes every other identity')
                origin_context = {k: local_submission[k] for k in (
                    'caller_kind', 'local_actor_id', 'origin_instance_id', 'mode_epoch')}
            if native_identity is not None:
                from .auth_runtime import get_auth_runtime
                runtime = get_auth_runtime()
                await runtime.mid.authorize(native_identity, space_id, agent)
                from .auth_session_ticket import SessionIdentity
                from .auth_compaction_policy import PolicyMaintenanceIdentity
                if type(native_identity) is PolicyMaintenanceIdentity:
                    raise RuntimeError('consolidation_authority')
                instance_id = (await offload_read(getattr(runtime, 'authority', None), runtime.authority_snapshot)).deployment['instance_id']
                if isinstance(native_identity, SessionIdentity):
                    origin_context = dict(user_id=native_identity.user_id, session_id=native_identity.session_id,
                        origin_instance_id=instance_id)
                else:
                    actual = runtime.short_receipts._authorize(native_identity, space_id,
                        'write' if agent == native_identity.agent_id else 'manage')
                    principal = (await offload_read(getattr(runtime, 'authority', None), runtime.authority_reader)).scoped(actual.tenant_id).get('agents', (actual.principal_id,))
                    if principal is None or principal['status'] != 'active' or principal['revision'] != actual.association_revision:
                        raise RuntimeError('consolidation_authority')
                    owner = principal['owner_user_id'] if principal['kind'] == 'owned' else None
                    origin_context = dict(agent_id=actual.principal_id, origin_instance_id=instance_id,
                        association_kind='user' if owner else 'none', associated_principal_id=owner,
                        association_revision=actual.association_revision)
            async with self._state_lock:
                if self._sealed:
                    raise RuntimeError('maintenance_queue_closed')
                if agent:
                    existing_id = self._find_pending_job(space_id, agent, native_identity,
                                                         local_submission, mode_context)
                    if existing_id:
                        return self._job_payload(self._jobs[existing_id])

                job_id = f"consol_{uuid.uuid4().hex}"
                from .analytics.activity import binding_for
                job = ConsolidationJob(
                    analytics_binding=binding_for(space_id),
                    job_id=job_id,
                    space_id=space_id,
                    agent=agent,
                    requested_by=requested_by,
                    native_identity=native_identity,
                    origin_context=origin_context,
                    local_submission=local_submission,
                    mode_context=mode_context,
                    progress={
                        "phase": "queued",
                        "batch_size": get_settings().consolidation_batch_size,
                        "notes_total": None,
                        "notes_done": 0,
                        "batches_total": None,
                        "batches_done": 0,
                        "current_batch": 0,
                    },
                )
                from hivemind_inference.selective_maintenance import retain_current
                job.maintenance_ticket = retain_current()
                job.activity = ConsolidationActivity(space_id, job_id, requested_by, queued_at=job.queued_at)
                if eligibility is not None:
                    job.trigger = {'kind': 'note_threshold', **{k: eligibility[k]
                        for k in ('threshold', 'source', 'eligible_notes')}}
                    job.automatic_incarnation = eligibility['space_created_at']
                job.activity.record("queued")
                self._jobs[job_id] = job

                if space_id not in self._active_jobs:
                    job.status = "running"
                    job.started_at = _now()
                    job.activity.record("running", started_at=job.started_at)
                    self._active_jobs[space_id] = job_id
                else:
                    self._queues[space_id].append(job_id)

                self._trim_history_locked()
                self._ensure_worker_locked(space_id)
                _lane_changed(space_id)
                return self._job_payload(job)

    def space_admission_lock(self, space_id: str) -> asyncio.Lock:
        """Return the queue/preparation admission lock for one space.

        Callers may hold it across a quiesced transition only after confirming
        the lane is idle. Queue workers do not take this lock: an already-running
        worker is detected by the lane summary and must finish before preparation.
        """

        return self._admission_locks.setdefault(space_id, asyncio.Lock())

    async def close(self):
        async with self._state_lock:
            self._sealed = True
        drained, failure = set(), None
        while workers := set(self._workers.values()) - drained:
            results = await asyncio.gather(*(asyncio.shield(t) for t in workers), return_exceptions=True)
            drained.update(workers)
            for result in results:
                if isinstance(result, BaseException) and failure is None:
                    failure = result
        if failure is not None:
            raise failure

    async def get_job(self, job_id: str) -> dict:
        async with self._state_lock:
            job = self._jobs.get(job_id)
            if not job:
                return {
                    "status": "not_found",
                    "message": f"Consolidation job '{job_id}' not found",
                }
            return self._job_payload(job)

    async def get_space_summary(self, space_id: str) -> dict:
        async with self._state_lock:
            active_id = self._active_jobs.get(space_id)
            active = self._jobs.get(active_id) if active_id else None
            queued_ids = list(self._queues.get(space_id, ()))
            queued_jobs = [self._job_payload(self._jobs[job_id]) for job_id in queued_ids]
            latest = [
                self._job_payload(job)
                for job in reversed(self._jobs.values())
                if job.space_id == space_id and job.kind == "consolidation"
            ][:10]
            manual_compaction = next((
                self._job_payload(job) for job in reversed(self._jobs.values())
                if job.space_id == space_id and job.kind == "manual_compaction"
            ), None)
            if active:
                lane_state = "running"
            elif queued_ids:
                lane_state = "queued"
            elif latest and latest[0].get("status") == "failed":
                lane_state = "failed"
            else:
                lane_state = "idle"

            return {
                "space_id": space_id,
                "lane_state": lane_state,
                "parallelism_model": self.parallelism_model,
                "guarantee": QUEUE_GUARANTEE,
                "running_job": self._job_payload(active) if active else None,
                "queued_count": len(queued_ids),
                "queued_job_ids": queued_ids,
                "queued_jobs": queued_jobs,
                "latest_jobs": latest,
                "manual_compaction": manual_compaction,
                "service_config": {
                    "batch_size": get_settings().consolidation_batch_size,
                },
            }

    async def get_space_readiness_summary(self, space_id: str) -> dict:
        """Return the O(1), fixed-shape lane head used by Mesh readiness.

        Readiness needs only whether admission is busy and a stable running id;
        materializing queued job ids/payloads or historical jobs would make a
        state-token read proportional to attacker-controlled queue history.
        """

        async with self._state_lock:
            active_id = self._active_jobs.get(space_id)
            return {
                "running_job_id": active_id or "",
                "queued_count": len(self._queues.get(space_id, ())),
            }

    async def lane_activity(self, space_id: str) -> tuple[bool, int, None]:
        """This queue's jobs run in this process: catalog scopes already see them."""
        return (*await self.lane_snapshot(space_id), None)

    async def lane_snapshot(self, space_id: str) -> tuple[bool, int]:
        """Runtime truth of one lane for the operational catalog: (running, queued).

        Deliberately principal-free and outcome-free: neither a terminal status,
        a result, nor a requester can be derived from it, so it is safe to show
        to every reader. History stays in process memory and Analytics.
        """

        async with self._state_lock:
            running = bool(self._active_jobs.get(space_id)) or any(
                job.space_id == space_id and job.kind == "manual_compaction" and job.status == "running"
                for job in self._jobs.values())
            return running, len(self._queues.get(space_id, ()))

    def _find_pending_job(self, space_id: str, agent: str, native_identity=None,
                          local_submission=None, mode_context=None) -> str | None:
        for job_id in self._queues.get(space_id, ()):
            job = self._jobs[job_id]
            if (job.agent == agent and job.status == "queued" and job.native_identity == native_identity
                    and job.local_submission == local_submission and job.mode_context == mode_context):
                return job_id
        return None

    def _ensure_worker_locked(self, space_id: str) -> None:
        worker = self._workers.get(space_id)
        if worker and not worker.done():
            return
        # LOCAL-2: a worker serves many jobs and never inherits the submitting
        # request's local caller (its jobs carry their own provenance).
        from ..auth.context import detached_local_context
        self._workers[space_id] = asyncio.create_task(self._worker(space_id),
                                                      context=detached_local_context())

    async def _worker(self, space_id: str) -> None:
        while True:
            async with self._state_lock:
                active_id = self._active_jobs.get(space_id)
                if not active_id:
                    next_id = self._pop_next_job_locked(space_id)
                    if not next_id:
                        self._workers.pop(space_id, None)
                        return
                    active_id = next_id

                job = self._jobs[active_id]

            from hivemind_inference.selective_maintenance import CURRENT
            maintenance_context = CURRENT.set(job.maintenance_ticket)
            completed_result = None
            try:
                async def progress_callback(progress: dict) -> None:
                    await self._update_progress(job.job_id, progress)

                async with get_lock_manager().consolidation(space_id):
                    automatic_ready = None
                    from .local_mode import EpochJobStorage, held_result, job_hold
                    epoch_refusal = await job_hold(job.local_submission or job.mode_context, space_id)
                    from .auth_runtime import get_auth_runtime
                    runtime = get_auth_runtime()
                    if runtime is not None and getattr(runtime, 'authority', None) is not None:
                        from .store_effect_guard import MaintenanceRefusal, admit_memory_effect
                        try:
                            (await offload_read(getattr(runtime, 'authority', None), admit_memory_effect, runtime, space_id, 'background'))
                        except MaintenanceRefusal as error:
                            epoch_refusal = epoch_refusal or str(error)
                    if job.trigger is not None and epoch_refusal is None:
                        from .mid_automation import get_auto_consolidation_service
                        automatic_ready = await get_auto_consolidation_service().begin(job)
                    options = {}
                    if (epoch_refusal is None and job.native_identity is not None
                            and (automatic_ready is None or automatic_ready['status'] == 'ready')):
                        options['storage'] = await get_auth_runtime().mid.facade(job.native_identity, space_id, job.agent)
                    refused = None if epoch_refusal is None else held_result(epoch_refusal)
                    if job.local_submission is not None:
                        # LOCAL-2 (§7.5): execution start requires the job's
                        # epoch and a common space; every effect re-proves it.
                        from .local_mode import (LocalAutomaticMidStorage, LocalMidStorage, LocalModeError,
                                                 held_result, prove_local_effect)
                        from .storage import get_storage
                        try:
                            await prove_local_effect(job.local_submission['mode_epoch'], space_id)
                        except LocalModeError as error:
                            refused = held_result(str(error))
                        # #2913: an automatic run selects only this deployment's
                        # local notes; a caller's job keeps its own selection.
                        options['storage'] = (LocalAutomaticMidStorage(get_storage(), job.local_submission, space_id)
                                              if job.trigger is not None else
                                              LocalMidStorage(get_storage(), job.local_submission, space_id, job.agent))
                    elif job.mode_context is not None:
                        from .storage import get_storage
                        options['storage'] = EpochJobStorage(options.get('storage', get_storage()), job.mode_context, space_id)
                    if automatic_ready is not None and automatic_ready['status'] != 'ready':
                        result = {'status': 'not_run', 'notes_processed': 0,
                                  'message': 'Automatic consolidation was not started because eligibility or space identity changed. Refresh the space status.',
                                  'automatic_skip_reason': automatic_ready['reason']}
                    elif refused is not None:
                        result = refused
                    else:
                        with track_inference(job.activity):
                            result = await get_consolidator().consolidate(
                                space_id,
                                agent=job.agent,
                                enforce_cooldown=False,
                                progress_callback=progress_callback,
                                **options,
                            )
                    if (type(result) is dict and result.get('status') == 'ok'
                            and type(result.get('notes_processed')) is int
                            and result['notes_processed'] > 0):
                        # Separate follow-up stage under the same existing lock.
                        # SHORT is already acknowledged; never report its work as
                        # failed merely because maintenance failed afterwards.
                        from .mid_automation import compact_after_consolidation
                        completed_result = _sanitize_failure_diagnostics_in_result(result)
                        await progress_callback({'phase': 'compacting'})
                        # #2287: as on the durable queue, every native caller's
                        # job is followed by the instance's compaction policy.
                        # #2913: a local job compacts under its own submission.
                        result = {**completed_result, 'auto_compaction':
                                  await compact_after_consolidation(space_id, native_identity=job.native_identity)
                                  if job.local_submission is None
                                  else await compact_after_consolidation(
                                      space_id, native_identity=None, local_submission=job.local_submission)}
                    # Cleanup only follows a verified successful result. The
                    # durable marker remains on failure, interruption or unknown
                    # writes; policy edits alone never clear it.
                    from .mid_automation import _auto_consolidation_service
                    if _auto_consolidation_service is not None and not job.agent:
                        try:
                            await _auto_consolidation_service.finish(job.space_id, result,
                                job_id=job.job_id if job.trigger is not None else None, identity=job.native_identity)
                        except asyncio.CancelledError as cancelled:
                            if isinstance(result, dict) and isinstance(result.get('auto_compaction'), dict):
                                cancelled.mid_auto_compaction_result = result['auto_compaction']
                            raise
                        except Exception:
                            logger.warning('Automatic consolidation admission remains paused')
                if type(result) is dict:
                    result = _sanitize_failure_diagnostics_in_result(result)
                async with self._state_lock:
                    job.result = result
                    job.progress.update(
                        {
                            # P12-1 : phase terminale honnête — `done` réservé
                            # au succès complet ; `error` et `partial`
                            # terminent en `failed`.
                            "phase": (
                                "done" if result.get("status") == "ok"
                                else "held" if result.get("status") == "held" else "failed"
                            ),
                            "batch_size": result.get(
                                "batch_size", job.progress.get("batch_size")
                            ),
                            "notes_total": result.get(
                                "notes_total", job.progress.get("notes_total")
                            ),
                            "notes_done": result.get(
                                "notes_processed", job.progress.get("notes_done")
                            ),
                            "batches_total": result.get(
                                "batches_total", job.progress.get("batches_total")
                            ),
                            "batches_done": result.get(
                                "batches_completed",
                                job.progress.get("batches_done"),
                            ),
                        }
                    )
                    job.finished_at = _now()
                    job.status = ("succeeded" if result.get("status") == "ok"
                                  else "held" if result.get("status") == "held" else "failed")
                    if job.status != "succeeded":
                        job.error = result.get("message", "Consolidation failed")
                    self._finish_active_locked(space_id, job.job_id)
            except asyncio.CancelledError as cancelled:
                # A consolidator can raise CancelledError as a job-level
                # outcome. That must finish this job and let the lane advance;
                # otherwise queued siblings are orphaned behind a dead worker.
                # In contrast, cancellation delivered to this worker task is
                # lifecycle control flow and must still propagate after cleanup.
                worker_task = asyncio.current_task()
                worker_is_cancelling = (
                    worker_task is not None and worker_task.cancelling() > 0
                )

                # A queued job must never stay "running" after the consolidator
                # raised a job-level cancellation. If only the subsequent
                # maintenance was interrupted, SHORT was already acknowledged.
                generic_message = (
                    "Consolidation was cancelled; bank recovery may be "
                    "incomplete. Check the server logs before retrying."
                )
                async with self._state_lock:
                    job.status = "succeeded" if completed_result is not None else "failed"
                    job.error = None if completed_result is not None else generic_message
                    job.result = {**completed_result, 'auto_compaction': getattr(
                        cancelled, 'mid_auto_compaction_result',
                        {'status': 'cancelled', 'recovery_required': True})
                    } if completed_result is not None else {
                        "status": "partial",
                        "message": generic_message,
                        "failure_reason": "consolidation_cancelled",
                    }
                    completed_progress = completed_result or {}
                    job.progress.update({
                        "phase": "done" if completed_result is not None else "failed",
                        "batch_size": completed_progress.get(
                            "batch_size", job.progress.get("batch_size")),
                        "notes_total": completed_progress.get(
                            "notes_total", job.progress.get("notes_total")),
                        "notes_done": completed_progress.get(
                            "notes_processed", job.progress.get("notes_done")),
                        "batches_total": completed_progress.get(
                            "batches_total", job.progress.get("batches_total")),
                        "batches_done": completed_progress.get(
                            "batches_completed", job.progress.get("batches_done")),
                    })
                    job.finished_at = _now()
                    self._finish_active_locked(space_id, job.job_id)
                    if (
                        worker_is_cancelling
                        and worker_task is not None
                        and self._workers.get(space_id) is worker_task
                    ):
                        # A worker-task cancellation must retain the caller's
                        # signal, but it must not strand jobs which were
                        # already accepted in this lane.  Replace the worker
                        # before re-raising so the existing FIFO continues.
                        self._workers.pop(space_id, None)
                        if self._queues.get(space_id):
                            self._ensure_worker_locked(space_id)
                if worker_is_cancelling:
                    raise
                continue
            except Exception as error:
                logger.exception("Consolidation job failed — job=%s", job.job_id)
                # Closed cause of a fixed-code refusal only; never its text.
                from .stop_diagnostics import exception_diagnostic
                crash_stop = exception_diagnostic(error)
                # Ne JAMAIS persister str(e)
                # dans le payload du job — bank_consolidation_status le
                # renvoie à tout appelant read et une exception provider/
                # storage peut contenir endpoint et credentials. Message
                # générique + raison stable ; le détail reste dans les
                # journaux serveur (logger.exception ci-dessus).
                generic_message = (
                    "Consolidation failed unexpectedly before producing a "
                    "result; check the server logs for details."
                )
                async with self._state_lock:
                    job.status = "succeeded" if completed_result is not None else "failed"
                    job.error = None if completed_result is not None else generic_message
                    job.result = {**completed_result, "auto_compaction": {"status": "error"}} if completed_result is not None else {
                        "status": "error",
                        "message": generic_message,
                        "failure_reason": "consolidation_crashed",
                        **({"diagnostic": crash_stop} if crash_stop is not None else {}),
                    }
                    # P12-1 : même contrat de phase terminale sur le chemin
                    # d'exception — le job ne reste jamais figé sur une phase
                    # de progression intermédiaire.
                    job.progress.update({"phase": "done" if completed_result is not None else "failed"})
                    job.finished_at = _now()
                    self._finish_active_locked(space_id, job.job_id)

            finally:
                CURRENT.reset(maintenance_context)

    async def _update_progress(self, job_id: str, progress: dict[str, Any]) -> None:
        async with self._state_lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            if job.activity is not None:
                job.activity.observe_progress(progress)
            job.progress.update({k: v for k, v in progress.items()
                                 if k not in {"llm_attempt_started", "llm_usage"}})

    def _pop_next_job_locked(self, space_id: str) -> str | None:
        queue = self._queues.get(space_id)
        if not queue:
            return None

        job_id = queue.popleft()
        if not queue:
            self._queues.pop(space_id, None)

        job = self._jobs[job_id]
        job.status = "running"
        job.started_at = _now()
        job.activity.record("running", started_at=job.started_at)
        self._active_jobs[space_id] = job_id
        _lane_changed(space_id)
        return job_id

    def _finish_active_locked(self, space_id: str, job_id: str) -> None:
        job = self._jobs.get(job_id)
        if job is not None:
            from hivemind_inference.selective_maintenance import finish_job
            finish_job(job.maintenance_ticket)
        if job is not None and job.activity is not None:
            job.activity.record(outcome(job.result or {}), finished_at=job.finished_at, result=job.result)
        result = job.result if job is not None else None
        if type(result) is dict and type(result.get("auto_compaction")) is dict:
            from .analytics.activity import compaction
            compaction(space_id, job_id + ":compact", result["auto_compaction"],
                       origin="automatic", parent=job_id, binding=job.analytics_binding)
        if self._active_jobs.get(space_id) == job_id:
            self._active_jobs.pop(space_id, None)
        self._trim_history_locked()
        _lane_changed(space_id)

    def _queue_position_locked(self, job: ConsolidationJob) -> int:
        if job.kind == "manual_compaction":
            return 1 if job.status == "running" else 0
        if self._active_jobs.get(job.space_id) == job.job_id:
            return 1
        queue = self._queues.get(job.space_id, ())
        try:
            return list(queue).index(job.job_id) + 2
        except ValueError:
            return 0

    def _job_payload(self, job: ConsolidationJob | None) -> dict | None:
        if job is None:
            return None
        payload = {
            "status": job.status,
            "job_id": job.job_id,
            "space_id": job.space_id,
            "agent": job.agent,
            "scope": "agent" if job.agent else "all_agents",
            "scope_label": f"Agent: {job.agent}" if job.agent else "All agents",
            "requested_by": job.requested_by,
            "queue_position": self._queue_position_locked(job),
            "guarantee": job.guarantee,
            "requested_at": job.requested_at,
            "queued_at": job.queued_at,
            "started_at": job.started_at,
            "finished_at": job.finished_at,
            "progress": dict(job.progress),
            "next_action": NO_AUTO_POLLING_NEXT_ACTION,
            "polling": dict(NO_AUTO_POLLING_CONTRACT),
        }
        if job.local_submission is not None:
            payload["submission"] = dict(job.local_submission)
            payload["scope_label"] = (f"Local actor: {job.agent}" if job.agent
                                      else "This deployment's local notes (automatic)" if job.trigger is not None
                                      else "All notes (explicit common selection)")
        if job.mode_context is not None:
            payload.update(job.mode_context)
        if job.kind == "manual_compaction":
            payload.update({"kind": job.kind, "scope": "manual_compaction",
                            "scope_label": "Manual compaction"})
            if job.status == "running":
                payload["message"] = "Manual compaction is running in the original request. No percentage is reported."
        elif job.status == "running":
            payload["message"] = (
                "Async consolidation job accepted and running for "
                f"space '{job.space_id}'. Do not wait for completion by "
                "default. Use bank_consolidation_status only for an explicit "
                "status check."
            )
        elif job.status == "queued":
            payload["message"] = (
                "Async consolidation job accepted. Another consolidation is "
                f"running for '{job.space_id}'; this job is queued at "
                f"position {payload['queue_position']}. Do not wait for "
                "completion by default. Use bank_consolidation_status only "
                "for an explicit status check."
            )
        if job.origin_context is not None:
            payload['origin_context'] = dict(job.origin_context)
        if job.trigger is not None:
            payload['trigger'] = dict(job.trigger)
        if job.result is not None:
            payload["result"] = job.result
            # Same place as the durable queue: the closed stop description sits
            # beside the result, re-sanitized, and grants nothing.
            from hivemind_authority.job_diagnostics import safe_diagnostic
            stop = safe_diagnostic(job.result.get("diagnostic")) if isinstance(job.result, dict) else None
            if stop is not None:
                payload["diagnostic"] = stop
        if job.error:
            payload["error"] = job.error
        return payload

    def _trim_history_locked(self) -> None:
        if len(self._jobs) <= self._max_history:
            return

        protected = set(self._active_jobs.values())
        for queue in self._queues.values():
            protected.update(queue)

        for job_id, job in list(self._jobs.items()):
            if len(self._jobs) <= self._max_history:
                break
            if job_id not in protected and job.status in TERMINAL_STATUSES:
                self._jobs.pop(job_id, None)


class DeferredConsolidationQueue:
    """Resolve the queue for a pre-start consumer only when it is used."""

    def space_admission_lock(self, space_id):
        return get_consolidation_queue().space_admission_lock(space_id)

    async def get_space_readiness_summary(self, space_id):
        return await get_consolidation_queue().get_space_readiness_summary(space_id)


_queue_service: ConsolidationQueueService | None = None


def get_consolidation_queue() -> ConsolidationQueueService:
    global _queue_service
    from .auth_runtime import get_auth_runtime
    runtime = get_auth_runtime()
    durable = (runtime is not None and getattr(runtime, 'authority', None) is not None
               and get_settings().hivemind_auth != 'off')
    if _queue_service is None:
        if durable:
            from .durable_queue import DurableConsolidationQueue
            _queue_service = DurableConsolidationQueue(runtime)
        else:
            _queue_service = ConsolidationQueueService()
    elif durable:
        from .durable_queue import DurableConsolidationQueue
        if not isinstance(_queue_service, DurableConsolidationQueue) or _queue_service.runtime is not runtime:
            raise RuntimeError('consolidation_queue_runtime_changed')
    else:
        from .durable_queue import DurableConsolidationQueue
        if isinstance(_queue_service, DurableConsolidationQueue):
            raise RuntimeError('consolidation_queue_runtime_changed')
    return _queue_service


def peek_consolidation_queue() -> ConsolidationQueueService | None:
    """The live queue if one exists; never creates one (unlike the getter)."""
    return _queue_service


def reset_consolidation_queue_for_tests() -> None:
    """Reset singleton state for deterministic unit tests."""
    global _queue_service
    _queue_service = None
