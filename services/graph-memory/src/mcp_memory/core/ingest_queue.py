# -*- coding: utf-8 -*-
"""
File d'ingestion asynchrone in-memory (best-effort).

Transposition du pattern `live-mem/core/consolidation_queue.py` à l'ingestion
de documents Graph Memory.

- FIFO avec UN worker asyncio par `memory_id` (sérialise les écritures
  Neo4j/Qdrant d'une même mémoire ; parallélise entre mémoires distinctes).
- État des jobs en mémoire → garantie explicite `in_memory_best_effort`
  (l'historique ne survit pas à un redémarrage du conteneur). L'idempotence
  documentaire, elle, est durable (source_path + sha256 + ingestion_status
  vivent dans Neo4j).
- Annulation coopérative : `cancel_requested` testé par le pipeline aux
  frontières de phase, sans corrompre le graphe.
- Quotas anti-saturation (jobs/mémoire + octets en file).

Voir DESIGN/INGESTION_ASYNCHRONE.md.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from contextlib import asynccontextmanager
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import wraps
from typing import Any, Optional

from ..config import get_settings
from .ingest_pipeline import IngestCancelled, resolve_ingestion, run_ingest_pipeline

logger = logging.getLogger("mcp_memory.ingest_queue")

QUEUE_GUARANTEE = "in_memory_best_effort"
# ``held`` is terminal for scheduling, not proof that no effect ran. Mode
# refusals precede execution; a missing Core receipt may follow durable work.
# Inspect the retained outcome before explicitly resubmitting uncertain work.
TERMINAL_STATUSES = {"succeeded", "failed", "cancelled", "skipped", "changed_skipped", "held"}
HOLD_CODES = frozenset({"mode_changed", "mode_unverifiable", "local_submission_invalid", "auth17_ticket_unavailable"})
NO_AUTO_POLLING_CONTRACT = {
    "recommended": False,
    "mode": "manual_only",
    "status_tool": "ingest_job_status",
    "instruction": (
        "Do not wait for completion or poll automatically. Keep the job_id and "
        "call ingest_job_status only for an explicit status check."
    ),
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class AutomaticBatchAdmittedError(RuntimeError):
    """Admission completed before maintenance release reported a failure."""

    def __init__(self, batch_id: str, results: list[dict]):
        self.batch_id = batch_id
        self.results = results
        super().__init__("automatic_batch_admitted_release_failed")


def _own_registration(method):
    """Keep accepted producers owned until they publish their final workers."""
    @wraps(method)
    async def guarded(self, *args, **kwargs):
        task = asyncio.current_task()
        nested = task in self._registrations
        if self._sealed and not nested:
            raise RuntimeError('maintenance_queue_closed')
        self._registrations.add(task)
        try:
            return await method(self, *args, **kwargs)
        finally:
            if not nested:
                self._registrations.discard(task)
    return guarded


def _guard_queue_admission(method):
    """Linearize source reads and enqueue with maintenance admission."""

    @wraps(method)
    async def guarded(self, *args, **kwargs):
        memory_id = kwargs.get("memory_id")
        if memory_id is None and args:
            memory_id = args[0]
        from .maintenance import get_maintenance_coordinator

        async with get_maintenance_coordinator().ordinary(memory_id):
            return await method(self, *args, **kwargs)

    return guarded


@dataclass
class IngestJob:
    job_id: str
    memory_id: str
    source_path: Optional[str]
    sha256: str
    filename: str
    requested_by: str = ""
    replace_existing: bool = False
    batch_id: Optional[str] = None
    ontology: Optional[str] = None
    status: str = "queued"
    current_step: str = "queued"
    progress_percent: int = 0
    created_entities: int = 0
    created_relations: int = 0
    document_id: Optional[str] = None
    error: Optional[str] = None
    purge_status: Optional[str] = None
    purge_errors: list[str] = field(default_factory=list)
    guarantee: str = QUEUE_GUARANTEE
    created_at: str = field(default_factory=_now)
    started_at: Optional[str] = None
    updated_at: str = field(default_factory=_now)
    finished_at: Optional[str] = None
    cancel_requested: bool = False
    result: Optional[dict] = None
    # Payload d'entrée (libéré dès consommation par le worker)
    _content: Optional[bytes] = None
    _metadata: Optional[dict] = None
    _source_modified_at: Optional[str] = None
    _content_size: int = 0
    _automatic_ontology: Any = field(default=None, repr=False)
    ontology_diagnostics: Optional[dict] = None
    inference_error: Optional[dict] = None
    # #1281: the bound managed caller of a bridged submission. The worker
    # commits this job only under that caller's Core ticket, never under
    # another request's context.
    commit_caller: Optional[dict] = field(default=None, repr=False)
    maintenance_ticket: object = field(default=None, repr=False)
    # Hivemind #1433: the machine bearer of the submitting request (local
    # backend only). Memory only, never in a payload; cleared when finished.
    authority_credential: Optional[str] = field(default=None, repr=False)


def _job_commit(job):
    """The Core commit ticket of a bridged job's final flip, or ``None``."""
    if job.commit_caller is None:
        return None
    from ..auth.native_reader import caller_commit
    return caller_commit(job.commit_caller)


