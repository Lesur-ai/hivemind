"""One initial batch's calibration, using the existing Graph and inference runtime.

The queue owns execution. Only admitted construction outputs survive restart;
clients resubmit the same batch to resume the existing best-effort queue.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from dataclasses import dataclass, field

import yaml

from hivemind_inference.records import ChatRequest

from ..config import get_settings
from .graph import get_graph_service
from .inference_runtime import get_inference_runtime
from .ingest_pipeline import CancelCheck, IngestCancelled
from .maintenance import get_maintenance_coordinator
from .ontology_validator import _validate_and_parse_ontology
from .ontology_construction import OntologyConstructionError, VALIDATION_REASONS

logger = logging.getLogger("mcp_memory.automatic_ontology")

# Closed resumption table. An identical resubmission resumes from admitted
# calls; the server itself never resubmits. Any other code is not resumable.
RESUBMIT = "resubmit_same_batch"
CORRECT_THEN_RESUBMIT = "correct_cause_then_resubmit_same_batch"
_RESUME_ACTIONS = {
    **dict.fromkeys((
        "inference_unavailable", "inference_timeout", "inference_rate_limited",
        "inference_invalid_response", "inference_retries_exhausted", "invalid_output",
        "automatic_ontology_interrupted_resubmit_batch",
    ), RESUBMIT),
    # Credentials, quota and storage are outside the bound profile digest.
    **dict.fromkeys((
        "inference_auth", "inference_quota_exhausted", "inference_incomplete",
        "inference_failed", "invalid_provider_result",
        "automatic_ontology_chat_not_configured", "automatic_ontology_state_or_storage_failed",
    ), CORRECT_THEN_RESUBMIT),
}
_SOURCE_CODES = {"invalid_documents", "document_text_checksum_mismatch", "empty_corpus"}


def batch_fingerprint(documents: list[dict]) -> str:
    manifest = sorted((doc["source_path"], doc["sha256"], doc["filename"])
                      for doc in documents)
    return hashlib.sha256(json.dumps(manifest, ensure_ascii=False).encode()).hexdigest()


@dataclass
class AutomaticOntologyBatch:
    created_at: str
    fingerprint: str
    documents: list[dict] = field(repr=False)
    ontology_yaml: str | None = field(default=None, repr=False)
    diagnostics: dict = field(default_factory=dict)
    _failure_code: str | None = None
    _rejection_reason: str | None = None

    async def check_memory_identity(self, memory_id: str) -> None:
        memory = await get_graph_service().get_memory(memory_id)
        if memory is None or memory.created_at.isoformat() != self.created_at:
            raise OntologyConstructionError("automatic_ontology_memory_changed")

    async def check_admission(self, memory_id: str) -> dict | None:
        """Caller holds exclusive admission; populated graphs are not migrated."""
        await self.check_memory_identity(memory_id)
        graph = get_graph_service()
        state = await graph.load_automatic_ontology(memory_id)
        if state is not None and state["batch_fingerprint"] != self.fingerprint:
            raise OntologyConstructionError("automatic_ontology_batch_mismatch")
        if state is None or state["ontology_yaml"] is None:
            stats = await graph.get_memory_stats(memory_id)
            if any((stats.document_count, stats.entity_count, stats.relation_count)):
                raise OntologyConstructionError("automatic_ontology_requires_empty_memory")
        return state

    async def prepare(self, memory_id: str, cancel_check: CancelCheck | None = None,
                      effect_guard=None, commit_factory=None) -> str:
        """``effect_guard`` (Hivemind LOCAL-2 #756) returns a hold code or ``None``;
        it is awaited before every durable checkpoint and the catalogue freeze."""
        if self._failure_code:
            raise OntologyConstructionError(self._failure_code, rejection_reason=self._rejection_reason)
        if self.ontology_yaml is not None:
            return self.ontology_yaml
        cancelled = False
        uncertain = False
        # Shared-preparation diagnostics: the step reached, the construction
        # ledger (admitted calls survive), and whether the freeze is known absent.
        phase, checkpoint, frozen = "admission", None, None

        def check_cancel() -> None:
            nonlocal cancelled
            if cancel_check and cancel_check():
                cancelled = True
                raise IngestCancelled("automatic_ontology_cancelled")

        async def check_effect() -> None:
            # Work of another auth mode epoch never leaves a durable effect; the
            # constructor propagates a checkpoint error unchanged, so the hold
            # code reaches the batch failure and the queue maps it to ``held``.
            code = None if effect_guard is None else await effect_guard()
            if code is not None:
                raise OntologyConstructionError(code)

        async def commit_effect(factory, run, outcome):
            nonlocal uncertain
            from ..auth.session_writer import commit_effect as commit
            from ..auth.native_reader import TicketDenied
            try:
                return await commit(factory, run, outcome)
            except TicketDenied as error:
                # Constructor callbacks may normalize exceptions. Retain the
                # missing receipt independently, without manufacturing fencing.
                uncertain = uncertain or str(error) == 'auth17_ticket_unavailable'
                raise

        try:
            async with get_maintenance_coordinator().maintenance(memory_id):
                check_cancel()
                state = await self.check_admission(memory_id)
                frozen = state is not None and state["ontology_yaml"] is not None
                if frozen:
                    self.ontology_yaml = state["ontology_yaml"]
                    self.diagnostics = self._diagnostics(state["checkpoint"])
                    return self.ontology_yaml

                # Import the constructor lazily: chosen ingestion does not depend
                # on calibration, and no provider is built during submission.
                from .ontology_construction import construct_ontology
                from ..server import _extract_text

                phase = "source_text"
                texts = []
                for doc in self.documents:
                    check_cancel()
                    text = await asyncio.to_thread(_extract_text, doc["content"], doc["filename"])
                    if not isinstance(text, str) or not text.strip():
                        raise OntologyConstructionError("automatic_ontology_document_has_no_text")
                    texts.append({"source_path": doc["source_path"], "text": text,
                                  "sha256": hashlib.sha256(text.encode()).hexdigest()})

                phase = "configuration"
                runtime = get_inference_runtime()
                profile = runtime.config.chat
                if profile is None:
                    raise OntologyConstructionError("automatic_ontology_chat_not_configured")
                profile_hash = hashlib.sha256(json.dumps(
                    profile.safe_snapshot(), sort_keys=True, separators=(",", ":"),
                ).encode()).hexdigest()
                phase = "checkpoint"
                if state is not None:
                    envelope = state["checkpoint"]
                    if (envelope.get("profile_sha256") != profile_hash
                            or not isinstance(envelope.get("construction"), dict)):
                        raise OntologyConstructionError("automatic_ontology_profile_changed")
                    checkpoint = envelope["construction"]
                else:
                    checkpoint = {}
                phase = "construction"
                provider = runtime.chat_provider()

                async def complete(messages, response_schema_json):
                    # A completed call must reach the constructor's checkpoint;
                    # observe cancellation only before the next provider call.
                    check_cancel()
                    return await provider.complete(ChatRequest(
                        messages=messages,
                        response_schema_json=response_schema_json,
                        timeout_seconds=get_settings().extraction_timeout_seconds,
                        reasoning_effort=profile.reasoning_effort,
                        retry_policy="none",
                    ))

                async def save(value):
                    await check_effect()
                    await commit_effect(commit_factory, lambda: get_graph_service().save_automatic_ontology(
                        memory_id, expected_created_at=self.created_at,
                        batch_fingerprint=self.fingerprint,
                        checkpoint={"profile_sha256": profile_hash, "construction": value},
                    ), {'phase': 'checkpoint', 'memory_id': memory_id, 'batch_fingerprint': self.fingerprint})

                # UTF-8 bytes conservatively upper-bound text tokens. Reserve
                # generation and framing; measured usage remains provider-native.
                input_budget = profile.context_window - profile.max_output_tokens - 1024
                result = await construct_ontology(
                    texts, checkpoint=checkpoint, complete=complete,
                    save_checkpoint=save, input_budget_bytes=input_budget,
                )
                phase = "catalogue"
                catalogue = result["catalogue"]
                ontology_yaml = yaml.safe_dump({
                    "name": "auto_" + result["catalogue_sha256"][:16],
                    "version": "1.0",
                    "description": "Corpus-derived documentary ontology (Hivemind D1/D2).",
                    "context": "Classify only the meanings supported by the document.",
                    **catalogue,
                }, sort_keys=False, allow_unicode=True)
                validation, _ = _validate_and_parse_ontology(ontology_yaml)
                if not validation["valid"]:
                    raise OntologyConstructionError("automatic_ontology_catalogue_not_supported")
                check_cancel()
                phase = "freeze"
                await check_effect()
                await commit_effect(commit_factory, lambda: get_graph_service().save_automatic_ontology(
                    memory_id, expected_created_at=self.created_at,
                    batch_fingerprint=self.fingerprint,
                    # Frozen catalogues never resume construction: drop its
                    # source quotes and call ledger before document ingestion.
                    checkpoint={"profile_sha256": profile_hash,
                                "diagnostics": {
                                    "method": result["method"],
                                    "catalogue_sha256": result["catalogue_sha256"],
                                    "entity_types": len(catalogue["entity_types"]),
                                    "relation_types": len(catalogue["relation_types"]),
                                    "usage": result["usage"],
                                }},
                    ontology_yaml=ontology_yaml,
                ), {'phase': 'freeze', 'memory_id': memory_id, 'batch_fingerprint': self.fingerprint})
                self.ontology_yaml = ontology_yaml
                self.diagnostics = {
                    "method": result["method"],
                    "catalogue_sha256": result["catalogue_sha256"],
                    "entity_types": len(catalogue["entity_types"]),
                    "relation_types": len(catalogue["relation_types"]),
                    "usage": result["usage"],
                }
                return ontology_yaml
        except asyncio.CancelledError:
            self._record_failure("automatic_ontology_interrupted_resubmit_batch", phase, {}, checkpoint, frozen)
            raise
        except IngestCancelled:
            self._record_failure("automatic_ontology_interrupted_resubmit_batch", phase, {}, checkpoint, frozen)
            raise
        except OntologyConstructionError as exc:
            if uncertain:
                self._record_failure('auth17_ticket_unavailable', phase, {}, checkpoint, frozen)
                raise OntologyConstructionError(self._failure_code) from None
            if cancelled:
                # The reusable constructor normalizes caller exceptions after
                # checkpointing. Restore the queue's cancellation contract.
                self._record_failure("automatic_ontology_interrupted_resubmit_batch", phase, {}, checkpoint, frozen)
                raise IngestCancelled("automatic_ontology_cancelled") from None
            self._rejection_reason = exc.rejection_reason
            self._record_failure(str(exc), phase, exc.detail, checkpoint, frozen)
            raise
        except Exception:
            # Source text, catalogue definitions and provider payloads must not
            # enter the job error or an exception traceback emitted by the queue.
            self._record_failure('auth17_ticket_unavailable' if uncertain else
                                 'automatic_ontology_state_or_storage_failed', phase, {}, checkpoint, frozen)
            raise OntologyConstructionError(self._failure_code, rejection_reason=self._rejection_reason) from None
        finally:
            # Jobs keep their own bounded payload; history never pins the corpus.
            self.documents.clear()

    def _record_failure(self, code: str, phase: str, detail: dict, checkpoint, frozen) -> None:
        """Record the one failure every job of this batch shares (value-free)."""
        self._failure_code = code
        if code.startswith("checkpoint_") or code == "invalid_construction_input":
            phase = "checkpoint"
        elif code in _SOURCE_CODES:
            phase = "source_text"
        phase = detail.get("phase", phase)
        calls = checkpoint.get("calls") if isinstance(checkpoint, dict) else None
        action = _RESUME_ACTIONS.get(code)
        preparation = {
            "status": "held" if code == 'auth17_ticket_unavailable' else "failed",
            "scope": "batch", "phase": phase, "code": code,
            "category": detail.get("category"),
            "diagnostic": detail.get("diagnostic"),
            "rejection_reason": self._rejection_reason,
            "validation_reason": detail.get("validation_reason") if detail.get("validation_reason") in VALIDATION_REASONS else None,
            "correlation_id": detail.get("correlation_id"),
            "response_sha256": detail.get("response_sha256"),
            "logical_call_sha256": detail.get("logical_call_sha256"),
            # Durable across resubmissions: clients bound their own resumptions.
            "logical_call_attempts": detail.get("attempts"),
            "admitted_calls": len(calls) if isinstance(calls, dict) else 0,
            # A lost report can follow a completed freeze. Only a confirmed
            # failure before freeze establishes absence; otherwise stay unknown.
            "catalogue_frozen": None if code == 'auth17_ticket_unavailable' else (False if frozen is False else None),
            "resumable": action is not None,
            "resume_action": action,
        }
        self.diagnostics = {"failure_reason": code,
                            **({"rejection_reason": self._rejection_reason} if self._rejection_reason else {}),
                            "preparation": preparation}
        logger.warning(
            "Automatic ontology preparation failed for the whole batch: code=%s phase=%s "
            "category=%s correlation_id=%s resumable=%s",
            code, phase, preparation["category"], preparation["correlation_id"], preparation["resumable"],
        )

    @staticmethod
    def _diagnostics(checkpoint: dict) -> dict:
        # A resumed freeze needs no new inference. Its checkpoint retains only
        # the profile fingerprint and these source-free diagnostics.
        return {**checkpoint.get("diagnostics", {}), "resumed": True}
