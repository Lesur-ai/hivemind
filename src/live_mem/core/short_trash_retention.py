"""Daily system pass that enforces ``SHORT_TRASH_RETENTION_DAYS`` (#3759).

The retention of the SHORT trash is an instance setting, so the system applies
it to every space, whether or not the space is consolidated again. One Core
task runs a pass shortly after start and then every 24 hours. Each pass walks
every eligible space and, in each, the whole trash by exact pages; it deletes
only entries that validate and are expired under the current setting.

Authority-store mode: each delete is a MID effect of ``TrashRetentionIdentity``
(``system``/``system`` audit), admitted at every effect (tenant active, space
active and same incarnation, not Mesh-bound, no maintenance pause) behind the
direct-local write guard. Local mode ``off``: each delete proves the admitted
epoch and the maintenance pause through ``LocalJobStorage``. A space or entry
that is refused is counted and left for the next pass; the pass goes on.

The pass logs closed counters only: never a key or content.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import Counter
from datetime import datetime, timezone

from hivemind_authority.loader import offload_read

logger = logging.getLogger("live_mem.short_trash_retention")

INTERVAL_SECONDS = 24 * 3600
FIRST_PASS_DELAY_SECONDS = 300

_task: asyncio.Task | None = None
_last: dict | None = None


def status() -> dict | None:
    """Counters of the last completed pass, or ``None`` before the first."""
    return None if _last is None else dict(_last)


def _skip_reason(row, tenants) -> str | None:
    tenant = tenants.get(row["tenant_id"])
    if tenant is None or tenant["status"] != "active":
        return "tenant_inactive"
    if row["status"] != "active" or row["retired_at"] is not None:
        return "space_inactive"
    if row["mesh_bound"] or row["mesh_transition_id"] is not None:
        return "mesh_bound"
    return None


async def _purge_native(runtime, identity, moment) -> dict:
    from . import short_trash
    from .write_sink import DirectLocalWriteSink

    space = identity.space_id
    await runtime.mid.authorize(identity, space, "")
    storage = runtime.storage
    sink = DirectLocalWriteSink(storage=storage, space_id=space)
    last = {}

    async def read(key):
        last.clear()
        observed = await storage.read_exact_observation(key, max_bytes=short_trash.ENTRY_BYTES)
        if observed is None:
            return None
        last[key] = observed
        try:
            return observed.content.decode("utf-8")
        except UnicodeError:
            return ""  # Never valid: kept and counted as invalid.

    async def delete(key, raw):
        observed = last.pop(key)
        await sink._assert_mutation_allowed([key])
        # Conditional on the bytes just read: a restore or replacement in
        # between makes the effect fail, never delete other bytes.
        await runtime.mid.commit(identity, space, "", key, "delete", raw, observed.etag, raw)

    return await short_trash.purge(storage.list_exact_page, read, delete, space, now=moment)


async def _purge_local(storage, space, moment) -> dict:
    from . import short_trash
    from .local_mode import LocalJobStorage, automatic_submission
    from .write_sink import DirectLocalWriteSink

    guarded = LocalJobStorage(storage, automatic_submission(), space)
    sink = DirectLocalWriteSink(storage=storage, space_id=space)

    async def read(key):
        return await storage.get(key)

    async def delete(key, raw):
        from .locks import get_lock_manager
        from .publication_apply import _settled
        # Consolidation (retain) and restore change entries under this lock;
        # the entry is deleted only if it still holds the bytes judged expired.
        async with get_lock_manager().consolidation(space):
            if await storage.get(key) != raw:
                raise short_trash.TrashError("trash_conflict")
            await sink._assert_mutation_allowed([key])
            # #3886: a cancellation waits for the guarded delete to settle, so
            # the lock never lets a renewal in under an in-flight delete.
            await _settled(guarded.delete(key))

    return await short_trash.purge(storage.list_exact_page, read, delete, space, now=moment)


async def _local_spaces(runtime) -> list[str]:
    """Common, active, non-Mesh spaces of the ``off`` deployment's tenant."""
    from .local_mode import current_mode_state, space_visible
    state = current_mode_state()
    if state is None or state.mode != "off" or not state.store_bound:
        return []
    snapshot = await offload_read(runtime.authority, runtime.authority_snapshot)
    deployment = snapshot.deployment
    if ((deployment["auth_mode"], deployment["auth_mode_epoch"]) != ("off", state.epoch)
            or deployment["instance_id"] != state.origin_instance_id):
        return []
    tenant = deployment["default_tenant_id"]
    return sorted(row["space_id"] for row in snapshot.tables["spaces"]
                  if row["tenant_id"] == tenant and row["kind"] == "common"
                  and row["status"] == "active" and row["retired_at"] is None
                  and not row["mesh_bound"] and space_visible(row["space_id"]))


async def run_pass(now: datetime | None = None) -> dict:
    """One pass over every space; returns closed counters."""
    from .auth_runtime import get_auth_runtime
    from .auth_trash_retention import TrashRetentionIdentity
    from .local_mode import local_mode_active
    from .storage import get_storage

    moment = now or datetime.now(timezone.utc)
    totals = Counter()
    runtime = get_auth_runtime()
    if runtime is None or getattr(runtime, "authority", None) is None:
        totals["skipped_no_authority"] += 1
    elif local_mode_active():
        storage = get_storage()
        for space in await _local_spaces(runtime):
            try:
                totals.update(await _purge_local(storage, space, moment))
                totals["spaces"] += 1
            except asyncio.CancelledError:
                raise
            except Exception:
                totals["skipped_refused"] += 1
    else:
        snapshot = await offload_read(runtime.authority, runtime.authority_snapshot)
        tenants = {row["tenant_id"]: row for row in snapshot.tables["tenants"]}
        for row in sorted(snapshot.tables["spaces"], key=lambda r: r["space_id"]):
            reason = _skip_reason(row, tenants)
            if reason is not None:
                totals["skipped_" + reason] += 1
                continue
            try:
                identity = TrashRetentionIdentity(row["space_id"], row["created_at"])
                totals.update(await _purge_native(runtime, identity, moment))
                totals["spaces"] += 1
            except asyncio.CancelledError:
                raise
            except Exception:
                totals["skipped_refused"] += 1
    result = dict(sorted(totals.items()))
    logger.info("SHORT trash retention pass: %s",
                " ".join(f"{name}={value}" for name, value in result.items()) or "nothing")
    return result


async def _loop() -> None:
    global _last
    await asyncio.sleep(FIRST_PASS_DELAY_SECONDS)
    while True:
        try:
            _last = await run_pass()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.warning("SHORT trash retention pass failed (%s); next pass in 24 h", type(error).__name__)
        await asyncio.sleep(INTERVAL_SECONDS)


async def start_trash_retention() -> None:
    global _task
    if _task is None:
        _task = asyncio.create_task(_loop(), name="short-trash-retention")


async def stop_trash_retention() -> None:
    global _task
    task, _task = _task, None
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