class IngestQueueService:
    """File FIFO avec un worker en arrière-plan par mémoire."""

    def __init__(self):
        settings = get_settings()
        self._sealed = False
        self._registrations: set[asyncio.Task] = set()
        self._state_lock = asyncio.Lock()
        self._queues: dict[str, deque[str]] = defaultdict(deque)
        self._active_jobs: dict[str, str] = {}
        self._workers: dict[str, asyncio.Task] = {}
        self._jobs: dict[str, IngestJob] = {}
        self._queued_bytes = 0
        self._max_history = settings.ingest_max_history
        self._max_queued_per_memory = settings.ingest_max_queued_per_memory
        self._max_queued_bytes = settings.ingest_max_queued_bytes

    # ------------------------------------------------------------------ submit
    @_own_registration
    @_guard_queue_admission
    async def submit(
        self,
        *,
        memory_id: str,
        content: bytes,
        filename: str,
        sha256: str,
        source_path: Optional[str],
        replace_existing: bool,
        metadata: Optional[dict] = None,
        source_modified_at: Optional[str] = None,
        requested_by: str = "",
        job_id: Optional[str] = None,
        batch_id: Optional[str] = None,
        ontology: Optional[str] = None,
        _automatic_ontology=None,
        _defer_worker: bool = False,
        commit_caller: Optional[dict] = None,
    ) -> dict:
        """
        Résout l'idempotence puis met le job en file si nécessaire.

        Réponses immédiates possibles sans créer de job :
          - skipped        (source_path + sha256 déjà ingérés avec succès)
          - changed_skipped (checksum différent, replace_existing=False)
        Sinon : crée et met en file un job (status queued|running).
        """
        # 1. Résolution d'idempotence (lecture Neo4j durable). Décision PRÉLIMINAIRE :
        #    elle n'est validée comme terminale (skip/conflict) que sous le lock et
        #    seulement s'il n'y a PAS de job en vol sur le même source_path (anti-TOCTOU).
        decision = await resolve_ingestion(memory_id, source_path, sha256, replace_existing)
        action = decision["action"]
        existing = decision.get("existing") or {}
        replace_doc_id = existing.get("id") if action == "replace" else None
        content_size = len(content)
        # Clé canonique = source_path NORMALISÉ (cohérent avec Neo4j) pour que
        # le coalescing et la détection de job en vol ne soient pas contournables
        # par des variantes lexicales ('/foo.md' vs 'foo.md').
        sp_key = decision.get("norm_source_path") or ""

        async with self._state_lock:
            # 2. Idempotence sur job_id client : si déjà connu, le renvoyer
            #    AVANT tout contrôle de quota (un resubmit ne doit jamais voir queue_full).
            jid = job_id or f"ing_{uuid.uuid4().hex}"
            if jid in self._jobs:
                return self._job_payload(self._jobs[jid])

            # 3. Coalescing : un job identique (même source_path + sha) déjà en cours/attente ?
            dup = self._find_pending_job(memory_id, sp_key, sha256, requested_by=requested_by)
            if dup:
                return {**self._job_payload(self._jobs[dup]), "coalesced": True}

            # 4. Y a-t-il un job NON terminal pour le même source_path (autre sha) ?
            #    Si oui, la décision skip/conflict serait fondée sur un état Neo4j en
            #    train de changer → on met en file et le worker rejouera resolve_ingestion.
            inflight = self._find_active_source_path_locked(memory_id, sp_key)

            # 5. Décision terminale (skip/conflict) uniquement si rien en vol sur ce source_path
            if action in ("skip", "conflict") and not inflight:
                status = "skipped" if action == "skip" else "changed_skipped"
                payload = {
                    "status": status,
                    "document_id": existing.get("id"),
                    "source_path": source_path,
                    "sha256": sha256,
                    "reason": decision["reason"],
                    "message": (
                        "Document already ingested with the same source_path and checksum."
                        if action == "skip" else
                        "The checksum changed for this source_path. Retry with "
                        "replace_existing=true to replace it explicitly."
                    ),
                }
                if batch_id:
                    payload["job_id"] = await self._record_terminal_locked(
                        memory_id=memory_id, source_path=sp_key, sha256=sha256,
                        filename=filename, status=status, batch_id=batch_id,
                        document_id=existing.get("id"),
                        requested_by=requested_by,
                    )
                return payload

            # 6. Quotas anti-saturation
            if len(self._queues.get(memory_id, ())) >= self._max_queued_per_memory:
                return {
                    "status": "queue_full",
                    "message": f"Queue is full for '{memory_id}' (max {self._max_queued_per_memory}).",
                }
            if self._queued_bytes + content_size > self._max_queued_bytes:
                return {
                    "status": "queue_full",
                    "message": "Queue memory capacity exceeded (max_queued_bytes).",
                }

            # 7. Création du job (le worker rejouera resolve_ingestion avant le pipeline)
            job = IngestJob(
                job_id=jid,
                memory_id=memory_id,
                source_path=sp_key,  # clé canonique normalisée
                sha256=sha256,
                filename=filename,
                requested_by=requested_by,
                replace_existing=replace_existing,
                batch_id=batch_id,
                ontology=ontology,
                _content=content,
                _metadata=metadata,
                _source_modified_at=source_modified_at,
                _content_size=content_size,
                _automatic_ontology=_automatic_ontology,
                commit_caller=commit_caller,
            )
            # On mémorise la décision/replace_doc_id pour le worker
            job.result = {"_replace_doc_id": replace_doc_id}
            from hivemind_inference.selective_maintenance import retain_current
            job.maintenance_ticket = retain_current()
            from ..auth.core_authority import credential as authority_credential
            job.authority_credential = authority_credential.get()
            self._jobs[jid] = job
            self._queued_bytes += content_size

            if memory_id not in self._active_jobs:
                job.status = "running"
                job.started_at = _now()
                self._active_jobs[memory_id] = jid
            else:
                self._queues[memory_id].append(jid)

            self._trim_history_locked()
            if not _defer_worker:
                self._ensure_worker_locked(memory_id)
            return self._job_payload(job)

    @_own_registration
    async def submit_automatic_batch(
        self, *, memory_id: str, documents: list[dict], batch_id: str,
        replace_existing: bool, requested_by: str, commit_caller: Optional[dict] = None,
    ) -> list[dict]:
        """Admit the whole bootstrap batch before starting its existing worker.

        The exclusive boundary is short: validation/read/enqueue only, no LLM.
        Idle admission prevents mixing an earlier chosen batch with calibration.
        """
        from .automatic_ontology import AutomaticOntologyBatch, batch_fingerprint
        from .ontology_construction import OntologyConstructionError
        from .graph import get_graph_service
        from .maintenance import get_maintenance_coordinator

        results = []
        admitted = False
        try:
            async with get_maintenance_coordinator().maintenance(
                memory_id, idle_check=lambda: self.is_idle_for_memory(memory_id),
            ):
                memory = await get_graph_service().get_memory(memory_id)
                if memory is None:
                    raise OntologyConstructionError("automatic_ontology_memory_missing")
                batch = AutomaticOntologyBatch(
                    created_at=memory.created_at.isoformat(),
                    fingerprint=batch_fingerprint(documents), documents=list(documents),
                )
                await batch.check_admission(memory_id)
                async with self._state_lock:
                    # Retain existing queue capacity, with all-or-nothing admission.
                    if (len(documents) > self._max_queued_per_memory + 1
                            or self._queued_bytes + sum(len(d["content"]) for d in documents)
                            > self._max_queued_bytes):
                        raise OntologyConstructionError("automatic_ontology_queue_full")
                try:
                    for doc in documents:
                        results.append(await self.submit(
                            memory_id=memory_id, content=doc["content"],
                            filename=doc["filename"], sha256=doc["sha256"],
                            source_path=doc["source_path"], replace_existing=replace_existing,
                            metadata=doc.get("metadata"), source_modified_at=doc.get("source_modified_at"),
                            requested_by=requested_by, batch_id=batch_id,
                            _automatic_ontology=batch, _defer_worker=True, commit_caller=commit_caller,
                        ))
                        if results[-1]["status"] == "queue_full":
                            raise OntologyConstructionError("automatic_ontology_queue_full")
                        if results[-1]["status"] == "error":
                            raise RuntimeError("automatic_ontology_batch_admission_failed")
                except BaseException:
                    # No worker has started and no document effect has occurred.
                    # Undo only this incomplete admission; its client can retry.
                    async with self._state_lock:
                        owned = {jid for jid, job in self._jobs.items()
                                 if job.memory_id == memory_id and job.batch_id == batch_id}
                        for jid in owned:
                            rolled_back = self._jobs.pop(jid)
                            from hivemind_inference.selective_maintenance import finish_job
                            finish_job(rolled_back.maintenance_ticket)
                            self._release_content_locked(rolled_back)
                        if self._active_jobs.get(memory_id) in owned:
                            self._active_jobs.pop(memory_id)
                        if memory_id in self._queues:
                            remaining = deque(jid for jid in self._queues[memory_id] if jid not in owned)
                            if remaining:
                                self._queues[memory_id] = remaining
                            else:
                                self._queues.pop(memory_id)
                    raise
                admitted = True
        except Exception:
            if admitted:
                raise AutomaticBatchAdmittedError(batch_id, results) from None
            raise
        finally:
            # maintenance.__aexit__ drains its release before propagating a
            # cancellation. Starting the admitted worker is synchronous (no
            # await / task interleaving), so that boundary cannot orphan jobs.
            if admitted:
                self._ensure_worker_locked(memory_id)
        return results

    async def _record_terminal_locked(
        self, *, memory_id, source_path, sha256, filename, status, batch_id, document_id, requested_by=""
    ) -> str:
        """Crée un job déjà terminal (skipped/changed_skipped) pour la traçabilité d'un lot."""
        jid = f"ing_{uuid.uuid4().hex}"
        now = _now()
        job = IngestJob(
            job_id=jid, memory_id=memory_id, source_path=source_path, sha256=sha256,
            filename=filename, batch_id=batch_id, status=status, current_step=status,
            progress_percent=100 if status == "skipped" else 0, document_id=document_id,
            started_at=now, finished_at=now,
            requested_by=requested_by,
        )
        self._jobs[jid] = job
        self._trim_history_locked()
        return jid

    # ------------------------------------------------------------------ status
    async def get_job(self, job_id: str) -> dict:
        async with self._state_lock:
            job = self._jobs.get(job_id)
            if not job:
                return {"status": "not_found", "message": f"Job '{job_id}' not found"}
            return self._job_payload(job)

    async def job_owner(self, job_id: str) -> Optional[str]:
        """The submitter recorded on a job (#1281 cancellation ownership), never exposed."""
        async with self._state_lock:
            job = self._jobs.get(job_id)
            return None if job is None else job.requested_by

    async def list_jobs(
        self,
        memory_id: str,
        status: Optional[str] = None,
        source_path: Optional[str] = None,
        batch_id: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
        requested_by: Optional[str] = None,
    ) -> dict:
        if type(limit) is not int or limit < 1 or limit > 100:
            return {"status": "error", "message": "limit must be an integer between 1 and 100"}
        if type(offset) is not int or offset < 0:
            return {"status": "error", "message": "offset must be a non-negative integer"}

        async with self._state_lock:
            jobs = [j for j in self._jobs.values() if j.memory_id == memory_id]
            if requested_by is not None:
                jobs = [j for j in jobs if j.requested_by == requested_by]
            if status:
                jobs = [j for j in jobs if j.status == status]
            if source_path:
                # Normaliser le filtre comme la clé stockée (cohérent avec Neo4j)
                sp_filter = source_path.strip().lstrip("/")
                jobs = [j for j in jobs if (j.source_path or "") == sp_filter]
            if batch_id:
                jobs = [j for j in jobs if j.batch_id == batch_id]
            jobs.sort(key=lambda j: j.created_at, reverse=True)
            total = len(jobs)
            paginated = jobs[offset : offset + limit] if limit > 0 else jobs[offset:]
            return {
                "status": "ok",
                "memory_id": memory_id,
                "total": total,
                "limit": limit,
                "offset": offset,
                "count": len(paginated),
                "guarantee": QUEUE_GUARANTEE,
                "jobs": [self._job_payload(j) for j in paginated],
            }

    async def is_idle_for_memory(self, memory_id: str) -> bool:
        """Return exact queue/worker idleness for maintenance admission."""
        async with self._state_lock:
            if memory_id in self._active_jobs:
                return False
            # Every deque entry is worker-visible: _pop_next_job_locked will
            # promote it to running regardless of a stale/missing job record.
            # Treat even terminal or orphan entries as non-idle so corrupted
            # queue bookkeeping cannot admit maintenance over future work.
            return not bool(self._queues.get(memory_id))

    async def has_automatic_preparation(self, memory_id: str, created_at: str) -> bool:
        """Read admitted automatic work for this exact memory incarnation."""
        async with self._state_lock:
            return any(job.memory_id == memory_id and job.status not in TERMINAL_STATUSES
                       and job._automatic_ontology is not None
                       and job._automatic_ontology.created_at == created_at
                       for job in self._jobs.values())

    async def batch_summary(self, batch_id: str) -> dict:
        async with self._state_lock:
            jobs = [j for j in self._jobs.values() if j.batch_id == batch_id]
            counts = {k: 0 for k in ("queued", "running", "succeeded", "failed", "cancelled", "skipped", "changed_skipped")}
            errors = []
            for j in jobs:
                counts[j.status] = counts.get(j.status, 0) + 1
                if j.status == "failed":
                    errors.append({"source_path": j.source_path, "filename": j.filename, "error": j.error})
            return {
                "status": "ok",
                "batch_id": batch_id,
                "total": len(jobs),
                "counts": counts,
                "errors": errors,
                "jobs": [self._job_payload(j) for j in jobs],
            }

    async def cancel(self, job_id: str) -> dict:
        async with self._state_lock:
            job = self._jobs.get(job_id)
            if not job:
                return {"status": "not_found", "message": f"Job '{job_id}' not found"}
            if job.status in TERMINAL_STATUSES:
                return {"status": "noop", "job_status": job.status, "message": "Job already completed"}
            if job.status == "queued":
                # Retirer de la file immédiatement
                try:
                    self._queues[job.memory_id].remove(job_id)
                except (KeyError, ValueError):
                    pass
                self._release_content_locked(job)
                job.authority_credential = None
                job.status = "cancelled"
                job.current_step = "cancelled"
                job.finished_at = _now()
                job.updated_at = _now()
                self._release_automatic_batch_if_terminal_locked(job)
                return {"status": "cancelled", "job_id": job_id, "message": "Queued job cancelled"}
            # running : annulation coopérative (le pipeline s'arrête à la prochaine frontière)
            job.cancel_requested = True
            job.updated_at = _now()
            return {
                "status": "cancelling",
                "job_id": job_id,
                "message": "Cancellation requested (best effort at the next phase boundary).",
            }

    async def close(self):
        async with self._state_lock:
            self._sealed = True
            registrations = tuple(self._registrations)
        # A failed producer may have refused before enqueue; storage owns any
        # actual SDK effects. All producers must finish before the worker drain.
        await asyncio.gather(*(asyncio.shield(t) for t in registrations), return_exceptions=True)
        drained, failure = set(), None
        while workers := set(self._workers.values()) - drained:
            results = await asyncio.gather(*(asyncio.shield(t) for t in workers), return_exceptions=True)
            drained.update(workers)
            for result in results:
                if isinstance(result, BaseException) and failure is None:
                    failure = result
        if failure is not None:
            raise failure

    # ------------------------------------------------------------------ worker
    def _ensure_worker_locked(self, memory_id: str) -> None:
        worker = self._workers.get(memory_id)
        if worker and not worker.done():
            return
        # A fresh context: the worker serves many jobs and must never inherit
        # the first submitter's request identity (#1281).
        import contextvars
        self._workers[memory_id] = asyncio.create_task(self._worker(memory_id), context=contextvars.Context())

    async def _worker(self, memory_id: str) -> None:
        from .ontology_construction import OntologyConstructionError

        while True:
            async with self._state_lock:
                active_id = self._active_jobs.get(memory_id)
                if not active_id:
                    next_id = self._pop_next_job_locked(memory_id)
                    if not next_id:
                        self._workers.pop(memory_id, None)
                        return
                    active_id = next_id
                job = self._jobs[active_id]
                from hivemind_inference.selective_maintenance import CURRENT
                CURRENT.set(job.maintenance_ticket)
                from ..auth.core_authority import credential as authority_credential
                authority_credential.set(job.authority_credential)
                # Consommer le contenu (libère la comptabilité d'octets)
                content = job._content
                metadata = job._metadata
                source_modified_at = job._source_modified_at
                replace_doc_id = (job.result or {}).get("_replace_doc_id")
                self._release_content_locked(job)
                job.result = None

            # Annulation demandée avant démarrage effectif
            if job.cancel_requested:
                async with self._state_lock:
                    job.status = "cancelled"
                    job.current_step = "cancelled"
                    job.finished_at = _now()
                    job.updated_at = _now()
                    self._finish_active_locked(memory_id, job.job_id)
                continue

            # LOCAL-2 (§7.5): a job submitted by an ``off`` Core starts only
            # while Core's durable mode record is still at the job's epoch.
            from ..auth.local_mode_gate import ModeEpochTicket, job_submission, refusal
            from ..auth.native_reader import get_native_reader
            from hivemind_identity.local_mode_values import job_mode, LocalModeValueError
            submission = job_submission(metadata)
            reader, hold = get_native_reader(), None
            if reader is not None and reader.started:
                # Pin comparison also refuses old on/zero inputs when a later
                # window observes a missing/rolled-back durable record. Within
                # an on/zero window, unmarked work keeps its historical no-read
                # path: a transition must stop and drain that process first.
                from ..auth.core_authority import AuthorityUnavailable
                try:
                    pinned = getattr(reader, 'mode_context', None)
                    if getattr(reader, 'store', False):
                        # #1777: a store reader re-reads Core's window, never the mode record.
                        pinned = await reader.store_window()
                    elif getattr(reader, 'local', False):
                        # #1433: every local start observes Core; the first
                        # observation pins the window, a later one must match it.
                        await reader.observe('mode')
                        pinned = reader.mode_context
                    if pinned is None:
                        hold = 'mode_unverifiable'
                    elif job_mode(submission) != pinned:
                        hold = 'mode_changed'
                except LocalModeValueError:
                    hold = 'local_submission_invalid'
                except AuthorityUnavailable as error:
                    hold = 'mode_changed' if str(error) == 'mode_changed' else 'mode_unverifiable'
            # #1433: locally every promotion is fenced, unmarked work as on/0.
            from ..auth.local_mode_gate import local_fence
            fenced = local_fence(submission)
            if hold is None and fenced is not None:
                hold = await refusal(fenced)
            if hold is not None:
                async with self._state_lock:
                    job.status = "held"
                    job.current_step = "held"
                    job.error = hold
                    job.finished_at = _now()
                    job.updated_at = _now()
                    self._finish_active_locked(memory_id, job.job_id)
                continue

            # Re-résolution de l'idempotence à l'EXÉCUTION (anti-TOCTOU) :
            # entre la soumission et maintenant, l'état Neo4j a pu changer
            # (un job précédent du même source_path vient de réussir, etc.).
            # Comme un seul worker tourne par mémoire, cette décision est sérialisée.
            try:
                decision = await resolve_ingestion(
                    memory_id, job.source_path, job.sha256, job.replace_existing
                )
            except Exception as e:
                # Ne JAMAIS ingérer à l'aveugle si l'idempotence ne peut pas être
                # re-résolue (Neo4j indisponible, etc.) → échec explicite du job.
                async with self._state_lock:
                    job.status = "failed"
                    job.current_step = "failed"
                    job.error = f"Could not re-resolve idempotency: {e}"
                    job.finished_at = _now()
                    job.updated_at = _now()
                    self._finish_active_locked(memory_id, job.job_id)
                continue

            if decision["action"] in ("skip", "conflict"):
                existing = decision.get("existing") or {}
                async with self._state_lock:
                    job.status = "skipped" if decision["action"] == "skip" else "changed_skipped"
                    job.current_step = job.status
                    job.document_id = existing.get("id")
                    job.progress_percent = 100 if decision["action"] == "skip" else 0
                    job.finished_at = _now()
                    job.updated_at = _now()
                    self._finish_active_locked(memory_id, job.job_id)
                continue

            # Décision fraîche : remplacer l'éventuel replace_doc_id périmé
            if decision["action"] == "replace":
                replace_doc_id = (decision.get("existing") or {}).get("id")
            else:  # ingest
                replace_doc_id = None

            try:
                async def progress_cb(step: str, percent: int, extra: dict):
                    async with self._state_lock:
                        job.current_step = step
                        job.progress_percent = percent
                        job.updated_at = _now()

                def cancel_check() -> bool:
                    return job.cancel_requested

                if job._automatic_ontology is not None:
                    await progress_cb("ontology_construction", 1, {})
                    job.ontology = await job._automatic_ontology.prepare(
                        memory_id, cancel_check=cancel_check,
                        **({'commit_factory': lambda: _job_commit(job)}
                           if job.commit_caller is not None else {}),
                        # LOCAL-2: every durable construction effect re-proves the epoch.
                        **({} if fenced is None else {"effect_guard": lambda: refusal(fenced)}))
                async with self._automatic_identity_guard(job):
                    commit = _job_commit(job)
                    result = await run_ingest_pipeline(
                        memory_id=memory_id,
                        content=content if content is not None else b"",
                        filename=job.filename,
                        doc_hash=job.sha256,
                        metadata=metadata,
                        source_path=job.source_path,
                        source_modified_at=source_modified_at,
                        last_ingest_job_id=job.job_id,
                        replace_doc_id=replace_doc_id,
                        ontology=job.ontology,
                        progress_cb=progress_cb,
                        cancel_check=cancel_check,
                        # The promotion re-proves the submission's epoch (§7.5).
                        commit_ticket=(commit if fenced is None else ModeEpochTicket(fenced, commit)),
                    )
                if (job.commit_caller is not None
                        and result.get('status') == 'ok' and not getattr(commit, 'confirmed', False)):
                    # The active document is preserved. Missing Core report
                    # acknowledgement is visible uncertainty, never a completed
                    # bridged job or permission to replay/clean up that effect.
                    result = {**result, 'status': 'error', 'code': 'auth17_ticket_unavailable',
                              'committed': True}
                async with self._state_lock:
                    self._apply_result_locked(job, result)
                    self._finish_active_locked(memory_id, job.job_id)
            except IngestCancelled:
                async with self._state_lock:
                    self._apply_result_locked(job, {"status": "cancelled"})
                    self._finish_active_locked(memory_id, job.job_id)
            except OntologyConstructionError as e:
                # Shared automatic preparation or identity refusal: its value-free
                # code and batch diagnostic suffice; no traceback per document.
                logger.warning("Ingest job failed by automatic ontology batch — job=%s code=%s", job.job_id, e)
                async with self._state_lock:
                    # A construction refused by the epoch gate is held, not failed.
                    job.status = "held" if str(e) in HOLD_CODES else "failed"
                    job.error = str(e)
                    job.current_step = job.status
                    job.finished_at = _now()
                    job.updated_at = _now()
                    self._finish_active_locked(memory_id, job.job_id)
            except Exception as e:  # pragma: no cover - défensif
                logger.exception("Ingest job failed — job=%s", job.job_id)
                async with self._state_lock:
                    job.status = "failed"
                    job.error = str(e)
                    job.current_step = "failed"
                    job.finished_at = _now()
                    job.updated_at = _now()
                    self._finish_active_locked(memory_id, job.job_id)

    @asynccontextmanager
    async def _automatic_identity_guard(self, job):
        if job._automatic_ontology is None:
            yield
            return
        from .maintenance import get_maintenance_coordinator

        async with get_maintenance_coordinator().maintenance(job.memory_id):
            await job._automatic_ontology.check_memory_identity(job.memory_id)
            yield

    def _apply_result_locked(self, job: IngestJob, result: dict) -> None:
        status = result.get("status")
        job.updated_at = _now()
        job.finished_at = _now()
        if result.get('committed') is True and result.get('code') == 'auth17_ticket_unavailable':
            job.status = job.current_step = 'held'
            job.document_id = result.get('document_id')
            job.error = 'auth17_ticket_unavailable'
            return
        if status == "ok":
            job.status = "succeeded"
            job.current_step = "done"
            job.progress_percent = 100
            job.document_id = result.get("document_id")
            job.created_entities = result.get("entities_created", 0)
            job.created_relations = result.get("relations_created", 0)
            job.ontology_diagnostics = result.get("ontology_diagnostics")
            if result.get("purge_status"):
                job.purge_status = result["purge_status"]
            if result.get("purge_errors"):
                job.purge_errors = list(result["purge_errors"])
        elif status == "cancelled":
            job.status = "cancelled"
            job.current_step = "cancelled"
            if result.get("cleanup", {}).get("errors"):
                job.error = f"incomplete rollback: {result['cleanup']['errors']}"
        elif status == "warning":
            job.status = "failed"
            job.error = result.get("message", "Text extraction failed")
        elif result.get("code") in HOLD_CODES:
            # Refused at the final-commit gate: rolled back, never promoted.
            job.status = "held"
            job.current_step = "held"
            job.error = result["code"]
        else:
            job.status = "failed"
            job.ontology_diagnostics = result.get("ontology_diagnostics")
            if isinstance(result.get("inference_error"), dict):
                from hivemind_inference import InferenceError
                try:
                    job.inference_error = InferenceError(**result["inference_error"]).safe_payload()
                except (TypeError, ValueError):
                    pass  # Unknown metadata never becomes an outward payload.
            code = result.get("code")
            job.error = (code if code in ("invalid_output", "unresolved_relation_endpoints", "inference_timeout",
                                         "inference_rate_limited", "inference_unavailable")
                         else result.get("message", "Ingestion failed"))
            if result.get("cleanup", {}).get("errors"):
                job.purge_status = "cleanup_pending"
                job.purge_errors = list(result["cleanup"]["errors"])

    # ------------------------------------------------------------------ helpers
    def _find_active_source_path_locked(self, memory_id: str, source_path: str) -> Optional[str]:
        """Job NON terminal (running/queued) pour ce source_path (toute version sha)."""
        if not source_path:
            return None
        active_id = self._active_jobs.get(memory_id)
        candidates = list(self._queues.get(memory_id, ()))
        if active_id:
            candidates.append(active_id)
        for jid in candidates:
            j = self._jobs.get(jid)
            if not j or j.status in TERMINAL_STATUSES:
                continue
            if (j.source_path or "") == source_path:
                return jid
        return None

    def _find_pending_job(self, memory_id: str, norm_source_path: str, sha256: str,
                          *, requested_by: str = "") -> Optional[str]:
        active_id = self._active_jobs.get(memory_id)
        candidates = list(self._queues.get(memory_id, ()))
        if active_id:
            candidates.append(active_id)
        for jid in candidates:
            j = self._jobs.get(jid)
            if not j or j.status in TERMINAL_STATUSES:
                continue
            if ((j.source_path or "") == norm_source_path and j.sha256 == sha256
                    and (not requested_by.startswith('user:') and not j.requested_by.startswith('user:')
                         or j.requested_by == requested_by)):
                return jid
        return None

    def _pop_next_job_locked(self, memory_id: str) -> Optional[str]:
        queue = self._queues.get(memory_id)
        if not queue:
            return None
        job_id = queue.popleft()
        if not queue:
            self._queues.pop(memory_id, None)
        job = self._jobs[job_id]
        job.status = "running"
        job.started_at = _now()
        job.updated_at = _now()
        self._active_jobs[memory_id] = job_id
        return job_id

    def _finish_active_locked(self, memory_id: str, job_id: str) -> None:
        from hivemind_inference.selective_maintenance import finish_job
        job = self._jobs[job_id]
        finish_job(job.maintenance_ticket)
        job.authority_credential = None
        if self._active_jobs.get(memory_id) == job_id:
            self._active_jobs.pop(memory_id, None)
        self._release_automatic_batch_if_terminal_locked(self._jobs[job_id])
        self._trim_history_locked()

    def _release_automatic_batch_if_terminal_locked(self, job: IngestJob) -> None:
        batch = job._automatic_ontology
        if batch is not None and not any(
            item._automatic_ontology is batch and item.status not in TERMINAL_STATUSES
            for item in self._jobs.values()
        ):
            batch.documents.clear()

    def _release_content_locked(self, job: IngestJob) -> None:
        if job._content is not None:
            self._queued_bytes = max(0, self._queued_bytes - job._content_size)
            job._content = None
            job._metadata = None

    def _queue_position_locked(self, job: IngestJob) -> int:
        if self._active_jobs.get(job.memory_id) == job.job_id:
            return 1
        queue = self._queues.get(job.memory_id, ())
        try:
            return list(queue).index(job.job_id) + 2
        except ValueError:
            return 0

    def _job_payload(self, job: IngestJob) -> dict:
        payload = {
            "status": job.status,
            "job_id": job.job_id,
            "memory_id": job.memory_id,
            "source_path": job.source_path,
            "sha256": job.sha256,
            "filename": job.filename,
            "batch_id": job.batch_id,
            "current_step": job.current_step,
            "progress_percent": job.progress_percent,
            "created_entities": job.created_entities,
            "created_relations": job.created_relations,
            "document_id": job.document_id,
            "queue_position": self._queue_position_locked(job),
            "guarantee": job.guarantee,
            "created_at": job.created_at,
            "started_at": job.started_at,
            "updated_at": job.updated_at,
            "finished_at": job.finished_at,
            "polling": dict(NO_AUTO_POLLING_CONTRACT),
        }
        if job.error:
            payload["error"] = job.error
        if job.inference_error is not None:
            payload["inference_error"] = job.inference_error
        if job.purge_status:
            payload["purge_status"] = job.purge_status
        if job.purge_errors:
            payload["purge_errors"] = job.purge_errors
        if job.ontology_diagnostics is not None:
            payload["ontology_diagnostics"] = job.ontology_diagnostics
        if job._automatic_ontology is not None:
            payload["automatic_ontology"] = job._automatic_ontology.diagnostics
        if job.status in ("queued", "running"):
            payload["message"] = (
                f"Ingestion job {job.status} for '{job.memory_id}'. Do not wait for "
                "completion by default; use ingest_job_status for an explicit check."
            )
        return payload

    def _trim_history_locked(self) -> None:
        if len(self._jobs) <= self._max_history:
            return
        protected = set(self._active_jobs.values())
        for queue in self._queues.values():
            protected.update(queue)
        # Supprimer les plus anciens jobs terminaux
        for job_id, job in sorted(self._jobs.items(), key=lambda kv: kv[1].created_at):
            if len(self._jobs) <= self._max_history:
                break
            if job_id not in protected and job.status in TERMINAL_STATUSES:
                self._jobs.pop(job_id, None)


_queue_service: Optional[IngestQueueService] = None


def get_ingest_queue() -> IngestQueueService:
    global _queue_service
    if _queue_service is None:
        _queue_service = IngestQueueService()
    return _queue_service


def reset_ingest_queue_for_tests() -> None:
    global _queue_service
    _queue_service = None
