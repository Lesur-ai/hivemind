"""One lifecycle-owned dependency heartbeat; HTTP/MCP/analytics only read it."""

from __future__ import annotations

import asyncio
import copy
import logging
import time
from contextlib import suppress
from datetime import datetime, timedelta, timezone

from .inference_runtime import PROBE_TIMEOUT_SECONDS, build_llmaas_health_blocks

logger = logging.getLogger("live_mem.health")
INTERVAL_SECONDS = 30
STALE_AFTER_SECONDS = 90
# A running job no worker has renewed for this long blocks its space's lane:
# held by an unsettled effect the worker cannot settle itself (an unknown
# DELETE), or left by a stopped worker (#3133). A write the live worker can
# settle is settled well within it.
HELD_JOB_AFTER_SECONDS = 300
_monotonic = time.monotonic


async def _collect():
    from .storage import get_storage
    from .local_mode import space_visible

    storage = get_storage()

    async def storage_probe():
        try:
            return await asyncio.wait_for(storage.test_connection(), PROBE_TIMEOUT_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("health: storage probe failed (%s)", type(exc).__name__)
            return {"status": "error", "message": "S3 unreachable"}

    async def count_spaces():
        try:
            prefixes = await asyncio.wait_for(storage.list_prefixes(""), PROBE_TIMEOUT_SECONDS)
            return sum(not p.startswith("_") and space_visible(p.rstrip("/")) for p in prefixes)
        except asyncio.CancelledError:
            raise
        except Exception:
            return -1

    s3, inference, spaces, jobs = await asyncio.gather(
        storage_probe(), build_llmaas_health_blocks(), count_spaces(), held_jobs()
    )
    public, authenticated = inference
    services = {"s3": s3, "llmaas": public}
    private = {"s3": copy.deepcopy(s3), "llmaas": authenticated}
    if jobs is not None:
        services["jobs"], private["jobs"] = jobs, copy.deepcopy(jobs)
    return services, private, spaces


async def held_jobs(now=None):
    """Count running jobs whose lease ended long ago; ``None`` without an authority store.

    One read through the one-running-per-space index. The block carries a
    count only: no space, job or tenant identifier. It adds ``recovering`` while
    the live worker runs its startup recovery, before it dispatches any job (#4310).
    """
    from ..config import get_settings
    from .auth_runtime import get_auth_runtime
    from .job_recovery import announced_worker

    runtime = get_auth_runtime()
    store = getattr(runtime, "authority", None) if runtime is not None else None
    if store is None:
        return None
    moment = now or datetime.now(timezone.utc)
    current, cutoff = (at.isoformat(timespec="microseconds").replace("+00:00", "Z")
                       for at in (moment, moment - timedelta(seconds=HELD_JOB_AFTER_SECONDS)))
    try:
        from hivemind_authority.loader import offload_read

        rows = await asyncio.wait_for(
            offload_read(store, store.read, None, lambda q: q.running_jobs()), PROBE_TIMEOUT_SECONDS
        )
        held = sum(1 for row in rows if row["lease_until"] is not None and row["lease_until"] <= cutoff)
        recovering = False
        announced = await asyncio.to_thread(announced_worker, get_settings())
        if announced is not None:
            lease = await asyncio.wait_for(
                offload_read(store, store.read, None, lambda q: q.get("worker_lease", (1,))), PROBE_TIMEOUT_SECONDS
            )
            # A worker that stopped during recovery leaves its marker, not a live lease of that term.
            recovering = (lease is not None and lease["lease_until"] > current
                          and (lease["worker_id"], lease["term"]) == announced)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("health: held job read failed (%s)", type(exc).__name__)
        return {"status": "error", "held_jobs": -1}
    block = {"status": "warning" if held or recovering else "ok", "held_jobs": held}
    return block | {"recovering": True} if recovering else block


class ServiceHealthHeartbeat:
    def __init__(self):
        self._task = None
        self._public = self._authenticated = None
        self._completed = None
        self._checked_at = self._expires_at = None
        self._spaces = -1

    async def sample(self):
        try:
            public, authenticated, spaces = await _collect()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("health: heartbeat unavailable (%s)", type(exc).__name__)
            public = authenticated = None
            spaces = -1
        # Only completed samples publish. Readers never see a partial mutation.
        now = datetime.now(timezone.utc)
        self._public, self._authenticated, self._spaces = public, authenticated, spaces
        self._checked_at = now.isoformat()
        self._expires_at = (now + timedelta(seconds=STALE_AFTER_SECONDS)).isoformat()
        self._completed = _monotonic()

    def snapshot(self, *, authenticated=False):
        freshness = "unavailable" if self._public is None else (
            "stale" if _monotonic() - self._completed >= STALE_AFTER_SECONDS else "fresh"
        )
        # Stale/failed data never claims current availability, on either API.
        services = (self._authenticated if authenticated else self._public) if freshness == "fresh" else {}
        result = {
            "services": copy.deepcopy(services or {}),
            "checked_at": self._checked_at,
            "expires_at": self._expires_at,
            "freshness": freshness,
        }
        if authenticated:
            result["spaces_count"] = self._spaces if freshness == "fresh" else -1
        return result

    async def _run(self):
        while True:
            await self.sample()
            await asyncio.sleep(INTERVAL_SECONDS)

    async def start(self):
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="service-health-heartbeat")

    async def close(self):
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        self._public = self._authenticated = None
        self._completed = self._checked_at = self._expires_at = None
        self._spaces = -1


_heartbeat = ServiceHealthHeartbeat()


async def start_service_health():
    await _heartbeat.start()


async def stop_service_health():
    await _heartbeat.close()


def service_health_snapshot(*, authenticated=False):
    return _heartbeat.snapshot(authenticated=authenticated)


def overall_status(snapshot):
    if snapshot["freshness"] != "fresh":
        return "unhealthy"
    services = snapshot["services"]
    if services.get("s3", {}).get("status") != "ok":
        return "unhealthy"
    inference = services.get("llmaas", {})
    roles = [inference.get(role, inference if role == "chat" else {}) for role in ("chat", "embedding")]
    # A blocked lane degrades the service; it never makes Core unhealthy (HTTP 503).
    jobs = services.get("jobs", {"status": "ok"})
    return "healthy" if all(role.get("status") == "ok" for role in roles) and jobs.get("status") == "ok" else "degraded"
